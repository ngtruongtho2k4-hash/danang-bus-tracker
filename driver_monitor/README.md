# Driver Monitor: nhận diện tài xế buồn ngủ bằng webcam

Chương trình chạy trên laptop. Nó đọc webcam, dùng **MediaPipe Face Landmarker** để lấy 478 điểm mốc trên khuôn mặt, rồi phân loại tài xế vào một trong ba mức:

| Trạng thái | Điều kiện | Còi ESP32 |
|---|---|---|
| **Tỉnh táo** (`AWAKE`) | Không thỏa điều kiện nào bên dưới liên tục trong 3 giây | Tắt |
| **Buồn ngủ** (`SLEEPY`) | PERCLOS ≥ 15 %, hoặc ngáp ≥ 2 lần trong 2 phút, hoặc chớp mắt chậm ≥ 3 lần trong 1 phút | 2 tiếng bíp mỗi 2 giây |
| **Ngủ gục** (`ASLEEP`) | Nhắm mắt liên tục ≥ 1,5 giây, hoặc gục đầu ≥ 20° trong ≥ 2 giây | Kêu dồn dập |
| Không thấy mặt (`NO_FACE`) | Không thấy khuôn mặt quá 1 giây | 1 tiếng bíp mỗi 3 giây (khi kéo dài quá 3 giây) |

Một số định nghĩa:
- **EAR** (Eye Aspect Ratio): chiều cao mắt chia cho chiều rộng mắt. Mắt mở khoảng 0,25–0,30, mắt nhắm dưới 0,15.
- **PERCLOS**: phần trăm thời gian mắt nhắm trong 60 giây gần nhất. Đây là chỉ số chuẩn trong nghiên cứu về buồn ngủ khi lái xe.
- **Hiệu chuẩn**: trong 5 giây đầu, chương trình đo EAR và tư thế đầu của chính người ngồi trước camera. Ngưỡng nhắm mắt được đặt bằng 72 % EAR lúc mở, vì độ mở mắt mỗi người khác nhau.
- **Chống báo nhầm**:
  - Lúc ngáp mắt thường nheo lại, nên khoảng đó không tính là nhắm mắt.
  - Nói chuyện chỉ mở miệng ngắn, không đủ 1,2 giây nên không bị tính là ngáp.
  - Muốn hạ mức cảnh báo thì tình trạng tốt hơn phải giữ ổn định 3 giây.
  - Tài xế đang ngủ gục mà gục hẳn ra khỏi khung hình thì vẫn giữ cảnh báo.

## Cài đặt (chỉ làm một lần)

MediaPipe cần **Python 3.10–3.12**. Không dùng 3.14.

```bash
cd driver_monitor
python3.12 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Lần chạy đầu, chương trình tự tải model `models/face_landmarker.task` (khoảng 3,6 MB).

**macOS:** vào System Settings → Privacy & Security → **Camera** và bật quyền cho Terminal hoặc VS Code.

## Chạy

1. Nạp firmware cho ESP32 và cắm cáp USB vào laptop.
2. **Đóng Serial Monitor của Arduino IDE.** Một cổng Serial chỉ một chương trình mở được tại một thời điểm.
3. Chạy lệnh:
   ```bash
   python driver_monitor.py                # tự dò cổng ESP32 (CP210x / CH340)
   python driver_monitor.py --port /dev/cu.usbserial-0001   # chỉ định cổng
   python driver_monitor.py --no-serial    # chỉ test camera, không cần ESP32
   python driver_monitor.py --camera 1     # dùng webcam USB thứ hai
   ```
4. Ngồi nhìn thẳng camera 5 giây để chương trình hiệu chuẩn.

Phím tắt trong cửa sổ:

| Phím | Tác dụng |
|---|---|
| `Q` hoặc `ESC` | Thoát |
| `C` | Hiệu chuẩn lại (khi đổi người lái hoặc đổi vị trí camera) |
| `P` | Đảo chiều góc cúi đầu |

**Kiểm tra góc cúi đầu:** sau khi hiệu chuẩn, cúi đầu xuống. Dòng "Cui dau" trên HUD phải hiện **số âm**. Nếu hiện số dương, bấm `P` (hoặc chạy lại với `--invert-pitch`).

Mỗi lần trạng thái thay đổi, một dòng được ghi vào `logs/events_*.csv`. File này dùng được để làm báo cáo.

## Giao thức gửi sang ESP32

Chương trình gửi một dòng JSON mỗi 0,5 giây. Ngoài ra, mỗi khi trạng thái thay đổi thì gửi ngay một dòng, không chờ đủ 0,5 giây:

```json
{"s":"ASLEEP","perclos":34.5,"yawn":2,"closed":1800,"ear":0.112}
```

Nếu ESP32 không nhận được gì trong 5 giây, nó tự tắt còi và báo `CAM_OFFLINE` lên web. Vì vậy khi chương trình Python bị tắt, còi sẽ không kêu mãi.

## Kiểm thử logic (không cần camera)

```bash
python -m unittest discover -s tests -v
```

## Mẹo để nhận diện chính xác

- Đặt camera ngang tầm mắt, cách mặt 50–80 cm, có đủ ánh sáng phía trước mặt.
- Kính râm làm hỏng việc đo mắt. Kính cận thường thì vẫn dùng được.
- Khi triển khai thật trên xe chạy ban đêm, nên dùng camera hồng ngoại (IR) kèm đèn LED IR 850 nm.
