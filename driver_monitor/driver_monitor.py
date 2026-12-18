"""DanaBus Driver Monitor: nhận diện tài xế tỉnh táo / buồn ngủ / ngủ gục bằng webcam.

Chạy:
    python driver_monitor.py                 # tự dò cổng ESP32
    python driver_monitor.py --port /dev/cu.usbserial-0001
    python driver_monitor.py --no-serial     # chỉ chạy camera, không cần ESP32

Phím tắt trong cửa sổ:  Q/ESC = thoát,  C = hiệu chuẩn lại,  P = đảo chiều góc cúi đầu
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
import mediapipe as mp
import numpy as np
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision

from detector import ASLEEP, AWAKE, NO_FACE, SLEEPY, DrowsinessDetector, FaceObservation, Result

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/"
    "face_landmarker/float16/1/face_landmarker.task"
)
MODEL_PATH = os.path.join(HERE, "models", "face_landmarker.task")

# Chỉ số điểm mốc MediaPipe Face Mesh (p1..p6 theo công thức EAR)
LEFT_EYE = [33, 160, 158, 133, 153, 144]
RIGHT_EYE = [362, 385, 387, 263, 373, 380]
MOUTH = [13, 14, 78, 308]  # môi trên, môi dưới, khóe trái, khóe phải

# Màu BGR cho từng trạng thái
STATE_STYLE = {
    AWAKE: ((80, 200, 60), "TINH TAO"),
    SLEEPY: ((0, 190, 255), "BUON NGU"),
    ASLEEP: ((40, 40, 235), "NGU GUC - CANH BAO!"),
    NO_FACE: ((160, 160, 160), "KHONG THAY MAT"),
}

SEND_INTERVAL_S = 0.5


# ----------------------------------------------------------------------------
def ensure_model(path: str) -> str:
    if os.path.exists(path):
        return path
    os.makedirs(os.path.dirname(path), exist_ok=True)
    print(f"[MODEL] Đang tải model Face Landmarker (~3.6 MB)...\n        {MODEL_URL}")
    try:
        urllib.request.urlretrieve(MODEL_URL, path)
    except Exception as exc:  # noqa: BLE001
        print(f"[MODEL] Tải thất bại: {exc}")
        print(f"        Tải thủ công link trên và lưu vào: {path}")
        sys.exit(1)
    return path


def dist(a, b) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def eye_aspect_ratio(pts, idx) -> float:
    p1, p2, p3, p4, p5, p6 = (pts[i] for i in idx)
    horizontal = dist(p1, p4)
    if horizontal < 1e-6:
        return 0.0
    return (dist(p2, p6) + dist(p3, p5)) / (2.0 * horizontal)


def mouth_aspect_ratio(pts) -> float:
    top, bottom, left, right = (pts[i] for i in MOUTH)
    width = dist(left, right)
    return dist(top, bottom) / width if width > 1e-6 else 0.0


def head_pitch_deg(matrix) -> float | None:
    """Góc ngẩng(+)/cúi(-) từ ma trận biến đổi khuôn mặt của MediaPipe."""
    if matrix is None:
        return None
    m = np.asarray(matrix)
    forward = m[:3, 2]  # trục Z của khuôn mặt (hướng mũi) trong hệ tọa độ camera
    return math.degrees(math.atan2(forward[1], forward[2]))


# ----------------------------------------------------------------------------
def draw_hud(frame, res: Result, fps: float, serial_text: str, pts=None):
    h, w = frame.shape[:2]
    color, label = STATE_STYLE.get(res.state, STATE_STYLE[AWAKE])

    if pts is not None:
        for i in LEFT_EYE + RIGHT_EYE:
            cv2.circle(frame, (int(pts[i][0]), int(pts[i][1])), 2, color, -1)
        for i in MOUTH:
            cv2.circle(frame, (int(pts[i][0]), int(pts[i][1])), 2, (255, 200, 0), -1)

    # Thanh trạng thái phía trên
    if res.calibrating:
        cv2.rectangle(frame, (0, 0), (w, 56), (90, 60, 20), -1)
        cv2.putText(frame, "HIEU CHUAN: nhin thang, mat mo binh thuong", (12, 24),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
        cv2.rectangle(frame, (12, 36), (w - 12, 46), (60, 40, 10), -1)
        cv2.rectangle(frame, (12, 36), (12 + int((w - 24) * res.calib_progress), 46), (255, 200, 0), -1)
    else:
        blink = res.state == ASLEEP and int(time.time() * 4) % 2 == 0
        cv2.rectangle(frame, (0, 0), (w, 56), (255, 255, 255) if blink else color, -1)
        cv2.putText(frame, label, (12, 38), cv2.FONT_HERSHEY_DUPLEX, 1.0,
                    color if blink else (255, 255, 255), 2)
        if res.state == ASLEEP:
            cv2.rectangle(frame, (0, 0), (w - 1, h - 1), color, 8)

    # Bảng chỉ số phía dưới
    panel_h = 92
    overlay = frame.copy()
    cv2.rectangle(overlay, (0, h - panel_h), (w, h), (20, 20, 20), -1)
    cv2.addWeighted(overlay, 0.65, frame, 0.35, 0, frame)

    ear = f"{res.ear:.3f}" if res.ear is not None else "--"
    thr = f"{res.ear_threshold:.3f}" if res.ear_threshold is not None else "--"
    pitch = f"{res.pitch_rel:+.0f}" if res.pitch_rel is not None else "--"
    lines = [
        f"EAR {ear} (nguong {thr})   Nham mat {res.eyes_closed_ms} ms   Cui dau {pitch} do",
        f"PERCLOS {res.perclos:4.1f}%   Ngap {res.yawns}/2ph{' (DANG NGAP)' if res.yawning else ''}   "
        f"Chop cham {res.slow_blinks}/ph",
        f"FPS {fps:4.1f}   ESP32: {serial_text}",
    ]
    for i, text in enumerate(lines):
        cv2.putText(frame, text, (12, h - panel_h + 24 + i * 26), cv2.FONT_HERSHEY_SIMPLEX, 0.52,
                    (235, 235, 235), 1, cv2.LINE_AA)
    if res.reasons and not res.calibrating:
        cv2.putText(frame, " | ".join(res.reasons), (12, 80), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                    color, 2, cv2.LINE_AA)


# ----------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description="DanaBus - giám sát tài xế buồn ngủ")
    ap.add_argument("--camera", type=int, default=0, help="chỉ số webcam (mặc định 0)")
    ap.add_argument("--port", help="cổng Serial ESP32, vd /dev/cu.usbserial-0001 hoặc COM5")
    ap.add_argument("--no-serial", action="store_true", help="không kết nối ESP32")
    ap.add_argument("--width", type=int, default=960)
    ap.add_argument("--height", type=int, default=540)
    ap.add_argument("--invert-pitch", action="store_true",
                    help="đảo dấu góc cúi đầu nếu cúi xuống mà HUD hiện số dương")
    ap.add_argument("--quiet", action="store_true", help="không in log của ESP32")
    args = ap.parse_args()

    landmarker = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=ensure_model(MODEL_PATH)),
        running_mode=vision.RunningMode.VIDEO,
        num_faces=1,
        min_face_detection_confidence=0.5,
        min_face_presence_confidence=0.5,
        min_tracking_confidence=0.5,
        output_face_blendshapes=True,
        output_facial_transformation_matrixes=True,
    ))

    cap = cv2.VideoCapture(args.camera)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
    if not cap.isOpened():
        print("[CAMERA] Không mở được webcam. Trên macOS: System Settings > Privacy & Security > Camera,"
              " cấp quyền cho Terminal / VS Code rồi chạy lại.")
        sys.exit(1)

    link = None
    if not args.no_serial:
        from serial_link import Esp32Link
        link = Esp32Link(args.port, echo_logs=not args.quiet)
        if not link.connect():
            print("[SERIAL] Chưa thấy ESP32, vẫn chạy camera và sẽ tự kết nối khi cắm cáp.")

    os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
    log_path = os.path.join(HERE, "logs", f"events_{datetime.now():%Y%m%d_%H%M%S}.csv")
    log_file = open(log_path, "w", newline="", encoding="utf-8")
    log = csv.writer(log_file)
    log.writerow(["time", "state", "reasons", "perclos", "yawns", "eyes_closed_ms"])

    det = DrowsinessDetector()
    pitch_sign = -1.0 if args.invert_pitch else 1.0
    t0 = time.monotonic()
    last_ts_ms = -1
    last_send = 0.0
    last_state = None
    fps = 0.0
    prev_frame_t = time.monotonic()

    print("[APP] Đang chạy. Nhìn thẳng camera 5 giây để hiệu chuẩn. Q = thoát, C = hiệu chuẩn lại.")
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                print("[CAMERA] Mất khung hình, thử lại...")
                time.sleep(0.2)
                continue
            frame = cv2.flip(frame, 1)  # hiển thị như gương
            h, w = frame.shape[:2]
            now = time.monotonic()
            fps = 0.9 * fps + 0.1 * (1.0 / max(1e-3, now - prev_frame_t))
            prev_frame_t = now

            ts_ms = int((now - t0) * 1000)
            if ts_ms <= last_ts_ms:
                ts_ms = last_ts_ms + 1
            last_ts_ms = ts_ms

            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            result = landmarker.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), ts_ms)

            pts = None
            obs = None
            if result.face_landmarks:
                pts = [(lm.x * w, lm.y * h) for lm in result.face_landmarks[0]]
                ear = (eye_aspect_ratio(pts, LEFT_EYE) + eye_aspect_ratio(pts, RIGHT_EYE)) / 2.0
                blink = jaw = None
                if result.face_blendshapes:
                    scores = {c.category_name: c.score for c in result.face_blendshapes[0]}
                    if "eyeBlinkLeft" in scores:
                        blink = (scores["eyeBlinkLeft"] + scores["eyeBlinkRight"]) / 2.0
                    jaw = scores.get("jawOpen")
                matrix = result.facial_transformation_matrixes[0] if result.facial_transformation_matrixes else None
                pitch = head_pitch_deg(matrix)
                obs = FaceObservation(
                    ear=ear, blink_score=blink, jaw_open=jaw, mar=mouth_aspect_ratio(pts),
                    pitch_deg=pitch * pitch_sign if pitch is not None else None,
                )

            res = det.update(now, obs)

            # Gửi sang ESP32: ngay khi đổi trạng thái + heartbeat mỗi 0.5 s
            if res.state != last_state and not res.calibrating:
                log.writerow([datetime.now().isoformat(timespec="seconds"), res.state,
                              "; ".join(res.reasons), f"{res.perclos:.1f}", res.yawns, res.eyes_closed_ms])
                log_file.flush()
                print(f"[STATE] {last_state} -> {res.state}  {' | '.join(res.reasons)}")
                last_state = res.state
                last_send = 0.0
            if link and now - last_send >= SEND_INTERVAL_S:
                payload = {
                    "s": AWAKE if res.calibrating else res.state,
                    "perclos": round(res.perclos, 1),
                    "yawn": res.yawns,
                    "closed": res.eyes_closed_ms,
                }
                if res.ear is not None:
                    payload["ear"] = round(res.ear, 3)
                if link.send(payload):
                    last_send = now

            serial_text = "tat (--no-serial)" if link is None else (
                f"{link.port} {'OK' if link.ready else 'dang cho...'}" if link.connected else "chua ket noi")
            draw_hud(frame, res, fps, serial_text, pts)
            cv2.imshow("DanaBus Driver Monitor", frame)

            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), 27):
                break
            if key == ord("c"):
                det.reset()
                last_state = None
                print("[APP] Hiệu chuẩn lại...")
            if key == ord("p"):
                pitch_sign = -pitch_sign
                det.reset()
                last_state = None
                print(f"[APP] Đảo chiều góc cúi đầu (sign={pitch_sign:+.0f}), hiệu chuẩn lại...")
    finally:
        if link:
            link.close()
        cap.release()
        cv2.destroyAllWindows()
        landmarker.close()
        log_file.close()
        print(f"[APP] Đã lưu nhật ký sự kiện: {log_path}")


if __name__ == "__main__":
    main()
