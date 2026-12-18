"""Kết nối USB Serial tới ESP32: tự dò cổng, tự kết nối lại, gửi JSON mỗi dòng."""

from __future__ import annotations

import json
import threading
import time

import serial
from serial.tools import list_ports

# VID của các chip USB-UART hay gặp trên board ESP32
KNOWN_VIDS = {
    0x10C4: "CP210x",
    0x1A86: "CH340/CH9102",
    0x0403: "FTDI",
    0x303A: "Espressif USB",
}


def find_esp32_port() -> str | None:
    ports = list(list_ports.comports())
    for p in ports:
        if p.vid in KNOWN_VIDS:
            return p.device
    for p in ports:  # dự phòng theo tên trên macOS / Linux
        name = p.device.lower()
        if "usbserial" in name or "slab_usbtouart" in name or "wchusbserial" in name or "ttyusb" in name:
            return p.device
    return None


class Esp32Link:
    def __init__(self, port: str | None = None, baud: int = 115200, echo_logs: bool = True):
        self.port_arg = port
        self.baud = baud
        self.echo_logs = echo_logs
        self.ser: serial.Serial | None = None
        self.port: str | None = None
        self.ready = False
        self._lock = threading.Lock()
        self._last_attempt = 0.0
        self._stop = threading.Event()
        self.last_log = ""

    # ------------------------------------------------------------------
    @property
    def connected(self) -> bool:
        return self.ser is not None and self.ser.is_open

    @property
    def active(self) -> bool:
        """ESP32 đang nhận lệnh: đã mở cổng và firmware đã sẵn sàng (hoặc đã chờ đủ 3 s)."""
        return self.connected and (self.ready or time.monotonic() - self._last_attempt >= 3.0)

    def connect(self) -> bool:
        """Thử mở cổng (tối đa 1 lần mỗi 2 s). Không chặn lâu."""
        now = time.monotonic()
        if self.connected or now - self._last_attempt < 2.0:
            return self.connected
        self._last_attempt = now

        port = self.port_arg or find_esp32_port()
        if not port:
            return False
        try:
            ser = serial.Serial(port, self.baud, timeout=0.1, write_timeout=0.5)
        except (serial.SerialException, OSError) as exc:
            print(f"[SERIAL] Không mở được {port}: {exc}")
            print("         -> Đóng Serial Monitor của Arduino IDE nếu đang mở.")
            return False

        self.ser = ser
        self.port = port
        self.ready = False
        print(f"[SERIAL] Đã mở {port}. Chờ ESP32 khởi động...")
        threading.Thread(target=self._reader, daemon=True).start()
        return True

    def _reader(self) -> None:
        buf = b""
        while not self._stop.is_set() and self.connected:
            try:
                chunk = self.ser.read(256)
            except (serial.SerialException, OSError, TypeError):
                self._drop("mất kết nối khi đọc")
                return
            if not chunk:
                continue
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                text = line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                if "[SERIAL] Ready" in text:
                    self.ready = True
                self.last_log = text
                if self.echo_logs and not text.startswith("[GPS] ->"):
                    print(f"  ESP32> {text}")

    def _drop(self, why: str, reconnect: bool = True) -> None:
        with self._lock:
            if self.ser is not None:
                print(f"[SERIAL] {why}" + (", sẽ thử kết nối lại..." if reconnect else ""))
                try:
                    self.ser.close()
                except Exception:
                    pass
            self.ser = None
            self.ready = False

    # ------------------------------------------------------------------
    def send(self, payload: dict) -> bool:
        if not self.connected:
            self.connect()
            return False
        # ESP32 tự reset khi mở cổng; nếu firmware cũ không in "Ready" thì vẫn gửi sau 3 s
        if not self.ready and time.monotonic() - self._last_attempt < 3.0:
            return False
        # UTF-8 thô (không \uXXXX) để tên tài xế tiếng Việt ngắn gọn, ESP32 nhận nguyên văn
        line = json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n"
        try:
            with self._lock:
                if self.ser is None:
                    return False
                self.ser.write(line.encode("utf-8"))
            return True
        except (serial.SerialException, OSError) as exc:
            self._drop(f"lỗi ghi: {exc}")
            return False

    def close(self) -> None:
        self._stop.set()
        if self.connected:
            try:
                self.send({"s": "AWAKE"})
            except Exception:
                pass
        self._drop("Đã đóng cổng", reconnect=False)
