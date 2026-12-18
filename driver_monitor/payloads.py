"""Đóng gói kết quả AI.

serial_payload: gửi ESP32 qua USB (khóa ngắn, ESP32 đọc rồi chuyển lên MQTT topic driver/bus-xx)
web_payload   : gửi thẳng MQTT từ laptop khi không có ESP32 (cùng định dạng ESP32 publish)
"""

from __future__ import annotations

import json

MAX_SERIAL_BYTES = 380   # firmware nhận tối đa 400 byte mỗi dòng
MAX_NAME_CHARS = 40


def _r(v, n):
    return None if v is None else round(float(v), n)


def serial_payload(state: str, *, ear=None, perclos=0.0, yawns=0, closed_ms=0,
                   label=None, conf=None, identity=None) -> dict:
    p = {"s": state, "perclos": _r(perclos, 1), "yawn": int(yawns), "closed": int(closed_ms)}
    if ear is not None:
        p["ear"] = _r(ear, 3)
    if label:
        p["lbl"] = label
        p["cf"] = _r(conf, 2)
    if identity is not None:
        p["drv"] = identity.id
        p["dn"] = (identity.name or "")[:MAX_NAME_CHARS]
        p["ds"] = _r(identity.score, 2)
    # Đảm bảo vừa bộ đệm của ESP32
    while len(encode(p)) > MAX_SERIAL_BYTES and p.get("dn"):
        p["dn"] = p["dn"][:-4]
    return p


def web_payload(bus_id: str, state: str, *, ear=None, perclos=0.0, yawns=0, closed_ms=0,
                label=None, conf=None, identity=None, since_ms=0) -> dict:
    p = {
        "busId": bus_id,
        "state": state,
        "sinceMs": int(since_ms),
        "perclos": _r(perclos, 1),
        "yawns": int(yawns),
        "eyesClosedMs": int(closed_ms),
        "source": "laptop",
    }
    if ear is not None:
        p["ear"] = _r(ear, 3)
    if label:
        p["label"] = label
        p["conf"] = _r(conf, 2)
    if identity is not None:
        p["driverId"] = identity.id
        p["driverName"] = identity.name
        p["idScore"] = _r(identity.score, 2)
    return p


def encode(p: dict) -> bytes:
    return (json.dumps(p, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
