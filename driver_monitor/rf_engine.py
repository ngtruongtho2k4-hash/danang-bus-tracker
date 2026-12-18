"""Model AI Random Forest của project DriverMonitoringAI (PBL5), dùng lại nguyên vẹn.

Đặc trưng tính GIỐNG HỆT training/collect_data.py:
    FaceMesh (refine_landmarks) trên ảnh đã lật gương, EAR theo 6 điểm mỗi mắt, MAR theo 4 điểm miệng.

Sửa lỗi tỉ lệ khung hình:
    collect_data.py tính EAR/MAR trên tọa độ chuẩn hóa (x/W, y/H) ở 1280x720 (16:9).
    Nếu camera lúc chạy có tỉ lệ khác (vd 640x480 = 4:3) thì mọi đặc trưng lệch ~25% và model
    dễ đoán nhầm "drowsy". Ở đây điểm mốc được quy về đúng hệ tọa độ lúc train:
        (x_px / W_train, y_px / H_train)  tương đương  (x_px / train_aspect, y_px)  (tỉ số không đổi khi nhân đều)
    nên kết quả đúng với mọi độ phân giải, và bằng hệt code gốc khi camera là 16:9.
"""

from __future__ import annotations

import math
from collections import Counter, deque
from dataclasses import dataclass, field

import numpy as np

# Chỉ số điểm mốc theo đúng collect_data.py / detect.py của project gốc
LEFT_EYE = [362, 385, 387, 263, 373, 380]
RIGHT_EYE = [33, 160, 158, 133, 153, 144]
MOUTH = (13, 14, 78, 308)  # môi trên, môi dưới, khóe trái, khóe phải

DEFAULT_TRAIN_ASPECT = 1280 / 720  # collect_data.py đặt camera 1280x720

LABEL_ALERT = "alert"
LABEL_DROWSY = "drowsy"   # nhắm mắt (nhãn closed_eyes khi thu dữ liệu)
LABEL_YAWNING = "yawning"


def parse_aspect(text: str | float | None) -> float:
    """'16:9' -> 1.777..., '1280x720' -> 1.777..., số thực giữ nguyên."""
    if text is None:
        return DEFAULT_TRAIN_ASPECT
    if isinstance(text, (int, float)):
        return float(text)
    for sep in (":", "x", "/"):
        if sep in text:
            a, b = text.split(sep, 1)
            return float(a) / float(b)
    return float(text)


def _dist(a, b) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def ear_of(pts, idx) -> float:
    """Công thức EAR của collect_data.py: (|p2-p6| + |p3-p5|) / (2|p1-p4|)."""
    p = [pts[i] for i in idx]
    return (_dist(p[1], p[5]) + _dist(p[2], p[4])) / (2 * _dist(p[0], p[3]) + 1e-6)


def mar_of(pts) -> float:
    top, bottom, left, right = (pts[i] for i in MOUTH)
    return _dist(top, bottom) / (_dist(left, right) + 1e-6)


def train_space_points(landmarks, width: int, height: int, train_aspect: float):
    """Điểm mốc trong hệ tọa độ lúc train (chỉ cần đúng tỉ lệ x:y, không cần đúng thang đo)."""
    sx = width / train_aspect
    return [(lm.x * sx, lm.y * height) for lm in landmarks]


def compute_features(landmarks, width: int, height: int, train_aspect: float = DEFAULT_TRAIN_ASPECT) -> dict:
    """5 đặc trưng của model + EAR/MAR theo pixel thật (để hiển thị)."""
    tp = train_space_points(landmarks, width, height, train_aspect)
    left = ear_of(tp, LEFT_EYE)
    right = ear_of(tp, RIGHT_EYE)
    ear = (left + right) / 2
    px = [(lm.x * width, lm.y * height) for lm in landmarks]
    return {
        "left_ear": left,
        "right_ear": right,
        "ear": ear,
        "mar": mar_of(tp),
        "mean_ear": ear,
        # Giá trị "thật" theo pixel: mắt mở ~0.25-0.35, dùng cho HUD và web
        "ear_px": (ear_of(px, LEFT_EYE) + ear_of(px, RIGHT_EYE)) / 2,
        "mar_px": mar_of(px),
    }


# ----------------------------------------------------------------------------
# Góc cúi đầu từ 6 điểm mốc (solvePnP). Mô hình 3D chuẩn, trục: x phải, y xuống, z ra xa camera.
_MODEL_3D = np.array([
    (0.0, 0.0, 0.0),          # đầu mũi (1)
    (0.0, 330.0, 65.0),       # cằm (152)
    (-225.0, -170.0, 135.0),  # khóe mắt ngoài bên trái ảnh
    (225.0, -170.0, 135.0),   # khóe mắt ngoài bên phải ảnh
    (-150.0, 150.0, 125.0),   # khóe miệng bên trái ảnh
    (150.0, 150.0, 125.0),    # khóe miệng bên phải ảnh
], dtype=np.float64)


def head_pitch_deg(pts_px, width: int, height: int) -> float | None:
    """Góc ngẩng(+)/cúi(-) đầu, độ. pts_px: danh sách (x, y) pixel của 478 điểm."""
    import cv2

    eye_a, eye_b = pts_px[33], pts_px[263]
    mouth_a, mouth_b = pts_px[61], pts_px[291]
    if eye_a[0] > eye_b[0]:
        eye_a, eye_b = eye_b, eye_a
    if mouth_a[0] > mouth_b[0]:
        mouth_a, mouth_b = mouth_b, mouth_a
    image_pts = np.array([pts_px[1], pts_px[152], eye_a, eye_b, mouth_a, mouth_b], dtype=np.float64)
    f = float(width)
    cam = np.array([[f, 0, width / 2], [0, f, height / 2], [0, 0, 1]], dtype=np.float64)
    ok, rvec, _ = cv2.solvePnP(_MODEL_3D, image_pts, cam, np.zeros(4), flags=cv2.SOLVEPNP_ITERATIVE)
    if not ok:
        return None
    rot, _ = cv2.Rodrigues(rvec)
    # Quay quanh trục x dương = mũi chúc xuống -> cúi đầu; đổi dấu để cúi = âm
    theta = math.degrees(math.atan2(rot[2, 1], rot[2, 2]))
    return -theta


# ----------------------------------------------------------------------------
@dataclass
class RFOutput:
    face: bool
    label: str | None = None        # nhãn sau khi bỏ phiếu 10 khung (như detect.py)
    raw_label: str | None = None    # nhãn của riêng khung này
    conf: float = 0.0               # xác suất trung bình của nhãn được chọn
    probs: dict = field(default_factory=dict)
    features: dict = field(default_factory=dict)
    pitch_deg: float | None = None
    pts_px: list | None = None      # để vẽ HUD


class RFClassifier:
    """Chỉ phần model (không camera) để test được độc lập."""

    def __init__(self, model_path: str, vote_frames: int = 10):
        import joblib

        data = joblib.load(model_path)
        self.model = data["model"]
        self.feature_columns = list(data["features"])
        # 1 mẫu mỗi lần: chạy 1 luồng nhanh hơn nhiều so với n_jobs=-1 (tốn công tạo luồng)
        try:
            self.model.n_jobs = 1
        except Exception:  # noqa: BLE001
            pass
        self.classes = [str(c) for c in self.model.classes_]
        self._history: deque[tuple[str, np.ndarray]] = deque(maxlen=vote_frames)

    def reset(self) -> None:
        self._history.clear()

    def predict(self, features: dict) -> tuple[str, str, float, dict]:
        """Trả về (nhãn sau bỏ phiếu, nhãn khung này, độ tin cậy, xác suất từng nhãn)."""
        import pandas as pd

        row = pd.DataFrame([[features[c] for c in self.feature_columns]], columns=self.feature_columns)
        proba = self.model.predict_proba(row)[0]
        raw = self.classes[int(np.argmax(proba))]
        self._history.append((raw, proba))
        # Bỏ phiếu đa số như detect.py (hòa thì ưu tiên nhãn xuất hiện gần nhất)
        counts = Counter(lbl for lbl, _ in self._history)
        best = max(counts.values())
        voted = next(lbl for lbl, _ in reversed(self._history) if counts[lbl] == best)
        idx = self.classes.index(voted)
        conf = float(np.mean([p[idx] for _, p in self._history]))
        return voted, raw, conf, {c: float(p) for c, p in zip(self.classes, proba)}


class RFEngine:
    """Camera frame (đã lật gương) -> FaceMesh -> đặc trưng -> Random Forest."""

    def __init__(self, model_path: str, train_aspect: float = DEFAULT_TRAIN_ASPECT, vote_frames: int = 10):
        import mediapipe as mp

        self.clf = RFClassifier(model_path, vote_frames)
        self.train_aspect = train_aspect
        self._mesh = mp.solutions.face_mesh.FaceMesh(
            max_num_faces=1,
            refine_landmarks=True,
            min_detection_confidence=0.5,
            min_tracking_confidence=0.5,
        )

    def process(self, frame_bgr) -> RFOutput:
        import cv2

        h, w = frame_bgr.shape[:2]
        result = self._mesh.process(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB))
        if not result.multi_face_landmarks:
            self.clf.reset()  # giống detect.py: mất mặt thì xóa lịch sử bỏ phiếu
            return RFOutput(face=False)
        lm = result.multi_face_landmarks[0].landmark
        feats = compute_features(lm, w, h, self.train_aspect)
        label, raw, conf, probs = self.clf.predict(feats)
        pts = [(p.x * w, p.y * h) for p in lm]
        return RFOutput(
            face=True, label=label, raw_label=raw, conf=conf, probs=probs,
            features=feats, pitch_deg=head_pitch_deg(pts, w, h), pts_px=pts,
        )

    def close(self) -> None:
        self._mesh.close()
