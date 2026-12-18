/*
 * DanaBus ESP32 – GPS Telemetry + Cảnh báo tài xế buồn ngủ / ngủ gục
 * ===================================================================
 * Chức năng:
 *   1. Đọc GPS NEO-6M (UART2) và gửi vị trí xe buýt lên MQTT mỗi 2 giây.
 *   2. Nhận trạng thái tài xế từ chương trình Python/MediaPipe (qua USB Serial)
 *      hoặc từ MQTT, rồi điều khiển còi theo 3 mức:
 *        AWAKE  (tỉnh táo)   -> tắt còi
 *        SLEEPY (buồn ngủ)   -> 2 tiếng bíp ngắn, lặp lại mỗi 2 giây
 *        ASLEEP (ngủ gục)    -> kêu dồn dập liên tục
 *        NO_FACE (> 3 giây)  -> 1 tiếng bíp mỗi 3 giây (tài xế quay đi / che camera)
 *      Quá 5 giây không nhận được tín hiệu từ camera -> CAM_OFFLINE, tắt còi.
 *   3. Chuyển tiếp trạng thái tài xế lên web qua MQTT.
 *
 * Còi chạy trong một FreeRTOS task riêng, nên dù WiFi/MQTT đang kết nối lại
 * thì nhịp còi vẫn đúng.
 *
 * ---------------------------------------------------------------------------
 * GIAO THỨC USB SERIAL (115200 baud, mỗi lệnh 1 dòng, kết thúc bằng '\n'):
 *   JSON (khuyên dùng, Python gửi mỗi 0.5 giây = heartbeat):
 *     {"s":"ASLEEP","ear":0.12,"perclos":34.5,"yawn":2,"closed":1800,
 *      "lbl":"drowsy","cf":0.93,"drv":"TX-DN104","dn":"Nguyễn Văn Hùng","ds":0.82}
 *     lbl/cf  = nhãn + độ tin cậy của model AI Random Forest
 *     drv/dn/ds = danh tính khuôn mặt (mã, tên, độ giống); drv="UNKNOWN" là người lạ
 *   Text đơn giản (gõ tay trong Serial Monitor để test):
 *     AWAKE | SLEEPY | ASLEEP | NO_FACE
 *   Tương thích bản cũ: NORMAL/OK/OFF/0 = AWAKE, YAWNING = SLEEPY, DROWSY/ON/1 = ASLEEP
 *
 * TOPIC MQTT (TOPIC_PREFIX = "danabus/24srlo"):
 *   <prefix>/telemetry/bus-05  ESP32 -> web    vị trí, tốc độ, GPS, trạng thái tài xế (2 s)
 *   <prefix>/driver/bus-05     ESP32 -> web    trạng thái tài xế + chỉ số AI (retained)
 *   <prefix>/status/bus-05     ESP32 -> web    "online" / "offline" (retained, LWT)
 *   <prefix>/alert/bus-05      web   -> ESP32  lệnh giống Serial (dùng để test còi từ xa)
 *
 * ---------------------------------------------------------------------------
 * THƯ VIỆN (Arduino IDE > Library Manager):
 *   - PubSubClient (Nick O'Leary)       - ArduinoJson (Benoit Blanchon) v7
 *   - TinyGPSPlus (Mikal Hart)
 * Board: "ESP32 Dev Module" (esp32 by Espressif Systems, core >= 2.0.14)
 *
 * NỐI DÂY:
 *   GPS GY-GPS6MV2 (NEO-6M): VCC -> 3V3 (hoặc VIN 5V), GND -> GND,
 *                            TX  -> GPIO16 (RX2), RX -> GPIO17 (TX2)
 *   Buzzer qua transistor NPN S8050/2N2222 (khuyên dùng, kêu to hơn):
 *       GPIO25 --[1kΩ]--> B ;  E -> GND ;  Buzzer(+) -> VIN 5V, Buzzer(-) -> C
 *   Hoặc nối thẳng (nhỏ tiếng hơn): Buzzer(+) -> GPIO25, Buzzer(-) -> GND
 */

#include <WiFi.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <TinyGPS++.h>

// ======================== CẤU HÌNH NGƯỜI DÙNG ========================
const char* WIFI_SSID     = "TEN_WIFI_CUA_BAN";
const char* WIFI_PASSWORD = "MAT_KHAU_WIFI";

const char* MQTT_BROKER = "broker.emqx.io";
const int   MQTT_PORT   = 1883;      // ESP32 dùng TCP 1883; web dùng WSS 8084
const char* MQTT_USER   = "";        // để trống với broker public
const char* MQTT_PASS   = "";

// Tiền tố riêng để người khác trên broker public không đụng topic của bạn.
// PHẢI giống CONFIG.topicPrefix trong app.js của web.
#define TOPIC_PREFIX "danabus/24srlo"
#define BUS_ID       "bus-05"

const char* ROUTE_ID    = "05";
const char* BUS_PLATE   = "43B-028.45";
const char* BUS_COLOR   = "Vàng - Xanh DanaBus";
const char* DRIVER_NAME = "Nguyễn Văn Hùng";

// GPS
#define USE_REAL_GPS        true   // false: luôn chạy giả lập (test trong nhà)
#define DEMO_WHEN_NO_FIX    true   // true: khi chưa bắt được vệ tinh thì gửi vị trí giả lập (có cờ source="demo")
#define GPS_RX_PIN          16
#define GPS_TX_PIN          17
#define GPS_BAUD            9600

// Buzzer
#define BUZZER_PIN          25
#define BUZZER_IS_PASSIVE   false  // true nếu còi thụ động (cấp điện chỉ kêu "tách")
#define BUZZER_ACTIVE_LOW   false  // true nếu module còi kêu khi chân ở mức LOW
// =====================================================================

#define TOPIC_TELEMETRY TOPIC_PREFIX "/telemetry/" BUS_ID
#define TOPIC_DRIVER    TOPIC_PREFIX "/driver/" BUS_ID
#define TOPIC_STATUS    TOPIC_PREFIX "/status/" BUS_ID
#define TOPIC_ALERT     TOPIC_PREFIX "/alert/" BUS_ID

const unsigned long TELEMETRY_INTERVAL_MS   = 2000;
const unsigned long DRIVER_PUBLISH_MS       = 2000;
const unsigned long DRIVER_SIGNAL_TIMEOUT   = 5000;   // mất tín hiệu camera -> CAM_OFFLINE
const unsigned long IDENTITY_FRESH_MS       = 10000;  // danh tính khuôn mặt còn hiệu lực trong 10 s
const unsigned long NO_FACE_BEEP_AFTER_MS   = 3000;
const unsigned long WIFI_RETRY_MS           = 10000;
const unsigned long MQTT_RETRY_MS           = 5000;
const unsigned long GPS_MAX_AGE_MS          = 3000;
const unsigned long DEMO_FALLBACK_AFTER_MS  = 30000;  // chờ fix 30 s rồi mới chuyển giả lập

WiFiClient   espClient;
PubSubClient mqtt(espClient);
TinyGPSPlus  gps;
HardwareSerial gpsSerial(2);

// --------------------------- Trạng thái tài xế ---------------------------
enum DriverState : uint8_t { DS_AWAKE = 0, DS_SLEEPY, DS_ASLEEP, DS_NO_FACE, DS_CAM_OFFLINE };
const char* STATE_NAMES[] = { "AWAKE", "SLEEPY", "ASLEEP", "NO_FACE", "CAM_OFFLINE" };

volatile DriverState driverState = DS_CAM_OFFLINE;
volatile uint32_t stateSinceMs   = 0;
volatile uint32_t lastDriverMsgMs = 0;
volatile bool     driverDirty    = true;   // cần publish ngay
portMUX_TYPE      stateMux       = portMUX_INITIALIZER_UNLOCKED;

struct DriverMetrics {
  float ear = -1;
  float perclos = -1;
  int   yawns = -1;
  long  closedMs = -1;
  char  source[8] = "-";
  // Kết quả model AI (Random Forest) trên laptop
  char  label[12] = "";          // alert / drowsy / yawning
  float conf = -1;               // độ tin cậy 0..1
  // Nhận diện danh tính khuôn mặt (YuNet + SFace trên laptop)
  char  driverId[20] = "";       // mã tài xế, hoặc "UNKNOWN" = người lạ
  char  driverName[128] = "";    // UTF-8
  float idScore = -1;            // độ giống 0..1
  uint32_t idAtMs = 0;
} metrics;

// ------------------------------ Còi -----------------------------------
// Mỗi mẫu là dãy thời lượng: phần tử chẵn = kêu, lẻ = nghỉ (ms)
const uint16_t PAT_SLEEPY[]  = { 120, 120, 120, 1640 };
const uint16_t PAT_ASLEEP[]  = { 150, 100 };
const uint16_t PAT_NO_FACE[] = { 100, 2900 };

struct BuzzerPattern { const uint16_t* steps; uint8_t count; uint16_t freq; };
const BuzzerPattern PATTERNS[] = {
  { nullptr,     0, 0    },   // 0: tắt
  { PAT_SLEEPY,  4, 2000 },   // 1
  { PAT_ASLEEP,  2, 2700 },   // 2
  { PAT_NO_FACE, 2, 1500 },   // 3
};

bool buzzerOn = false;

void setBuzzerOutput(bool on, uint16_t freqHz) {
  buzzerOn = on;
  if (BUZZER_IS_PASSIVE) {
    if (on) tone(BUZZER_PIN, freqHz);
    else noTone(BUZZER_PIN);
  } else {
    digitalWrite(BUZZER_PIN, on == !BUZZER_ACTIVE_LOW ? HIGH : LOW);
  }
}

uint8_t selectPattern(uint32_t now) {
  switch (driverState) {
    case DS_SLEEPY: return 1;
    case DS_ASLEEP: return 2;
    case DS_NO_FACE: return (now - stateSinceMs >= NO_FACE_BEEP_AFTER_MS) ? 3 : 0;
    default: return 0;
  }
}

void setDriverState(DriverState s, const char* source);

// Task riêng cho còi + watchdog tín hiệu camera: chạy mỗi 10 ms, không bị ảnh hưởng khi mạng chặn.
void buzzerTask(void*) {
  uint8_t  current = 0;
  uint8_t  step = 0;
  uint32_t stepStart = 0;
  for (;;) {
    uint32_t now = millis();

    if (driverState != DS_CAM_OFFLINE && now - lastDriverMsgMs > DRIVER_SIGNAL_TIMEOUT) {
      setDriverState(DS_CAM_OFFLINE, "timeout");
    }

    uint8_t wanted = selectPattern(now);
    if (wanted != current) {
      current = wanted;
      step = 0;
      stepStart = now;
      setBuzzerOutput(current != 0, PATTERNS[current].freq);   // luôn bắt đầu bằng pha "kêu"
    } else if (current != 0) {
      const BuzzerPattern& p = PATTERNS[current];
      if (now - stepStart >= p.steps[step]) {
        step = (step + 1) % p.count;
        stepStart = now;
        setBuzzerOutput(step % 2 == 0, p.freq);
      }
    }
    vTaskDelay(pdMS_TO_TICKS(10));
  }
}

void setDriverState(DriverState s, const char* source) {
  bool changed = false;
  portENTER_CRITICAL(&stateMux);
  if (s != driverState) {
    driverState = s;
    stateSinceMs = millis();
    driverDirty = true;
    changed = true;
  }
  portEXIT_CRITICAL(&stateMux);
  if (changed) {
    Serial.printf("[DRIVER] -> %s (%s)\n", STATE_NAMES[s], source);
  }
}

// ------------------------ Xử lý lệnh trạng thái ------------------------
// Trả về -1 nếu không hiểu lệnh
int parseStateToken(String t) {
  t.trim();
  t.toUpperCase();
  if (t.length() == 0) return -1;
  if (t == "NO_FACE" || t == "NOFACE") return DS_NO_FACE;
  if (t == "ASLEEP" || t == "DROWSY" || t == "ON" || t == "1" || t.indexOf("SLEEPING") >= 0) return DS_ASLEEP;
  if (t == "SLEEPY" || t.indexOf("YAWN") >= 0) return DS_SLEEPY;
  if (t == "AWAKE" || t == "NORMAL" || t == "OK" || t == "OFF" || t == "0" ||
      t == "ALERT" || t == "ALERT_OFF") return DS_AWAKE;
  return -1;
}

void handleDriverMessage(const String& raw, const char* source) {
  String msg = raw;
  msg.trim();
  if (msg.length() == 0) return;

  int state = -1;

  if (msg.startsWith("{")) {
    JsonDocument doc;
    if (deserializeJson(doc, msg)) {
      Serial.println("[CMD] JSON loi, bo qua");
      return;
    }
    const char* token = doc["s"].as<const char*>();
    if (!token) token = doc["state"].as<const char*>();
    if (!token) token = doc["status"].as<const char*>();
    if (token) state = parseStateToken(String(token));
    // Định dạng cũ: chỉ có {"alert":true/false}
    if (state < 0 && doc["alert"].is<bool>()) state = doc["alert"].as<bool>() ? DS_ASLEEP : DS_AWAKE;

    if (state >= 0) {
      const char* lbl = doc["lbl"].as<const char*>();
      const char* drv = doc["drv"].as<const char*>();
      const char* dn  = doc["dn"].as<const char*>();
      portENTER_CRITICAL(&stateMux);
      metrics.ear      = doc["ear"]     | -1.0f;
      metrics.perclos  = doc["perclos"] | -1.0f;
      metrics.yawns    = doc["yawn"]    | -1;
      metrics.closedMs = doc["closed"]  | -1L;
      strlcpy(metrics.label, lbl ? lbl : "", sizeof(metrics.label));
      metrics.conf     = doc["cf"]      | -1.0f;
      if (drv) {  // không có "drv" (chưa thấy mặt / chưa đăng ký) thì giữ danh tính cũ tới khi hết hạn
        strlcpy(metrics.driverId, drv, sizeof(metrics.driverId));
        strlcpy(metrics.driverName, dn ? dn : "", sizeof(metrics.driverName));
        metrics.idScore = doc["ds"] | -1.0f;
        metrics.idAtMs  = millis();
      }
      portEXIT_CRITICAL(&stateMux);
    }
  } else {
    state = parseStateToken(msg);
    if (state >= 0) {
      portENTER_CRITICAL(&stateMux);
      metrics.ear = metrics.perclos = -1;
      metrics.yawns = -1;
      metrics.closedMs = -1;
      metrics.label[0] = '\0';
      metrics.conf = -1;
      portEXIT_CRITICAL(&stateMux);
    }
  }

  if (state < 0) {
    Serial.printf("[CMD] Khong hieu lenh: %s\n", msg.c_str());
    return;
  }
  strlcpy(metrics.source, source, sizeof(metrics.source));
  lastDriverMsgMs = millis();
  setDriverState((DriverState)state, source);
}

String serialBuf;

void pollSerialCommands() {
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\n' || c == '\r') {
      if (serialBuf.length() > 0) {
        handleDriverMessage(serialBuf, "serial");
        serialBuf = "";
      }
    } else if (serialBuf.length() < 400) {  // gói JSON từ Python tối đa ~380 byte
      serialBuf += c;
    }
  }
}

void onMqttMessage(char* topic, byte* payload, unsigned int length) {
  String msg;
  msg.reserve(length + 1);
  for (unsigned int i = 0; i < length; i++) msg += (char)payload[i];
  Serial.printf("[MQTT] <- %s: %s\n", topic, msg.c_str());
  if (strcmp(topic, TOPIC_ALERT) == 0) handleDriverMessage(msg, "mqtt");
}

// --------------------------- GPS giả lập -----------------------------
// Điểm lấy từ polyline tuyến 05 (Chợ Hàn -> Cầu Rồng -> Võ Văn Kiệt -> CV Biển Đông)
const double DEMO_PATH[][2] = {
  {16.068610, 108.223699}, {16.067632, 108.223805}, {16.066229, 108.223662},
  {16.065049, 108.223522}, {16.063873, 108.223411}, {16.062761, 108.223309},
  {16.061662, 108.223188}, {16.060968, 108.223738}, {16.061158, 108.230008},
  {16.061209, 108.231450}, {16.061279, 108.232791}, {16.061346, 108.234141},
  {16.061502, 108.235171}, {16.061798, 108.236904}, {16.062065, 108.238538},
  {16.062281, 108.239826}, {16.062638, 108.241134}, {16.063204, 108.243073},
  {16.063668, 108.244759}, {16.063989, 108.245779}, {16.065157, 108.245490},
  {16.066433, 108.245459}, {16.067991, 108.245414}, {16.069134, 108.245376},
  {16.070168, 108.245336}
};
const int DEMO_N = sizeof(DEMO_PATH) / sizeof(DEMO_PATH[0]);
double demoCum[DEMO_N];
double demoDist = 0;
int    demoDir = 1;
uint32_t demoLastMs = 0;

void initDemoPath() {
  demoCum[0] = 0;
  for (int i = 1; i < DEMO_N; i++) {
    demoCum[i] = demoCum[i - 1] + TinyGPSPlus::distanceBetween(
      DEMO_PATH[i - 1][0], DEMO_PATH[i - 1][1], DEMO_PATH[i][0], DEMO_PATH[i][1]);
  }
}

// Di chuyển xe giả lập theo tốc độ dao động 25–40 km/h, quay đầu ở 2 đầu tuyến
void demoStep(double& lat, double& lng, double& speedKmh, double& heading) {
  uint32_t now = millis();
  double dt = demoLastMs ? (now - demoLastMs) / 1000.0 : 0;
  demoLastMs = now;
  speedKmh = 32.0 + 7.0 * sin(now / 9000.0);
  demoDist += demoDir * speedKmh / 3.6 * dt;
  double total = demoCum[DEMO_N - 1];
  if (demoDist >= total) { demoDist = total; demoDir = -1; }
  if (demoDist <= 0)     { demoDist = 0;     demoDir = 1;  }

  int i = 1;
  while (i < DEMO_N - 1 && demoCum[i] < demoDist) i++;
  double segLen = demoCum[i] - demoCum[i - 1];
  double t = segLen > 0 ? (demoDist - demoCum[i - 1]) / segLen : 0;
  lat = DEMO_PATH[i - 1][0] + (DEMO_PATH[i][0] - DEMO_PATH[i - 1][0]) * t;
  lng = DEMO_PATH[i - 1][1] + (DEMO_PATH[i][1] - DEMO_PATH[i - 1][1]) * t;
  heading = TinyGPSPlus::courseTo(DEMO_PATH[i - 1][0], DEMO_PATH[i - 1][1], DEMO_PATH[i][0], DEMO_PATH[i][1]);
  if (demoDir < 0) heading = fmod(heading + 180.0, 360.0);
}

// ---------------------------- Mạng -----------------------------------
uint32_t lastWifiAttempt = 0;
uint32_t lastMqttAttempt = 0;
bool     wifiWasConnected = false;

void maintainNetwork() {
  uint32_t now = millis();

  if (WiFi.status() != WL_CONNECTED) {
    if (wifiWasConnected) {
      Serial.println("[WIFI] Mat ket noi");
      wifiWasConnected = false;
    }
    if (now - lastWifiAttempt >= WIFI_RETRY_MS) {
      lastWifiAttempt = now;
      Serial.printf("[WIFI] Dang ket noi %s ...\n", WIFI_SSID);
      WiFi.disconnect();
      WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    }
    return;
  }

  if (!wifiWasConnected) {
    wifiWasConnected = true;
    Serial.printf("[WIFI] OK, IP %s, RSSI %d dBm\n", WiFi.localIP().toString().c_str(), WiFi.RSSI());
    lastMqttAttempt = 0;
  }

  if (mqtt.connected()) return;
  if (lastMqttAttempt != 0 && now - lastMqttAttempt < MQTT_RETRY_MS) return;
  lastMqttAttempt = now;

  String clientId = String("esp32-" BUS_ID "-") + String((uint32_t)esp_random(), HEX);
  Serial.printf("[MQTT] Ket noi %s:%d ...\n", MQTT_BROKER, MQTT_PORT);
  bool hasAuth = strlen(MQTT_USER) > 0;
  // LWT: broker tự đăng "offline" (retained) khi ESP32 mất điện/rớt mạng
  bool ok = mqtt.connect(clientId.c_str(),
                         hasAuth ? MQTT_USER : nullptr, hasAuth ? MQTT_PASS : nullptr,
                         TOPIC_STATUS, 1, true, "offline");
  if (ok) {
    Serial.println("[MQTT] Da ket noi");
    mqtt.publish(TOPIC_STATUS, "online", true);
    mqtt.subscribe(TOPIC_ALERT);
    driverDirty = true;
  } else {
    Serial.printf("[MQTT] That bai rc=%d, thu lai sau %lus\n", mqtt.state(), (unsigned long)(MQTT_RETRY_MS / 1000));
  }
}

// --------------------------- Publish ---------------------------------
void publishDriver() {
  JsonDocument doc;
  uint32_t now = millis();
  portENTER_CRITICAL(&stateMux);
  DriverState s = driverState;
  uint32_t since = stateSinceMs;
  DriverMetrics m = metrics;
  driverDirty = false;
  portEXIT_CRITICAL(&stateMux);

  doc["busId"] = BUS_ID;
  doc["state"] = STATE_NAMES[s];
  doc["sinceMs"] = now - since;
  if (m.ear >= 0)      doc["ear"] = serialized(String(m.ear, 3));
  if (m.perclos >= 0)  doc["perclos"] = serialized(String(m.perclos, 1));
  if (m.yawns >= 0)    doc["yawns"] = m.yawns;
  if (m.closedMs >= 0) doc["eyesClosedMs"] = m.closedMs;
  if (m.label[0]) {
    doc["label"] = m.label;
    if (m.conf >= 0) doc["conf"] = serialized(String(m.conf, 2));
  }
  if (m.driverId[0] && now - m.idAtMs < IDENTITY_FRESH_MS) {
    doc["driverId"]   = m.driverId;
    doc["driverName"] = m.driverName;
    if (m.idScore >= 0) doc["idScore"] = serialized(String(m.idScore, 2));
  }
  doc["source"] = m.source;
  doc["uptime"] = now / 1000;

  char buf[512];
  size_t len = serializeJson(doc, buf, sizeof(buf));
  mqtt.publish(TOPIC_DRIVER, (const uint8_t*)buf, len, true);
}

void publishTelemetry(double lat, double lng, double speedKmh, double heading,
                      bool realFix, int sats, double hdop) {
  JsonDocument doc;
  doc["busId"]   = BUS_ID;
  doc["routeId"] = ROUTE_ID;
  doc["lat"]     = serialized(String(lat, 6));
  doc["lng"]     = serialized(String(lng, 6));
  doc["speed"]   = serialized(String(speedKmh, 1));
  doc["heading"] = (int)round(heading);
  doc["source"]  = realFix ? "gps" : "demo";
  doc["gpsFix"]  = realFix;
  if (sats >= 0) doc["sats"] = sats;
  if (hdop >= 0) doc["hdop"] = serialized(String(hdop, 1));
  doc["rssi"]    = WiFi.RSSI();
  doc["uptime"]  = millis() / 1000;
  doc["driverState"] = STATE_NAMES[driverState];
  doc["plate"]      = BUS_PLATE;
  doc["color"]      = BUS_COLOR;
  // Tên tài xế: ưu tiên người AI vừa nhận diện được (còn hiệu lực), không thì tên cấu hình
  char idName[128] = "";
  char idCode[20] = "";
  portENTER_CRITICAL(&stateMux);
  if (metrics.driverId[0] && strcmp(metrics.driverId, "UNKNOWN") != 0 &&
      millis() - metrics.idAtMs < IDENTITY_FRESH_MS) {
    strlcpy(idName, metrics.driverName, sizeof(idName));
    strlcpy(idCode, metrics.driverId, sizeof(idCode));
  }
  portEXIT_CRITICAL(&stateMux);
  doc["driverName"] = idName[0] ? idName : DRIVER_NAME;
  if (idCode[0]) doc["driverId"] = idCode;

  char buf[640];
  size_t len = serializeJson(doc, buf, sizeof(buf));
  if (mqtt.publish(TOPIC_TELEMETRY, (const uint8_t*)buf, len, false)) {
    Serial.printf("[GPS] -> %s\n", buf);
  }
}

// ---------------------------- Setup / Loop ---------------------------
uint32_t lastTelemetryMs = 0;
uint32_t lastDriverPubMs = 0;
uint32_t bootMs = 0;
uint32_t lastNoFixLogMs = 0;

void setup() {
  Serial.setRxBufferSize(1024);   // đủ chỗ cho lệnh Python khi loop đang bận kết nối mạng
  Serial.begin(115200);
  delay(200);

  pinMode(BUZZER_PIN, OUTPUT);
  setBuzzerOutput(false, 0);
  setBuzzerOutput(true, 2000);    // bíp thử khi khởi động để kiểm tra dây
  delay(120);
  setBuzzerOutput(false, 0);

  if (USE_REAL_GPS) {
    gpsSerial.setRxBufferSize(2048);
    gpsSerial.begin(GPS_BAUD, SERIAL_8N1, GPS_RX_PIN, GPS_TX_PIN);
  }
  initDemoPath();

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  lastWifiAttempt = millis();

  mqtt.setServer(MQTT_BROKER, MQTT_PORT);
  mqtt.setCallback(onMqttMessage);
  mqtt.setBufferSize(768);
  mqtt.setKeepAlive(15);
  mqtt.setSocketTimeout(4);

  bootMs = millis();
  stateSinceMs = bootMs;
  xTaskCreatePinnedToCore(buzzerTask, "buzzer", 3072, nullptr, 2, nullptr, 1);

  Serial.println("[SERIAL] Ready. Commands: AWAKE, SLEEPY, ASLEEP, NO_FACE (JSON: {\"s\":\"ASLEEP\"})");
  Serial.println("[MQTT] Topic: " TOPIC_PREFIX "/{telemetry,driver,status,alert}/" BUS_ID);
}

void loop() {
  pollSerialCommands();

  if (USE_REAL_GPS) {
    while (gpsSerial.available() > 0) gps.encode(gpsSerial.read());
  }

  maintainNetwork();
  if (mqtt.connected()) mqtt.loop();

  uint32_t now = millis();

  if (mqtt.connected() && (driverDirty || now - lastDriverPubMs >= DRIVER_PUBLISH_MS)) {
    lastDriverPubMs = now;
    publishDriver();
  }

  if (now - lastTelemetryMs >= TELEMETRY_INTERVAL_MS) {
    lastTelemetryMs = now;

    bool fixOk = USE_REAL_GPS && gps.location.isValid() && gps.location.age() < GPS_MAX_AGE_MS;
    int sats = (USE_REAL_GPS && gps.satellites.isValid()) ? (int)gps.satellites.value() : -1;
    double hdop = (USE_REAL_GPS && gps.hdop.isValid()) ? gps.hdop.hdop() : -1;

    if (fixOk) {
      double speed = gps.speed.isValid() ? gps.speed.kmph() : 0.0;
      if (speed < 2.0) speed = 0.0;   // lọc nhiễu khi xe đứng yên
      double heading = gps.course.isValid() ? gps.course.deg() : 0.0;
      if (mqtt.connected()) publishTelemetry(gps.location.lat(), gps.location.lng(), speed, heading, true, sats, hdop);
    } else {
      bool useDemo = !USE_REAL_GPS || (DEMO_WHEN_NO_FIX && now - bootMs > DEMO_FALLBACK_AFTER_MS);
      if (USE_REAL_GPS && now - lastNoFixLogMs > 10000) {
        lastNoFixLogMs = now;
        Serial.printf("[GPS] Chua co fix: sats=%d, chars=%lu, sentences fail=%lu%s\n",
                      sats, (unsigned long)gps.charsProcessed(), (unsigned long)gps.failedChecksum(),
                      gps.charsProcessed() < 10 ? "  <-- KHONG nhan du lieu GPS, kiem tra day TX->GPIO16" : "");
      }
      if (useDemo && mqtt.connected()) {
        double lat, lng, speed, heading;
        demoStep(lat, lng, speed, heading);
        publishTelemetry(lat, lng, speed, heading, false, sats, hdop);
      }
    }
  }
}
