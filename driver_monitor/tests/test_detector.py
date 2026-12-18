"""Kiểm thử logic phân loại bằng dữ liệu giả (không cần camera).

Chạy:  python3 -m unittest discover -s tests -v   (trong thư mục driver_monitor)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from detector import ASLEEP, AWAKE, NO_FACE, SLEEPY, DrowsinessDetector, FaceObservation  # noqa: E402

FPS = 20
DT = 1.0 / FPS
OPEN = 0.30     # EAR mắt mở
CLOSED = 0.10   # EAR mắt nhắm


class Sim:
    def __init__(self):
        self.det = DrowsinessDetector()
        self.t = 0.0
        self.last = None

    def run(self, seconds, ear=OPEN, jaw=0.05, pitch=0.0, face=True):
        for _ in range(int(round(seconds * FPS))):
            obs = FaceObservation(ear=ear, jaw_open=jaw, pitch_deg=pitch) if face else None
            self.last = self.det.update(self.t, obs)
            self.t += DT
        return self.last

    def calibrate(self):
        r = self.run(5.2)
        assert self.det.calibrated, "phải hiệu chuẩn xong sau 5 s"
        return r


class DetectorTests(unittest.TestCase):
    def test_calibration_sets_threshold(self):
        s = Sim()
        r = s.run(1.0)
        self.assertTrue(r.calibrating)
        s.run(4.5)
        self.assertAlmostEqual(s.det.ear_threshold, 0.30 * 0.72, places=3)

    def test_normal_blinks_stay_awake(self):
        s = Sim()
        s.calibrate()
        for _ in range(15):            # chớp mắt nhanh 150 ms mỗi 4 s trong 60 s
            s.run(3.85)
            s.run(0.15, ear=CLOSED)
        self.assertEqual(s.last.state, AWAKE)
        self.assertLess(s.last.perclos, 15)

    def test_eyes_closed_1_6s_is_asleep(self):
        s = Sim()
        s.calibrate()
        s.run(1.0, ear=CLOSED)
        self.assertNotEqual(s.last.state, ASLEEP, "1 s chưa phải ngủ gục")
        s.run(0.6, ear=CLOSED)
        self.assertEqual(s.last.state, ASLEEP)
        self.assertGreaterEqual(s.last.eyes_closed_ms, 1500)

    def test_recovery_needs_3s_hold(self):
        s = Sim()
        s.calibrate()
        s.run(2.0, ear=CLOSED)
        self.assertEqual(s.last.state, ASLEEP)
        s.run(2.0)
        self.assertEqual(s.last.state, ASLEEP, "chưa đủ 3 s thì vẫn giữ cảnh báo")
        s.run(1.5)
        self.assertNotEqual(s.last.state, ASLEEP)

    def test_perclos_20_percent_is_sleepy(self):
        s = Sim()
        s.calibrate()
        for _ in range(20):            # mỗi 3 s nhắm 0.6 s => 20%
            s.run(2.4)
            s.run(0.6, ear=CLOSED)
        self.assertEqual(s.last.state, SLEEPY)
        self.assertGreaterEqual(s.last.perclos, 15)

    def test_two_yawns_is_sleepy(self):
        s = Sim()
        s.calibrate()
        s.run(3.0, jaw=0.8, ear=CLOSED)   # ngáp, mắt nheo lại
        self.assertNotEqual(s.last.state, ASLEEP, "nheo mắt khi ngáp không phải ngủ gục")
        s.run(10)
        s.run(3.0, jaw=0.8)
        s.run(0.2)
        self.assertEqual(s.last.yawns, 2)
        self.assertEqual(s.last.state, SLEEPY)

    def test_talking_is_not_yawn(self):
        s = Sim()
        s.calibrate()
        for _ in range(20):            # mở miệng ngắn 0.4 s khi nói
            s.run(0.4, jaw=0.7)
            s.run(0.4)
        self.assertEqual(s.last.yawns, 0)
        self.assertEqual(s.last.state, AWAKE)

    def test_head_down_2s_is_asleep(self):
        s = Sim()
        s.calibrate()
        s.run(1.5, pitch=-30)
        self.assertNotEqual(s.last.state, ASLEEP)
        s.run(0.7, pitch=-30)
        self.assertEqual(s.last.state, ASLEEP)

    def test_no_face(self):
        s = Sim()
        s.calibrate()
        s.run(1.2, face=False)
        self.assertEqual(s.last.state, NO_FACE)

    def test_face_lost_while_asleep_keeps_alarm(self):
        s = Sim()
        s.calibrate()
        s.run(2.0, ear=CLOSED)
        s.run(3.0, face=False)
        self.assertEqual(s.last.state, ASLEEP)


if __name__ == "__main__":
    unittest.main()
