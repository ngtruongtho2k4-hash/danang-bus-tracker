"""Hai đường cảnh báo dự phòng khi KHÔNG có ESP32:
- MqttDirect: laptop gửi thẳng kết quả AI lên web (MQTT) để web vẫn hiển thị.
- LaptopBeeper: laptop tự kêu (winsound trên Windows) theo nhịp giống còi ESP32.
"""

from __future__ import annotations

import sys
import threading
import time
import uuid

ASLEEP, SLEEPY, NO_FACE = "ASLEEP", "SLEEPY", "NO_FACE"


class MqttDirect:
    def __init__(self, broker: str, port: int, prefix: str, bus_id: str, on_telemetry=None, publish: bool = True):
        import paho.mqtt.client as mqtt

        self.topic = f"{prefix}/driver/{bus_id}"
        self.telemetry_topic = f"{prefix}/telemetry/{bus_id}"
        self.on_telemetry = on_telemetry   # nhận vị trí GPS do ESP32 gửi (dùng cho cảnh báo Telegram)
        self.can_publish = publish
        self.connected = False
        self._closing = False
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id=f"danabus-laptop-{uuid.uuid4().hex[:8]}")
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.client.reconnect_delay_set(1, 10)
        print(f"[MQTT] Kết nối {broker}:{port}"
              + (" (gửi thẳng lên web khi không có ESP32)" if publish else " (chỉ nhận vị trí GPS)") + " ...")
        self.client.connect_async(broker, port, keepalive=30)
        self.client.loop_start()

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        self.connected = not reason_code.is_failure
        print(f"[MQTT] {'Đã kết nối' if self.connected else f'Lỗi kết nối: {reason_code}'} -> {self.topic}")
        if self.connected and self.on_telemetry:
            client.subscribe(self.telemetry_topic, qos=0)

    def _on_message(self, client, userdata, msg):
        if self.on_telemetry and msg.topic == self.telemetry_topic:
            import json

            try:
                data = json.loads(msg.payload.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return
            if isinstance(data, dict):
                self.on_telemetry(data)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        self.connected = False
        if not self._closing:
            print("[MQTT] Mất kết nối, đang thử lại...")

    def publish(self, payload: dict) -> bool:
        if not self.connected or not self.can_publish:
            return False
        import json

        info = self.client.publish(self.topic, json.dumps(payload, ensure_ascii=False), qos=0, retain=False)
        return info.rc == 0

    def close(self) -> None:
        self._closing = True
        self.client.disconnect()
        self.client.loop_stop()


class LaptopBeeper:
    """Nhịp kêu giống firmware: ASLEEP dồn dập, SLEEPY 2 tiếng mỗi 2 s, NO_FACE 1 tiếng mỗi 3 s (sau 3 s)."""

    def __init__(self):
        self.state = None
        self.since = time.monotonic()
        self.enabled = False
        self._stop = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def set(self, state: str, enabled: bool) -> None:
        if state != self.state:
            self.state = state
            self.since = time.monotonic()
        self.enabled = enabled

    @staticmethod
    def _beep(freq: int, ms: int) -> None:
        if sys.platform == "win32":
            import winsound

            winsound.Beep(freq, ms)
        elif sys.platform == "darwin":
            # macOS: phát âm thanh hệ thống (chuông terminal thường bị tắt trong VS Code / Cursor)
            import subprocess

            sound = "/System/Library/Sounds/Sosumi.aiff" if freq >= 2500 else "/System/Library/Sounds/Tink.aiff"
            subprocess.run(["afplay", "-t", f"{max(ms, 120) / 1000:.2f}", sound], check=False)
        else:
            sys.stdout.write("\a")
            sys.stdout.flush()
            time.sleep(ms / 1000)

    def _run(self) -> None:
        while not self._stop.is_set():
            st = self.state if self.enabled else None
            if st == ASLEEP:
                self._beep(2700, 150)
                time.sleep(0.1)
            elif st == SLEEPY:
                self._beep(2000, 120)
                time.sleep(0.12)
                self._beep(2000, 120)
                self._sleep_while(SLEEPY, 1.64)
            elif st == NO_FACE and time.monotonic() - self.since >= 3.0:
                self._beep(1800, 100)
                self._sleep_while(NO_FACE, 2.9)
            else:
                time.sleep(0.05)

    def _sleep_while(self, state: str, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end and self.state == state and self.enabled and not self._stop.is_set():
            time.sleep(0.05)

    def close(self) -> None:
        self._stop.set()
