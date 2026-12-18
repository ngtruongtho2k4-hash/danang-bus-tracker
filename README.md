# DanaBus: Giám sát xe buýt và tài xế theo thời gian thực

Hệ thống gồm 3 phần chạy cùng nhau:

1. **AI nhận diện tài xế** (`driver_monitor/`): Python chạy trên laptop. Dùng webcam và **model Random Forest của project DriverMonitoringAI** để phân loại tài xế **tỉnh táo / buồn ngủ / ngủ gục**, đồng thời **nhận diện danh tính** (ai đang lái, có phải người lạ không).
2. **Thiết bị trên xe** (`esp32/`): ESP32 nhận trạng thái tài xế qua cáp USB, **bật còi cảnh báo**, đọc **GPS NEO-6M** và gửi lên MQTT.
3. **Web** (`index.html`, `app.js`): bản đồ xe buýt realtime, tình trạng tài xế, cảnh báo, và **chỉ đường cho người dùng tới trạm gần nhất**.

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
| Người chưa đăng ký ngồi vào | Web: **Người lạ đang lái** (đỏ) + thông báo. Còi không kêu |
| Rút cáp ESP32, Python vẫn chạy | Laptop tự kêu bíp; web vẫn nhận kết quả, nguồn "AI trên laptop (gửi thẳng)" |
| Tắt chương trình Python | Sau 5 giây còi tắt. Web: "Mất tín hiệu camera" |
| Rút điện ESP32 | Web: "Thiết bị xe Offline", marker xe chuyển xám "Mất tín hiệu" |
| Điện thoại mở link Pages, bấm "Tìm trạm gần tôi" | Thấy đường đi bộ tới trạm gần nhất, ETA xe, chỉ dẫn từng bước |

## Lưu ý khi đưa vào dùng thật
- Broker public phù hợp để demo. Khi dùng thật nên chuyển sang broker riêng có TLS và mật khẩu (ví dụ EMQX Cloud Serverless).
- Ảnh tài xế trong `assets/drivers/` sẽ công khai khi đưa lên GitHub Pages (hiện chỉ đưa `driver-1.jpg`).
- Dữ liệu khuôn mặt đã đăng ký (`driver_monitor/drivers/registry.json`) là dữ liệu sinh trắc học: chỉ để trên laptop, không đưa lên GitHub. MQTT chỉ gửi mã, tên và % giống.
- Model Random Forest hiện được train bằng dữ liệu của **1 người**. Nên thu thêm dữ liệu của nhiều tài xế (xem `driver_monitor/training/`) để model chính xác hơn.
- Nên dùng camera hồng ngoại (IR) để nhận diện được khi lái xe ban đêm.
