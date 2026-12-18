"""Test chế độ model AI (Random Forest): logic thời gian, kiểm tra chéo, bù tỉ lệ khung, danh tính, gói tin.

Chạy: python -m unittest discover -s tests -v   (trong thư mục driver_monitor)
Các test này không cần camera; test bù tỉ lệ khung và gói tin không cần mediapipe/sklearn.
"""

import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from detector import ASLEEP, AWAKE, NO_FACE, SLEEPY, DrowsinessDetector, FaceObservation, rf_config  # noqa: E402
from fusion import LabelFusion  # noqa: E402
from payloads import MAX_SERIAL_BYTES, encode, serial_payload, web_payload  # noqa: E402

FPS = 20
DT = 1.0 / FPS


def obs(closed=False, yawn=False, pitch=0.0, ear=0.28):
    return FaceObservation(ear=ear, mar=0.1, pitch_deg=pitch, eyes_closed_hint=closed, yawning_hint=yawn)


class Runner:
    def __init__(self):
        self.det = DrowsinessDetector(rf_config())
        self.t = 0.0
        self.res = None

    def run(self, seconds, make):
        for _ in range(int(round(seconds * FPS))):
            self.t += DT
            self.res = self.det.update(self.t, make())
        return self.res


class RFTimingTest(unittest.TestCase):
    def test_no_calibration_needed(self):
        r = Runner()
        res = r.run(0.5, lambda: obs())
        self.assertFalse(res.calibrating)
        self.assertEqual(res.state, AWAKE)

    def test_closed_2s_is_asleep(self):
        r = Runner()
        r.run(5, lambda: obs())
        self.assertNotEqual(r.run(1.9, lambda: obs(closed=True)).state, ASLEEP)
        self.assertEqual(r.run(0.2, lambda: obs(closed=True)).state, ASLEEP)

    def test_yawn_is_sleepy_then_recovers(self):
        r = Runner()
        r.run(5, lambda: obs())
        self.assertEqual(r.run(0.7, lambda: obs(yawn=True)).state, AWAKE)
        self.assertEqual(r.run(0.2, lambda: obs(yawn=True)).state, SLEEPY)    # ngáp 0,8 s -> Buồn ngủ
        self.assertEqual(r.run(1.2, lambda: obs()).state, SLEEPY)             # giữ 1,5 s chống nhấp nháy
        self.assertEqual(r.run(0.8, lambda: obs()).state, AWAKE)              # ~2 s sau khi hết ngáp

    def test_repeated_yawns_recover_fast(self):
        # Log thật: sau vài lần ngáp, "Buồn ngủ" bị giữ 46-62 s. Giờ phải về Tỉnh táo trong ~2 s.
        r = Runner()
        r.run(5, lambda: obs())
        for _ in range(4):
            r.run(3, lambda: obs(yawn=True))
            r.run(4, lambda: obs())
        self.assertEqual(r.res.state, AWAKE)
        self.assertEqual(r.res.yawns, 4)                                     # vẫn đếm để hiện trên web

    def test_asleep_recovers_fast(self):
        # Nhắm mắt 6 s (Ngủ gục) rồi mở: PERCLOS không được giữ "Buồn ngủ" thêm hàng chục giây
        r = Runner()
        r.run(15, lambda: obs())
        self.assertEqual(r.run(6, lambda: obs(closed=True)).state, ASLEEP)
        self.assertEqual(r.run(1.0, lambda: obs()).state, ASLEEP)
        self.assertEqual(r.run(1.0, lambda: obs()).state, AWAKE)

    def test_microsleeps_are_sleepy(self):
        # Nhắm 1,5 s mỗi 4 s (chưa tới 2 s nên không phải Ngủ gục) -> PERCLOS cao -> Buồn ngủ
        r = Runner()
        r.run(5, lambda: obs())
        for _ in range(4):
            r.run(1.5, lambda: obs(closed=True))
            r.run(2.5, lambda: obs())
        self.assertEqual(r.res.state, SLEEPY)
        r.run(20, lambda: obs())
        self.assertEqual(r.res.state, AWAKE)

    def test_flicker_does_not_restart_timers(self):
        # Khung nhiễu "mở mắt" 0,1 s giữa lúc nhắm không làm đếm lại 2 s
        r = Runner()
        r.run(5, lambda: obs())
        r.run(1.2, lambda: obs(closed=True))
        r.run(0.1, lambda: obs())
        self.assertEqual(r.run(0.8, lambda: obs(closed=True)).state, ASLEEP)
        # tương tự cho ngáp
        r2 = Runner()
        r2.run(5, lambda: obs())
        r2.run(0.5, lambda: obs(yawn=True))
        r2.run(0.1, lambda: obs())
        self.assertEqual(r2.run(0.3, lambda: obs(yawn=True)).state, SLEEPY)

    def test_no_face(self):
        r = Runner()
        r.run(5, lambda: obs())
        self.assertEqual(r.run(1.2, lambda: None).state, NO_FACE)

    def test_head_down_after_auto_baseline(self):
        r = Runner()
        r.run(4, lambda: obs(pitch=-8.0))                 # tư thế chuẩn hơi cúi -8°
        self.assertEqual(r.run(1.0, lambda: obs(pitch=-15.0)).state, AWAKE)  # cúi thêm 7° vẫn ổn
        self.assertEqual(r.run(2.2, lambda: obs(pitch=-32.0, closed=True)).state, ASLEEP)  # gục + nhắm > 2 s

    def test_looking_down_with_open_eyes(self):
        # Log thật: nhìn xuống (mắt mở) bị báo "Gục đầu" 9 lần. Mắt mở cần cúi >= 6 s.
        r = Runner()
        r.run(4, lambda: obs())
        self.assertEqual(r.run(3, lambda: obs(pitch=-30.0)).state, AWAKE)
        self.assertEqual(r.run(3.2, lambda: obs(pitch=-30.0)).state, ASLEEP)


class FusionTest(unittest.TestCase):
    def warm(self, f, ear=0.30):
        t = 0.0
        for _ in range(60):
            t += 0.05
            f.update(t, "alert", ear, 0.05)
        return t

    def test_talking_is_not_yawning(self):
        f = LabelFusion()
        t = self.warm(f)
        self.assertFalse(f.update(t + 0.05, "yawning", 0.30, 0.20).yawning)  # model nói ngáp, miệng hé
        self.assertTrue(f.update(t + 0.1, "yawning", 0.25, 0.55).yawning)
        self.assertTrue(f.update(t + 0.15, "alert", 0.25, 0.75).yawning)     # há rất to

    def test_small_eyes_open_not_closed(self):
        f = LabelFusion()
        t = self.warm(f, ear=0.22)                                            # người mắt nhỏ
        self.assertFalse(f.update(t + 0.05, "drowsy", 0.21, 0.05).eyes_closed)
        self.assertTrue(f.update(t + 0.1, "drowsy", 0.15, 0.05).eyes_closed)
        self.assertTrue(f.update(t + 0.15, "alert", 0.10, 0.05).eyes_closed)  # nhắm rõ ràng

    def test_fusion_off_uses_raw_label(self):
        f = LabelFusion(enabled=False)
        r = f.update(1.0, "yawning", 0.30, 0.0)
        self.assertTrue(r.yawning)
        self.assertFalse(r.eyes_closed)


class AspectTest(unittest.TestCase):
    def landmarks(self, width, height, train_aspect=16 / 9):
        """Cùng một khuôn mặt (tọa độ pixel cố định, đặt giữa khung) trong khung hình kích thước khác nhau."""
        import random

        random.seed(1)
        pts_px = [(500 + random.uniform(-150, 150), 300 + random.uniform(-150, 150)) for _ in range(478)]
        ox, oy = (width - 1000) / 2, (height - 600) / 2
        return [SimpleNamespace(x=(x + ox) / width, y=(y + oy) / height) for x, y in pts_px]

    def test_features_same_for_any_aspect(self):
        from rf_engine import compute_features

        a = compute_features(self.landmarks(1280, 720), 1280, 720)
        b = compute_features(self.landmarks(1066, 800), 1066, 800)   # 4:3
        for k in ("left_ear", "right_ear", "ear", "mar", "ear_px", "mar_px"):
            self.assertAlmostEqual(a[k], b[k], places=6, msg=k)

    def test_identical_to_original_code_at_16_9(self):
        from rf_engine import LEFT_EYE, compute_features, ear_of

        lm = self.landmarks(1280, 720)
        original = ear_of([(p.x, p.y) for p in lm], LEFT_EYE)  # collect_data.py dùng (x, y) chuẩn hóa
        self.assertAlmostEqual(compute_features(lm, 1280, 720)["left_ear"], original, places=4)  # chỉ khác do hằng số +1e-6 của công thức gốc


class VoteTest(unittest.TestCase):
    def test_vote_needs_two_of_three(self):
        from face_id import Identity, VoteBuffer

        a, b = Identity("A", "An", 0.7), Identity("B", "Bình", 0.6)
        v = VoteBuffer()
        self.assertIsNone(v.push(a))
        self.assertEqual(v.push(a).id, "A")
        self.assertEqual(v.push(b).id, "A")
        self.assertEqual(v.push(b).id, "B")
        v.push(None)
        self.assertIsNone(v.push(None))


class PayloadTest(unittest.TestCase):
    def test_serial_payload_fits_buffer(self):
        ident = SimpleNamespace(id="TX-DN104", name="Nguyễn Thị Phương Thảo Hoàng Long Lâm " * 3, score=0.71234)
        p = serial_payload("SLEEPY", ear=0.2312, perclos=12.345, yawns=1, closed_ms=0,
                           label="yawning", conf=0.874, identity=ident)
        self.assertLessEqual(len(encode(p)), MAX_SERIAL_BYTES)
        self.assertEqual(p["s"], "SLEEPY")
        self.assertEqual(p["lbl"], "yawning")
        self.assertEqual(p["cf"], 0.87)
        self.assertEqual(p["drv"], "TX-DN104")
        self.assertIn("Nguyễn", encode(p).decode("utf-8"))  # UTF-8 thô, không \\u

    def test_web_payload_marks_laptop_source(self):
        p = web_payload("bus-05", "ASLEEP", ear=0.1, perclos=30, yawns=0, closed_ms=2100, label="drowsy", conf=0.9)
        self.assertEqual(p["source"], "laptop")
        self.assertEqual(p["state"], "ASLEEP")
        self.assertEqual(p["eyesClosedMs"], 2100)
        self.assertNotIn("driverId", p)


if __name__ == "__main__":
    unittest.main()
