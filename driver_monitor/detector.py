"""Phân loại trạng thái tài xế: AWAKE / SLEEPY / ASLEEP / NO_FACE.

File này chỉ chứa logic (không dùng camera, OpenCV hay MediaPipe) để có thể test bằng dữ liệu giả.
Mỗi khung hình gọi `DrowsinessDetector.update(t, obs)`:
    t   : thời điểm (giây, tăng dần)
    obs : FaceObservation, hoặc None nếu không thấy khuôn mặt.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from statistics import median

AWAKE = "AWAKE"
SLEEPY = "SLEEPY"
ASLEEP = "ASLEEP"
NO_FACE = "NO_FACE"

LEVEL = {AWAKE: 0, SLEEPY: 1, ASLEEP: 2}


@dataclass
class Config:
    calibrate: bool = True              # False: không hiệu chuẩn EAR (dùng nhãn của model AI)
    calib_seconds: float = 5.0          # thời gian hiệu chuẩn mắt mở bình thường
    ear_ratio: float = 0.72             # ngưỡng mắt nhắm = 0.72 x EAR trung bình khi mở
    ear_min_thr: float = 0.12
    ear_max_thr: float = 0.30
    blink_score_closed: float = 0.70    # blendshape eyeBlink >= 0.7 coi như nhắm

    asleep_eyes_closed_s: float = 1.5   # nhắm mắt liên tục >= 1.5 s -> ngủ gục
    head_down_deg: float = 20.0         # cúi đầu thấp hơn tư thế chuẩn >= 20 độ
    asleep_head_down_s: float = 2.0     # ... trong >= 2 s -> ngủ gục
    head_down_open_eyes_s: float | None = None  # đặt giá trị: cúi đầu mà mắt vẫn mở cần lâu hơn (nhìn điện thoại)

    perclos_window_s: float = 60.0
    perclos_min_data_s: float = 10.0
    perclos_sleepy: float = 0.15        # >= 15% thời gian nhắm mắt -> buồn ngủ
    perclos_cap_long_closures: bool = False  # True: phần nhắm quá asleep_eyes_closed_s không cộng vào PERCLOS

    yawn_jaw_open: float = 0.60         # blendshape jawOpen (0..1)
    yawn_mar: float = 0.60              # dự phòng khi không có blendshape
    yawn_min_s: float = 1.2
    yawn_window_s: float = 120.0
    yawn_sleepy_count: int = 2          # 0 = tắt luật "ngáp nhiều lần"
    sleepy_while_yawning: bool = False  # True: đang ngáp (>= yawn_min_s) là cảnh báo buồn ngủ ngay

    slow_blink_min_s: float = 0.40
    slow_blink_window_s: float = 60.0
    slow_blink_sleepy_count: int = 3    # 0 = tắt luật "chớp mắt chậm"

    recover_hold_s: float = 3.0         # cần 3 s ổn định mới hạ mức cảnh báo
    no_face_after_s: float = 1.0
    gap_tolerance_s: float = 0.0        # bỏ qua chớp nhoáng ngắn hơn mức này khi đo nhắm mắt / há miệng


@dataclass
class FaceObservation:
    ear: float                       # Eye Aspect Ratio trung bình 2 mắt
    blink_score: float | None = None  # blendshape eyeBlink trung bình (0..1)
    jaw_open: float | None = None     # blendshape jawOpen (0..1)
    mar: float | None = None          # Mouth Aspect Ratio
    pitch_deg: float | None = None    # góc ngẩng(+)/cúi(-) đầu
    # Kết quả từ model AI (Random Forest). Khi có, dùng thay cho ngưỡng EAR / jawOpen.
    eyes_closed_hint: bool | None = None
    yawning_hint: bool | None = None


def rf_config() -> Config:
    """Thông số cho model Random Forest, ưu tiên phản hồi nhanh.

    Trạng thái phản ánh việc tài xế đang làm *bây giờ*: không dùng các luật cửa sổ dài
    (ngáp 2 lần/2 phút, chớp chậm/phút, PERCLOS 60 s) vì chúng giữ "Buồn ngủ" tới 1-2 phút
    sau khi tài xế đã tỉnh (đo được trong log thật: 46-62 s).
    """
    return Config(
        calibrate=False,
        calib_seconds=3.0,              # chỉ dùng để lấy tư thế đầu chuẩn, không chặn cảnh báo
        asleep_eyes_closed_s=2.0,       # DROWSY_TIME = 2.0 của detect.py
        yawn_min_s=0.8,                 # ngáp thật kéo dài 3-6 s; fusion đã yêu cầu miệng há to thật
        sleepy_while_yawning=True,
        yawn_sleepy_count=0,
        slow_blink_sleepy_count=0,
        perclos_window_s=15.0,
        perclos_min_data_s=10.0,
        perclos_sleepy=0.25,
        perclos_cap_long_closures=True,  # 1 lần nhắm lâu đã báo Ngủ gục, không kéo dài Buồn ngủ sau đó
        recover_hold_s=1.5,
        gap_tolerance_s=0.25,
        head_down_open_eyes_s=6.0,
    )


@dataclass
class Result:
    state: str
    calibrating: bool = False
    calib_progress: float = 0.0
    ear: float | None = None
    ear_threshold: float | None = None
    eyes_closed: bool = False
    eyes_closed_ms: int = 0
    perclos: float = 0.0             # phần trăm 0..100
    yawns: int = 0                   # số lần ngáp trong 2 phút
    yawning: bool = False
    slow_blinks: int = 0             # số lần chớp chậm trong 60 s
    pitch_rel: float | None = None
    reasons: list[str] = field(default_factory=list)


class DrowsinessDetector:
    def __init__(self, cfg: Config | None = None):
        self.cfg = cfg or Config()
        self.reset()

    # ------------------------------------------------------------------
    def reset(self) -> None:
        self._calib_ears: list[float] = []
        self._calib_pitch: list[float] = []
        self._calib_time = 0.0
        self.ear_threshold: float | None = None
        self.pitch_baseline = 0.0
        self._pitch_ready = self.cfg.calibrate  # chế độ AI: chờ có tư thế chuẩn mới xét cúi đầu

        self._last_t: float | None = None
        self._closed_samples: deque[tuple[float, float, bool]] = deque()  # (t, dt, closed)
        self._closed_since: float | None = None
        self._closed_last: float | None = None
        self._mouth_last: float | None = None
        self._head_down_since: float | None = None
        self._mouth_open_since: float | None = None
        self._yawn_counted = False
        self._yawn_times: deque[float] = deque()
        self._slow_blink_times: deque[float] = deque()
        self._no_face_since: float | None = None

        self.state = AWAKE
        self._lower_since: float | None = None

    @property
    def calibrated(self) -> bool:
        return self.ear_threshold is not None or not self.cfg.calibrate

    # ------------------------------------------------------------------
    def update(self, t: float, obs: FaceObservation | None) -> Result:
        cfg = self.cfg
        dt = 0.0 if self._last_t is None else max(0.0, min(0.5, t - self._last_t))
        self._last_t = t

        # ---------------- Không thấy mặt ----------------
        if obs is None:
            if self._no_face_since is None:
                self._no_face_since = t
            self._closed_since = None
            self._head_down_since = None
            self._mouth_open_since = None
            lost_for = t - self._no_face_since
            # Đang ngủ gục mà mất mặt (gục hẳn xuống) -> giữ cảnh báo ngủ gục
            if self.state == ASLEEP:
                return Result(state=ASLEEP, reasons=["Mất khuôn mặt khi đang ngủ gục"])
            if lost_for >= cfg.no_face_after_s:
                return Result(state=NO_FACE, reasons=[f"Không thấy mặt {lost_for:.1f}s"])
            return Result(state=self.state, calibrating=not self.calibrated)
        self._no_face_since = None

        # ---------------- Hiệu chuẩn ----------------
        if not self.calibrated:
            self._calib_ears.append(obs.ear)
            if obs.pitch_deg is not None:
                self._calib_pitch.append(obs.pitch_deg)
            self._calib_time += dt
            progress = min(1.0, self._calib_time / cfg.calib_seconds)
            if progress >= 1.0 and len(self._calib_ears) >= 10:
                base = median(self._calib_ears)
                self.ear_threshold = min(cfg.ear_max_thr, max(cfg.ear_min_thr, base * cfg.ear_ratio))
                self.pitch_baseline = median(self._calib_pitch) if self._calib_pitch else 0.0
                self._pitch_ready = True
            return Result(state=AWAKE, calibrating=True, calib_progress=progress, ear=obs.ear)

        # Chế độ model AI: lấy tư thế đầu chuẩn trong vài giây đầu, không chặn cảnh báo
        if not cfg.calibrate and self._calib_time < cfg.calib_seconds:
            if obs.pitch_deg is not None:
                self._calib_pitch.append(obs.pitch_deg)
            self._calib_time += dt
            if self._calib_time >= cfg.calib_seconds and self._calib_pitch:
                self.pitch_baseline = median(self._calib_pitch)
                self._pitch_ready = True

        # ---------------- Chỉ số tức thời ----------------
        thr = self.ear_threshold
        if obs.eyes_closed_hint is not None:
            eyes_closed = obs.eyes_closed_hint
        else:
            eyes_closed = obs.ear < thr or (obs.blink_score is not None and obs.blink_score >= cfg.blink_score_closed)

        mouth_open = False
        if obs.yawning_hint is not None:
            mouth_open = obs.yawning_hint
        elif obs.jaw_open is not None:
            mouth_open = obs.jaw_open >= cfg.yawn_jaw_open
        elif obs.mar is not None:
            mouth_open = obs.mar >= cfg.yawn_mar

        # Ngáp: miệng mở rộng liên tục >= 1.2 s (nói chuyện không mở lâu như vậy)
        yawning = False
        if mouth_open:
            self._mouth_last = t
        elif self._mouth_open_since is not None and t - self._mouth_last <= cfg.gap_tolerance_s:
            mouth_open = True  # khung nhiễu ngắn giữa lúc ngáp: không đếm lại từ đầu
        if mouth_open:
            if self._mouth_open_since is None:
                self._mouth_open_since = t
            if t - self._mouth_open_since >= cfg.yawn_min_s:
                yawning = True
                if not self._yawn_counted:
                    self._yawn_counted = True
                    self._yawn_times.append(t)
        else:
            self._mouth_open_since = None
            self._yawn_counted = False

        # Khi ngáp mắt thường nheo lại -> không tính là nhắm mắt để tránh báo nhầm ngủ gục
        counts_as_closed = eyes_closed and not (yawning or mouth_open)

        # Thời gian nhắm liên tục + chớp mắt chậm
        if counts_as_closed:
            self._closed_last = t
        elif (self._closed_since is not None and not (yawning or mouth_open)
              and t - self._closed_last <= cfg.gap_tolerance_s):
            counts_as_closed = True  # khung nhiễu "mở mắt" ngắn: vẫn tính đang nhắm
        if counts_as_closed:
            if self._closed_since is None:
                self._closed_since = t
        else:
            if self._closed_since is not None:
                dur = self._closed_last - self._closed_since
                if cfg.slow_blink_min_s <= dur < cfg.asleep_eyes_closed_s:
                    self._slow_blink_times.append(t)
            self._closed_since = None
        closed_for = (t - self._closed_since) if self._closed_since is not None else 0.0

        # PERCLOS: tỷ lệ thời gian nhắm mắt trong 60 s gần nhất
        in_perclos = counts_as_closed and not (cfg.perclos_cap_long_closures and closed_for >= cfg.asleep_eyes_closed_s)
        self._closed_samples.append((t, dt, in_perclos))
        while self._closed_samples and self._closed_samples[0][0] < t - cfg.perclos_window_s:
            self._closed_samples.popleft()
        total = sum(s[1] for s in self._closed_samples)
        closed_total = sum(s[1] for s in self._closed_samples if s[2])
        perclos = closed_total / total if total >= cfg.perclos_min_data_s else 0.0

        while self._yawn_times and self._yawn_times[0] < t - cfg.yawn_window_s:
            self._yawn_times.popleft()
        while self._slow_blink_times and self._slow_blink_times[0] < t - cfg.slow_blink_window_s:
            self._slow_blink_times.popleft()

        # Cúi đầu (so với tư thế lúc hiệu chuẩn)
        pitch_rel = None
        head_down_for = 0.0
        if obs.pitch_deg is not None and self._pitch_ready:
            pitch_rel = obs.pitch_deg - self.pitch_baseline
            if pitch_rel <= -cfg.head_down_deg:
                if self._head_down_since is None:
                    self._head_down_since = t
                head_down_for = t - self._head_down_since
            else:
                self._head_down_since = None

        # ---------------- Phân loại ----------------
        reasons: list[str] = []
        raw = AWAKE
        if closed_for >= cfg.asleep_eyes_closed_s:
            raw = ASLEEP
            reasons.append(f"Nhắm mắt {closed_for:.1f}s")
        need_down = cfg.asleep_head_down_s
        if cfg.head_down_open_eyes_s is not None and not counts_as_closed:
            need_down = cfg.head_down_open_eyes_s  # mắt vẫn mở: thường là nhìn xuống, không phải gục
        if head_down_for >= need_down:
            raw = ASLEEP
            reasons.append(f"Gục đầu {head_down_for:.1f}s")
        if raw != ASLEEP:
            if perclos >= cfg.perclos_sleepy:
                raw = SLEEPY
                reasons.append(f"PERCLOS {perclos * 100:.0f}%")
            if cfg.yawn_sleepy_count and len(self._yawn_times) >= cfg.yawn_sleepy_count:
                raw = SLEEPY
                reasons.append(f"Ngáp {len(self._yawn_times)} lần/2 phút")
            elif cfg.sleepy_while_yawning and yawning:
                raw = SLEEPY
                reasons.append("Đang ngáp")
            if cfg.slow_blink_sleepy_count and len(self._slow_blink_times) >= cfg.slow_blink_sleepy_count:
                raw = SLEEPY
                reasons.append(f"Chớp mắt chậm {len(self._slow_blink_times)} lần/phút")

        self._apply_hysteresis(t, raw)

        return Result(
            state=self.state,
            ear=obs.ear,
            ear_threshold=thr,
            eyes_closed=counts_as_closed,
            eyes_closed_ms=int(closed_for * 1000),
            perclos=perclos * 100,
            yawns=len(self._yawn_times),
            yawning=yawning,
            slow_blinks=len(self._slow_blink_times),
            pitch_rel=pitch_rel,
            reasons=reasons,
        )

    # ------------------------------------------------------------------
    def _apply_hysteresis(self, t: float, raw: str) -> None:
        """Tăng mức cảnh báo ngay lập tức, chỉ hạ mức khi ổn định đủ `recover_hold_s`."""
        if LEVEL[raw] >= LEVEL[self.state]:
            self.state = raw
            self._lower_since = None
            return
        if self._lower_since is None:
            self._lower_since = t
        if t - self._lower_since >= self.cfg.recover_hold_s:
            self.state = raw
            self._lower_since = None
