"""Nhận diện DANH TÍNH tài xế bằng OpenCV YuNet (tìm mặt) + SFace (vector đặc trưng 128 chiều).

- Không cần cài thêm thư viện: có sẵn trong opencv-python >= 4.8.
- Model ONNX chính thức của OpenCV (opencv_zoo), tự tải về driver_monitor/models/ lần đầu chạy.
- Vector khuôn mặt của tài xế đã đăng ký lưu ở driver_monitor/drivers/registry.json
  (dữ liệu sinh trắc học: chỉ để trên laptop, đã nằm trong .gitignore, không gửi lên mạng).
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
MODELS_DIR = os.path.join(HERE, "models")
REGISTRY_PATH = os.path.join(HERE, "drivers", "registry.json")

_ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models"
YUNET = ("face_detection_yunet_2023mar.onnx", f"{_ZOO}/face_detection_yunet/face_detection_yunet_2023mar.onnx")
SFACE = ("face_recognition_sface_2021dec.onnx", f"{_ZOO}/face_recognition_sface/face_recognition_sface_2021dec.onnx")

# OpenCV khuyến nghị 0.363 cho SFace. Ở đây dùng 0.50 vì đăng ký và nhận diện cùng một webcam
# (đúng người thường đạt 0.7-0.95); thử nghiệm với 5 ảnh chân dung khác người cùng phong cách
# cho độ giống chéo tới 0.64 -> nếu người lạ vẫn bị nhận nhầm, tăng --id-threshold lên 0.6-0.7.
DEFAULT_THRESHOLD = 0.50
UNKNOWN = "UNKNOWN"


def ensure_model(name: str, url: str) -> str:
    path = os.path.join(MODELS_DIR, name)
    if os.path.exists(path) and os.path.getsize(path) > 10_000:
        return path
    os.makedirs(MODELS_DIR, exist_ok=True)
    print(f"[FACE-ID] Đang tải {name} ...\n          {url}")
    try:
        urllib.request.urlretrieve(url, path)
    except Exception as exc:  # noqa: BLE001
        print(f"[FACE-ID] Tải thất bại: {exc}\n          Tải thủ công link trên và lưu vào: {path}")
        sys.exit(1)
    return path


# ----------------------------------------------------------------------------
class Registry:
    """Danh sách tài xế đã đăng ký: id, tên, nhiều vector khuôn mặt."""

    def __init__(self, path: str = REGISTRY_PATH):
        self.path = path
        self.drivers: list[dict] = []
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                self.drivers = json.load(f).get("drivers", [])
        self._cache()

    def _cache(self) -> None:
        self._emb = [(d, np.asarray(d["embeddings"], dtype=np.float32)) for d in self.drivers if d.get("embeddings")]

    def __len__(self) -> int:
        return len(self.drivers)

    def get(self, driver_id: str) -> dict | None:
        return next((d for d in self.drivers if d["id"] == driver_id), None)

    def add(self, driver_id: str, name: str, embeddings: list[np.ndarray], replace: bool = False) -> dict:
        d = self.get(driver_id)
        if d is None:
            d = {"id": driver_id, "name": name, "embeddings": [], "created": datetime.now().isoformat(timespec="seconds")}
            self.drivers.append(d)
        if replace:
            d["embeddings"] = []
        d["name"] = name
        d["embeddings"] += [np.asarray(e, dtype=np.float32).reshape(-1).round(6).tolist() for e in embeddings]
        d["updated"] = datetime.now().isoformat(timespec="seconds")
        self._cache()
        return d

    def remove(self, driver_id: str) -> bool:
        n = len(self.drivers)
        self.drivers = [d for d in self.drivers if d["id"] != driver_id]
        self._cache()
        return len(self.drivers) != n

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "drivers": self.drivers}, f, ensure_ascii=False)

    def best_match(self, feature: np.ndarray, score_fn) -> tuple[dict | None, float]:
        best, best_score = None, -1.0
        for d, embs in self._emb:
            s = max(score_fn(feature, e.reshape(1, -1)) for e in embs)
            if s > best_score:
                best, best_score = d, s
        return best, best_score


# ----------------------------------------------------------------------------
@dataclass
class Identity:
    id: str            # mã tài xế, hoặc "UNKNOWN" nếu là người lạ
    name: str
    score: float       # độ giống cosine 0..1 với tài xế khớp nhất

    @property
    def known(self) -> bool:
        return self.id != UNKNOWN


class FaceEmbedder:
    """Ảnh BGR -> (vector 128 chiều, khung mặt) của khuôn mặt lớn nhất."""

    def __init__(self, min_face_px: int = 60):
        self.detector = cv2.FaceDetectorYN.create(ensure_model(*YUNET), "", (320, 320), 0.8, 0.3, 5000)
        self.recognizer = cv2.FaceRecognizerSF.create(ensure_model(*SFACE), "")
        self.min_face_px = min_face_px

    def detect(self, frame):
        h, w = frame.shape[:2]
        self.detector.setInputSize((w, h))
        _, faces = self.detector.detect(frame)
        if faces is None or len(faces) == 0:
            return None
        face = max(faces, key=lambda f: f[2] * f[3])
        if min(face[2], face[3]) < self.min_face_px:
            return None
        return face

    def embed(self, frame, face=None):
        if face is None:
            face = self.detect(frame)
            if face is None:
                return None, None
        aligned = self.recognizer.alignCrop(frame, face)
        return self.recognizer.feature(aligned).copy(), face

    def similarity(self, a: np.ndarray, b: np.ndarray) -> float:
        return float(self.recognizer.match(a, b, cv2.FaceRecognizerSF_FR_COSINE))


class VoteBuffer:
    """Ổn định kết quả: một danh tính phải xuất hiện >= need lần trong `size` lần kiểm tra gần nhất."""

    def __init__(self, size: int = 3, need: int = 2):
        self.need = need
        self.items: deque[Identity | None] = deque(maxlen=size)
        self.current: Identity | None = None

    def push(self, ident: Identity | None) -> Identity | None:
        self.items.append(ident)
        counts = Counter(i.id if i else None for i in self.items)
        winner, n = counts.most_common(1)[0]
        if n >= self.need:
            if winner is None:
                self.current = None
            else:
                latest = next(i for i in reversed(self.items) if i and i.id == winner)
                self.current = latest
        elif self.current is not None and ident is not None and ident.id == self.current.id:
            self.current = ident  # cập nhật điểm mới nhất
        return self.current


class FaceIdentifier:
    """Gọi update() mỗi khung hình; thực sự nhận diện mỗi `interval` giây để không tụt FPS."""

    def __init__(self, registry: Registry | None = None, threshold: float = DEFAULT_THRESHOLD, interval: float = 1.0):
        self.registry = registry or Registry()
        self.threshold = threshold
        self.interval = interval
        self.embedder = FaceEmbedder()
        self.votes = VoteBuffer()
        self._last = -1e9
        self.last_box = None

    @property
    def enabled(self) -> bool:
        return len(self.registry) > 0

    def identify(self, frame) -> Identity | None:
        feat, face = self.embedder.embed(frame)
        self.last_box = face
        if feat is None:
            return None
        d, score = self.registry.best_match(feat, self.embedder.similarity)
        if d is not None and score >= self.threshold:
            return Identity(d["id"], d["name"], score)
        return Identity(UNKNOWN, "Người lạ", max(0.0, score))

    def update(self, t: float, frame) -> Identity | None:
        if not self.enabled:
            return None
        if t - self._last >= self.interval:
            self._last = t
            self.votes.push(self.identify(frame))
        return self.votes.current
