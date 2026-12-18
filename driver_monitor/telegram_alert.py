"""Cảnh báo Telegram cho người quản lý.

Khi tài xế NGỦ GỤC hoặc có NGƯỜI LẠ ngồi ghế lái, bot gửi ngay vào điện thoại quản lý:
ảnh chụp từ camera + tên tài xế + biển số + tốc độ + link vị trí GPS. Khi tài xế tỉnh lại,
bot trả lời vào tin đó "Đã tỉnh lại sau X s".

Quản lý có thể nhắn lệnh cho bot: /trangthai /vitri /anh /homnay

Cấu hình trong driver_monitor/.env (không đưa lên GitHub), xem .env.example.
Mọi lệnh gọi mạng chạy trong luồng nền: mất mạng hay Telegram lỗi cũng không làm chậm
vòng lặp camera và không ảnh hưởng còi ESP32.
Chỉ dùng thư viện chuẩn của Python (urllib), không cần cài thêm gì.
"""

from __future__ import annotations

import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ENV = os.path.join(HERE, ".env")

AWAKE, SLEEPY, ASLEEP, NO_FACE = "AWAKE", "SLEEPY", "ASLEEP", "NO_FACE"
STRANGER, DRIVER_ON = "STRANGER", "DRIVER_ON"
UNKNOWN_ID = "UNKNOWN"

STATE_VI = {AWAKE: "Tỉnh táo", SLEEPY: "Buồn ngủ", ASLEEP: "Ngủ gục", NO_FACE: "Không thấy mặt"}
TITLE = {
    ASLEEP: "🚨 NGỦ GỤC",
    SLEEPY: "⚠️ BUỒN NGỦ",
    STRANGER: "⚠️ NGƯỜI LẠ ĐANG NGỒI GHẾ LÁI",
    DRIVER_ON: "🟢 TÀI XẾ NHẬN CA",
}
LABEL_VI = {"alert": "tỉnh táo", "drowsy": "nhắm mắt", "yawning": "ngáp"}
ENV_KEYS = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_IDS", "TELEGRAM_NOTIFY", "BUS_PLATE", "ROUTE_ID", "TELEGRAM_API")


# ----------------------------------------------------------------------------
# Cấu hình
def load_env(path: str = DEFAULT_ENV) -> dict:
    """Đọc file KEY=VALUE (bỏ dòng trống và dòng #). Biến môi trường cùng tên được ưu tiên."""
    values: dict[str, str] = {}
    if path and os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                else:
                    v = v.split(" #", 1)[0].strip()
                values[k.strip()] = v
    for k in ENV_KEYS:
        if os.environ.get(k):
            values[k] = os.environ[k]
    return values


def _parse_ids(text: str) -> list[int]:
    ids = []
    for part in (text or "").replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            ids.append(int(part))
    return ids


@dataclass
class TelegramConfig:
    token: str = ""
    chat_ids: list[int] = field(default_factory=list)
    notify: set[str] = field(default_factory=lambda: {ASLEEP, STRANGER})
    plate: str = "43B-028.45"
    route_id: str = "05"
    api_base: str = "https://api.telegram.org"
    cooldown_s: float = 60.0

    @classmethod
    def from_env(cls, env: dict) -> "TelegramConfig":
        notify = {t.strip().upper() for t in env.get("TELEGRAM_NOTIFY", "ASLEEP,STRANGER").split(",") if t.strip()}
        return cls(
            token=env.get("TELEGRAM_BOT_TOKEN", "").strip(),
            chat_ids=_parse_ids(env.get("TELEGRAM_CHAT_IDS", "")),
            notify=notify,
            plate=env.get("BUS_PLATE", "43B-028.45") or "43B-028.45",
            route_id=env.get("ROUTE_ID", "05") or "05",
            api_base=(env.get("TELEGRAM_API") or "https://api.telegram.org").rstrip("/"),
        )

    @property
    def configured(self) -> bool:
        return bool(self.token)


# ----------------------------------------------------------------------------
# Vị trí GPS mới nhất (từ MQTT telemetry của ESP32)
class GpsCache:
    def __init__(self, max_age_s: float = 30.0):
        self.max_age_s = max_age_s
        self._lock = threading.Lock()
        self._data: dict | None = None

    def update(self, payload: dict) -> None:
        try:
            lat, lng = float(payload["lat"]), float(payload["lng"])
        except (KeyError, TypeError, ValueError):
            return
        speed = payload.get("speed")
        try:
            speed = float(speed) if speed is not None else None
        except (TypeError, ValueError):
            speed = None
        with self._lock:
            self._data = {"lat": lat, "lng": lng, "speed": speed,
                          "demo": payload.get("source") == "demo" or payload.get("gpsFix") is False,
                          "t": time.monotonic()}

    def get(self) -> dict | None:
        with self._lock:
            d = self._data
        if d is None or time.monotonic() - d["t"] > self.max_age_s:
            return None
        return dict(d)


# ----------------------------------------------------------------------------
# Từ trạng thái từng khung hình -> sự kiện cần báo
@dataclass
class Signal:
    kind: str                # "begin" | "end" | "stranger" | "driver_on"
    type: str                # ASLEEP / SLEEPY / STRANGER / DRIVER_ON
    key: str                 # mã đợt (để trả lời đúng tin khi tỉnh lại)
    info: dict = field(default_factory=dict)


@dataclass
class Shift:
    driver_id: str | None = None
    driver_name: str | None = None
    started: datetime = field(default_factory=lambda: datetime.now().astimezone())
    t_start: float = 0.0
    n_asleep: int = 0
    n_sleepy: int = 0
    n_stranger: int = 0
    longest_asleep_s: float = 0.0

    def minutes(self, t: float) -> float:
        return max(0.0, (t - self.t_start) / 60.0)

    def score(self, t: float) -> int:
        return safety_score(self.minutes(t), self.n_asleep, self.n_sleepy, self.n_stranger)


def safety_score(minutes: float, n_asleep: int, n_sleepy: int, n_stranger: int) -> int:
    """Điểm an toàn của ca lái: 100 trừ điểm phạt mỗi giờ lái (ca dưới 1 giờ tính như 1 giờ)."""
    hours = max(minutes / 60.0, 1.0)
    penalty = (10 * n_asleep + 4 * n_sleepy + 15 * n_stranger) / hours
    return max(0, round(100 - penalty))


class AlertTracker:
    """Logic thuần (không mạng, không camera) để test được."""

    def __init__(self, stranger_cooldown_s: float = 300.0):
        self.stranger_cooldown_s = stranger_cooldown_s
        self.state: str | None = None
        self._ep: dict | None = None
        self._last_ident: str | None = None
        self._last_stranger = -1e9
        self.shift: Shift | None = None

    def update(self, t: float, state: str, ident, info: dict | None = None) -> list[Signal]:
        info = info or {}
        out: list[Signal] = []
        if self.shift is None:
            self.shift = Shift(t_start=t)

        # Danh tính: nhận ca / người lạ
        if ident is not None:
            if ident.id != UNKNOWN_ID:
                if self.shift.driver_id is None:
                    self.shift.driver_id, self.shift.driver_name = ident.id, ident.name
                    out.append(Signal("driver_on", DRIVER_ON, uuid.uuid4().hex, {"score": ident.score}))
                elif self.shift.driver_id != ident.id:
                    self.shift = Shift(driver_id=ident.id, driver_name=ident.name, t_start=t)
                    out.append(Signal("driver_on", DRIVER_ON, uuid.uuid4().hex, {"score": ident.score}))
            elif self._last_ident != UNKNOWN_ID and t - self._last_stranger >= self.stranger_cooldown_s:
                self._last_stranger = t
                self.shift.n_stranger += 1
                out.append(Signal("stranger", STRANGER, uuid.uuid4().hex, {"score": ident.score}))
        self._last_ident = ident.id if ident is not None else None

        # Đợt ngủ gục / buồn ngủ
        if state != self.state:
            if self._ep is not None:
                ep = self._ep
                dur = t - ep["t"]
                if ep["type"] == ASLEEP:
                    self.shift.longest_asleep_s = max(self.shift.longest_asleep_s, dur)
                out.append(Signal("end", ep["type"], ep["key"], {"duration_s": dur, "next": state}))
                self._ep = None
            if state in (ASLEEP, SLEEPY):
                if state == ASLEEP:
                    self.shift.n_asleep += 1
                else:
                    self.shift.n_sleepy += 1
                self._ep = {"type": state, "t": t, "key": uuid.uuid4().hex}
                out.append(Signal("begin", state, self._ep["key"], dict(info)))
            self.state = state
        return out


# ----------------------------------------------------------------------------
# Soạn nội dung tin nhắn
def _fmt_s(x: float) -> str:
    return f"{x:.1f}".replace(".", ",")


def gps_line(gps: dict | None) -> str:
    if not gps:
        return "📍 Chưa có vị trí GPS (ESP32 chưa gửi telemetry)"
    demo = " (vị trí giả lập, GPS chưa bắt được vệ tinh)" if gps.get("demo") else ""
    return f"📍 https://maps.google.com/?q={gps['lat']:.6f},{gps['lng']:.6f}{demo}"


def driver_line(shift: Shift | None, ident=None) -> str:
    if ident is not None and ident.id == UNKNOWN_ID:
        return f"Người ngồi ghế lái: KHÔNG KHỚP tài xế đã đăng ký (giống nhất {round(ident.score * 100)}%)"
    if shift is not None and shift.driver_id:
        score = f", khớp {round(ident.score * 100)}%" if ident is not None and ident.id == shift.driver_id else ""
        return f"Tài xế: {shift.driver_name} ({shift.driver_id}{score})"
    return "Tài xế: chưa xác thực khuôn mặt"


def alert_caption(kind: str, cfg: TelegramConfig, shift: Shift | None, ident, info: dict,
                  gps: dict | None, when: datetime) -> str:
    lines = [f"{TITLE.get(kind, kind)} – Xe {cfg.plate} · Tuyến {cfg.route_id}", driver_line(shift, ident)]
    detail = []
    if info.get("reason"):  # "Nhắm mắt 2.0s" -> "Nhắm mắt 2,0 s"
        detail.append(re.sub(r"(\d)\.(\d)s\b", r"\1,\2 s", str(info["reason"])))
    if info.get("label"):
        detail.append(f"AI: {LABEL_VI.get(info['label'], info['label'])} {round((info.get('conf') or 0) * 100)}%")
    detail.append(when.strftime("%H:%M:%S %d/%m"))
    if gps and gps.get("speed") is not None:
        detail.append(f"{gps['speed']:.0f} km/h")
    lines.append(" · ".join(detail))
    lines.append(gps_line(gps))
    return "\n".join(lines)


# ----------------------------------------------------------------------------
# Telegram Bot API (urllib)
class TelegramError(Exception):
    pass


class TelegramApi:
    def __init__(self, token: str, base: str = "https://api.telegram.org", timeout: float = 15.0):
        self.token = token
        self.base = base.rstrip("/")
        self.timeout = timeout

    def call(self, method: str, params: dict | None = None, files: dict | None = None,
             timeout: float | None = None):
        url = f"{self.base}/bot{self.token}/{method}"
        params = {k: v for k, v in (params or {}).items() if v is not None}
        if files:
            body, ctype = _multipart(params, files)
        else:
            body = urllib.parse.urlencode(
                {k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in params.items()}).encode()
            ctype = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=body, headers={"Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:  # Telegram trả lỗi dạng JSON kèm mô tả
            try:
                data = json.loads(e.read().decode("utf-8"))
            except Exception:
                raise TelegramError(f"HTTP {e.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise TelegramError(f"Không kết nối được Telegram: {getattr(e, 'reason', e)}") from None
        if not data.get("ok"):
            raise TelegramError(data.get("description") or "lỗi không rõ")
        return data.get("result")


def _multipart(params: dict, files: dict) -> tuple[bytes, str]:
    boundary = "----danabus" + uuid.uuid4().hex
    parts = []
    for k, v in params.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n'.encode() + str(v).encode("utf-8") + b"\r\n")
    for k, (filename, content, ctype) in files.items():
        head = (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{filename}"\r\n'
                f"Content-Type: {ctype}\r\n\r\n").encode()
        parts.append(head + content + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class TelegramNotifier:
    """Gửi tin trong luồng nền (hàng đợi) + nhận lệnh bằng long-polling getUpdates."""

    def __init__(self, api: TelegramApi, chat_ids: list[int], on_command=None, poll: bool = True):
        self.api = api
        self.chat_ids = list(chat_ids)
        self.on_command = on_command
        self.ok: bool | None = None          # None = chưa gửi lần nào
        self.last_error = ""
        self.sent = 0
        self._q: queue.Queue = queue.Queue(maxsize=50)
        self._msgs: dict[str, list[tuple[int, int]]] = {}
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._run, name="telegram-send", daemon=True)
        self._worker.start()
        self._poller = None
        if poll:
            self._poller = threading.Thread(target=self._poll, name="telegram-poll", daemon=True)
            self._poller.start()

    # ---- gửi ----
    def send_photo(self, key: str | None, caption: str, jpeg: bytes | None) -> None:
        self._put(("photo", key, caption, jpeg))

    def send_text(self, text: str, reply_key: str | None = None) -> None:
        self._put(("text", reply_key, text, None))

    @property
    def pending(self) -> int:
        return self._q.qsize()

    def _put(self, job) -> None:
        try:
            self._q.put_nowait(job)
        except queue.Full:
            print("[TELEGRAM] Hàng đợi đầy, bỏ qua 1 tin.")

    def _run(self) -> None:
        while not (self._stop.is_set() and self._q.empty()):
            try:
                kind, key, text, jpeg = self._q.get(timeout=0.3)
            except queue.Empty:
                continue
            for chat in self.chat_ids:
                try:
                    if kind == "photo" and jpeg:
                        res = self.api.call("sendPhoto", {"chat_id": chat, "caption": text[:1024]},
                                            files={"photo": ("canh-bao.jpg", jpeg, "image/jpeg")}, timeout=20)
                    else:
                        reply = next((m for c, m in self._msgs.get(key or "", []) if c == chat), None)
                        res = self.api.call("sendMessage", {
                            "chat_id": chat, "text": text,
                            "reply_parameters": {"message_id": reply, "allow_sending_without_reply": True} if reply else None,
                            "link_preview_options": {"is_disabled": True},
                        })
                    if key and kind == "photo":
                        self._msgs.setdefault(key, []).append((chat, res["message_id"]))
                    self.sent += 1
                    self._set_ok(True)
                except Exception as e:  # mạng lỗi: báo 1 lần, không làm hỏng chương trình
                    self._set_ok(False, str(e))

    def _set_ok(self, ok: bool, err: str = "") -> None:
        if ok and self.ok is not True:
            print("[TELEGRAM] Gửi tin thành công.")
        if not ok and (self.ok is not False or err != self.last_error):
            print(f"[TELEGRAM] Lỗi gửi tin: {err}")
        self.ok, self.last_error = ok, err

    # ---- nhận lệnh ----
    def _poll(self) -> None:
        offset = None
        try:  # bỏ qua tin cũ gửi lúc chương trình chưa chạy
            old = self.api.call("getUpdates", {"offset": -1, "timeout": 0})
            if old:
                offset = old[-1]["update_id"] + 1
        except Exception:
            pass
        while not self._stop.is_set():
            try:
                updates = self.api.call("getUpdates", {"offset": offset, "timeout": 20,
                                                       "allowed_updates": ["message"]}, timeout=30)
            except Exception:
                self._stop.wait(5)
                continue
            for u in updates or []:
                offset = u["update_id"] + 1
                msg = u.get("message") or {}
                try:
                    self._handle(msg)
                except Exception as e:
                    print(f"[TELEGRAM] Lỗi xử lý lệnh: {e}")

    def _handle(self, msg: dict) -> None:
        text = (msg.get("text") or "").strip()
        chat = (msg.get("chat") or {}).get("id")
        if not text.startswith("/") or chat is None:
            return
        cmd = text.split()[0].split("@")[0].lower()
        if chat not in self.chat_ids:
            if cmd in ("/start", "/id"):
                self.api.call("sendMessage", {"chat_id": chat, "text":
                              f"Chat id của bạn: {chat}\nThêm số này vào TELEGRAM_CHAT_IDS trong file "
                              f"driver_monitor/.env rồi chạy lại chương trình để nhận cảnh báo."})
            return
        reply = self.on_command(cmd) if self.on_command else None
        if not reply:
            return
        kind = reply[0]
        if kind == "photo" and reply[1]:
            self.api.call("sendPhoto", {"chat_id": chat, "caption": reply[2][:1024]},
                          files={"photo": ("camera.jpg", reply[1], "image/jpeg")}, timeout=20)
        elif kind == "location":
            _, lat, lng, text = reply
            self.api.call("sendLocation", {"chat_id": chat, "latitude": lat, "longitude": lng})
            self.api.call("sendMessage", {"chat_id": chat, "text": text, "link_preview_options": {"is_disabled": True}})
        else:
            self.api.call("sendMessage", {"chat_id": chat, "text": reply[-1], "link_preview_options": {"is_disabled": True}})

    def close(self, timeout: float = 3.0) -> None:
        self._stop.set()
        self._worker.join(timeout)


# ----------------------------------------------------------------------------
# Ảnh chụp kèm dòng trạng thái
def snapshot_jpeg(frame, title: str, quality: int = 80) -> bytes | None:
    if frame is None:
        return None
    import cv2

    from text_util import ascii_vi

    img = frame.copy()
    h, w = img.shape[:2]
    if w > 1280:
        img = cv2.resize(img, (1280, int(h * 1280 / w)))
        h, w = img.shape[:2]
    bar = max(32, h // 18)
    cv2.rectangle(img, (0, 0), (w, bar), (20, 20, 20), -1)
    title = re.sub(r"[\U0001F000-\U0001FFFF\u2600-\u27BF\uFE0F]", "", title).strip()  # OpenCV không vẽ được emoji
    cv2.putText(img, ascii_vi(title), (10, int(bar * 0.72)), cv2.FONT_HERSHEY_SIMPLEX, bar / 48, (255, 255, 255), 2)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else None


# ----------------------------------------------------------------------------
class TelegramHub:
    """Nối driver_monitor.py với Telegram: gọi on_frame() mỗi khung hình."""

    SNAP_EVERY_S = 0.5

    def __init__(self, cfg: TelegramConfig, notifier: TelegramNotifier | None = None, gps: GpsCache | None = None):
        self.cfg = cfg
        self.gps = gps or GpsCache()
        self.tracker = AlertTracker()
        self.notifier = notifier or TelegramNotifier(TelegramApi(cfg.token, cfg.api_base), cfg.chat_ids,
                                                     on_command=self.command)
        if notifier is not None and notifier.on_command is None:
            notifier.on_command = self.command
        self._last_sent: dict[str, float] = {}
        self._notified: set[str] = set()
        self._latest = None
        self._snap_t = -1e9
        self._status: dict = {}
        self._state_since = 0.0
        if not cfg.chat_ids:
            print("[TELEGRAM] Chưa có TELEGRAM_CHAT_IDS: nhắn /start cho bot để lấy chat id.")

    # ---- gọi từ vòng lặp camera ----
    def on_frame(self, t: float, frame, state: str, ident, res=None, label=None, conf=None) -> None:
        if frame is not None and t - self._snap_t >= self.SNAP_EVERY_S:
            self._latest = frame.copy()
            self._snap_t = t
        info = {
            "reason": res.reasons[0] if res is not None and getattr(res, "reasons", None) else "",
            "label": label, "conf": conf,
        }
        if self.tracker.state != state:
            self._state_since = t
        self._status = {"state": state, "ident": ident, "t": t, "label": label, "conf": conf,
                        "since": self._state_since}
        for sig in self.tracker.update(t, state, ident, info):
            self._handle(sig, t, frame, ident)

    def _handle(self, sig: Signal, t: float, frame, ident) -> None:
        cfg = self.cfg
        now = datetime.now().astimezone()
        shift = self.tracker.shift
        if sig.kind in ("begin", "stranger", "driver_on"):
            if sig.type not in cfg.notify:
                return
            if t - self._last_sent.get(sig.type, -1e9) < cfg.cooldown_s:
                print(f"[TELEGRAM] Bỏ qua {sig.type} (đã gửi trong {cfg.cooldown_s:.0f} s qua)")
                return
            self._last_sent[sig.type] = t
            self._notified.add(sig.key)
            caption = alert_caption(sig.type, cfg, shift, ident, sig.info, self.gps.get(), now)
            title = f"{TITLE[sig.type]} | Xe {cfg.plate} | {now:%H:%M:%S}"
            self.notifier.send_photo(sig.key, caption, snapshot_jpeg(frame, title))
            print(f"[TELEGRAM] Gửi cảnh báo {sig.type} tới {len(cfg.chat_ids)} người nhận")
        elif sig.kind == "end" and sig.key in self._notified:
            self._notified.discard(sig.key)
            nxt = STATE_VI.get(sig.info.get("next"), sig.info.get("next") or "")
            verb = "Đã tỉnh lại" if sig.info.get("next") == AWAKE else f"Hết {STATE_VI[sig.type].lower()}, hiện: {nxt}"
            self.notifier.send_text(f"✅ {verb} sau {_fmt_s(sig.info['duration_s'])} s ({now:%H:%M:%S})",
                                    reply_key=sig.key)

    # ---- lệnh của quản lý ----
    def command(self, cmd: str):
        cfg, st, shift = self.cfg, self._status, self.tracker.shift
        gps = self.gps.get()
        ident = st.get("ident")
        if cmd in ("/start", "/help", "/trogiup"):
            return ("text", f"Bot giám sát tài xế xe {cfg.plate} · Tuyến {cfg.route_id}\n"
                            "/trangthai – trạng thái tài xế hiện tại\n"
                            "/vitri – vị trí xe trên bản đồ\n"
                            "/anh – ảnh camera ngay lúc này\n"
                            "/homnay – tóm tắt ca lái\n"
                            "Bot tự gửi cảnh báo khi tài xế ngủ gục hoặc có người lạ ngồi ghế lái.")
        if cmd in ("/trangthai", "/status"):
            return ("text", self._status_text(cfg, st, shift, ident, gps))
        if cmd in ("/vitri", "/location"):
            if not gps:
                return ("text", gps_line(None))
            return ("location", round(gps["lat"], 6), round(gps["lng"], 6), f"Xe {cfg.plate}\n{gps_line(gps)}")
        if cmd in ("/anh", "/photo"):
            if self._latest is None:
                return ("text", "Chưa có hình từ camera.")
            now = datetime.now().astimezone()
            jpeg = snapshot_jpeg(self._latest, f"{STATE_VI.get(st.get('state'), '')} | Xe {cfg.plate} | {now:%H:%M:%S}")
            return ("photo", jpeg, self._status_text(cfg, st, shift, ident, gps))
        if cmd in ("/homnay", "/today"):
            return ("text", self._shift_text(shift, st.get("t", 0.0)))
        return ("text", "Lệnh không hỗ trợ. Gõ /help để xem danh sách lệnh.")

    @staticmethod
    def _status_text(cfg, st, shift, ident, gps) -> str:
        state = st.get("state")
        since = max(0.0, st.get("t", 0.0) - st.get("since", st.get("t", 0.0)))
        lines = [f"Xe {cfg.plate} · Tuyến {cfg.route_id}",
                 f"Trạng thái: {STATE_VI.get(state, 'chưa có dữ liệu')} (đã {since:.0f} s)",
                 driver_line(shift, ident)]
        if st.get("label"):
            lines.append(f"AI: {LABEL_VI.get(st['label'], st['label'])} {round((st.get('conf') or 0) * 100)}%")
        if gps and gps.get("speed") is not None:
            lines.append(f"Tốc độ: {gps['speed']:.0f} km/h")
        lines.append(gps_line(gps))
        return "\n".join(lines)

    @staticmethod
    def _shift_text(shift: Shift | None, t: float) -> str:
        if shift is None:
            return "Chưa có ca lái."
        who = f"{shift.driver_name} ({shift.driver_id})" if shift.driver_id else "chưa xác thực"
        return (f"Ca lái hiện tại – tài xế {who}\n"
                f"Bắt đầu {shift.started:%H:%M}, đã lái {shift.minutes(t):.0f} phút\n"
                f"Ngủ gục: {shift.n_asleep} lần (lâu nhất {_fmt_s(shift.longest_asleep_s)} s)\n"
                f"Buồn ngủ: {shift.n_sleepy} lần · Người lạ: {shift.n_stranger} lần\n"
                f"Điểm an toàn: {shift.score(t)}/100")

    def status_text(self) -> str:
        n = self.notifier
        state = "chua gui" if n.ok is None else ("OK" if n.ok else "LOI mang")
        return f"Telegram: {state}" + (f" ({n.pending} cho gui)" if n.pending else "")

    def close(self) -> None:
        self.notifier.close()
