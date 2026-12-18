"""DanaBus Driver Monitor: AI nhận diện tài xế tỉnh táo / buồn ngủ / ngủ gục + nhận diện danh tính.

Luồng:  webcam -> model AI (Random Forest của project DriverMonitoringAI) -> AWAKE/SLEEPY/ASLEEP/NO_FACE
        webcam -> YuNet + SFace (mỗi 1 s) -> tài xế đã đăng ký / người lạ
        -> USB Serial -> ESP32 (còi) -> MQTT -> web
        Không có ESP32: laptop gửi thẳng MQTT lên web + laptop tự kêu bíp.

Chạy (Windows PowerShell hoặc Terminal macOS, trong thư mục driver_monitor, đã kích hoạt venv):
    python driver_monitor.py                   # tự dò cổng ESP32 (COMx / /dev/cu.usbserial-*)
    python driver_monitor.py --port COM5
    python driver_monitor.py --no-serial       # không có ESP32: gửi thẳng lên web
    python driver_monitor.py --engine rules    # dùng bộ luật EAR/PERCLOS thay cho model AI
    python driver_monitor.py --video test.mp4 --no-window   # chạy thử bằng file video

Phím tắt trong cửa sổ:  Q/ESC = thoát,  C = đặt lại,  P = đảo chiều góc cúi đầu
"""

from __future__ import annotations

import argparse
import csv
import math
import os
import sys
import time
import urllib.request
from datetime import datetime

import cv2

from detector import ASLEEP, AWAKE, NO_FACE, SLEEPY, Config, DrowsinessDetector, FaceObservation, Result, rf_config
from payloads import serial_payload, web_payload
from text_util import ascii_vi

HERE = os.path.dirname(os.path.abspath(__file__))
RF_MODEL_PATH = os.path.join(HERE, "ai_model", "driver_rf.pkl")
LANDMARKER_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/"
    "face_landmarker/float16/1/face_landmarker.task"
)
LANDMARKER_PATH = os.path.join(HERE, "models", "face_landmarker.task")

DEFAULT_PREFIX = "danabus/24srlo"   # phải trùng TOPIC_PREFIX trong firmware và topicPrefix trên web
DEFAULT_BUS = "bus-05"

# Màu BGR cho từng trạng thái
STATE_STYLE = {
    AWAKE: ((80, 200, 60), "TINH TAO"),
    SLEEPY: ((0, 190, 255), "BUON NGU"),
    ASLEEP: ((40, 40, 235), "NGU GUC - CANH BAO!"),
    NO_FACE: ((160, 160, 160), "KHONG THAY MAT"),
}
LABEL_VI = {"alert": "tinh tao", "drowsy": "nham mat", "yawning": "ngap"}

SEND_INTERVAL_S = 0.5      # gửi ESP32 (cũng là heartbeat: ESP32 tắt còi nếu 5 s không nhận được)
MQTT_INTERVAL_S = 1.0      # gửi thẳng lên web khi không có ESP32


# ----------------------------------------------------------------------------
# Engine 1: model AI Random Forest (mặc định)
class RFMode:
    name = "rf"

    def __init__(self, args):
        from fusion import LabelFusion
        from rf_engine import RFEngine, parse_aspect

        self.engine = RFEngine(args.model, train_aspect=parse_aspect(args.train_aspect))
        self.fusion = LabelFusion(enabled=args.fusion == "on")
        self.pitch_sign = -1.0 if args.invert_pitch else 1.0
        self.last = None
        self.fused = None

    def observe(self, frame, now: float):
        out = self.engine.process(frame)
        self.last = out
        if not out.face:
            return None, None
        f = out.features
        self.fused = self.fusion.update(now, out.label, f["ear_px"], f["mar_px"])
        obs = FaceObservation(
            ear=f["ear_px"], mar=f["mar_px"],
            pitch_deg=out.pitch_deg * self.pitch_sign if out.pitch_deg is not None else None,
            eyes_closed_hint=self.fused.eyes_closed,
            yawning_hint=self.fused.yawning,
        )
        return obs, out.pts_px

    def label(self):
        o = self.last
        return (o.label, o.conf) if o is not None and o.face else (None, None)

    def threshold(self):
        return self.fused.open_ear * self.fusion.cfg.rf_closed_ratio if self.fused else None

    def reset(self):
        self.engine.clf.reset()
        self.fusion.reset()

    def close(self):
        self.engine.close()


# Engine 2: bộ luật EAR / blendshape / PERCLOS (MediaPipe Face Landmarker, Tasks API)
class RulesMode:
    name = "rules"
    LEFT_EYE = [33, 160, 158, 133, 153, 144]
    RIGHT_EYE = [362, 385, 387, 263, 373, 380]
    MOUTH = [13, 14, 78, 308]

    def __init__(self, args):
        import mediapipe as mp
        from mediapipe.tasks import python as mp_python
        from mediapipe.tasks.python import vision

        self.mp = mp
        self.landmarker = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
            base_options=mp_python.BaseOptions(model_asset_path=ensure_landmarker()),
            running_mode=vision.RunningMode.VIDEO,
            num_faces=1,
            min_face_detection_confidence=0.5,
            min_face_presence_confidence=0.5,
            min_tracking_confidence=0.5,
            output_face_blendshapes=True,
            output_facial_transformation_matrixes=True,
        ))
        self.pitch_sign = -1.0 if args.invert_pitch else 1.0
        self.t0 = time.monotonic()
        self.last_ts = -1
        self.det = None  # gán từ ngoài để đọc ngưỡng

    @staticmethod
    def _dist(a, b):
        return math.hypot(a[0] - b[0], a[1] - b[1])

    def _ear(self, pts, idx):
        p1, p2, p3, p4, p5, p6 = (pts[i] for i in idx)
        hor = self._dist(p1, p4)
        return 0.0 if hor < 1e-6 else (self._dist(p2, p6) + self._dist(p3, p5)) / (2.0 * hor)

    def observe(self, frame, now: float):
        import numpy as np

        h, w = frame.shape[:2]
        ts = int((now - self.t0) * 1000)
        ts = max(ts, self.last_ts + 1)
        self.last_ts = ts
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        result = self.landmarker.detect_for_video(self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=rgb), ts)
        if not result.face_landmarks:
            return None, None
        pts = [(lm.x * w, lm.y * h) for lm in result.face_landmarks[0]]
        ear = (self._ear(pts, self.LEFT_EYE) + self._ear(pts, self.RIGHT_EYE)) / 2.0
        top, bottom, left, right = (pts[i] for i in self.MOUTH)
        width = self._dist(left, right)
        mar = self._dist(top, bottom) / width if width > 1e-6 else 0.0
        blink = jaw = None
        if result.face_blendshapes:
            scores = {c.category_name: c.score for c in result.face_blendshapes[0]}
            if "eyeBlinkLeft" in scores:
                blink = (scores["eyeBlinkLeft"] + scores["eyeBlinkRight"]) / 2.0
            jaw = scores.get("jawOpen")
        pitch = None
        if result.facial_transformation_matrixes:
            fwd = np.asarray(result.facial_transformation_matrixes[0])[:3, 2]
            pitch = math.degrees(math.atan2(fwd[1], fwd[2])) * self.pitch_sign
        return FaceObservation(ear=ear, blink_score=blink, jaw_open=jaw, mar=mar, pitch_deg=pitch), pts

    def label(self):
        return None, None

    def threshold(self):
        return self.det.ear_threshold if self.det else None

    def reset(self):
        pass

    def close(self):
        self.landmarker.close()


def ensure_landmarker() -> str:
    if os.path.exists(LANDMARKER_PATH):
        return LANDMARKER_PATH
    os.makedirs(os.path.dirname(LANDMARKER_PATH), exist_ok=True)
    print(f"[MODEL] Đang tải Face Landmarker (~3.6 MB)...\n        {LANDMARKER_URL}")
    try:
        urllib.request.urlretrieve(LANDMARKER_URL, LANDMARKER_PATH)
    except Exception as exc:  # noqa: BLE001
        print(f"[MODEL] Tải thất bại: {exc}\n        Tải thủ công và lưu vào: {LANDMARKER_PATH}")
        sys.exit(1)
    return LANDMARKER_PATH


# ----------------------------------------------------------------------------
def draw_hud(frame, res: Result, fps: float, link_text: str, pts, mode, ident, face_box):
    h, w = frame.shape[:2]
    color, title = STATE_STYLE.get(res.state, STATE_STYLE[AWAKE])

    if pts is not None:
        for i in (33, 160, 158, 133, 153, 144, 362, 385, 387, 263, 373, 380):
            cv2.circle(frame, (int(pts[i][0]), int(pts[i][1])), 2, color, -1)
        for i in (13, 14, 78, 308):
            cv2.circle(frame, (int(pts[i][0]), int(pts[i][1])), 2, (255, 200, 0), -1)

    # Khung mặt + tên tài xế
    if face_box is not None and ident is not None:
        x, y, bw, bh = map(int, face_box[:4])
        c = (80, 200, 60) if ident.known else (40, 40, 235)
        cv2.rectangle(frame, (x, y), (x + bw, y + bh), c, 2)
        tag = f"{ascii_vi(ident.name)} {ident.score * 100:.0f}%" if ident.known else f"NGUOI LA ({ident.score * 100:.0f}%)"
        cv2.putText(frame, tag, (x, max(70, y - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.6, c, 2, cv2.LINE_AA)

    if res.calibrating:
        cv2.rectangle(frame, (0, 0), (w, 56), (90, 60, 20), -1)
        cv2.putText(frame, "HIEU CHUAN: nhin thang, mat mo binh thuong", (12, 24),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
        cv2.rectangle(frame, (12, 36), (w - 12, 46), (60, 40, 10), -1)
        cv2.rectangle(frame, (12, 36), (12 + int((w - 24) * res.calib_progress), 46), (255, 200, 0), -1)
    else:
        blink = res.state == ASLEEP and int(time.time() * 4) % 2 == 0
        cv2.rectangle(frame, (0, 0), (w, 56), (255, 255, 255) if blink else color, -1)
        cv2.putText(frame, title, (12, 38), cv2.FONT_HERSHEY_DUPLEX, 1.0, color if blink else (255, 255, 255), 2)
        if res.state == ASLEEP:
            cv2.rectangle(frame, (0, 0), (w - 1, h - 1), color, 8)

    panel_h = 118
    overlay = frame.copy()
    cv2.rectangle(overlay, (0, h - panel_h), (w, h), (20, 20, 20), -1)
    cv2.addWeighted(overlay, 0.65, frame, 0.35, 0, frame)

    label, conf = mode.label()
    thr = mode.threshold()
    ear = f"{res.ear:.3f}" if res.ear is not None else "--"
    pitch = f"{res.pitch_rel:+.0f}" if res.pitch_rel is not None else "--"
    ai = (f"AI Random Forest: {LABEL_VI.get(label, label).upper()} {conf * 100:.0f}%" if label
          else ("AI: bo luat EAR/PERCLOS" if mode.name == "rules" else "AI: --"))
    who = ("Tai xe: chua dang ky (python enroll_driver.py)" if ident is None
           else f"Tai xe: {ascii_vi(ident.name)} ({ident.id}) khop {ident.score * 100:.0f}%")
    lines = [
        f"{ai}    {who}",
        f"EAR {ear} (nguong {thr:.3f})   Nham mat {res.eyes_closed_ms} ms   Cui dau {pitch} do" if thr
        else f"EAR {ear}   Nham mat {res.eyes_closed_ms} ms   Cui dau {pitch} do",
        f"PERCLOS {res.perclos:4.1f}%   Ngap {res.yawns}/2ph{' (DANG NGAP)' if res.yawning else ''}   "
        f"Chop cham {res.slow_blinks}/ph",
        f"FPS {fps:4.1f}   {link_text}",
    ]
    for i, text in enumerate(lines):
        cv2.putText(frame, text, (12, h - panel_h + 24 + i * 26), cv2.FONT_HERSHEY_SIMPLEX, 0.52,
                    (235, 235, 235), 1, cv2.LINE_AA)
    if res.reasons and not res.calibrating:
        cv2.putText(frame, ascii_vi(" | ".join(res.reasons)), (12, 80), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                    color, 2, cv2.LINE_AA)


# ----------------------------------------------------------------------------
def open_source(args):
    if args.video:
        cap = cv2.VideoCapture(args.video)
    else:
        backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_ANY
        cap = cv2.VideoCapture(args.camera, backend)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
    if not cap.isOpened():
        print("[CAMERA] Không mở được nguồn hình." + ("" if args.video else
              " Windows: Settings > Privacy > Camera cho phép ứng dụng desktop; đóng Zoom/Teams/Camera."
              " macOS: System Settings > Privacy & Security > Camera, cấp quyền cho Terminal / VS Code."))
        sys.exit(1)
    return cap


def parse_args():
    ap = argparse.ArgumentParser(description="DanaBus - AI giám sát tài xế")
    ap.add_argument("--engine", choices=["auto", "rf", "rules"], default="auto",
                    help="rf = model Random Forest (mặc định nếu có ai_model/driver_rf.pkl), rules = bộ luật EAR")
    ap.add_argument("--model", default=RF_MODEL_PATH)
    ap.add_argument("--train-aspect", default="16:9", help="tỉ lệ khung hình lúc thu dữ liệu train (mặc định 16:9)")
    ap.add_argument("--fusion", choices=["on", "off"], default="on",
                    help="kiểm tra chéo nhãn AI bằng độ mở mắt/miệng thật (khuyên dùng)")
    ap.add_argument("--camera", type=int, default=0, help="chỉ số webcam (mặc định 0)")
    ap.add_argument("--video", help="chạy bằng file video thay cho webcam")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--no-window", action="store_true", help="không mở cửa sổ (chạy nền / test)")
    ap.add_argument("--max-seconds", type=float, default=0, help="tự dừng sau N giây (0 = không)")
    ap.add_argument("--port", help="cổng Serial ESP32, vd COM5 hoặc /dev/cu.usbserial-0001")
    ap.add_argument("--no-serial", action="store_true", help="không kết nối ESP32")
    ap.add_argument("--no-id", action="store_true", help="tắt nhận diện danh tính")
    ap.add_argument("--registry", help="file tài xế đã đăng ký (mặc định drivers/registry.json)")
    ap.add_argument("--id-threshold", type=float, default=0.50,
                    help="ngưỡng giống khuôn mặt cosine (mặc định 0.50; người lạ bị nhận nhầm thì tăng lên 0.6-0.7)")
    ap.add_argument("--mqtt", choices=["auto", "on", "off"], default="auto",
                    help="auto = gửi thẳng lên web chỉ khi không có ESP32")
    ap.add_argument("--broker", default="broker.emqx.io")
    ap.add_argument("--mqtt-port", type=int, default=1883)
    ap.add_argument("--prefix", default=DEFAULT_PREFIX)
    ap.add_argument("--bus", default=DEFAULT_BUS)
    ap.add_argument("--beep", choices=["auto", "on", "off"], default="auto",
                    help="laptop tự kêu: auto = chỉ khi không có ESP32")
    ap.add_argument("--invert-pitch", action="store_true",
                    help="đảo dấu góc cúi đầu nếu cúi xuống mà HUD hiện số dương")
    ap.add_argument("--quiet", action="store_true", help="không in log của ESP32")
    ap.add_argument("--notify", choices=["auto", "on", "off"], default="auto",
                    help="cảnh báo Telegram cho quản lý: auto = bật nếu .env có TELEGRAM_BOT_TOKEN")
    ap.add_argument("--env", default=None, help="file cấu hình (mặc định driver_monitor/.env)")
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    engine_name = args.engine
    if engine_name == "auto":
        engine_name = "rf" if os.path.exists(args.model) else "rules"
    if engine_name == "rf" and not os.path.exists(args.model):
        print(f"[AI] Không thấy model {args.model}")
        sys.exit(1)

    mode = RFMode(args) if engine_name == "rf" else RulesMode(args)
    det = DrowsinessDetector(rf_config() if engine_name == "rf" else Config())
    if engine_name == "rules":
        mode.det = det
    print(f"[AI] Engine: {'Random Forest (DriverMonitoringAI)' if engine_name == 'rf' else 'bộ luật EAR/PERCLOS'}"
          + (f", kiểm tra chéo: {args.fusion}" if engine_name == "rf" else ""))

    ident_engine = None
    if not args.no_id:
        from face_id import FaceIdentifier, Registry

        reg = Registry(args.registry) if args.registry else Registry()
        if len(reg):
            ident_engine = FaceIdentifier(reg, threshold=args.id_threshold)
            print(f"[FACE-ID] {len(reg)} tài xế đã đăng ký: " + ", ".join(f"{d['id']} {d['name']}" for d in reg.drivers))
        else:
            print("[FACE-ID] Chưa đăng ký tài xế nào -> bỏ qua nhận diện danh tính.\n"
                  "          Đăng ký: python enroll_driver.py --id TX-DN104 --name \"Họ Tên\"")

    cap = open_source(args)
    fw, fh = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    print(f"[CAMERA] {fw}x{fh}" + (f"  (tỉ lệ {fw / fh:.2f}; model train ở {args.train_aspect}, đã tự bù)" if engine_name == "rf" else ""))
    video_fps = cap.get(cv2.CAP_PROP_FPS) if args.video else 0
    video_fps = video_fps if video_fps and video_fps > 1 else 25

    link = None
    if not args.no_serial:
        from serial_link import Esp32Link

        link = Esp32Link(args.port, echo_logs=not args.quiet)
        if not link.connect():
            print("[SERIAL] Chưa thấy ESP32, vẫn chạy AI và sẽ tự kết nối khi cắm cáp.")

    tg = None
    if args.notify != "off":
        from telegram_alert import DEFAULT_ENV, TelegramConfig, TelegramHub, load_env

        env_path = args.env or DEFAULT_ENV
        tg_cfg = TelegramConfig.from_env(load_env(env_path))
        if tg_cfg.configured:
            tg = TelegramHub(tg_cfg)
            print(f"[TELEGRAM] Bật cảnh báo cho {len(tg_cfg.chat_ids)} người nhận "
                  f"({', '.join(sorted(tg_cfg.notify))}). Lệnh: /trangthai /vitri /anh /homnay")
        elif args.notify == "on":
            print(f"[TELEGRAM] Chưa cấu hình: tạo {env_path} theo .env.example rồi chạy python notify_setup.py")

    mqtt = None
    if args.mqtt != "off" or tg:
        try:
            from alerts import MqttDirect

            mqtt = MqttDirect(args.broker, args.mqtt_port, args.prefix, args.bus,
                              on_telemetry=tg.gps.update if tg else None, publish=args.mqtt != "off")
        except ImportError:
            print("[MQTT] Thiếu thư viện paho-mqtt (pip install paho-mqtt) -> không gửi thẳng lên web.")

    beeper = None
    if args.beep != "off":
        from alerts import LaptopBeeper

        beeper = LaptopBeeper()

    os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
    log_path = os.path.join(HERE, "logs", f"events_{datetime.now():%Y%m%d_%H%M%S}.csv")
    log_file = open(log_path, "w", newline="", encoding="utf-8")
    log = csv.writer(log_file)
    log.writerow(["time", "state", "reasons", "ai_label", "ai_conf", "perclos", "yawns", "eyes_closed_ms",
                  "driver_id", "driver_name", "id_score"])

    t_start = time.monotonic()
    last_send = last_mqtt = 0.0
    last_state = None
    last_ident_id = None
    state_since = t_start
    fps = 0.0
    prev_t = t_start
    frame_idx = 0

    print("[APP] Đang chạy. Q = thoát, C = đặt lại, P = đảo chiều góc cúi đầu.")
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                if args.video:
                    break
                print("[CAMERA] Mất khung hình, thử lại...")
                time.sleep(0.2)
                continue
            if args.video:  # phát đúng tốc độ thật như camera
                wait = t_start + frame_idx / video_fps - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                frame_idx += 1
            frame = cv2.flip(frame, 1)  # gương, giống lúc thu dữ liệu train
            now = time.monotonic()
            fps = 0.9 * fps + 0.1 * (1.0 / max(1e-3, now - prev_t))
            prev_t = now

            obs, pts = mode.observe(frame, now)
            res = det.update(now, obs)
            ident = ident_engine.update(now, frame) if ident_engine else None
            label, conf = mode.label()
            state = AWAKE if res.calibrating else res.state
            if tg:
                tg.on_frame(now, frame, state, ident, res, label, conf)

            if state != last_state:
                log.writerow([datetime.now().isoformat(timespec="seconds"), state, "; ".join(res.reasons),
                              label or "", f"{conf:.2f}" if conf else "", f"{res.perclos:.1f}", res.yawns,
                              res.eyes_closed_ms, ident.id if ident else "", ident.name if ident else "",
                              f"{ident.score:.2f}" if ident else ""])
                log_file.flush()
                print(f"[STATE] {last_state} -> {state}  {' | '.join(res.reasons)}"
                      + (f"  (AI: {label} {conf:.2f})" if label else ""))
                last_state = state
                state_since = now
                last_send = last_mqtt = 0.0
            ident_id = ident.id if ident else None
            if ident_id != last_ident_id:
                print(f"[FACE-ID] {'Không xác định' if ident is None else (f'{ident.name} ({ident.id}) khớp {ident.score:.2f}' if ident.known else f'NGƯỜI LẠ (giống nhất {ident.score:.2f})')}")
                last_ident_id = ident_id
                last_send = last_mqtt = 0.0

            fields = dict(ear=res.ear, perclos=res.perclos, yawns=res.yawns, closed_ms=res.eyes_closed_ms,
                          label=label, conf=conf, identity=ident)
            esp_active = link is not None and link.active
            if link and now - last_send >= SEND_INTERVAL_S:
                if link.send(serial_payload(state, **fields)):
                    last_send = now
            if mqtt and mqtt.can_publish and (args.mqtt == "on" or not esp_active) and now - last_mqtt >= MQTT_INTERVAL_S:
                if mqtt.publish(web_payload(args.bus, state, since_ms=(now - state_since) * 1000, **fields)):
                    last_mqtt = now
            if beeper:
                beeper.set(state, args.beep == "on" or not esp_active)

            if not args.no_window:
                link_text = "ESP32: tat (--no-serial)" if link is None else (
                    f"ESP32: {link.port} {'OK' if link.active else 'dang cho...'}" if link.connected else "ESP32: chua ket noi")
                if tg:
                    link_text += f"   {tg.status_text()}"
                if mqtt and mqtt.can_publish:
                    link_text += f"   Web(MQTT): {'gui thang' if (args.mqtt == 'on' or not esp_active) and mqtt.connected else ('qua ESP32' if esp_active else 'dang ket noi...')}"
                draw_hud(frame, res, fps, link_text, pts, mode, ident,
                         ident_engine.last_box if ident_engine else None)
                cv2.imshow("DanaBus Driver Monitor", frame)
                key = cv2.waitKey(1) & 0xFF
                if key in (ord("q"), 27):
                    break
                if key == ord("c"):
                    det.reset()
                    mode.reset()
                    last_state = None
                    print("[APP] Đặt lại...")
                if key == ord("p"):
                    mode.pitch_sign = -mode.pitch_sign
                    det.reset()
                    last_state = None
                    print(f"[APP] Đảo chiều góc cúi đầu (sign={mode.pitch_sign:+.0f})")
            if args.max_seconds and now - t_start >= args.max_seconds:
                break
    except KeyboardInterrupt:
        pass
    finally:
        if beeper:
            beeper.close()
        if link:
            link.close()
        if mqtt:
            mqtt.close()
        if tg:
            tg.close()
        cap.release()
        cv2.destroyAllWindows()
        mode.close()
        log_file.close()
        print(f"[APP] Đã lưu nhật ký sự kiện: {log_path}")


if __name__ == "__main__":
    main()
