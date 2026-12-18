# AI giám sát tài xế (laptop)

Chương trình dùng **model Random Forest của project DriverMonitoringAI** (`ai_model/driver_rf.pkl`) để:

1. Nhận diện trạng thái tài xế từ khuôn mặt: **tỉnh táo / buồn ngủ / ngủ gục / không thấy mặt**.
2. **Nhận diện danh tính**: ai đang lái, có phải người lạ không.
3. Gửi kết quả cho **ESP32** qua cáp USB. ESP32 **kêu còi** và đưa kết quả lên **web**.
4. **Cảnh báo Telegram cho người quản lý**: ngủ gục hoặc người lạ thì điện thoại quản lý nhận ngay ảnh + vị trí xe (mục 4).

```
Webcam ─▶ FaceMesh ─▶ 5 đặc trưng (left_ear, right_ear, ear, mar, mean_ear) ─▶ Random Forest ─▶ alert / drowsy / yawning
                                                                                          │ bỏ phiếu 10 khung
                                                                                          ▼ kiểm tra chéo + thời gian
                                                                          AWAKE / SLEEPY / ASLEEP / NO_FACE
Webcam ─▶ YuNet + SFace (mỗi 1 s) ─▶ so với tài xế đã đăng ký ─▶ mã + tên + % giống, hoặc NGƯỜI LẠ
                                    │
                                    ▼ USB Serial, JSON mỗi 0,5 s
                              ESP32 ─▶ còi ─▶ MQTT ─▶ web
```

## Kết quả mong đợi

| Tài xế làm gì | Trạng thái | Còi ESP32 | Web |
|---|---|---|---|
| Lái bình thường | Tỉnh táo | tắt | thẻ xanh |
| Ngáp: miệng há to liên tục ≥ 0,8 giây | Buồn ngủ | 2 tiếng bíp, lặp lại mỗi 2 giây | thẻ vàng |
| Nhắm mắt chập chờn: tổng thời gian nhắm ≥ 25 % trong 15 giây gần nhất (PERCLOS) | Buồn ngủ | như trên | thẻ vàng |
| **Nhắm mắt liên tục ≥ 2 giây** | **Ngủ gục** | kêu dồn dập | banner đỏ + âm thanh |
| Gục đầu xuống ≥ 20° **và nhắm mắt** trong ≥ 2 giây (mắt vẫn mở: ≥ 6 giây) | Ngủ gục | kêu dồn dập | banner đỏ |
| Quay đi hoặc che camera | Không thấy mặt | 1 tiếng bíp mỗi 3 giây (sau 3 giây) | thẻ tím |
| Người chưa đăng ký ngồi vào | (giữ nguyên trạng thái) | không kêu | **Người lạ đang lái** (đỏ) |
| Tắt chương trình / rút cáp USB | Mất camera | tắt sau 5 giây | "Mất tín hiệu camera" |

Mốc **2,0 giây** nhắm mắt lấy từ `detect.py` của project gốc. Khi tài xế trở lại bình thường, trạng thái về **Tỉnh táo sau khoảng 2 giây**.

Trạng thái phản ánh việc tài xế đang làm *ngay lúc này*:
- Số lần ngáp vẫn được đếm và hiện trên web, nhưng không giữ "Buồn ngủ" lâu hơn.
- Các luật cửa sổ dài (ngáp 2 lần/2 phút, chớp mắt chậm/phút, PERCLOS 60 giây) đã bỏ khỏi chế độ AI. Trong log chạy thật, chúng giữ "Buồn ngủ" thêm 46–62 giây sau khi tài xế đã tỉnh.
- Cúi đầu mà mắt vẫn mở (ví dụ nhìn điện thoại) cần 6 giây mới báo, vì trong log thật đây là nguồn báo nhầm "Gục đầu" nhiều nhất.
- Thông số nằm trong hàm `rf_config()` của [detector.py](detector.py).

---

## 1. Cài đặt trên Windows (một lần)

**1.1. Python 3.11**
- Tải từ python.org (bản **3.11**, giống máy đã train model).
- Lúc cài, tick **Add python.exe to PATH**.
- Kiểm tra trong PowerShell: `py -3.11 --version`.

**1.2. Tạo môi trường và cài thư viện**

```powershell
cd C:\đường-dẫn\danang-bus-tracker\driver_monitor
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

- PowerShell báo *"running scripts is disabled"*: chạy `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` rồi kích hoạt venv lại.
- `requirements.txt` cố định **scikit-learn 1.9.1**. Phải đúng phiên bản này thì mới mở được file model `.pkl`.

**1.3. Driver USB cho ESP32**
- Cắm ESP32, mở **Device Manager → Ports (COM & LPT)**, ghi lại tên cổng (vd `COM5`).
- Không thấy cổng nào: cài driver **CP210x** (Silicon Labs) hoặc **CH340** (WCH), tùy chip USB trên board.

**1.4. Model nhận diện khuôn mặt**
Lần chạy đầu, chương trình tự tải 2 file ONNX chính thức của OpenCV vào `models/` (khoảng 38 MB, cần internet một lần).

### Cài trên macOS
```bash
brew install python@3.11                  # nếu chưa có
cd ~/Downloads/danang-bus-tracker/driver_monitor
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```
- **Quyền camera:** lần đầu chạy, macOS hỏi quyền camera cho ứng dụng đang chạy lệnh (Cursor, VS Code hoặc Terminal), chọn **Allow**. Nếu lỡ bấm từ chối: vào **System Settings → Privacy & Security → Camera**, bật cho ứng dụng đó, rồi **thoát hẳn và mở lại** ứng dụng.
- **Cổng ESP32:** chương trình tự tìm cổng. Muốn xem tên cổng thì chạy `ls /dev/cu.*`, thường là `/dev/cu.usbserial-XXXX` (chip CP210x) hoặc `/dev/cu.wchusbserial-XXXX` (chip CH340). Chỉ định bằng `--port /dev/cu.usbserial-0001`.
- **Tiếng bíp** khi không có ESP32: dùng âm thanh hệ thống của macOS (`afplay`).
- Các lệnh ở mục 2 và mục 3 giữ nguyên, chỉ thay `.venv\Scripts\Activate.ps1` bằng `source .venv/bin/activate`.

---

## 2. Đăng ký khuôn mặt tài xế

```powershell
python enroll_driver.py --id TX-DN104 --name "Nguyễn Văn Hùng"
```

1. Một cửa sổ camera hiện ra. Ngồi đúng tư thế lái, nhìn vào camera.
2. Bấm **SPACE**. Trong 5 giây, xoay đầu nhẹ sang trái, phải, lên, xuống. Chương trình chụp 15 khung hình.
3. Thông báo *"Đã lưu 30 mẫu cho TX-DN104"* là xong.

Các lệnh khác:
- Thêm mẫu ở điều kiện ánh sáng khác (khuyên dùng): chạy lại đúng lệnh trên, dữ liệu được cộng dồn.
- Dùng ảnh có sẵn thay cho webcam: `python enroll_driver.py --id TX-DN105 --name "Trần Văn B" --images anh1.jpg anh2.jpg`
- Xem danh sách: `python enroll_driver.py --list`
- Xóa một tài xế: `python enroll_driver.py --remove TX-DN105`

**Mã tài xế** (`--id`) nên trùng với danh sách trên web trong [`data/drivers.js`](../data/drivers.js), để web hiện đúng ảnh. Tài xế không có trong danh sách thì web hiện chữ cái đầu của tên.

Dữ liệu khuôn mặt lưu ở `drivers/registry.json`. Đây là **dữ liệu sinh trắc học**: chỉ nằm trên laptop, đã được loại khỏi git, không gửi lên mạng. MQTT chỉ gửi mã, tên và % giống.

---

## 3. Chạy

1. **Đóng Serial Monitor** của Arduino IDE. Một cổng COM chỉ một chương trình mở được tại một thời điểm.
2. Cắm ESP32 vào laptop.
3. Chạy:

```powershell
python driver_monitor.py              # tự tìm cổng ESP32
python driver_monitor.py --port COM5  # chỉ định cổng nếu tự tìm sai
```

Log khi chạy đúng:

```
[AI] Engine: Random Forest (DriverMonitoringAI), kiểm tra chéo: on
[FACE-ID] 1 tài xế đã đăng ký: TX-DN104 Nguyễn Văn Hùng
[CAMERA] 1280x720  (tỉ lệ 1.78; model train ở 16:9, đã tự bù)
[SERIAL] Đã mở COM5. Chờ ESP32 khởi động...
  ESP32> [SERIAL] Ready
[STATE] None -> AWAKE
[FACE-ID] Nguyễn Văn Hùng (TX-DN104) khớp 0.86
```

**Cửa sổ camera** hiển thị:
- thanh trạng thái phía trên, đổi màu theo mức;
- khung mặt kèm tên và % giống;
- nhãn của model AI và độ tin cậy;
- các chỉ số EAR, PERCLOS, số lần ngáp, góc cúi đầu;
- trạng thái kết nối ESP32 và web.

**Phím tắt:**
- `Q` hoặc `ESC`: thoát.
- `C`: đặt lại.
- `P`: đảo chiều góc cúi đầu (khi cúi xuống mà số hiện dương).

**Nhật ký sự kiện** lưu ở `logs/events_*.csv`.

### Khi không có ESP32
```powershell
python driver_monitor.py --no-serial
```
- Laptop **tự kêu bíp** (winsound), cùng nhịp với còi ESP32.
- Laptop **gửi thẳng kết quả lên web** qua MQTT. Web ghi nguồn là "AI trên laptop (gửi thẳng)".
- Hai chức năng này cũng tự bật khi ESP32 bị rút giữa chừng.

### Các tùy chọn
| Tùy chọn | Ý nghĩa |
|---|---|
| `--engine rules` | Dùng bộ luật EAR/PERCLOS (MediaPipe Face Landmarker) thay cho model Random Forest |
| `--fusion off` | Dùng nguyên nhãn của model, tắt kiểm tra chéo (xem mục 6) |
| `--no-id` | Tắt nhận diện danh tính |
| `--id-threshold 0.6` | Ngưỡng giống khuôn mặt (mặc định 0,50). Người lạ bị nhận nhầm thì tăng lên |
| `--mqtt off` / `--mqtt on` | Không gửi thẳng lên web / luôn gửi thẳng, kể cả khi có ESP32 |
| `--beep off` / `--beep on` | Tắt / luôn bật tiếng bíp trên laptop |
| `--prefix danabus/24srlo` | Tiền tố topic, phải trùng với firmware và web |
| `--camera 1` | Chọn webcam khác (webcam USB rời) |
| `--video file.mp4 --no-window` | Chạy thử bằng file video |
| `--notify off` | Tắt cảnh báo Telegram (mặc định tự bật nếu `.env` có token) |

---

## 4. Cảnh báo Telegram cho người quản lý

Khi tài xế **ngủ gục** hoặc có **người lạ** ngồi ghế lái, điện thoại người quản lý nhận ngay tin nhắn:

```
🚨 NGỦ GỤC – Xe 43B-028.45 · Tuyến 05          [ảnh chụp từ camera]
Tài xế: Phan Quang Khải (TX-DN104, khớp 86%)
Nhắm mắt 2,0 s · AI: nhắm mắt 93% · 08:30:05 19/12 · 35 km/h
📍 https://maps.google.com/?q=16.061000,108.223800
```

Khi tài xế tỉnh lại, bot trả lời vào đúng tin đó: **"✅ Đã tỉnh lại sau 3,2 s"**.

Quản lý có thể nhắn lệnh cho bot bất cứ lúc nào:

| Lệnh | Bot trả lời |
|---|---|
| `/trangthai` | Trạng thái tài xế, tên, nhãn AI, tốc độ, link vị trí |
| `/vitri` | Ghim vị trí xe trên bản đồ Telegram |
| `/anh` | Ảnh camera ngay lúc này |
| `/homnay` | Tóm tắt ca lái: số lần ngủ gục, buồn ngủ, người lạ, **điểm an toàn /100** |

**Điểm an toàn** của ca lái = 100 − (10 × ngủ gục + 4 × buồn ngủ + 15 × người lạ) ÷ số giờ lái (ca dưới 1 giờ tính như 1 giờ).

### Cài đặt (khoảng 5 phút)
1. Mở Telegram, tìm **@BotFather**, gửi `/newbot`, đặt tên (ví dụ `DanaBus Canh Bao`) và username (phải kết thúc bằng `bot`, ví dụ `danabus_canhbao_bot`). BotFather trả về **token** dạng `123456789:AA...`.
2. Trong thư mục `driver_monitor`, copy `.env.example` thành `.env` rồi dán token:
   ```
   TELEGRAM_BOT_TOKEN=123456789:AA...
   ```
3. Chạy công cụ cài đặt:
   ```bash
   python notify_setup.py
   ```
   Công cụ kiểm tra token, rồi **chờ bạn nhắn `/start` cho bot**. Sau đó nó tự ghi chat id vào `.env` và gửi 1 tin thử kèm ảnh.
   Muốn thêm người nhận (ví dụ giảng viên): người đó nhắn `/start` cho bot khi `driver_monitor.py` đang chạy, bot trả về chat id của họ. Thêm id đó vào `TELEGRAM_CHAT_IDS`, cách nhau dấu phẩy.
4. Chạy như bình thường: `python driver_monitor.py` (hoặc `--no-serial`). Dòng dưới cửa sổ camera hiện **Telegram: OK** sau khi gửi được tin đầu tiên.

Ghi chú:
- **Vị trí GPS** lấy từ telemetry ESP32 gửi lên MQTT. Chưa cắm ESP32 thì tin nhắn ghi "Chưa có vị trí GPS". ESP32 đang chạy vị trí giả lập (GPS chưa bắt được vệ tinh) thì tin nhắn ghi rõ "vị trí giả lập".
- **Chống spam**: cùng một loại cảnh báo chỉ gửi 1 lần mỗi 60 giây; người lạ chỉ báo lại sau 5 phút.
- Chọn loại cảnh báo trong `TELEGRAM_NOTIFY`: `ASLEEP` (ngủ gục), `STRANGER` (người lạ), `DRIVER_ON` (tài xế nhận ca), `SLEEPY` (buồn ngủ, dễ nhiều tin).
- **Bảo mật**: file `.env` (token) không lên GitHub. Bot chỉ trả lời lệnh từ chat id có trong `.env`; người khác nhắn chỉ nhận được chat id của chính họ. Ảnh chỉ gửi vào Telegram, không lưu lên server nào khác.
- Mất mạng hoặc Telegram lỗi thì tin nhắn bị bỏ qua, nhưng **còi và web vẫn chạy bình thường** vì gửi Telegram chạy ở luồng riêng.

| # | Thử | Kết quả đúng |
|---|---|---|
| T1 | `python notify_setup.py` | Điện thoại nhận tin thử kèm ảnh |
| T2 | Chạy `driver_monitor.py`, nhìn camera | Tin "🟢 TÀI XẾ NHẬN CA" kèm ảnh (nếu bật `DRIVER_ON`) |
| T3 | Nhắm mắt 2 giây | Trong 1–3 giây: tin "🚨 NGỦ GỤC" kèm ảnh và vị trí |
| T4 | Mở mắt | Bot trả lời "✅ Đã tỉnh lại sau … s" |
| T5 | Người chưa đăng ký ngồi vào | Tin "⚠️ NGƯỜI LẠ ĐANG NGỒI GHẾ LÁI" kèm ảnh |
| T6 | Nhắn `/anh`, `/vitri`, `/homnay` | Bot trả lời ảnh camera, vị trí, tóm tắt ca |

---

## 5. Các bước kiểm tra

| # | Thao tác | Kết quả đúng |
|---|---|---|
| 1 | Chạy `driver_monitor.py`, nhìn thẳng camera | Cửa sổ camera: **TINH TAO** xanh, "Tai xe: ... khop 80-95%". Web, tab Tài xế: **Đã xác thực** + tên |
| 2 | Nói chuyện, cười | Vẫn **Tỉnh táo**. Nhãn AI có thể nhảy sang "ngap", nhưng kiểm tra chéo chặn lại |
| 3 | Ngáp thật, há to ≥ 1 giây | **BUON NGU** vàng, còi bíp 2 tiếng; web vàng, mục "Kết quả mô hình AI" ghi Ngáp |
| 4 | Nhắm mắt 2 giây | **NGU GUC** đỏ, còi kêu dồn dập; web hiện banner đỏ trong vòng dưới 2 giây |
| 5 | Mở mắt, ngồi bình thường | Khoảng 2 giây sau: còi tắt, về **TINH TAO** |
| 6 | Cúi gục đầu **và nhắm mắt** 2 giây | **NGU GUC**. Nếu không báo: bấm `P` rồi thử lại |
| 6b | Nhìn xuống bàn phím/điện thoại 3 giây, mắt mở | Vẫn **TINH TAO** (cúi ≥ 6 giây mới báo) |
| 7 | Quay mặt đi 4 giây | **KHONG THAY MAT**, còi bíp thưa |
| 8 | Một người chưa đăng ký ngồi vào | Khung mặt đỏ "NGUOI LA"; web báo **Người lạ đang lái** |
| 9 | Rút cáp ESP32 | Laptop tự bíp khi cảnh báo; web vẫn cập nhật (nguồn: laptop) |
| 10 | Tắt chương trình | Sau 5 giây còi tắt; web hiện "Mất tín hiệu camera" |

---

## 6. Model AI và các điểm đã sửa

**Model gốc:**
- File `ai_model/driver_rf.pkl`, giữ nguyên.
- Random Forest 300 cây, 3 nhãn: `alert`, `drowsy` (nhắm mắt), `yawning`.
- 5 đặc trưng tính từ FaceMesh, giống hệt `training/collect_data.py`.
- Độ chính xác trên dataset: 97,1 %.

**Đã sửa: lỗi tỉ lệ khung hình**
- Code gốc tính EAR/MAR trên tọa độ chuẩn hóa (0..1). Dữ liệu train thu ở 1280×720 (16:9), nhưng `detect.py` lại mở camera 640×480 (4:3).
- Hậu quả: mọi đặc trưng bị lệch khoảng 25 %. Thử trên chính dataset, chỉ **54 %** khung hình tỉnh táo còn được đoán đúng (không lệch thì đạt 98 %).
- Cách sửa trong `rf_engine.py`: quy điểm mốc về đúng hệ tọa độ lúc train, nên kết quả không còn phụ thuộc độ phân giải camera. Nếu sau này thu lại dữ liệu ở tỉ lệ khác, dùng `--train-aspect 4:3`.

**Đã thêm: kiểm tra chéo** (`fusion.py`, tắt bằng `--fusion off`)
- Model được train bằng dữ liệu của **1 người** nên ranh giới rất hẹp: miệng hé hơn khoảng 0,05 (nói chuyện, cười) đã bị đoán "yawning"; người mắt nhỏ bị đoán "drowsy".
- Kết luận cuối cùng vì vậy phải thỏa **cả** nhãn của model **và** điều kiện vật lý:
  - **Ngáp:** model nói ngáp **và** miệng thật sự há to (MAR ≥ 0,35). Miệng há rất to (MAR ≥ 0,6) thì luôn tính là ngáp.
  - **Nhắm mắt:** model nói nhắm **và** mắt hẹp hơn 85 % mức mở bình thường của chính người đó (tự học khi chạy). Mắt hẹp dưới 60 % mức mở thì luôn tính là nhắm.

**Nên làm để model tốt hơn:** thu thêm dữ liệu của nhiều người (xem `training/README.md`), sau đó train lại.

---

## 7. Xử lý sự cố

| Hiện tượng | Cách xử lý |
|---|---|
| `[SERIAL] Không mở được COM5 ... Access is denied` | Đóng Serial Monitor hoặc Arduino IDE, rồi chạy lại |
| `[CAMERA] Không mở được nguồn hình` | Đóng Zoom/Teams/Camera. Vào Settings → Privacy → Camera, cho phép ứng dụng desktop. Thử `--camera 1` |
| Lỗi khi mở `driver_rf.pkl` (`InconsistentVersionWarning`, `ModuleNotFoundError`) | Cài lại đúng phiên bản: `pip install -r requirements.txt` |
| Tỉnh táo mà vẫn hay báo Buồn ngủ | Ngồi đủ sáng, mặt đối diện camera; bấm `C` để học lại mức mắt mở |
| Người lạ bị nhận là tài xế | Tăng `--id-threshold 0.6`; đăng ký thêm mẫu cho tài xế thật |
| Tài xế thật bị báo người lạ | Đăng ký thêm mẫu ở đúng chỗ ngồi và ánh sáng lúc lái; hoặc giảm `--id-threshold 0.45` |
| Web không đổi | Topic phải trùng `danabus/24srlo`; xem MQTTX có gói `driver/bus-05` không |
| Không nghe tiếng bíp trên laptop | Chỉ kêu khi không có ESP32 (hoặc dùng `--beep on`); bật âm lượng hệ thống |

## 8. Cấu trúc thư mục

| Đường dẫn | Nội dung |
|---|---|
| `driver_monitor.py` | Chương trình chính |
| `rf_engine.py` | Model Random Forest: đặc trưng giống code gốc + bù tỉ lệ khung + góc cúi đầu |
| `fusion.py` | Kiểm tra chéo nhãn AI với độ mở mắt và miệng thật |
| `detector.py` | Bộ máy trạng thái theo thời gian (dùng cho cả 2 engine) |
| `face_id.py`, `enroll_driver.py` | Nhận diện danh tính, đăng ký khuôn mặt |
| `serial_link.py`, `payloads.py`, `alerts.py` | Gửi ESP32; gửi MQTT trực tiếp; tiếng bíp trên laptop |
| `telegram_alert.py`, `notify_setup.py`, `.env.example` | Cảnh báo Telegram cho quản lý; công cụ cài đặt; mẫu cấu hình |
| `ai_model/` | Model của project DriverMonitoringAI |
| `training/` | Script thu dữ liệu và train lại, kèm dataset (chỉ có số liệu, không có ảnh) |
| `tests/` | 45 test tự động: `python -m unittest discover -s tests -v` |
