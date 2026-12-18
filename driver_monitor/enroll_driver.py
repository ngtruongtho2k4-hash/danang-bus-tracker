"""Đăng ký khuôn mặt tài xế để AI nhận ra ai đang lái.

Ví dụ:
    python enroll_driver.py --id TX-DN104 --name "Nguyễn Văn Hùng"          # chụp từ webcam
    python enroll_driver.py --id TX-DN104 --name "Nguyễn Văn Hùng" --images a.jpg b.jpg
    python enroll_driver.py --list
    python enroll_driver.py --remove TX-DN104

Khi chụp từ webcam: ngồi đúng tư thế lái, nhìn camera, xoay đầu nhẹ trái/phải/lên/xuống trong 5 giây.
Mỗi tài xế nên đăng ký 1 lần ở ánh sáng ban ngày và 1 lần ở ánh sáng yếu (chạy lại lệnh, dữ liệu được cộng dồn).
"""

from __future__ import annotations

import argparse
import sys
import time

import cv2

from face_id import Registry, FaceEmbedder, REGISTRY_PATH
from text_util import ascii_vi


def embeddings_from_frame(emb: FaceEmbedder, frame) -> list:
    """Ảnh gốc + ảnh lật gương (driver_monitor xử lý ảnh đã lật) để nhận diện ổn định hơn."""
    out = []
    for img in (frame, cv2.flip(frame, 1)):
        feat, _ = emb.embed(img)
        if feat is not None:
            out.append(feat)
    return out


def from_images(emb: FaceEmbedder, paths: list[str]) -> list:
    feats = []
    for p in paths:
        img = cv2.imread(p)
        if img is None:
            print(f"  [BỎ QUA] Không đọc được ảnh: {p}")
            continue
        got = embeddings_from_frame(emb, img)
        print(f"  {'[OK]' if got else '[KHÔNG THẤY MẶT]'} {p}")
        feats += got
    return feats


def from_camera(emb: FaceEmbedder, camera: int, frames: int, seconds: float, name: str) -> list:
    backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_ANY
    cap = cv2.VideoCapture(camera, backend)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    if not cap.isOpened():
        print("[CAMERA] Không mở được webcam.")
        return []
    feats: list = []
    gap = seconds / frames
    last = 0.0
    started = None
    print("Nhìn vào camera. Nhấn SPACE để bắt đầu chụp, Q để hủy.")
    try:
        while len(feats) < frames * 2:
            ok, frame = cap.read()
            if not ok:
                continue
            frame = cv2.flip(frame, 1)
            view = frame.copy()
            face = emb.detect(frame)
            if face is not None:
                x, y, w, h = map(int, face[:4])
                cv2.rectangle(view, (x, y), (x + w, y + h), (80, 200, 60), 2)
            now = time.monotonic()
            if started is not None and face is not None and now - last >= gap:
                last = now
                feats += embeddings_from_frame(emb, frame)
            msg = (f"Dang chup {len(feats) // 2}/{frames} - xoay dau nhe" if started
                   else f"{ascii_vi(name)}: SPACE = bat dau, Q = huy")
            if face is None:
                msg += "  (KHONG THAY MAT)"
            cv2.rectangle(view, (0, 0), (view.shape[1], 44), (30, 30, 30), -1)
            cv2.putText(view, msg, (12, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (255, 255, 255), 2)
            cv2.imshow("Dang ky khuon mat tai xe", view)
            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), 27):
                print("Đã hủy.")
                return []
            if key == ord(" ") and started is None:
                started = now
    finally:
        cap.release()
        cv2.destroyAllWindows()
    return feats


def main() -> None:
    ap = argparse.ArgumentParser(description="Đăng ký khuôn mặt tài xế")
    ap.add_argument("--id", help="mã tài xế, vd TX-DN104 (trùng mã trên web)")
    ap.add_argument("--name", help='họ tên, vd "Nguyễn Văn Hùng"')
    ap.add_argument("--images", nargs="+", help="dùng ảnh có sẵn thay cho webcam")
    ap.add_argument("--camera", type=int, default=0)
    ap.add_argument("--frames", type=int, default=15, help="số khung hình chụp (mặc định 15)")
    ap.add_argument("--seconds", type=float, default=5.0)
    ap.add_argument("--replace", action="store_true", help="xóa dữ liệu cũ của tài xế này trước khi lưu")
    ap.add_argument("--list", action="store_true", help="liệt kê tài xế đã đăng ký")
    ap.add_argument("--remove", metavar="ID", help="xóa một tài xế")
    ap.add_argument("--registry", default=REGISTRY_PATH)
    args = ap.parse_args()

    reg = Registry(args.registry)

    if args.list:
        if not len(reg):
            print("Chưa có tài xế nào. Đăng ký: python enroll_driver.py --id TX-DN104 --name \"Họ Tên\"")
        for d in reg.drivers:
            print(f"  {d['id']:<12} {d['name']:<28} {len(d['embeddings'])} mẫu   cập nhật {d.get('updated', '')}")
        return
    if args.remove:
        print("Đã xóa." if reg.remove(args.remove) else "Không có mã này.")
        reg.save()
        return
    if not args.id or not args.name:
        ap.error("cần --id và --name (hoặc dùng --list / --remove)")

    emb = FaceEmbedder()
    feats = from_images(emb, args.images) if args.images else from_camera(emb, args.camera, args.frames, args.seconds, args.name)
    if not feats:
        print("Không lấy được khuôn mặt nào, chưa lưu gì.")
        sys.exit(1)

    d = reg.add(args.id, args.name, feats, replace=args.replace)
    reg.save()
    print(f"Đã lưu {len(feats)} mẫu cho {d['id']} - {d['name']} (tổng {len(d['embeddings'])} mẫu).")
    print(f"File: {args.registry}  (chỉ nằm trên máy này, không đưa lên GitHub)")


if __name__ == "__main__":
    main()
