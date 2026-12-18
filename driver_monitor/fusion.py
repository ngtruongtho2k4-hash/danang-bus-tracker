"""Kết hợp nhãn của model Random Forest với kiểm tra hình học để tránh báo nhầm.

Vì sao cần: model được train bằng dữ liệu của 1 người (1.200 mẫu). Kiểm tra cho thấy:
  - miệng hé > ~0.05 (nói chuyện, cười) đã bị đoán "yawning";
  - người có mắt nhỏ hơn người trong dataset bị đoán "yawning"/"drowsy" dù mắt đang mở.
Nên kết luận cuối cùng = nhãn model + điều kiện vật lý hợp lý:

  ngáp     = (model nói "yawning" VÀ miệng mở thật >= yawn_mar_px)   HOẶC miệng mở rất to >= sure_yawn_mar_px
  nhắm mắt = (model nói "drowsy"  VÀ EAR < 0.85 x mức mắt mở của người này) HOẶC EAR < 0.60 x mức mắt mở

"Mức mắt mở" tự học khi chạy: phân vị 75% EAR của 2 phút gần nhất (bỏ qua lúc đang nhắm).
Tắt bằng --fusion off để dùng nguyên model.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np


@dataclass
class FusionConfig:
    yawn_mar_px: float = 0.35        # MAR theo pixel: cười/nói 0.1-0.3, ngáp thật 0.5-0.9
    sure_yawn_mar_px: float = 0.60
    rf_closed_ratio: float = 0.85    # model nói nhắm + EAR < 85% mức mở -> nhắm
    sure_closed_ratio: float = 0.60  # EAR < 60% mức mở -> chắc chắn nhắm, kể cả model nói khác
    baseline_window_s: float = 120.0
    baseline_min_s: float = 2.0
    baseline_quantile: float = 75.0
    default_open_ear: float = 0.27   # dùng tạm khi chưa đủ dữ liệu


@dataclass
class FusionResult:
    eyes_closed: bool
    yawning: bool
    open_ear: float          # mức mắt mở đang dùng
    baseline_ready: bool


class LabelFusion:
    def __init__(self, cfg: FusionConfig | None = None, enabled: bool = True):
        self.cfg = cfg or FusionConfig()
        self.enabled = enabled
        self._samples: deque[tuple[float, float]] = deque()

    def reset(self) -> None:
        self._samples.clear()

    def open_ear(self, t: float) -> tuple[float, bool]:
        s = self._samples
        if not s or s[-1][0] - s[0][0] < self.cfg.baseline_min_s:
            return self.cfg.default_open_ear, False
        return float(np.percentile([e for _, e in s], self.cfg.baseline_quantile)), True

    def update(self, t: float, label: str | None, ear_px: float, mar_px: float) -> FusionResult:
        cfg = self.cfg
        base, ready = self.open_ear(t)
        if not self.enabled:
            return FusionResult(label == "drowsy", label == "yawning", base, ready)

        yawning = (label == "yawning" and mar_px >= cfg.yawn_mar_px) or mar_px >= cfg.sure_yawn_mar_px
        closed = (label == "drowsy" and ear_px < base * cfg.rf_closed_ratio) or (
            ready and ear_px < base * cfg.sure_closed_ratio)
        if yawning:
            closed = False  # khi ngáp mắt nheo lại: không tính là nhắm

        # Cập nhật mức mắt mở bằng các khung mắt đang mở (không học lúc đang nhắm / ngáp)
        if not closed and not yawning:
            self._samples.append((t, ear_px))
            while self._samples and self._samples[0][0] < t - cfg.baseline_window_s:
                self._samples.popleft()
        return FusionResult(closed, yawning, base, ready)
