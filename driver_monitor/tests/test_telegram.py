"""Test cảnh báo Telegram (không cần mạng, không cần camera).

Chạy: python -m unittest discover -s tests -v   (trong thư mục driver_monitor)
"""

import os
import sys
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from telegram_alert import (ASLEEP, AWAKE, DRIVER_ON, NO_FACE, SLEEPY, STRANGER, AlertTracker,  # noqa: E402
                            GpsCache, TelegramConfig, TelegramHub, TelegramNotifier, _multipart, alert_caption,
                            load_env, safety_score)
from notify_setup import save_chat_ids  # noqa: E402

KHAI = SimpleNamespace(id="TX-DN104", name="Phan Quang Khải", score=0.86)
HUNG = SimpleNamespace(id="TX-DN207", name="Trần Văn Hùng", score=0.80)
LA = SimpleNamespace(id="UNKNOWN", name="Người lạ", score=0.31)


def run(tracker, t0, t1, state, ident, dt=0.05):
    sigs, t = [], t0
    while t < t1 - 1e-9:
        sigs += tracker.update(t, state, ident)
        t += dt
    return sigs


class TrackerTest(unittest.TestCase):
    def test_asleep_episode(self):
        tr = AlertTracker()
        run(tr, 0, 5, AWAKE, KHAI)
        s = run(tr, 5, 8.5, ASLEEP, KHAI)
        self.assertEqual([(x.kind, x.type) for x in s], [("begin", ASLEEP)])
        s2 = run(tr, 8.5, 10, AWAKE, KHAI)
        self.assertEqual(s2[0].kind, "end")
        self.assertEqual(s2[0].key, s[0].key)
        self.assertAlmostEqual(s2[0].info["duration_s"], 3.5, places=1)
        self.assertEqual(s2[0].info["next"], AWAKE)
        self.assertEqual(tr.shift.n_asleep, 1)
        self.assertAlmostEqual(tr.shift.longest_asleep_s, 3.5, places=1)

    def test_asleep_then_sleepy_counts_both(self):
        tr = AlertTracker()
        run(tr, 0, 1, AWAKE, KHAI)
        run(tr, 1, 3, ASLEEP, KHAI)
        s = run(tr, 3, 4, SLEEPY, KHAI)
        self.assertEqual([(x.kind, x.type) for x in s], [("end", ASLEEP), ("begin", SLEEPY)])
        self.assertEqual((tr.shift.n_asleep, tr.shift.n_sleepy), (1, 1))

    def test_no_face_is_not_an_alert(self):
        tr = AlertTracker()
        self.assertEqual([x.kind for x in run(tr, 0, 10, NO_FACE, None)], [])

    def test_driver_on_and_shift_change(self):
        tr = AlertTracker()
        s = run(tr, 0, 2, AWAKE, None) + run(tr, 2, 4, AWAKE, KHAI)
        self.assertEqual([x.type for x in s], [DRIVER_ON])
        self.assertEqual(tr.shift.driver_id, "TX-DN104")
        run(tr, 4, 5, AWAKE, None)                      # mất mặt rồi quay lại: cùng ca
        self.assertEqual(run(tr, 5, 6, AWAKE, KHAI), [])
        s = run(tr, 6, 7, AWAKE, HUNG)                  # người khác: ca mới
        self.assertEqual([x.type for x in s], [DRIVER_ON])
        self.assertEqual(tr.shift.driver_id, "TX-DN207")

    def test_stranger_cooldown(self):
        tr = AlertTracker(stranger_cooldown_s=300)
        run(tr, 0, 2, AWAKE, KHAI)
        s = run(tr, 2, 4, AWAKE, LA)
        self.assertEqual([x.type for x in s], [STRANGER])
        run(tr, 4, 6, AWAKE, KHAI)
        self.assertEqual(run(tr, 6, 8, AWAKE, LA), [])   # trong 5 phút: không báo lại
        run(tr, 8, 400, AWAKE, KHAI, dt=1.0)
        self.assertEqual([x.type for x in run(tr, 400, 401, AWAKE, LA)], [STRANGER])
        self.assertEqual(tr.shift.n_stranger, 2)

    def test_safety_score(self):
        self.assertEqual(safety_score(30, 0, 0, 0), 100)
        self.assertEqual(safety_score(30, 1, 2, 0), 82)        # ca < 1 giờ tính như 1 giờ
        self.assertEqual(safety_score(120, 2, 0, 0), 90)       # 20 điểm phạt / 2 giờ
        self.assertEqual(safety_score(10, 5, 10, 3), 0)


class CaptionTest(unittest.TestCase):
    def setUp(self):
        self.cfg = TelegramConfig(token="x", chat_ids=[1])
        self.tr = AlertTracker()
        run(self.tr, 0, 1, AWAKE, KHAI)
        self.when = datetime(2026, 12, 19, 8, 30, 5)

    def test_asleep_with_gps(self):
        gps = {"lat": 16.061, "lng": 108.2238, "speed": 34.6, "demo": False}
        c = alert_caption(ASLEEP, self.cfg, self.tr.shift, KHAI,
                          {"reason": "Nhắm mắt 2.0s", "label": "drowsy", "conf": 0.93}, gps, self.when)
        self.assertIn("NGỦ GỤC – Xe 43B-028.45 · Tuyến 05", c)
        self.assertIn("Phan Quang Khải (TX-DN104, khớp 86%)", c)
        self.assertIn("Nhắm mắt 2,0 s", c)
        self.assertIn("AI: nhắm mắt 93%", c)
        self.assertIn("35 km/h", c)
        self.assertIn("https://maps.google.com/?q=16.061000,108.223800", c)
        self.assertNotIn("giả lập", c)

    def test_without_gps_and_demo_gps(self):
        c = alert_caption(ASLEEP, self.cfg, self.tr.shift, KHAI, {}, None, self.when)
        self.assertIn("Chưa có vị trí GPS", c)
        c = alert_caption(ASLEEP, self.cfg, self.tr.shift, KHAI, {}, {"lat": 1, "lng": 2, "speed": None, "demo": True}, self.when)
        self.assertIn("giả lập", c)

    def test_stranger(self):
        c = alert_caption(STRANGER, self.cfg, self.tr.shift, LA, {}, None, self.when)
        self.assertIn("NGƯỜI LẠ", c)
        self.assertIn("KHÔNG KHỚP", c)
        self.assertIn("31%", c)

    def test_gps_cache(self):
        g = GpsCache(max_age_s=30)
        self.assertIsNone(g.get())
        g.update({"lat": "16.05", "lng": "108.2", "speed": "12.5", "source": "gps"})
        self.assertEqual((g.get()["lat"], g.get()["speed"], g.get()["demo"]), (16.05, 12.5, False))
        g.update({"lat": "abc"})                       # gói hỏng: giữ giá trị cũ
        self.assertEqual(g.get()["lat"], 16.05)


class FakeNotifier:
    def __init__(self):
        self.photos, self.texts, self.on_command = [], [], None
        self.ok, self.pending = None, 0

    def send_photo(self, key, caption, jpeg):
        self.photos.append((key, caption))

    def send_text(self, text, reply_key=None):
        self.texts.append((text, reply_key))

    def close(self):
        pass


class HubTest(unittest.TestCase):
    def make(self, notify=(ASLEEP, STRANGER)):
        n = FakeNotifier()
        hub = TelegramHub(TelegramConfig(token="x", chat_ids=[1], notify=set(notify)), notifier=n)
        return hub, n

    def feed(self, hub, t0, t1, state, ident, dt=0.1):
        t = t0
        while t < t1 - 1e-9:
            hub.on_frame(t, None, state, ident)
            t += dt

    def test_asleep_alert_and_recovery_reply(self):
        hub, n = self.make()
        self.feed(hub, 0, 3, AWAKE, KHAI)
        self.feed(hub, 3, 6, ASLEEP, KHAI)
        self.assertEqual(len(n.photos), 1)
        self.feed(hub, 6, 7, AWAKE, KHAI)
        self.assertEqual(len(n.texts), 1)
        text, reply_key = n.texts[0]
        self.assertTrue(text.startswith("✅ Đã tỉnh lại sau 3,0 s"), text)
        self.assertEqual(reply_key, n.photos[0][0])

    def test_types_filter_and_cooldown(self):
        hub, n = self.make()
        self.feed(hub, 0, 1, AWAKE, KHAI)                 # DRIVER_ON không nằm trong danh sách
        self.feed(hub, 1, 3, SLEEPY, KHAI)                # SLEEPY không nằm trong danh sách
        self.assertEqual(n.photos, [])
        self.feed(hub, 3, 5, ASLEEP, KHAI)
        self.feed(hub, 5, 6, AWAKE, KHAI)
        self.feed(hub, 6, 8, ASLEEP, KHAI)                # trong 60 s: không gửi lại
        self.feed(hub, 8, 9, AWAKE, KHAI)
        self.assertEqual(len(n.photos), 1)
        self.assertEqual(len(n.texts), 1)                 # chỉ trả lời đợt đã báo
        self.feed(hub, 9, 70, AWAKE, KHAI, dt=1.0)
        self.feed(hub, 70, 72, ASLEEP, KHAI)
        self.assertEqual(len(n.photos), 2)

    def test_commands(self):
        hub, n = self.make()
        hub.gps.update({"lat": 16.06, "lng": 108.22, "speed": 30})
        self.feed(hub, 0, 2, AWAKE, KHAI)
        kind, text = hub.command("/trangthai")
        self.assertIn("Trạng thái: Tỉnh táo", text)
        self.assertIn("Phan Quang Khải", text)
        self.assertEqual(hub.command("/vitri")[:3], ("location", 16.06, 108.22))
        self.assertIn("Điểm an toàn: 100/100", hub.command("/homnay")[1])
        self.assertEqual(hub.command("/anh"), ("text", "Chưa có hình từ camera."))
        self.assertIn("/help", hub.command("/abc")[1])


class FakeApi:
    def __init__(self):
        self.calls = []

    def call(self, method, params=None, files=None, timeout=None):
        self.calls.append((method, params, files))
        if method == "getUpdates":
            return []
        return {"message_id": len(self.calls)}


class NotifierTest(unittest.TestCase):
    def test_only_authorized_chats_get_commands(self):
        api = FakeApi()
        seen = []
        n = TelegramNotifier(api, [111], on_command=lambda c: seen.append(c) or ("text", "ok"), poll=False)
        n._handle({"chat": {"id": 999}, "text": "/trangthai"})
        self.assertEqual(seen, [])
        n._handle({"chat": {"id": 999}, "text": "/start"})
        self.assertIn("999", api.calls[-1][1]["text"])        # người lạ chỉ được biết chat id của mình
        n._handle({"chat": {"id": 111}, "text": "/trangthai@DanaBusBot"})
        self.assertEqual(seen, ["/trangthai"])
        n.close()

    def test_worker_sends_and_replies(self):
        api = FakeApi()
        n = TelegramNotifier(api, [111, 222], poll=False)
        n.send_photo("k1", "Cảnh báo", b"\xff\xd8jpeg")
        n.send_text("Đã tỉnh lại", reply_key="k1")
        n.close(timeout=3)
        methods = [c[0] for c in api.calls]
        self.assertEqual(methods, ["sendPhoto", "sendPhoto", "sendMessage", "sendMessage"])
        reply = api.calls[2][1]["reply_parameters"]["message_id"]
        self.assertEqual(reply, 1)                              # trả lời đúng tin ảnh đã gửi cho chat 111
        self.assertTrue(n.ok)

    def test_multipart(self):
        body, ctype = _multipart({"chat_id": 5, "caption": "Ngủ gục"}, {"photo": ("a.jpg", b"JPEG", "image/jpeg")})
        boundary = ctype.split("boundary=")[1]
        self.assertIn(b'name="caption"\r\n\r\n' + "Ngủ gục".encode(), body)
        self.assertIn(b'filename="a.jpg"', body)
        self.assertTrue(body.endswith(f"--{boundary}--\r\n".encode()))


class EnvTest(unittest.TestCase):
    def test_load_and_save(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, ".env")
            with open(p, "w", encoding="utf-8") as f:
                f.write("# ghi chú\nTELEGRAM_BOT_TOKEN='123:abc'\nTELEGRAM_CHAT_IDS=\nBUS_PLATE=43B-999.99  # xe khác\n")
            env = load_env(p)
            self.assertEqual(env["TELEGRAM_BOT_TOKEN"], "123:abc")
            self.assertEqual(env["BUS_PLATE"], "43B-999.99")
            save_chat_ids(p, [111, -100222])
            cfg = TelegramConfig.from_env(load_env(p))
            self.assertEqual(cfg.chat_ids, [111, -100222])
            self.assertEqual(cfg.notify, {ASLEEP, STRANGER})


if __name__ == "__main__":
    unittest.main()
