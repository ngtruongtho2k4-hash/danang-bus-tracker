"""Cài đặt cảnh báo Telegram từng bước.

    python notify_setup.py

1. Kiểm tra token bot (TELEGRAM_BOT_TOKEN trong .env).
2. Nếu chưa có chat id: chờ bạn nhắn /start cho bot, rồi tự ghi chat id vào .env.
3. Gửi 1 tin thử (kèm ảnh) tới mọi người nhận.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import time

from telegram_alert import (DEFAULT_ENV, HERE, TelegramApi, TelegramConfig, TelegramError, gps_line, load_env,
                            snapshot_jpeg)


def ok(msg):
    print(f"  ✅ {msg}")


def fail(msg):
    print(f"  ❌ {msg}")
    sys.exit(1)


def save_chat_ids(path: str, ids: list[int]) -> None:
    lines = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    value = ",".join(str(i) for i in ids)
    for i, line in enumerate(lines):
        if line.strip().startswith("TELEGRAM_CHAT_IDS="):
            lines[i] = f"TELEGRAM_CHAT_IDS={value}"
            break
    else:
        lines.append(f"TELEGRAM_CHAT_IDS={value}")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def wait_for_start(api: TelegramApi, bot_name: str, seconds: int = 120) -> list[int]:
    print(f"\n  Mở Telegram, tìm @{bot_name} và nhắn /start (chờ tối đa {seconds} s)...")
    offset = None
    try:
        old = api.call("getUpdates", {"offset": -1, "timeout": 0})
        if old:
            offset = old[-1]["update_id"] + 1
    except TelegramError:
        pass
    found: list[int] = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not found:
        updates = api.call("getUpdates", {"offset": offset, "timeout": 10}, timeout=20)
        for u in updates or []:
            offset = u["update_id"] + 1
            msg = u.get("message") or {}
            chat = msg.get("chat") or {}
            if chat.get("id") is not None and chat["id"] not in found:
                who = chat.get("title") or " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")]))
                print(f"  -> Nhận tin từ {who or chat['id']} (chat id {chat['id']})")
                found.append(chat["id"])
    if offset is not None:  # đánh dấu đã đọc để driver_monitor.py không xử lý lại
        api.call("getUpdates", {"offset": offset, "timeout": 0})
    return found


def main() -> None:
    ap = argparse.ArgumentParser(description="Cài đặt cảnh báo Telegram")
    ap.add_argument("--env", default=DEFAULT_ENV)
    args = ap.parse_args()

    print("Bước 1. Đọc cấu hình")
    if not os.path.exists(args.env):
        example = os.path.join(HERE, ".env.example")
        shutil.copyfile(example, args.env)
        print(f"  Đã tạo {args.env} từ .env.example.")
    cfg = TelegramConfig.from_env(load_env(args.env))
    if not cfg.token:
        fail(f"Chưa có TELEGRAM_BOT_TOKEN trong {args.env}.\n"
             "     Mở Telegram -> @BotFather -> /newbot -> đặt tên -> copy token dán vào file rồi chạy lại.")
    api = TelegramApi(cfg.token, cfg.api_base)

    print("Bước 2. Kiểm tra token")
    try:
        me = api.call("getMe")
    except TelegramError as e:
        fail(f"Token không dùng được: {e}")
    ok(f"Bot @{me['username']} hoạt động")

    print("Bước 3. Người nhận cảnh báo")
    ids = cfg.chat_ids
    if not ids:
        ids = wait_for_start(api, me["username"])
        if not ids:
            fail("Không nhận được tin nào. Nhắn /start cho bot rồi chạy lại.")
        save_chat_ids(args.env, ids)
        ok(f"Đã ghi TELEGRAM_CHAT_IDS={','.join(map(str, ids))} vào {args.env}")
    else:
        ok(f"Đã có {len(ids)} người nhận: {', '.join(map(str, ids))}")

    print("Bước 4. Gửi tin thử")
    import numpy as np

    img = np.full((360, 640, 3), (60, 110, 10), np.uint8)
    jpeg = snapshot_jpeg(img, f"TIN THU | Xe {cfg.plate}")
    text = (f"🔔 Tin thử từ hệ thống DanaBus – Xe {cfg.plate} · Tuyến {cfg.route_id}\n"
            f"Bạn sẽ nhận cảnh báo: {', '.join(sorted(cfg.notify))}\n{gps_line(None)}\n"
            "Gõ /help để xem lệnh (khi driver_monitor.py đang chạy).")
    for chat in ids:
        try:
            api.call("sendPhoto", {"chat_id": chat, "caption": text},
                     files={"photo": ("test.jpg", jpeg, "image/jpeg")}, timeout=20)
            ok(f"Đã gửi tới {chat}")
        except TelegramError as e:
            fail(f"Gửi tới {chat} lỗi: {e} (người nhận phải nhắn /start cho bot trước)")
    print("\nXong! Chạy: python driver_monitor.py   (thêm --no-serial nếu chưa cắm ESP32)")


if __name__ == "__main__":
    main()
