# DanaBus: Giám sát xe buýt và tài xế theo thời gian thực

Hệ thống gồm 3 phần chạy cùng nhau:

1. **AI nhận diện tài xế** (`driver_monitor/`): Python chạy trên laptop. Dùng webcam và **model Random Forest của project DriverMonitoringAI** để phân loại tài xế **tỉnh táo / buồn ngủ / ngủ gục**, đồng thời **nhận diện danh tính** (ai đang lái, có phải người lạ không).
2. **Thiết bị trên xe** (`esp32/`): ESP32 nhận trạng thái tài xế qua cáp USB, **bật còi cảnh báo**, đọc **GPS NEO-6M** và gửi lên MQTT.
3. **Web** (`index.html`, `app.js`): bản đồ xe buýt realtime, tình trạng tài xế, cảnh báo, và **chỉ đường cho người dùng tới trạm gần nhất**.
4. **Cảnh báo Telegram cho người quản lý**: tài xế ngủ gục hoặc người lạ ngồi ghế lái thì điện thoại quản lý nhận ngay ảnh chụp + vị trí xe; quản lý nhắn `/anh`, `/vitri`, `/trangthai`, `/homnay` để hỏi bot.

```
Webcam ─▶ FaceMesh ─▶ model Random Forest ─▶ tỉnh táo / buồn ngủ / ngủ gục ─┐
       └▶ YuNet + SFace (mỗi 1 s) ─▶ tài xế đã đăng ký / người lạ ──────────┤
                                                                            ▼ USB Serial (JSON mỗi 0,5 s)
                                                          ESP32 ──▶ Còi (nhịp theo trạng thái)
                                                            │  GPS NEO-6M
                                                            ▼  MQTT (TCP 1883)
                                                     broker.emqx.io
                                                            ▼  MQTT (WebSocket 8084)
                  Web: bản đồ xe + tài xế + danh tính + chỉ đường ◀── vị trí điện thoại người dùng

Laptop ── (ngủ gục / người lạ: ảnh + GPS) ──▶ Telegram Bot ──▶ điện thoại người quản lý
       ◀── vị trí GPS (MQTT telemetry) ──── broker            ◀── lệnh /anh /vitri /trangthai /homnay
```

Python chỉ nói chuyện với ESP32 qua cáp USB và không cần internet. Vì vậy còi vẫn cảnh báo được khi xe mất sóng.
Khi **không có ESP32**, laptop tự gửi kết quả thẳng lên web qua MQTT và tự kêu bíp, để vẫn demo được.

---

## 1. Phần cứng

### Linh kiện
| Linh kiện | Ghi chú |
|---|---|
| ESP32 DevKit (WROOM-32) | Board đang có |
| GPS GY-GPS6MV2 (NEO-6M) + anten gốm | Board đang có |
| Còi (buzzer) 5V | Board đang có |
| Transistor NPN S8050 hoặc 2N2222 + điện trở 1 kΩ | **Nên thêm** để còi kêu to |
| Laptop có webcam (hoặc webcam USB) | Chạy AI |

### Sơ đồ nối dây
```
GPS GY-GPS6MV2            ESP32
  VCC  ───────────────────  3V3   (hoặc VIN 5V, module có sẵn LDO)
  GND  ───────────────────  GND
  TX   ───────────────────  GPIO16 (RX2)
  RX   ───────────────────  GPIO17 (TX2)   (không bắt buộc)

Còi qua transistor (khuyên dùng):
  GPIO25 ──[1kΩ]── B (S8050)
                   E ── GND
                   C ── (−) Còi (+) ── VIN 5V

Hoặc nối thẳng (kêu nhỏ hơn):  GPIO25 ── (+) Còi (−) ── GND
```

**Còi chủ động hay thụ động?** Cấp 3.3 V vào 2 chân còi:
- Nếu kêu "bíp" liên tục thì là còi **chủ động**. Giữ nguyên `BUZZER_IS_PASSIVE false`.
- Nếu chỉ nghe "tách" thì là còi **thụ động**. Đặt `BUZZER_IS_PASSIVE true`.

**Mạch đã hàn sẵn trên tấm đế:** dùng đồng hồ vạn năng đo thông mạch để biết cầu đấu 4 chân và 2 chân đang nối vào chân GPIO nào. Nếu khác 16/17/25 thì sửa `GPS_RX_PIN`, `GPS_TX_PIN`, `BUZZER_PIN` trong firmware.

**GPS:**
- Đặt anten gốm **mặt nâu hướng lên trời**, ở ngoài trời hoặc sát cửa kính.
- Lần đầu bắt vệ tinh mất 1–15 phút. Đèn LED trên module **nháy 1 lần/giây** nghĩa là đã có tọa độ.
- Trong nhà thường không bắt được. Khi đó firmware tự gửi vị trí giả lập và web ghi rõ "GPS giả lập".

---

## 2. Firmware ESP32

1. Cài **Arduino IDE 2**. Vào Boards Manager và cài **esp32 by Espressif Systems** (phiên bản ≥ 2.0.14).
2. Vào Library Manager và cài 3 thư viện: **PubSubClient** (Nick O'Leary), **ArduinoJson** (v7), **TinyGPSPlus** (Mikal Hart).
3. Mở `esp32/danabus_esp32_mqtt/danabus_esp32_mqtt.ino` và sửa 2 dòng:
   ```cpp
   const char* WIFI_SSID     = "TEN_WIFI_CUA_BAN";
   const char* WIFI_PASSWORD = "MAT_KHAU_WIFI";
   ```
   ESP32 chỉ dùng được **WiFi 2.4 GHz**. Có thể phát WiFi từ điện thoại để dùng.
4. Chọn board **ESP32 Dev Module** và đúng cổng, rồi bấm **Upload**.
5. Mở Serial Monitor ở tốc độ 115200. Bạn sẽ thấy lần lượt:
   - `[SERIAL] Ready`
   - `[WIFI] OK`
   - `[MQTT] Da ket noi`
   - `[GPS] -> {...}`, cứ 2 giây một dòng.

**Thử còi bằng tay:** trong Serial Monitor, gõ lần lượt từng lệnh rồi Enter:

| Lệnh | Còi |
|---|---|
| `SLEEPY` | 2 tiếng bíp, lặp lại mỗi 2 giây |
| `ASLEEP` | kêu dồn dập |
| `AWAKE` | tắt |

Nếu không gõ thêm lệnh nào, sau 5 giây còi tự tắt. Đây là cơ chế an toàn khi mất tín hiệu từ camera.

> **Tiền tố topic** `danabus/24srlo` là chuỗi riêng của dự án, để người khác dùng chung broker public không gửi nhầm lệnh làm kêu còi của bạn. Nếu đổi, phải đổi ở cả `TOPIC_PREFIX` (firmware) và `topicPrefix` (`app.js`, hoặc nút "Broker" trên web).

---

## 3. AI nhận diện tài xế (laptop)

Xem hướng dẫn từng bước (Windows) trong [driver_monitor/README.md](driver_monitor/README.md). Tóm tắt trên Windows PowerShell:

```powershell
cd driver_monitor
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python enroll_driver.py --id TX-DN104 --name "Nguyễn Văn Hùng"   # đăng ký khuôn mặt (1 lần)
python driver_monitor.py                                          # nhớ ĐÓNG Serial Monitor của Arduino IDE trước
```

Thử ngay:
- **nhắm mắt 2 giây**: còi kêu dồn dập, web hiện banner đỏ.
- **ngáp** (há miệng to hơn 0,8 giây): còi bíp 2 tiếng, web báo Buồn ngủ.
- **người khác ngồi vào**: web báo **Người lạ đang lái**.

Cảnh báo Telegram (tùy chọn, khoảng 5 phút cài đặt): tạo bot bằng @BotFather, copy `.env.example` thành `.env`, dán token, rồi chạy `python notify_setup.py`. Xem mục 4 trong [driver_monitor/README.md](driver_monitor/README.md).

---

## 4. Web

### Chạy thử trên máy
```bash
python3 -m http.server 8000
```
Mở http://localhost:8000.

Trang tự kết nối broker. Khi chưa có ESP32, trang chạy **chế độ demo**: có xe mô phỏng, và các nút thử còi trong tab Tài xế chỉ mô phỏng trên giao diện. Khi ESP32 gửi dữ liệu thật, trang tự chuyển sang **Trực tiếp**.

### Đưa lên GitHub Pages (để mở trên điện thoại, có HTTPS)
1. Tạo repo trên GitHub (ví dụ `danang-bus-tracker`). Có thể để Public, hoặc Private nếu tài khoản bạn có gói Pro.
2. Đẩy code lên:
   ```bash
   git init && git add . && git commit -m "DanaBus tracker"
   git branch -M main
   git remote add origin https://github.com/<tài-khoản>/danang-bus-tracker.git
   git push -u origin main
   ```
3. Trên GitHub, vào **Settings → Pages → Source: Deploy from a branch → main / (root) → Save**.
4. Khoảng 1 phút sau, trang có ở `https://<tài-khoản>.github.io/danang-bus-tracker/`.

Trình duyệt **chỉ cho phép lấy vị trí trên HTTPS** (hoặc localhost). Vì vậy tính năng "Tìm trạm gần tôi" trên điện thoại phải dùng link GitHub Pages.

### Tính năng
- **Tab Xe buýt:**
  - vị trí, tốc độ, hướng đi
  - chất lượng GPS: số vệ tinh, HDOP, sóng WiFi
  - trạm tiếp theo và ETA
  - 3 trạm sắp tới
- **Tab Tài xế:**
  - trạng thái AI theo màu: xanh = tỉnh táo, vàng = buồn ngủ, đỏ nhấp nháy = ngủ gục
  - các chỉ số EAR, PERCLOS, số lần ngáp
  - thống kê ca lái và nhật ký sự kiện
  - nút thử còi từ xa
- **Tab Tìm trạm:**
  - lấy vị trí realtime của người dùng
  - chọn trạm gần nhất tính theo **đường đi bộ thật** (OSRM)
  - vẽ đường đi, chỉ dẫn từng bước bằng tiếng Việt
  - so sánh thời gian đi bộ với thời gian xe tới để báo **kịp xe / nên đi nhanh / có thể lỡ chuyến**
  - có thể chọn vị trí thủ công trên bản đồ, hoặc bấm vào bất kỳ trạm nào rồi chọn "Chỉ đường tới đây"
- **Cảnh báo ngủ gục:** banner đỏ, âm thanh (có nút tắt tiếng) và rung trên điện thoại.
- **Phát hiện mất tín hiệu:**
  - khi ESP32 mất điện hoặc rớt mạng, broker tự báo `offline` (cơ chế LWT)
  - quá 15 giây không có dữ liệu cũng bị coi là mất tín hiệu
- **Giao diện:**
  - sáng/tối tự động theo hệ điều hành; marker xe có mũi tên chỉ hướng chạy
  - desktop: bảng điều khiển bên trái, bản đồ bên phải
  - điện thoại: bản đồ toàn màn hình, bảng thông tin dạng **bottom sheet** kéo lên/xuống được

---

## 5. Topic MQTT

Tiền tố: `danabus/24srlo`

| Topic | Chiều | Nội dung |
|---|---|---|
| `…/telemetry/bus-05` | ESP32 → web, mỗi 2 giây | `lat, lng, speed, heading, sats, hdop, rssi, source(gps/demo), driverState, …` |
| `…/driver/bus-05` | ESP32 → web (retained) | `state, ear, perclos, yawns, eyesClosedMs, sinceMs, source`, nhãn AI `label, conf`, danh tính `driverId, driverName, idScore` (`driverId = "UNKNOWN"` là người lạ). Khi không có ESP32, laptop gửi thẳng vào topic này với `source = "laptop"` |
| `…/status/bus-05` | ESP32 → web (retained, LWT) | `online` / `offline` |
| `…/alert/bus-05` | web → ESP32 | `{"s":"ASLEEP"}`: thử còi từ xa |

Theo dõi bằng **MQTTX**: kết nối `broker.emqx.io:1883`, rồi subscribe `danabus/24srlo/#`.

---

## 6. Kiểm tra toàn hệ thống

| Bước | Kết quả mong đợi |
|---|---|
| Cấp điện ESP32 | Còi bíp 1 tiếng. Web: ô "Thiết bị xe" chuyển **Trực tuyến** |
| GPS bắt được vệ tinh (ra ngoài trời) | Web: nhãn **Trực tiếp**, "ESP32 · GPS thật thời gian thực", số vệ tinh ≥ 4 |
| Chạy `driver_monitor.py`, nhìn camera | Web, tab Tài xế: **Tỉnh táo** (xanh), thẻ "Nhận diện khuôn mặt" **Đã xác thực** + tên |
| Nhắm mắt 2 giây | Còi kêu dồn dập. Web: banner đỏ **Tài xế đang ngủ gục** + âm thanh |
| Mở mắt 3 giây | Còi tắt. Web: trạng thái hạ về Buồn ngủ hoặc Tỉnh táo |
| Ngáp (há to hơn 0,8 giây) | Còi bíp 2 tiếng. Web: **Buồn ngủ** (vàng), "Kết quả mô hình AI": Ngáp |
| Người chưa đăng ký ngồi vào | Web: **Người lạ đang lái** (đỏ) + thông báo. Còi không kêu. Telegram: tin "Người lạ" kèm ảnh |
| (Có cấu hình Telegram) Nhắm mắt 2 giây | Điện thoại quản lý nhận ảnh + vị trí trong 1–3 giây; mở mắt thì bot báo "Đã tỉnh lại" |
| Rút cáp ESP32, Python vẫn chạy | Laptop tự kêu bíp; web vẫn nhận kết quả, nguồn "AI trên laptop (gửi thẳng)" |
| Tắt chương trình Python | Sau 5 giây còi tắt. Web: "Mất tín hiệu camera" |
| Rút điện ESP32 | Web: "Thiết bị xe Offline", marker xe chuyển xám "Mất tín hiệu" |
| Điện thoại mở link Pages, bấm "Tìm trạm gần tôi" | Thấy đường đi bộ tới trạm gần nhất, ETA xe, chỉ dẫn từng bước |

## Kịch bản demo trước hội đồng (khoảng 5 phút)

Chuẩn bị: laptop phát/bắt **hotspot điện thoại riêng** (Wi-Fi phòng bảo vệ thường chặn MQTT). Mở sẵn web trên điện thoại hoặc máy chiếu, và mở sẵn Telegram. Chạy `python driver_monitor.py` trước khi bắt đầu.

1. **Giới thiệu kiến trúc** bằng sơ đồ ở đầu file (camera → AI → ESP32 → còi → MQTT → web + Telegram).
2. **Nhận diện tài xế**: ngồi vào camera. Web hiện **Đã xác thực** + tên; Telegram nhận "Tài xế nhận ca".
3. **Ngáp**: còi bíp 2 tiếng, web chuyển vàng **Buồn ngủ**, khoảng 2 giây sau tự về **Tỉnh táo**.
4. **Nhắm mắt 2 giây**: còi kêu dồn dập, web hiện banner đỏ, **điện thoại nhận ảnh + vị trí xe**. Đưa điện thoại cho hội đồng xem. Mở mắt: bot báo "Đã tỉnh lại sau … s".
5. **Người lạ**: mời một bạn khác ngồi vào. Web báo **Người lạ đang lái**, Telegram nhận ảnh người đó.
6. **Quản lý hỏi bot**: nhắn `/anh` (ảnh camera ngay lúc đó), `/vitri` (ghim bản đồ), `/homnay` (điểm an toàn của ca).
7. **Người đi xe buýt**: trên điện thoại bấm **Tìm trạm gần tôi**, xem đường đi bộ và thời gian xe tới.
8. **Độ tin cậy**: rút cáp ESP32. Laptop tự bíp, web vẫn cập nhật; cắm lại thì tự kết nối lại.

Dự phòng: quay sẵn video toàn bộ kịch bản trên, phòng khi mạng ở phòng bảo vệ không ổn định.

## Lưu ý khi đưa vào dùng thật
- Broker public phù hợp để demo. Khi dùng thật nên chuyển sang broker riêng có TLS và mật khẩu (ví dụ EMQX Cloud Serverless).
- Ảnh tài xế trong `assets/drivers/` sẽ công khai khi đưa lên GitHub Pages (hiện chỉ đưa `driver-1.jpg`).
- Dữ liệu khuôn mặt đã đăng ký (`driver_monitor/drivers/registry.json`) là dữ liệu sinh trắc học: chỉ để trên laptop, không đưa lên GitHub. MQTT chỉ gửi mã, tên và % giống.
- Token bot Telegram nằm trong `driver_monitor/.env`, không đưa lên GitHub. Bot chỉ trả lời người có chat id trong `.env`; ảnh tài xế chỉ gửi vào Telegram của quản lý.
- Hướng phát triển: lưu lịch sử cảnh báo lên cloud (ví dụ Supabase/Firebase) để làm trang thống kê theo tài xế và theo ngày.
- Model Random Forest hiện được train bằng dữ liệu của **1 người**. Nên thu thêm dữ liệu của nhiều tài xế (xem `driver_monitor/training/`) để model chính xác hơn.
- Nên dùng camera hồng ngoại (IR) để nhận diện được khi lái xe ban đêm.
