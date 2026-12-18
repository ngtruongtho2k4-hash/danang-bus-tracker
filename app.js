(() => {
  "use strict";

  // ==========================================================================
  // 1. CẤU HÌNH
  // ==========================================================================
  // topicPrefix PHẢI giống TOPIC_PREFIX trong firmware ESP32
  const DEFAULT_CONFIG = {
    brokerUrl: "wss://broker.emqx.io:8084/mqtt",
    topicPrefix: "danabus/24srlo",
    username: "",
    password: "",
  };
  const STORAGE_KEY = "danabus.mqtt.v2";
  const MUTE_KEY = "danabus.alertMuted";
  const OFFLINE_AFTER_MS = 15000;          // quá 15 s không có telemetry -> mất tín hiệu
  const OSRM_FOOT_URL = "https://routing.openstreetmap.de/routed-foot/route/v1/foot";
  const DANANG_CENTER = [16.0544, 108.2022];
  const MAX_DISTANCE_FROM_DANANG_KM = 30;
  const WALK_SPEED_MS = 1.25;              // tốc độ đi bộ dự phòng khi không có OSRM
  const BUS_DWELL_PER_STOP_S = 20;         // thời gian dừng đón khách trung bình (thực tế)
  const TRAIL_MAX_POINTS = 60;

  function loadConfig() {
    try {
      return { ...DEFAULT_CONFIG, ...JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}") };
    } catch {
      return { ...DEFAULT_CONFIG };
    }
  }
  let config = loadConfig();

  const BUS_FLEET = [
    {
      id: "bus-05",
      routeId: "05",
      plate: "43B-028.45",
      colorName: "Vàng - Xanh DanaBus",
      colorCss: "linear-gradient(135deg, #facc15 50%, #0284c7 50%)",
      vehicleType: "Thaco Meadow 40 chỗ",
      driverName: "Nguyễn Văn Hùng",
      driverCode: "TX-DN104",
      driverPhoto: "assets/drivers/driver-1.jpg",
      baseSpeedKmh: 36,
      initialFraction: 0.28,
      direction: 1,
    },
  ];

  const TILE_LAYERS = {
    google: L.tileLayer("https://mt{s}.google.com/vt/lyrs=m&x={x}&y={y}&z={z}&hl=vi", {
      subdomains: ["0", "1", "2", "3"],
      maxZoom: 20,
      attribution: "&copy; Google Maps · Dữ liệu tuyến DanaBus",
    }),
    sat: L.tileLayer(
      "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
      { maxZoom: 19, attribution: "&copy; Esri World Imagery" }
    ),
    dark: L.tileLayer(
      "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}",
      { maxZoom: 16, attribution: "&copy; Esri Dark Gray" }
    ),
  };

  const $ = (id) => document.getElementById(id);
  const icon = (name) => `<svg class="i" aria-hidden="true"><use href="#i-${name}"/></svg>`;
  const esc = (s) =>
    String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // ==========================================================================
  // 2. TRẠNG THÁI CHUNG + BẢN ĐỒ
  // ==========================================================================
  const routes = window.DANANG_ROUTES || [];
  const routeMap = new Map(routes.map((r) => [r.id, r]));
  let selectedBusId = BUS_FLEET[0].id;
  let followSelectedBus = true;
  let simEnabled = true;
  let simMultiplier = 2;
  let currentTileKey = "google";

  const map = L.map("map", { center: [16.0544, 108.2022], zoom: 13, zoomControl: false });
  L.control.zoom({ position: "bottomright" }).addTo(map);
  TILE_LAYERS.google.addTo(map);

  // ==========================================================================
  // 3. HÌNH HỌC
  // ==========================================================================
  const toRad = (deg) => (deg * Math.PI) / 180;
  const toDeg = (rad) => (rad * 180) / Math.PI;

  function haversineMeters(lat1, lng1, lat2, lng2) {
    const R = 6371000;
    const dLat = toRad(lat2 - lat1);
    const dLng = toRad(lng2 - lng1);
    const a = Math.sin(dLat / 2) ** 2 + Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLng / 2) ** 2;
    return 2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  }

  function calcBearing(lat1, lng1, lat2, lng2) {
    const y = Math.sin(toRad(lng2 - lng1)) * Math.cos(toRad(lat2));
    const x =
      Math.cos(toRad(lat1)) * Math.sin(toRad(lat2)) -
      Math.sin(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.cos(toRad(lng2 - lng1));
    return (toDeg(Math.atan2(y, x)) + 360) % 360;
  }

  function bearingToVietnamese(deg) {
    const dirs = ["Bắc", "Đông Bắc", "Đông", "Đông Nam", "Nam", "Tây Nam", "Tây", "Tây Bắc"];
    return dirs[Math.round(deg / 45) % 8];
  }

  // Phép chiếu phẳng cục bộ (sai số không đáng kể trong phạm vi thành phố)
  const REF_LAT = 16.06;
  const M_PER_DEG_LAT = 110540;
  const M_PER_DEG_LNG = 111320 * Math.cos(toRad(REF_LAT));
  const toXY = (lat, lng) => [lng * M_PER_DEG_LNG, lat * M_PER_DEG_LAT];

  /** Tạo polyline có sẵn tọa độ phẳng và quãng đường tích lũy để chiếu điểm nhanh. */
  function buildPolyline(latlngs) {
    const xy = latlngs.map(([lat, lng]) => toXY(lat, lng));
    const cum = [0];
    for (let i = 1; i < latlngs.length; i++) {
      const [a, b] = [latlngs[i - 1], latlngs[i]];
      cum.push(cum[i - 1] + haversineMeters(a[0], a[1], b[0], b[1]));
    }
    return { latlngs, xy, cum, total: cum[cum.length - 1] || 1 };
  }

  /**
   * Chiếu (lat,lng) lên ĐOẠN THẲNG gần nhất của polyline.
   * Khi polyline đi qua cùng một con đường 2 lần (quay đầu, vòng xuyến), ưu tiên
   * đoạn gần `prevAlong` nhất để vị trí không nhảy lung tung.
   */
  function projectOnPolyline(poly, lat, lng, prevAlong = null) {
    const [px, py] = toXY(lat, lng);
    const cands = [];
    let minD = Infinity;
    for (let i = 0; i < poly.xy.length - 1; i++) {
      const [ax, ay] = poly.xy[i];
      const [bx, by] = poly.xy[i + 1];
      const dx = bx - ax;
      const dy = by - ay;
      const len2 = dx * dx + dy * dy;
      let t = len2 > 0 ? ((px - ax) * dx + (py - ay) * dy) / len2 : 0;
      t = Math.max(0, Math.min(1, t));
      const d = Math.hypot(px - (ax + t * dx), py - (ay + t * dy));
      const along = poly.cum[i] + t * (poly.cum[i + 1] - poly.cum[i]);
      cands.push({ d, along, i, t });
      if (d < minD) minD = d;
    }
    if (!cands.length) return { along: 0, dist: Infinity, i: 0, t: 0 };
    const near = cands.filter((c) => c.d <= minD + 20);
    let best = near[0];
    for (const c of near) {
      if (prevAlong == null ? c.d < best.d : Math.abs(c.along - prevAlong) < Math.abs(best.along - prevAlong)) best = c;
    }
    return { along: best.along, dist: best.d, i: best.i, t: best.t };
  }

  function pointAlong(poly, dist) {
    const d = Math.max(0, Math.min(poly.total, dist));
    const cum = poly.cum;
    let lo = 0;
    let hi = cum.length - 1;
    while (lo < hi - 1) {
      const mid = (lo + hi) >> 1;
      if (cum[mid] <= d) lo = mid;
      else hi = mid;
    }
    const segLen = cum[hi] - cum[lo] || 1;
    const t = (d - cum[lo]) / segLen;
    const [lat1, lng1] = poly.latlngs[lo];
    const [lat2, lng2] = poly.latlngs[hi];
    return { lat: lat1 + (lat2 - lat1) * t, lng: lng1 + (lng2 - lng1) * t, lo, hi, lat1, lng1, lat2, lng2 };
  }

  function prepareRouteGeometry(route) {
    route._poly = buildPolyline(route.path);
    route._cumDist = route._poly.cum;
    route._totalLength = route._poly.total;
    let searchStart = 0;
    route._stops = route.stops.map((stop, idx) => {
      let bestIdx = searchStart;
      let bestDist = Infinity;
      for (let i = searchStart; i < route.path.length; i++) {
        const d = haversineMeters(stop.lat, stop.lng, route.path[i][0], route.path[i][1]);
        if (d < bestDist) {
          bestDist = d;
          bestIdx = i;
        }
      }
      searchStart = bestIdx;
      return { ...stop, idx, routeId: route.id, pathIndex: bestIdx, distAlong: route._cumDist[bestIdx] };
    });
  }
  routes.forEach(prepareRouteGeometry);

  // ==========================================================================
  // 4. VẼ TUYẾN & TRẠM
  // ==========================================================================
  const routeLayers = new Map();
  const busMarkers = new Map();
  const busTrails = new Map();

  function renderRoutesAndStops() {
    const legend = $("legendItems");
    routes.forEach((route) => {
      L.polyline(route.path, { color: "#ffffff", weight: 11, opacity: 0.85, lineJoin: "round" }).addTo(map);
      const polyline = L.polyline(route.path, { color: route.color, weight: 6, opacity: 0.95, lineJoin: "round" }).addTo(map);
      polyline.bindPopup(
        `<strong>${esc(route.name)}</strong><br/>Chiều dài: ${(route._totalLength / 1000).toFixed(1)} km · ${route._stops.length} trạm`
      );
      routeLayers.set(route.id, polyline);

      route._stops.forEach((stop, idx) => {
        const icon = L.divIcon({
          className: "",
          html: `<div class="stop-dot" style="border-color:${route.color}"></div>`,
          iconSize: [18, 18],
          iconAnchor: [9, 9],
        });
        L.marker([stop.lat, stop.lng], { icon, zIndexOffset: 50 })
          .addTo(map)
          .bindPopup(
            `<div class="popup-route">Tuyến ${esc(route.id)} · Trạm ${idx + 1}/${route._stops.length}</div>
            <div class="popup-name">${esc(stop.name)}</div>
            <div class="popup-street">${esc(stop.street)}</div>
            <button class="popup-btn" data-walk-stop="${esc(route.id)}:${idx}">Chỉ đường đi bộ tới đây</button>`
          );
      });

      const leg = document.createElement("div");
      leg.className = "legend-item";
      leg.innerHTML = `<span class="legend-line" style="background:${route.color}"></span><span>Tuyến ${esc(route.id)} · ${esc(route.shortName)}</span>`;
      leg.addEventListener("click", () => map.fitBounds(routeLayers.get(route.id).getBounds(), { padding: [30, 30] }));
      legend.appendChild(leg);
    });

    // Nút "Chỉ đường tới đây" trong popup trạm
    map.on("popupopen", (e) => {
      const btn = e.popup.getElement()?.querySelector("[data-walk-stop]");
      if (!btn) return;
      btn.addEventListener("click", () => {
        const [rid, idx] = btn.dataset.walkStop.split(":");
        const stop = routeMap.get(rid)?._stops[Number(idx)];
        map.closePopup();
        if (stop) Nearby.routeToStop(stop);
      });
    });
  }

  // ==========================================================================
  // 5. TRẠNG THÁI XE (mô phỏng + dữ liệu thật)
  // ==========================================================================
  // mode: "sim" (mô phỏng) | "live" (đang nhận ESP32) | "lost" (đã từng live, nay mất tín hiệu)
  const busStates = BUS_FLEET.map((bus) => {
    const route = routeMap.get(bus.routeId);
    return {
      ...bus,
      route,
      mode: "sim",
      distAlong: route ? bus.initialFraction * route._totalLength : 0,
      speedKmh: bus.baseSpeedKmh,
      headingDeg: 0,
      lat: route ? route.path[0][0] : DANANG_CENTER[0],
      lng: route ? route.path[0][1] : DANANG_CENTER[1],
      displayLat: null,
      displayLng: null,
      anim: null,
      dwellSeconds: 0,
      lastStopIdxDwelt: -1,
      nearestStop: null,
      nearestDist: Infinity,
      prevStop: null,
      nextStop: null,
      nextStopIndex: 0,
      speedAvgKmh: null,
      offRouteMeters: 0,
      distToNextStop: 0,
      segmentProgress: 0,
      etaSeconds: 0,
      // dữ liệu ESP32
      lastMsgAt: 0,
      lastPacketPerf: 0,
      deviceOnline: null,
      gps: { sats: null, hdop: null, rssi: null, source: null },
      trail: [],
      customAddress: null,
      // tài xế
      driver: { state: null, since: 0, updatedAt: 0, label: null, conf: null },
      identity: null, // { id, name, score, at } từ nhận diện khuôn mặt
    };
  });

  const speedFactor = (bus) => (bus.mode === "sim" ? simMultiplier : 1);

  function updateBusSimulation(state, dtSeconds, elapsedClockSec) {
    const route = state.route;
    if (!route) return;

    if (state.dwellSeconds > 0) {
      state.dwellSeconds = Math.max(0, state.dwellSeconds - dtSeconds);
      state.speedKmh = 0;
    } else {
      const wave = Math.sin(elapsedClockSec * 0.45 + state.initialFraction * 20) * 6;
      const targetSpeed = Math.max(18, Math.min(48, state.baseSpeedKmh + wave));
      state.speedKmh += (targetSpeed - state.speedKmh) * Math.min(1, dtSeconds * 2.2);

      const metersMoved = (state.speedKmh / 3.6) * dtSeconds;
      state.distAlong += state.direction * metersMoved;

      if (state.distAlong >= route._totalLength) {
        state.distAlong = route._totalLength;
        state.direction = -1;
        state.dwellSeconds = 4;
        state.lastStopIdxDwelt = route._stops.length - 1;
      } else if (state.distAlong <= 0) {
        state.distAlong = 0;
        state.direction = 1;
        state.dwellSeconds = 4;
        state.lastStopIdxDwelt = 0;
      }

      route._stops.forEach((stop, idx) => {
        if (idx !== state.lastStopIdxDwelt && Math.abs(state.distAlong - stop.distAlong) < Math.max(25, metersMoved * 1.3)) {
          state.dwellSeconds = 3.5;
          state.speedKmh = 0;
          state.lastStopIdxDwelt = idx;
        }
      });
    }

    const pos = pointAlong(route._poly, state.distAlong);
    state.lat = state.displayLat = pos.lat;
    state.lng = state.displayLng = pos.lng;
    const rawBearing = calcBearing(pos.lat1, pos.lng1, pos.lat2, pos.lng2);
    state.headingDeg = state.direction === 1 ? rawBearing : (rawBearing + 180) % 360;
    computeStopsAndEta(state);
  }

  function computeStopsAndEta(state) {
    const route = state.route;
    if (!route) return;
    const stops = route._stops;
    let prevStop = stops[0];
    let nextStop = stops[stops.length - 1];
    let nextStopIndex = stops.length - 1;

    if (state.direction === 1) {
      for (let i = 0; i < stops.length; i++) {
        if (stops[i].distAlong > state.distAlong + 8) {
          nextStop = stops[i];
          nextStopIndex = i;
          prevStop = stops[Math.max(0, i - 1)];
          break;
        }
      }
    } else {
      nextStop = stops[0];
      nextStopIndex = 0;
      for (let i = stops.length - 1; i >= 0; i--) {
        if (stops[i].distAlong < state.distAlong - 8) {
          nextStop = stops[i];
          nextStopIndex = i;
          prevStop = stops[Math.min(stops.length - 1, i + 1)];
          break;
        }
      }
    }

    let nearest = stops[0];
    let nearestDist = Infinity;
    stops.forEach((s) => {
      const d = Math.abs(s.distAlong - state.distAlong);
      if (d < nearestDist) {
        nearestDist = d;
        nearest = s;
      }
    });

    const distToNext = Math.max(0, Math.abs(nextStop.distAlong - state.distAlong));
    const segTotal = Math.max(1, Math.abs(nextStop.distAlong - prevStop.distAlong));
    const segProgress = Math.max(0, Math.min(100, ((segTotal - distToNext) / segTotal) * 100));
    const speedMs = ((state.speedKmh > 12 ? state.speedKmh : state.baseSpeedKmh) / 3.6) * speedFactor(state);
    const etaSec = state.dwellSeconds > 0 && distToNext < 25 ? 0 : Math.round(distToNext / speedMs);

    Object.assign(state, {
      prevStop,
      nextStop,
      nextStopIndex,
      nearestStop: nearest,
      nearestDist,
      distToNextStop: distToNext,
      segmentProgress: segProgress,
      etaSeconds: etaSec,
    });
  }

  /**
   * Thời gian (giây thực) để xe tới một trạm bất kỳ, theo đúng chiều chạy.
   * Nếu xe đã đi qua trạm theo chiều hiện tại, xe phải chạy tới bến cuối rồi quay lại.
   */
  function etaBusToStop(bus, stop) {
    const route = bus.route;
    if (!route || stop.routeId !== route.id) return null;
    const L_ = route._totalLength;
    const d = bus.distAlong;
    const s = stop.distAlong;
    let meters;
    let between;
    if (bus.direction === 1) {
      if (s >= d - 8) {
        meters = s - d;
        between = route._stops.filter((x) => x.distAlong > d + 8 && x.distAlong < s - 8).length;
      } else {
        meters = L_ - d + (L_ - s);
        between = route._stops.filter((x) => x.distAlong > d + 8).length + route._stops.filter((x) => x.distAlong > s + 8).length;
      }
    } else if (s <= d + 8) {
      meters = d - s;
      between = route._stops.filter((x) => x.distAlong < d - 8 && x.distAlong > s + 8).length;
    } else {
      meters = d + s;
      between = route._stops.filter((x) => x.distAlong < d - 8).length + route._stops.filter((x) => x.distAlong < s - 8).length;
    }
    const cruiseKmh = bus.mode === "sim" ? bus.baseSpeedKmh : Math.max(18, Math.min(40, bus.speedAvgKmh || 25));
    const factor = speedFactor(bus);
    const dwell = bus.mode === "sim" ? 3.5 : BUS_DWELL_PER_STOP_S;
    const seconds = (meters / (cruiseKmh / 3.6) + between * dwell) / factor;
    return { seconds: Math.max(0, Math.round(seconds)), meters, stopsBetween: between };
  }

  // ==========================================================================
  // 6. MARKER XE
  // ==========================================================================
  const driverFresh = (bus) => Date.now() - (bus.driver.updatedAt || 0) < OFFLINE_AFTER_MS;

  function effectiveDriverState(bus) {
    const fromLaptop = bus.driver.source === "laptop";
    // Laptop gửi thẳng (không có ESP32): vẫn hiển thị dù ESP32 offline; laptop dừng gửi -> mất camera
    if (fromLaptop) return driverFresh(bus) ? bus.driver.state : "CAM_OFFLINE";
    if (bus.deviceOnline === false) return "DEVICE_OFFLINE";
    // Mất GPS/telemetry nhưng gói "driver" vẫn về đều -> ESP32 vẫn sống, vẫn hiện trạng thái tài xế
    if (bus.mode === "lost" && !driverFresh(bus)) return "DEVICE_OFFLINE";
    return bus.driver.state || "UNKNOWN";
  }

  function busIconKey(bus) {
    return [bus.id === selectedBusId, bus.mode, effectiveDriverState(bus)].join("|");
  }

  function buildBusIcon(bus) {
    const ds = effectiveDriverState(bus);
    const cls = [
      "bm",
      bus.id === selectedBusId ? "selected" : "",
      bus.mode === "lost" ? "lost" : "",
      ds === "ASLEEP" ? "alarm-asleep" : ds === "SLEEPY" ? "alarm-sleepy" : "",
    ].join(" ");
    const tagCls = bus.mode === "live" ? "live" : bus.mode === "lost" ? "lost" : "";
    const tagText = bus.mode === "live" ? `${esc(bus.routeId)} · Live` : bus.mode === "lost" ? `${esc(bus.routeId)} · Mất tín hiệu` : esc(bus.routeId);
    return L.divIcon({
      className: "",
      html: `<div class="${cls}" style="--c:${bus.route.color}">
        <div class="bm-dir" style="transform:rotate(${Math.round(bus.headingDeg)}deg)"></div>
        <div class="bm-body">${icon("bus")}</div>
        <span class="bm-num ${tagCls}">${tagText}</span>
      </div>`,
      iconSize: [48, 48],
      iconAnchor: [24, 24],
    });
  }

  function refreshBusIcon(bus, force = false) {
    const marker = busMarkers.get(bus.id);
    if (!marker) return;
    const key = busIconKey(bus);
    if (force || marker._iconKey !== key) {
      marker.setIcon(buildBusIcon(bus));
      marker.setZIndexOffset(bus.id === selectedBusId ? 1000 : 100);
      marker._iconKey = key;
    }
  }

  function createBusMarkers() {
    busStates.forEach((bus) => {
      const marker = L.marker([bus.lat, bus.lng], { icon: buildBusIcon(bus), zIndexOffset: 1000 }).addTo(map);
      marker._iconKey = busIconKey(bus);
      marker.on("click", () => selectBus(bus.id, true));
      busMarkers.set(bus.id, marker);
      busTrails.set(bus.id, L.polyline([], { color: "#38bdf8", weight: 4, opacity: 0.75, dashArray: "2 6" }).addTo(map));
    });
  }

  function selectBus(busId, centerMap = false) {
    selectedBusId = busId;
    busStates.forEach((b) => refreshBusIcon(b));
    const bus = getSelectedBus();
    if (bus && centerMap) map.panTo([bus.displayLat ?? bus.lat, bus.displayLng ?? bus.lng], { animate: true });
    renderSelectedDashboard();
    renderDriverPanel();
  }

  const getSelectedBus = () => busStates.find((b) => b.id === selectedBusId);
  const findBus = (busId) => busStates.find((b) => b.id === busId) || busStates[0];

  // ==========================================================================
  // 7. ĐỊNH DẠNG
  // ==========================================================================
  function formatDurationVi(seconds, short = false) {
    if (seconds == null || !Number.isFinite(seconds)) return "--";
    if (seconds <= 3 && !short) return "Đang vào trạm";
    const s = Math.round(seconds);
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const sec = s % 60;
    if (h > 0) return `${h} giờ ${String(m).padStart(2, "0")} phút`;
    if (short) return m === 0 ? `${sec} giây` : `${m} phút`;
    if (m === 0) return `${sec} giây`;
    return `${m} phút ${String(sec).padStart(2, "0")} giây`;
  }

  function formatDistance(meters) {
    if (meters == null || !Number.isFinite(meters)) return "--";
    if (meters < 1000) return `${Math.round(meters)} m`;
    return `${(meters / 1000).toFixed(2)} km`;
  }

  function formatAgo(ms) {
    const s = Math.max(0, Math.round(ms / 1000));
    if (s < 60) return `${s} giây trước`;
    const m = Math.floor(s / 60);
    if (m < 60) return `${m} phút trước`;
    return `${Math.floor(m / 60)} giờ trước`;
  }

  const timeVi = (d = new Date()) => d.toLocaleTimeString("vi-VN", { hour12: false });

  // ==========================================================================
  // 8. BẢNG THÔNG TIN XE
  // ==========================================================================
  function renderSelectedDashboard() {
    const bus = getSelectedBus();
    if (!bus || !bus.route) return;

    const roundedSpeed = Math.round(bus.speedKmh);
    const isStopped = bus.dwellSeconds > 0 || roundedSpeed === 0;
    const badge = $("busStatusBadge");
    if (bus.mode === "lost") {
      badge.textContent = "Mất tín hiệu";
      badge.className = "pill lost";
    } else {
      badge.textContent = isStopped ? "Đang dừng" : "Đang chạy";
      badge.className = "pill " + (isStopped ? "stopped" : "moving");
    }

    $("dataSourceLabel").textContent =
      bus.mode === "live"
        ? bus.gps.source === "demo"
          ? "ESP32 · GPS giả lập (chưa bắt được vệ tinh)"
          : "ESP32 · GPS thật thời gian thực"
        : bus.mode === "lost"
          ? `Vị trí cuối cùng · ${formatAgo(Date.now() - bus.lastMsgAt)}`
          : "Dữ liệu mô phỏng (chưa có ESP32)";

    $("speedValue").textContent = roundedSpeed;
    const ratio = Math.min(1, roundedSpeed / 60);
    const arcEl = $("speedArcFill");
    arcEl.style.strokeDashoffset = (144.5 * (1 - ratio)).toFixed(1);
    arcEl.style.stroke = roundedSpeed > 50 ? "var(--bad)" : roundedSpeed > 45 ? "var(--route)" : roundedSpeed === 0 ? "var(--muted)" : "var(--sea)";

    const locText = bus.customAddress
      ? bus.customAddress
      : bus.nearestStop
        ? bus.nearestDist < 90
          ? `Tại trạm ${bus.nearestStop.name}`
          : `Gần ${bus.nearestStop.street}`
        : "TP. Đà Nẵng";
    $("currentAddress").textContent = locText;
    $("gpsCoords").textContent = `${bus.lat.toFixed(6)}, ${bus.lng.toFixed(6)}`;
    $("headingValue").textContent = `${bearingToVietnamese(bus.headingDeg)} · ${Math.round(bus.headingDeg)}°`;
    $("tripDirection").textContent = bus.direction === 1 ? "Lượt đi" : "Lượt về";

    // Chất lượng GPS
    const isDevice = bus.mode !== "sim";
    $("gpsQuality").classList.toggle("hidden", !isDevice);
    if (isDevice) {
      const sats = bus.gps.sats;
      $("gpsSats").textContent = sats == null ? "--" : `${sats}`;
      $("gpsSats").className = sats == null ? "" : sats >= 7 ? "good" : sats >= 4 ? "warn" : "bad";
      const hdop = bus.gps.hdop;
      $("gpsHdop").textContent = hdop == null ? "--" : hdop.toFixed(1);
      $("gpsHdop").className = hdop == null ? "" : hdop <= 2 ? "good" : hdop <= 5 ? "warn" : "bad";
      const rssi = bus.gps.rssi;
      $("gpsRssi").textContent = rssi == null ? "--" : `${rssi} dBm`;
      $("gpsRssi").className = rssi == null ? "" : rssi >= -67 ? "good" : rssi >= -80 ? "warn" : "bad";
    }

    // Xe & tài xế
    $("routeNameSub").textContent = bus.route.name.replace(/^Tuyến\s*\S+:\s*/, "");
    const routePill = $("routeBadgeLarge");
    routePill.textContent = bus.routeId;
    routePill.style.background = bus.route.color;
    const idt = identityFresh(bus) ? bus.identity : null;
    const verified = idt && idt.id !== "UNKNOWN";
    const shownName = verified ? idt.name : bus.driverName;
    const shownPhoto = verified ? rosterPhoto(idt) || avatarDataUri(idt.name) : bus.driverPhoto;
    const photoEl = $("driverPhoto");
    if (photoEl.getAttribute("src") !== shownPhoto) {
      photoEl.setAttribute("src", shownPhoto);
      photoEl.setAttribute("alt", `Ảnh tài xế ${shownName}`);
    }
    const idBadge = $("idBadge");
    idBadge.className = `id-badge ${!idt ? "hidden" : verified ? "ok" : "bad"}`;
    idBadge.textContent = !idt ? "" : verified ? `Khớp khuôn mặt ${idt.score != null ? Math.round(idt.score * 100) + "%" : ""}` : "Người lạ đang lái";
    $("licensePlate").textContent = bus.plate;
    $("vehicleColorSwatch").style.background = bus.colorCss;
    $("vehicleColorName").textContent = bus.colorName;
    $("driverName").textContent = shownName;
    $("driverCode").textContent = `Mã TX: ${verified ? idt.id : bus.driverCode}`;
    $("vehicleType").textContent = bus.vehicleType;
    const ds = DRIVER_META[effectiveDriverState(bus)];
    const mini = $("driverMiniState");
    mini.className = `mini ${ds.cls}`;
    if (mini.dataset.icon !== ds.icon) {
      mini.innerHTML = icon(ds.icon);
      mini.dataset.icon = ds.icon;
    }
    mini.title = ds.title;

    // ETA trạm tiếp theo
    const stops = bus.route._stops;
    const stopOrder = bus.direction === 1 ? bus.nextStopIndex + 1 : stops.length - bus.nextStopIndex;
    $("stopProgressLabel").textContent = `${stopOrder}/${stops.length}`;
    $("nextStopName").textContent = bus.nextStop ? bus.nextStop.name : "--";
    $("nextStopStreet").textContent = bus.nextStop ? bus.nextStop.street.split("(")[0].trim() : "--";
    $("etaCountdown").textContent = bus.mode === "lost" ? "--" : bus.etaSeconds <= 3 ? "Đang vào" : formatDurationVi(bus.etaSeconds, true);
    $("etaDistance").textContent = `Cách ${formatDistance(bus.distToNextStop)}`;
    $("prevStopLabel").textContent = `Từ ${bus.prevStop ? bus.prevStop.name : "--"}`;
    $("segmentPercentLabel").textContent = `${Math.round(bus.segmentProgress)}%`;
    $("segmentProgressBar").style.width = `${bus.segmentProgress.toFixed(1)}%`;

    const rows = [];
    for (let step = 1; step <= 4; step++) {
      const idx = bus.nextStopIndex + bus.direction * step;
      if (idx < 0 || idx >= stops.length) break;
      const st = stops[idx];
      const eta = etaBusToStop(bus, st);
      const isEnd = idx === 0 || idx === stops.length - 1;
      rows.push(`<li class="${isEnd ? "end" : ""}"><span class="tl"></span>
        <span class="nm">${esc(st.name)}<small>${isEnd ? "Bến cuối" : esc(st.street.split("(")[0].trim())}</small></span>
        <span class="et">${Math.max(1, Math.round(eta.seconds / 60))} phút<small>${formatDistance(eta.meters)}</small></span></li>`);
    }
    const html = rows.length ? rows.join("") : '<li class="empty">Xe sắp tới bến cuối và quay đầu</li>';
    const upcomingEl = $("upcomingStopsList");
    if (upcomingEl._html !== html) {
      upcomingEl.innerHTML = html;
      upcomingEl._html = html;
    }
  }

  function updateHeaderStatus() {
    const anyLive = busStates.some((b) => b.mode === "live");
    const anyLost = busStates.some((b) => b.mode === "lost");
    const badge = $("liveBadge");
    badge.className = "live " + (anyLive ? "" : anyLost ? "lost" : "demo");
    $("liveBadgeText").textContent = anyLive ? "Trực tiếp" : anyLost ? "Mất tín hiệu" : simEnabled ? "Demo" : "Tạm dừng";

    const bus = getSelectedBus();
    const dot = $("deviceDot");
    const text = $("deviceText");
    if (bus.deviceOnline === true && bus.mode === "live") {
      dot.className = "dot ok";
      text.textContent = "Trực tuyến";
    } else if (bus.deviceOnline === true && driverFresh(bus)) {
      dot.className = "dot warn";
      text.textContent = "Trực tuyến · chờ GPS";
    } else if (bus.deviceOnline === false || bus.mode === "lost") {
      dot.className = "dot err";
      text.textContent = bus.lastMsgAt ? `Offline · ${formatAgo(Date.now() - bus.lastMsgAt)}` : "Offline";
    } else {
      dot.className = "dot";
      text.textContent = "Chưa kết nối";
    }

    const simBtn = $("btnToggleSim");
    simBtn.classList.toggle("on", simEnabled);
    simBtn.setAttribute("aria-checked", String(simEnabled));
  }

  // ==========================================================================
  // 9. TÌNH TRẠNG TÀI XẾ + CẢNH BÁO
  // ==========================================================================
  const DRIVER_META = {
    AWAKE: { cls: "awake", icon: "eye", title: "Tỉnh táo", desc: "Tài xế tập trung lái xe bình thường" },
    SLEEPY: { cls: "sleepy", icon: "eye-closed", title: "Buồn ngủ", desc: "Có dấu hiệu mệt mỏi, còi trên xe đang nhắc nhở" },
    ASLEEP: { cls: "asleep", icon: "moon", title: "Ngủ gục", desc: "Còi báo động đang kêu trên xe, cần liên hệ tài xế ngay" },
    NO_FACE: { cls: "noface", icon: "user-x", title: "Không thấy mặt", desc: "Tài xế quay đi hoặc camera bị che" },
    CAM_OFFLINE: { cls: "unknown", icon: "camera-off", title: "Mất tín hiệu camera", desc: "Chương trình AI trên laptop không chạy hoặc đã rút cáp USB" },
    DEVICE_OFFLINE: { cls: "unknown", icon: "wifi-off", title: "Thiết bị xe offline", desc: "Không nhận được dữ liệu từ ESP32" },
    UNKNOWN: { cls: "unknown", icon: "radar", title: "Chưa có dữ liệu", desc: "Chạy driver_monitor.py trên laptop và kết nối ESP32" },
  };
  const ALERT_STATES = ["AWAKE", "SLEEPY", "ASLEEP", "NO_FACE"];
  const driverStats = { sleepy: 0, asleep: 0, awakeMs: 0, knownMs: 0 };
  const timeline = [];
  let localTestTimer = null;

  function applyDriverUpdate(bus, d, { fromTelemetry = false } = {}) {
    const state = String(d.state || d.s || d.driverState || "").toUpperCase();
    if (!DRIVER_META[state]) return;
    // Telemetry chỉ chứa tên trạng thái: không ghi đè nếu vừa có gói "driver" chi tiết hơn
    if (fromTelemetry && Date.now() - bus.driver.updatedAt < 4000) return;

    const prev = bus.driver.state;
    const num = (v) => (v == null || v === "" || !Number.isFinite(Number(v)) ? null : Number(v));
    bus.driver = {
      ...bus.driver,
      state,
      updatedAt: Date.now(),
      ...(fromTelemetry
        ? {}
        : {
            ear: num(d.ear),
            perclos: num(d.perclos),
            yawns: num(d.yawns ?? d.yawn),
            eyesClosedMs: num(d.eyesClosedMs ?? d.closed),
            source: d.source || null,
            label: d.label ?? d.lbl ?? null,
            conf: num(d.conf ?? d.cf),
          }),
    };
    if (!fromTelemetry) applyIdentity(bus, d);
    if (state !== prev) {
      bus.driver.since = Date.now() - (num(d.sinceMs) || 0);
      if (prev !== null || state !== "AWAKE") addTimeline(bus, prev, state);
      if (state === "SLEEPY") driverStats.sleepy++;
      if (state === "ASLEEP") driverStats.asleep++;
    }
    refreshBusIcon(bus);
    if (bus.id === selectedBusId) {
      renderDriverPanel();
      renderSelectedDashboard();
    }
    updateAlertState();
  }

  const IDENTITY_FRESH_MS = 15000;
  const ROSTER = window.DRIVER_ROSTER || {};
  const identityFresh = (bus) => bus.identity && Date.now() - bus.identity.at < IDENTITY_FRESH_MS;
  const normName = (s) => String(s || "").normalize("NFC").trim().toLowerCase().replace(/\s+/g, " ");
  // Chỉ dùng ảnh trong danh sách khi tên đăng ký trùng tên trong danh sách,
  // tránh hiện ảnh người khác nếu một mã TX được đăng ký lại cho người mới.
  function rosterPhoto(idt) {
    const r = idt && ROSTER[idt.id];
    return r?.photo && normName(r.name) === normName(idt.name) ? r.photo : null;
  }

  function applyIdentity(bus, d) {
    const id = d.driverId ?? d.drv;
    if (!id) return; // gói không có danh tính: giữ kết quả cũ tới khi hết hạn
    const prevId = identityFresh(bus) ? bus.identity.id : null;
    const roster = ROSTER[id];
    bus.identity = {
      id: String(id),
      name: id === "UNKNOWN" ? "Người lạ" : String(d.driverName ?? d.dn ?? roster?.name ?? id),
      score: (() => { const v = Number(d.idScore ?? d.ds); return Number.isFinite(v) ? v : null; })(),
      at: Date.now(),
    };
    if (bus.identity.id === prevId) return;
    if (bus.identity.id === "UNKNOWN") {
      addEvent("asleep", `Người lạ ngồi ghế lái xe ${bus.plate}`, "Khuôn mặt không khớp tài xế đã đăng ký");
      toast(`Cảnh báo: người lạ đang lái xe ${bus.plate}`);
    } else {
      addEvent("awake", `Xác thực tài xế: ${bus.identity.name}`, `${bus.identity.id}${bus.identity.score != null ? ` · giống ${Math.round(bus.identity.score * 100)}%` : ""}`);
    }
  }

  const _avatarCache = new Map();
  function avatarDataUri(name) {
    if (!_avatarCache.has(name)) {
      const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="152" height="152"><rect width="152" height="152" rx="32" fill="#0a6f86"/><text x="76" y="94" font-family="Arial,sans-serif" font-size="56" font-weight="700" fill="#fff" text-anchor="middle">${initialsOf(name)}</text></svg>`;
      _avatarCache.set(name, "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg));
    }
    return _avatarCache.get(name);
  }

  function initialsOf(name) {
    const parts = String(name || "?").trim().split(/\s+/);
    return ((parts.length > 1 ? parts[parts.length - 2][0] : "") + parts[parts.length - 1][0]).toUpperCase();
  }

  function addEvent(cls, text, extra = "") {
    timeline.unshift({ time: timeVi(), cls, text, extra });
    if (timeline.length > 12) timeline.pop();
  }

  function addTimeline(bus, prev, state) {
    const m = DRIVER_META[state];
    const extra = [];
    if (bus.driver.perclos != null) extra.push(`PERCLOS ${bus.driver.perclos.toFixed(0)}%`);
    if (bus.driver.yawns) extra.push(`ngáp ${bus.driver.yawns} lần`);
    if (state === "ASLEEP" && bus.driver.eyesClosedMs) extra.push(`nhắm mắt ${(bus.driver.eyesClosedMs / 1000).toFixed(1)} s`);
    timeline.unshift({ time: timeVi(), cls: m.cls, text: `${prev ? DRIVER_META[prev].title + " → " : ""}${m.title}`, extra: extra.join(" · ") });
    if (timeline.length > 12) timeline.pop();
  }

  function renderIdentityCard(bus) {
    const idt = bus.identity;
    const fresh = identityFresh(bus);
    const known = fresh && idt.id !== "UNKNOWN";
    const stranger = fresh && idt.id === "UNKNOWN";
    const chip = $("idChip");
    chip.className = `chip-st ${known ? "ok" : stranger ? "bad" : "none"}`;
    chip.textContent = known ? "Đã xác thực" : stranger ? "Người lạ đang lái" : "Chưa xác thực";
    $("idName").textContent = known ? idt.name : stranger ? "Không khớp tài xế đã đăng ký" : idt ? `Lần cuối: ${idt.name}` : "Chưa nhận diện";
    $("idCode").textContent = known ? `Mã TX: ${idt.id}` : stranger ? "Kiểm tra người ngồi ghế lái" : "Đăng ký tài xế: python enroll_driver.py";
    const score = fresh ? idt.score : null;
    const bar = $("idScoreBar");
    bar.style.width = score != null ? `${Math.round(Math.max(0, Math.min(1, score)) * 100)}%` : "0%";
    bar.className = known ? "ok" : stranger ? "bad" : "";
    $("idScoreText").textContent = `Độ giống khuôn mặt ${score != null ? Math.round(score * 100) + "%" : "--"}`;
    const photoBox = $("idPhoto");
    photoBox.className = `ident-photo ${known ? "known" : stranger ? "stranger" : ""}`;
    const img = $("idPhotoImg");
    const photo = known ? rosterPhoto(idt) : null;
    if (photo) {
      if (img.getAttribute("src") !== photo) img.setAttribute("src", photo);
      img.alt = `Ảnh ${idt.name}`;
      img.hidden = false;
      $("idInitials").hidden = true;
    } else {
      img.hidden = true;
      const ini = $("idInitials");
      ini.hidden = false;
      const html = known ? esc(initialsOf(idt.name)) : stranger ? icon("user-x") : icon("scan");
      if (ini._html !== html) {
        ini.innerHTML = html;
        ini._html = html;
      }
    }
  }

  function renderDriverPanel() {
    const bus = getSelectedBus();
    const key = effectiveDriverState(bus);
    const m = DRIVER_META[key];
    const d = bus.driver;

    $("driverStateHero").className = `state ${m.cls}`;
    const ic = $("driverStateEmoji");
    if (ic.dataset.icon !== m.icon) {
      ic.innerHTML = icon(m.icon);
      ic.dataset.icon = m.icon;
    }
    $("driverStateTitle").textContent = m.title;
    const sinceTxt = ALERT_STATES.includes(key) && d.since ? ` · từ ${timeVi(new Date(d.since))} (${formatAgo(Date.now() - d.since).replace(" trước", "")})` : "";
    $("driverStateSub").textContent = m.desc + sinceTxt;
    $("driverSourceTag").textContent =
      d.source === "serial" ? "Nguồn: camera AI qua ESP32"
        : d.source === "laptop" ? "Nguồn: AI trên laptop (gửi thẳng, chưa qua ESP32)"
        : d.source === "mqtt" ? "Nguồn: lệnh MQTT"
        : d.source === "web-demo" ? "Nguồn: mô phỏng trên web" : "Nguồn: chưa có";
    $("driverTabDot").className = `tab-dot ${m.cls}`;

    const live = ALERT_STATES.includes(key);
    $("mEar").textContent = live && d.ear != null ? d.ear.toFixed(3) : "--";
    $("mEarBar").style.width = live && d.ear != null ? `${Math.min(100, (d.ear / 0.35) * 100)}%` : "0%";
    $("mPerclos").textContent = live && d.perclos != null ? `${d.perclos.toFixed(1)} %` : "--";
    $("mPerclosBar").style.width = live && d.perclos != null ? `${Math.min(100, (d.perclos / 30) * 100)}%` : "0%";
    $("mPerclosBar").className = live && d.perclos >= 15 ? "warn" : "";
    $("mYawns").textContent = live && d.yawns != null ? `${d.yawns} lần` : "--";
    $("mClosed").textContent = live && d.eyesClosedMs != null ? (d.eyesClosedMs > 0 ? `${(d.eyesClosedMs / 1000).toFixed(1)} s` : "Mắt mở") : "--";

    renderIdentityCard(bus);
    const AI_LABELS = { alert: "Tỉnh táo", drowsy: "Nhắm mắt", yawning: "Ngáp" };
    const lbl = live && d.label ? d.label : null;
    $("aiLabel").className = `ai-label ${lbl || "none"}`;
    $("aiLabelText").textContent = lbl ? `${AI_LABELS[lbl] || lbl} (${lbl})` : "Chưa có dữ liệu";
    const conf = lbl && d.conf != null ? d.conf : null;
    $("aiConfBar").style.width = conf != null ? `${Math.round(conf * 100)}%` : "0%";
    $("aiConfText").textContent = `Nhãn từng khung hình (bỏ phiếu 10 khung) · độ tin cậy ${conf != null ? Math.round(conf * 100) + "%" : "--"}`;

    $("statSleepy").textContent = driverStats.sleepy;
    $("statAsleep").textContent = driverStats.asleep;
    $("statAwakePct").textContent = driverStats.knownMs > 10000 ? `${Math.round((driverStats.awakeMs / driverStats.knownMs) * 100)}%` : "--";

    const tl = $("driverTimeline");
    const tlHtml = timeline.length
      ? timeline
          .map((e) => `<li><span class="ev-dot ${e.cls}"></span><time>${e.time}</time><span>${esc(e.text)}${e.extra ? `<small>${esc(e.extra)}</small>` : ""}</span></li>`)
          .join("")
      : '<li class="empty">Chưa có sự kiện</li>';
    if (tl._html !== tlHtml) {
      tl.innerHTML = tlHtml;
      tl._html = tlHtml;
    }
  }

  // ---- Âm thanh + banner cảnh báo ----
  let audioCtx = null;
  let alarmTimer = null;
  let alertMuted = localStorage.getItem(MUTE_KEY) === "1";
  const baseTitle = document.title;

  function unlockAudio() {
    if (!audioCtx) {
      const Ctx = window.AudioContext || /** @type {any} */ (window).webkitAudioContext;
      if (Ctx) audioCtx = new Ctx();
    }
    if (audioCtx && audioCtx.state === "suspended") audioCtx.resume();
  }
  document.addEventListener("pointerdown", unlockAudio, { passive: true });

  function beep(freq = 2400, ms = 160) {
    if (!audioCtx || audioCtx.state !== "running") return;
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.type = "square";
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0.0001, audioCtx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.18, audioCtx.currentTime + 0.01);
    gain.gain.exponentialRampToValueAtTime(0.0001, audioCtx.currentTime + ms / 1000);
    osc.connect(gain).connect(audioCtx.destination);
    osc.start();
    osc.stop(audioCtx.currentTime + ms / 1000 + 0.02);
  }

  function updateAlertState() {
    const alarmBus = busStates.find((b) => effectiveDriverState(b) === "ASLEEP");
    const banner = $("alertBanner");
    if (alarmBus) {
      banner.classList.remove("hidden");
      $("alertBannerSub").textContent = `Xe ${alarmBus.plate} · Tuyến ${alarmBus.routeId} · Tài xế ${alarmBus.driverName}`;
      renderMuteBtn();
      if (!alarmTimer) {
        let n = 0;
        alarmTimer = setInterval(() => {
          if (!alertMuted) beep(n % 2 ? 2000 : 2600, 150);
          document.title = n % 2 ? "⚠ Tài xế ngủ gục" : baseTitle;
          n++;
        }, 300);
        if (navigator.vibrate && !alertMuted) navigator.vibrate([400, 150, 400, 150, 400]);
      }
    } else {
      banner.classList.add("hidden");
      if (alarmTimer) {
        clearInterval(alarmTimer);
        alarmTimer = null;
        document.title = baseTitle;
      }
    }
  }

  function renderMuteBtn() {
    $("btnAlertMute").innerHTML = alertMuted ? `${icon("bell")}Bật tiếng` : `${icon("bell-off")}Tắt tiếng`;
  }

  function sendDriverTest(state) {
    const bus = getSelectedBus();
    if (mqttClient && mqttClient.connected) {
      mqttClient.publish(`${config.topicPrefix}/alert/${bus.id}`, JSON.stringify({ s: state, source: "web" }));
      toast(state === "AWAKE" ? "Đã gửi lệnh tắt còi tới ESP32" : `Đã gửi lệnh "${DRIVER_META[state].title}" · còi trên xe kêu khoảng 5 giây`);
      return;
    }
    // Chưa có broker: mô phỏng trên giao diện để demo
    clearTimeout(localTestTimer);
    applyDriverUpdate(bus, { state, source: "web-demo", perclos: state === "SLEEPY" ? 18 : state === "ASLEEP" ? 32 : 4, ear: state === "ASLEEP" ? 0.09 : 0.27, yawns: state === "SLEEPY" ? 2 : 0, eyesClosedMs: state === "ASLEEP" ? 1800 : 0 });
    if (state !== "AWAKE") localTestTimer = setTimeout(() => applyDriverUpdate(bus, { state: "AWAKE", source: "web-demo", perclos: 4, ear: 0.27, yawns: 0, eyesClosedMs: 0 }), 5000);
    toast("Chưa kết nối máy chủ: chỉ mô phỏng trên giao diện");
  }

  // ==========================================================================
  // 10. MQTT (ESP32 -> broker -> web)
  // ==========================================================================
  let mqttClient = null;
  const mqttLogs = [];

  function appendMqttLog(text) {
    mqttLogs.unshift(`[${timeVi()}] ${text}`);
    if (mqttLogs.length > 10) mqttLogs.pop();
    const list = $("mqttLogList");
    list.innerHTML = "";
    mqttLogs.forEach((entry) => {
      const li = document.createElement("li");
      li.textContent = entry;
      list.appendChild(li);
    });
  }

  function setMqttUiState(stateKey, label) {
    const statusText = $("mqttConnStatus");
    statusText.textContent = label;
    statusText.className = "mqtt-status" + (stateKey === "ok" ? " ok" : stateKey === "err" ? " err" : "");
    $("mqttDot").className = "dot " + (stateKey === "ok" ? "ok" : stateKey === "err" ? "err" : stateKey === "connecting" ? "wait" : "");
    $("mqttBtnText").textContent =
      stateKey === "ok" ? "Đã kết nối" : stateKey === "connecting" ? "Đang kết nối…" : stateKey === "err" ? "Lỗi kết nối" : "Ngắt kết nối";
    const isConnected = stateKey === "ok";
    $("btnMqttDisconnect").disabled = !isConnected && stateKey !== "connecting";
    $("btnMqttTest").disabled = !isConnected;
    $("testHint").textContent = isConnected
      ? "Lệnh được gửi tới ESP32 qua MQTT. Nếu laptop đang chạy AI thì trạng thái thật sẽ ghi đè sau 0,5 giây."
      : "Khi chưa kết nối máy chủ, nút chỉ mô phỏng trên giao diện.";
  }

  function renderTopicList() {
    const p = config.topicPrefix;
    const id = BUS_FLEET[0].id;
    $("topicList").innerHTML = [
      ["telemetry", "ESP32 → web · vị trí mỗi 2 giây"],
      ["driver", "ESP32 → web · trạng thái tài xế"],
      ["status", "ESP32 → web · online/offline"],
      ["alert", "web → ESP32 · lệnh thử còi"],
    ]
      .map(([k, d]) => `<li><code>${esc(`${p}/${k}/${id}`)}</code><span>${d}</span></li>`)
      .join("");
  }

  function routeMqttMessage(topic, text, retained = false) {
    const prefix = config.topicPrefix + "/";
    if (!topic.startsWith(prefix)) return;
    const [kind, busId] = topic.slice(prefix.length).split("/");

    if (kind === "status") {
      const bus = findBus(busId);
      const online = text.trim().toLowerCase() === "online";
      bus.deviceOnline = online;
      appendMqttLog(`${busId}: thiết bị ${online ? "ONLINE" : "OFFLINE"}`);
      if (!online && bus.mode === "live") markBusLost(bus);
      updateHeaderStatus();
      renderDriverPanel();
      return;
    }
    if (kind === "alert") return; // lệnh do chính web gửi

    let data;
    try {
      data = JSON.parse(text);
    } catch {
      appendMqttLog(`Bỏ qua gói không phải JSON từ ${topic}`);
      return;
    }
    if (kind === "telemetry") handleTelemetry(busId || data.busId, data, topic);
    else if (kind === "driver") {
      const bus = findBus(busId || data.busId);
      // Gói driver mới (không phải gói retained cũ) chỉ có thể đến từ thiết bị đang chạy
      if (!retained && data.source !== "laptop") bus.deviceOnline = true;
      applyDriverUpdate(bus, data);
      appendMqttLog(`${bus.id}: tài xế ${data.state}${data.perclos != null ? ` · PERCLOS ${data.perclos}%` : ""}`);
    }
  }

  function handleTelemetry(busId, data, topic) {
    const lat = Number(data.lat ?? data.latitude);
    const lng = Number(data.lng ?? data.lon ?? data.longitude);
    if (!Number.isFinite(lat) || !Number.isFinite(lng)) {
      appendMqttLog(`Thiếu lat/lng hợp lệ từ ${topic}`);
      return;
    }
    const bus = findBus(String(busId || ""));
    const wasLive = bus.mode === "live";
    const nowPerf = performance.now();

    bus.mode = "live";
    bus.deviceOnline = true;
    bus.lastMsgAt = Date.now();
    bus.dwellSeconds = 0;
    if (simEnabled) {
      simEnabled = false; // có dữ liệu thật -> tắt mô phỏng
      toast("Đã nhận dữ liệu thật từ ESP32 · tắt chế độ demo");
    }

    // Di chuyển mượt từ vị trí đang hiển thị tới vị trí mới trong khoảng thời gian giữa 2 gói
    const fromLat = bus.displayLat ?? lat;
    const fromLng = bus.displayLng ?? lng;
    const interval = bus.lastPacketPerf ? Math.min(3000, nowPerf - bus.lastPacketPerf) : 0;
    bus.lastPacketPerf = nowPerf;
    if (!wasLive || haversineMeters(fromLat, fromLng, lat, lng) > 600 || interval < 200) {
      bus.anim = null;
      bus.displayLat = lat;
      bus.displayLng = lng;
    } else {
      bus.anim = { fromLat, fromLng, toLat: lat, toLng: lng, start: nowPerf, dur: interval };
    }

    const prevLat = bus.lat;
    const prevLng = bus.lng;
    bus.lat = lat;
    bus.lng = lng;
    const speed = Number(data.speed);
    if (Number.isFinite(speed)) {
      bus.speedKmh = Math.max(0, speed);
      bus.speedAvgKmh = bus.speedAvgKmh == null ? speed : bus.speedAvgKmh * 0.9 + speed * 0.1;
    }
    const heading = Number(data.heading);
    if (Number.isFinite(heading) && bus.speedKmh > 3) bus.headingDeg = ((heading % 360) + 360) % 360;
    else if (wasLive && haversineMeters(prevLat, prevLng, lat, lng) > 3) bus.headingDeg = calcBearing(prevLat, prevLng, lat, lng);

    bus.gps = {
      sats: Number.isFinite(Number(data.sats)) ? Number(data.sats) : null,
      hdop: Number.isFinite(Number(data.hdop)) ? Number(data.hdop) : null,
      rssi: Number.isFinite(Number(data.rssi)) ? Number(data.rssi) : null,
      source: data.source || "gps",
    };
    if (data.plate) bus.plate = String(data.plate);
    if (data.color) bus.colorName = String(data.color);
    if (data.driverName) bus.driverName = String(data.driverName);
    bus.customAddress = data.address ? String(data.address) : null;

    if (bus.route) {
      const proj = projectOnPolyline(bus.route._poly, lat, lng, wasLive ? bus.distAlong : null);
      if (data.direction === 1 || data.direction === -1) bus.direction = data.direction;
      else if (wasLive && Math.abs(proj.along - bus.distAlong) > 5) bus.direction = proj.along > bus.distAlong ? 1 : -1;
      bus.distAlong = proj.along;
      bus.offRouteMeters = proj.dist;
      computeStopsAndEta(bus);
    }

    bus.trail.push([lat, lng]);
    if (bus.trail.length > TRAIL_MAX_POINTS) bus.trail.shift();
    busTrails.get(bus.id)?.setLatLngs(bus.trail);

    if (data.driverState) applyDriverUpdate(bus, { state: data.driverState }, { fromTelemetry: true });

    appendMqttLog(`${bus.id} (${lat.toFixed(5)}, ${lng.toFixed(5)}) ${Math.round(bus.speedKmh)} km/h · ${bus.gps.source}${bus.gps.sats != null ? ` · ${bus.gps.sats} vệ tinh` : ""}`);
    refreshBusIcon(bus);
    updateHeaderStatus();
    if (bus.id === selectedBusId) renderSelectedDashboard();
    else selectBus(bus.id, followSelectedBus);
  }

  function markBusLost(bus) {
    bus.mode = "lost";
    bus.anim = null;
    bus.speedKmh = 0;
    refreshBusIcon(bus);
    updateAlertState();
    toast(`Mất tín hiệu từ xe ${bus.plate}`);
  }

  function connectMqttBroker() {
    if (typeof window.mqtt === "undefined") {
      setMqttUiState("err", "Không tải được thư viện MQTT.js (kiểm tra mạng)");
      return;
    }
    if (!config.brokerUrl) {
      setMqttUiState("err", "Chưa nhập WebSocket URL");
      return;
    }
    if (mqttClient) {
      const old = mqttClient;
      mqttClient = null;
      old.end(true);
    }
    setMqttUiState("connecting", `Đang kết nối ${config.brokerUrl}…`);
    const opts = {
      clientId: "danabus-web-" + Math.random().toString(16).slice(2, 10),
      clean: true,
      reconnectPeriod: 4000,
      connectTimeout: 10000,
    };
    if (config.username) opts.username = config.username;
    if (config.password) opts.password = config.password;

    const client = window.mqtt.connect(config.brokerUrl, opts);
    mqttClient = client;
    const topic = `${config.topicPrefix}/#`;

    client.on("connect", () => {
      setMqttUiState("ok", `Đã kết nối ${config.brokerUrl}`);
      client.subscribe(topic, (err) => appendMqttLog(err ? `Lỗi subscribe: ${err.message}` : `Đang lắng nghe ${topic}`));
    });
    client.on("reconnect", () => mqttClient === client && setMqttUiState("connecting", "Đang kết nối lại…"));
    client.on("message", (t, payload, packet) => routeMqttMessage(t, payload.toString(), !!packet?.retain));
    client.on("error", (err) => setMqttUiState("err", `Lỗi: ${err.message || "không xác định"}`));
    client.on("close", () => mqttClient === client && setMqttUiState("connecting", "Mất kết nối, đang thử lại…"));
  }

  function disconnectMqttBroker() {
    if (mqttClient) {
      const client = mqttClient;
      mqttClient = null;
      client.end(true);
    }
    setMqttUiState("idle", "Đã ngắt kết nối");
  }

  function publishTestMqttPacket() {
    if (!mqttClient || !mqttClient.connected) return;
    const id = BUS_FLEET[0].id;
    mqttClient.publish(
      `${config.topicPrefix}/telemetry/${id}`,
      JSON.stringify({
        busId: id, routeId: "05", lat: 16.06105, lng: 108.22385, speed: 38.5, heading: 92, source: "gps", sats: 9, hdop: 1.1,
        plate: "43B-028.45", color: "Vàng - Xanh DanaBus", driverName: "Nguyễn Văn Hùng", address: "Cầu Rồng (Bờ Tây), Hải Châu, Đà Nẵng",
      })
    );
  }

  function initMqttModal() {
    const modal = $("mqttModal");
    const fill = () => {
      $("mqttBrokerUrl").value = config.brokerUrl;
      $("mqttPrefix").value = config.topicPrefix;
      $("mqttUsername").value = config.username;
      $("mqttPassword").value = config.password;
      renderTopicList();
    };
    $("btnOpenMqtt").addEventListener("click", () => {
      fill();
      modal.classList.remove("hidden");
    });
    $("btnCloseMqtt").addEventListener("click", () => modal.classList.add("hidden"));
    modal.addEventListener("click", (e) => e.target === modal && modal.classList.add("hidden"));
    document.addEventListener("keydown", (e) => e.key === "Escape" && modal.classList.add("hidden"));
    document.querySelectorAll(".preset-btn").forEach((btn) =>
      btn.addEventListener("click", () => ($("mqttBrokerUrl").value = btn.dataset.url))
    );
    $("btnMqttConnect").addEventListener("click", () => {
      config = {
        brokerUrl: $("mqttBrokerUrl").value.trim(),
        topicPrefix: $("mqttPrefix").value.trim().replace(/\/+$/, "") || DEFAULT_CONFIG.topicPrefix,
        username: $("mqttUsername").value.trim(),
        password: $("mqttPassword").value,
      };
      localStorage.setItem(STORAGE_KEY, JSON.stringify(config));
      renderTopicList();
      connectMqttBroker();
    });
    $("btnMqttDisconnect").addEventListener("click", disconnectMqttBroker);
    $("btnMqttTest").addEventListener("click", publishTestMqttPacket);
  }

  // ==========================================================================
  // 11. CHỈ ĐƯỜNG NGƯỜI DÙNG -> TRẠM GẦN NHẤT
  // ==========================================================================
  const Nearby = (() => {
    const st = {
      active: false,
      manual: false,
      watchId: null,
      user: null,           // {lat,lng,acc,heading,at}
      pinnedStop: null,     // trạm người dùng tự chọn
      stop: null,
      walk: null,           // {poly, duration, distance, steps, fallback}
      lastRouteAt: 0,
      routeOrigin: null,
      requesting: false,
      layers: { user: null, acc: null, line: null, lineBg: null, stop: null },
      progressAlong: 0,
    };

    const MOD_VI = {
      left: "trái", right: "phải", "slight left": "chếch sang trái", "slight right": "chếch sang phải",
      "sharp left": "gắt sang trái", "sharp right": "gắt sang phải", straight: "thẳng", uturn: "quay đầu",
    };
    const roadName = (n) => (n ? n.replace(/^Đường\s+/i, "đường ").replace(/^Kiệt\s+/i, "kiệt ").replace(/^Hẻm\s+/i, "hẻm ") : "");

    function stepIcon(s) {
      const m = s.maneuver || {};
      if (m.type === "arrive") return "flag";
      if (m.type === "depart") return "nav";
      if (/roundabout|rotary/.test(m.type || "")) return "round";
      if (m.modifier === "uturn") return "uturn";
      if ((m.modifier || "").includes("left")) return "turn-left";
      if ((m.modifier || "").includes("right")) return "turn-right";
      return "straight";
    }

    function stepText(s, stopName) {
      const m = s.maneuver || {};
      const name = roadName(s.name);
      const onto = name ? ` vào ${name}` : "";
      const mod = MOD_VI[m.modifier] || "";
      switch (m.type) {
        case "depart":
          return `Xuất phát, đi về hướng ${bearingToVietnamese(m.bearing_after || 0)}${name ? ` trên ${name}` : ""}`;
        case "arrive":
          return `Đến trạm ${stopName}`;
        case "turn":
        case "end of road":
          if (m.modifier === "uturn") return `Quay đầu${onto}`;
          if (m.modifier === "straight") return `Đi thẳng${onto}`;
          return `${m.type === "end of road" ? "Đến cuối đường, rẽ" : "Rẽ"} ${mod}${onto}`;
        case "new name":
        case "continue":
          return name ? `Đi tiếp trên ${name}` : "Đi tiếp";
        case "roundabout":
        case "rotary":
        case "roundabout turn":
          return `Vào vòng xuyến, ra ở lối thứ ${m.exit || 1}${onto}`;
        case "exit roundabout":
        case "exit rotary":
          return `Ra khỏi vòng xuyến${onto}`;
        case "fork":
          return `Đi theo nhánh ${mod}${onto}`;
        case "merge":
          return `Nhập vào ${name || "đường chính"}`;
        default:
          return `Tiếp tục${onto}`;
      }
    }

    function allStops() {
      return routes.flatMap((r) => r._stops);
    }

    function candidates(user, n) {
      return allStops()
        .map((stop) => ({ stop, crow: haversineMeters(user.lat, user.lng, stop.lat, stop.lng) }))
        .sort((a, b) => a.crow - b.crow)
        .slice(0, n);
    }

    async function fetchWalk(user, stop) {
      const url = `${OSRM_FOOT_URL}/${user.lng.toFixed(6)},${user.lat.toFixed(6)};${stop.lng.toFixed(6)},${stop.lat.toFixed(6)}?overview=full&geometries=geojson&steps=true`;
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 8000);
      try {
        const res = await fetch(url, { signal: ctrl.signal });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        const r = data.routes && data.routes[0];
        if (!r) throw new Error(data.code || "no route");
        const coords = r.geometry.coordinates.map(([lng, lat]) => [lat, lng]);
        let acc = 0;
        const steps = (r.legs[0]?.steps || []).map((s) => {
          const item = { text: stepText(s, stop.name), icon: stepIcon(s), distance: s.distance, start: acc, type: s.maneuver?.type };
          acc += s.distance;
          return item;
        });
        return { stop, poly: buildPolyline([[user.lat, user.lng], ...coords, [stop.lat, stop.lng]]), distance: r.distance, duration: r.duration, steps, fallback: false };
      } finally {
        clearTimeout(timer);
      }
    }

    function straightLine(user, stop) {
      const distance = haversineMeters(user.lat, user.lng, stop.lat, stop.lng) * 1.3;
      return {
        stop,
        poly: buildPolyline([[user.lat, user.lng], [stop.lat, stop.lng]]),
        distance,
        duration: distance / WALK_SPEED_MS,
        steps: [{ text: `Đi về hướng ${bearingToVietnamese(calcBearing(user.lat, user.lng, stop.lat, stop.lng))} tới trạm ${stop.name}`, icon: "nav", distance, start: 0 }],
        fallback: true,
      };
    }

    async function computeRoute() {
      if (st.requesting || !st.user) return;
      st.requesting = true;
      setStatus("Đang tìm đường…");
      const user = { ...st.user };
      const cands = st.pinnedStop ? [{ stop: st.pinnedStop }] : candidates(user, 3);
      const results = await Promise.all(cands.map((c) => fetchWalk(user, c.stop).catch(() => null)));
      const ok = results.filter(Boolean);
      let best = ok.sort((a, b) => a.duration - b.duration)[0];
      if (!best) {
        best = straightLine(user, cands[0].stop);
        toast("Không lấy được đường đi bộ chi tiết, tạm hiển thị đường thẳng");
      }
      const firstTime = !st.walk;
      const stopChanged = st.stop !== best.stop;
      st.walk = best;
      st.stop = best.stop;
      st.lastRouteAt = Date.now();
      st.routeOrigin = user;
      st.progressAlong = 0;
      st.requesting = false;
      drawRoute();
      if (firstTime || stopChanged) fitAll();
      render();
    }

    function drawRoute() {
      const L_ = st.layers;
      if (!L_.lineBg) {
        L_.lineBg = L.polyline([], { color: "#2f6fec", weight: 9, opacity: 0.18, lineCap: "round", lineJoin: "round" }).addTo(map);
        L_.line = L.polyline([], { color: "#2f6fec", weight: 6, opacity: 1, dashArray: "0.1 11", lineCap: "round" }).addTo(map);
      }
      L_.lineBg.setLatLngs(st.walk.poly.latlngs);
      updateRemainingLine();
      const stopIcon = L.divIcon({ className: "", html: `<div class="target-stop">${icon("stop")}</div>`, iconSize: [40, 40], iconAnchor: [20, 20] });
      if (!L_.stop) L_.stop = L.marker([st.stop.lat, st.stop.lng], { icon: stopIcon, zIndexOffset: 900 }).addTo(map);
      else L_.stop.setLatLng([st.stop.lat, st.stop.lng]);
      L_.stop.bindTooltip(st.stop.name, { direction: "top", offset: [0, -16] });
    }

    function updateRemainingLine() {
      if (!st.walk || !st.layers.line) return;
      const poly = st.walk.poly;
      const start = pointAlong(poly, st.progressAlong);
      st.layers.line.setLatLngs([[start.lat, start.lng], ...poly.latlngs.slice(start.hi)]);
    }

    function fitAll() {
      if (!st.user || !st.stop) return;
      setFollow(false);
      const pts = [[st.user.lat, st.user.lng], [st.stop.lat, st.stop.lng], ...(st.walk ? st.walk.poly.latlngs : [])];
      map.fitBounds(L.latLngBounds(pts), { padding: [60, 60], maxZoom: 17 });
    }

    function updateUserLayers() {
      const u = st.user;
      const L_ = st.layers;
      const html = `<div class="user-dot ${st.manual ? "manual" : ""}">${u.heading != null ? `<div class="user-heading" style="transform:rotate(${u.heading}deg)"></div>` : ""}</div>`;
      const userIcon = L.divIcon({ className: "", html, iconSize: [22, 22], iconAnchor: [11, 11] });
      if (!L_.user) {
        L_.user = L.marker([u.lat, u.lng], { icon: userIcon, zIndexOffset: 1200, draggable: st.manual }).addTo(map);
        L_.user.on("dragend", () => {
          const p = L_.user.getLatLng();
          setManualPosition(p.lat, p.lng);
        });
      } else {
        L_.user.setLatLng([u.lat, u.lng]);
        L_.user.setIcon(userIcon);
        if (st.manual) L_.user.dragging?.enable();
        else L_.user.dragging?.disable();
      }
      if (!st.manual && u.acc) {
        if (!L_.acc) L_.acc = L.circle([u.lat, u.lng], { radius: u.acc, color: "#3b82f6", weight: 1, fillOpacity: 0.12 }).addTo(map);
        else L_.acc.setLatLng([u.lat, u.lng]).setRadius(u.acc);
      } else if (L_.acc) {
        map.removeLayer(L_.acc);
        L_.acc = null;
      }
    }

    function onNewPosition() {
      updateUserLayers();
      const u = st.user;
      if (!st.walk) {
        computeRoute();
        return;
      }
      const proj = projectOnPolyline(st.walk.poly, u.lat, u.lng, st.progressAlong);
      const offRoute = proj.dist > Math.max(40, (u.acc || 0) * 0.8);
      const moved = st.routeOrigin ? haversineMeters(st.routeOrigin.lat, st.routeOrigin.lng, u.lat, u.lng) : 0;
      const canRequest = Date.now() - st.lastRouteAt > 10000;
      if ((offRoute || (!st.pinnedStop && moved > 150)) && canRequest) {
        computeRoute();
        return;
      }
      if (!offRoute) st.progressAlong = Math.max(st.progressAlong, proj.along);
      updateRemainingLine();
      render();
    }

    function setManualPosition(lat, lng) {
      st.manual = true;
      st.user = { lat, lng, acc: null, heading: null, at: Date.now() };
      st.active = true;
      st.walk = null;
      showActiveUi();
      onNewPosition();
    }

    function start() {
      showTab("nearby");
      if (!window.isSecureContext) {
        showError("Trình duyệt chỉ cho phép lấy vị trí trên HTTPS hoặc localhost. Hãy mở trang qua link GitHub Pages, hoặc bấm “Chọn trên bản đồ”.");
        return;
      }
      if (!navigator.geolocation) {
        showError("Trình duyệt này không hỗ trợ định vị. Hãy bấm “Chọn trên bản đồ”.");
        return;
      }
      stopWatch();
      st.manual = false;
      st.active = true;
      st.walk = null;
      setStatus("Đang lấy vị trí…");
      hideError();
      let first = true;
      st.watchId = navigator.geolocation.watchPosition(
        (pos) => {
          const c = pos.coords;
          const user = { lat: c.latitude, lng: c.longitude, acc: c.accuracy, heading: Number.isFinite(c.heading) && c.speed > 0.5 ? c.heading : null, at: Date.now() };
          const kmFromCenter = haversineMeters(user.lat, user.lng, DANANG_CENTER[0], DANANG_CENTER[1]) / 1000;
          if (first && kmFromCenter > MAX_DISTANCE_FROM_DANANG_KM) {
            stopWatch();
            st.active = false;
            showError(`Bạn đang ở cách Đà Nẵng khoảng ${Math.round(kmFromCenter)} km nên không có trạm tuyến 05 để đi bộ tới. Bấm “Chọn trên bản đồ” để thử với một vị trí ở Đà Nẵng.`);
            return;
          }
          if (!first && st.user && !user.heading && haversineMeters(st.user.lat, st.user.lng, user.lat, user.lng) > 4) {
            user.heading = calcBearing(st.user.lat, st.user.lng, user.lat, user.lng);
          }
          first = false;
          st.user = user;
          showActiveUi();
          onNewPosition();
        },
        (err) => {
          const msg =
            err.code === 1
              ? "Bạn đã từ chối quyền vị trí. Mở lại: iPhone → Cài đặt › Quyền riêng tư › Dịch vụ định vị › Safari › Khi dùng ứng dụng. Android/Chrome → bấm biểu tượng ổ khóa cạnh địa chỉ web › Quyền › Vị trí › Cho phép. Sau đó tải lại trang."
              : err.code === 3
                ? "Lấy vị trí quá lâu. Hãy ra chỗ thoáng hoặc bật GPS/Wi-Fi rồi thử lại."
                : "Không xác định được vị trí. Hãy bật dịch vụ định vị của thiết bị rồi thử lại.";
          if (!st.user) {
            st.active = false;
            showError(msg);
          } else {
            toast(msg);
          }
        },
        { enableHighAccuracy: true, maximumAge: 3000, timeout: 20000 }
      );
    }

    function pickOnMap() {
      showTab("nearby");
      stopWatch();
      hideError();
      toast("Chạm vào bản đồ để chọn vị trí của bạn");
      collapseSheetOnMobile();
      map.getContainer().classList.add("picking");
      map.once("click", (e) => {
        map.getContainer().classList.remove("picking");
        setManualPosition(e.latlng.lat, e.latlng.lng);
        expandSheetOnMobile();
      });
    }

    function routeToStop(stop) {
      st.pinnedStop = stop;
      if (st.user) {
        st.walk = null;
        computeRoute();
        showTab("nearby");
      } else {
        toast(`Đã chọn trạm ${stop.name}. Hãy bật vị trí hoặc chọn vị trí trên bản đồ.`);
        start();
      }
    }

    function stopWatch() {
      if (st.watchId != null) navigator.geolocation.clearWatch(st.watchId);
      st.watchId = null;
    }

    function stopAll() {
      stopWatch();
      Object.keys(st.layers).forEach((k) => {
        if (st.layers[k]) map.removeLayer(st.layers[k]);
        st.layers[k] = null;
      });
      Object.assign(st, { active: false, manual: false, user: null, pinnedStop: null, stop: null, walk: null, progressAlong: 0 });
      $("nearbyIdle").classList.remove("hidden");
      $("nearbyActive").classList.add("hidden");
      $("nbOtherStops").innerHTML = '<li class="empty">Bật định vị để xem danh sách</li>';
      setStatus("Chưa bật");
      $("btnFindStop").classList.remove("active");
    }

    function showActiveUi() {
      $("nearbyIdle").classList.add("hidden");
      $("nearbyActive").classList.remove("hidden");
      $("btnFindStop").classList.add("active");
    }

    function setStatus(text) {
      $("nearbyStatus").textContent = text;
    }

    function showError(msg) {
      const el = $("nearbyError");
      el.textContent = msg;
      el.classList.remove("hidden");
      $("nearbyIdle").classList.remove("hidden");
      $("nearbyActive").classList.add("hidden");
      setStatus("Cần xử lý");
    }
    const hideError = () => $("nearbyError").classList.add("hidden");

    /** Xe sớm nhất sẽ tới trạm */
    function bestBusEta(stop) {
      let best = null;
      busStates.forEach((bus) => {
        if (bus.mode === "lost" || (bus.mode === "sim" && !simEnabled)) return;
        const eta = etaBusToStop(bus, stop);
        if (eta && (!best || eta.seconds < best.eta.seconds)) best = { bus, eta };
      });
      return best;
    }

    function render() {
      if (!st.active || !st.user) return;
      const u = st.user;
      $("nbAccuracy").textContent = st.manual
        ? "Vị trí chọn thủ công · kéo ghim tím để đổi"
        : `${u.acc ? `GPS ±${Math.round(u.acc)} m` : "GPS"} · ${formatAgo(Date.now() - u.at)}`;

      // Danh sách trạm khác
      const others = candidates(u, 5);
      $("nbOtherStops").innerHTML = others
        .map(
          (c) =>
            `<li data-stop="${esc(c.stop.routeId)}:${c.stop.idx}" class="${st.stop === c.stop ? "current" : ""}"><span>${esc(c.stop.name)}</span><span class="d">${formatDistance(c.crow)}</span>${icon("chev")}</li>`
        )
        .join("");

      if (!st.walk) return;
      setStatus(st.walk.fallback ? "Đường ước lượng" : "Đang dẫn đường");
      const stop = st.stop;
      const remaining = Math.max(0, st.walk.poly.total - st.progressAlong);
      const ratio = st.walk.poly.total > 0 ? remaining / st.walk.poly.total : 0;
      const walkSec = Math.round(st.walk.duration * ratio);
      const arrived = remaining < 20 || haversineMeters(u.lat, u.lng, stop.lat, stop.lng) < 20;

      $("nbStopName").textContent = stop.name;
      $("nbStopStreet").textContent = `Tuyến ${stop.routeId} · ${stop.street}`;
      $("nbWalkTime").textContent = arrived ? "Đã tới" : formatDurationVi(walkSec, true);
      $("nbWalkDist").textContent = arrived ? "Bạn đang ở trạm" : formatDistance(remaining);

      const be = bestBusEta(stop);
      const verdict = $("nbVerdict");
      if (!be) {
        $("nbBusEta").textContent = "--";
        $("nbBusSub").textContent = "Không có xe trực tuyến";
        verdict.className = "verdict neutral";
        verdict.textContent = "Chưa có dữ liệu xe đang chạy trên tuyến này.";
      } else {
        const etaSec = be.eta.seconds;
        $("nbBusEta").textContent = etaSec < 30 ? "Sắp tới" : formatDurationVi(etaSec, true);
        $("nbBusSub").textContent = `Xe ${be.bus.plate} · cách ${formatDistance(be.eta.meters)}${be.bus.mode === "sim" ? " · mô phỏng" : ""}`;
        const margin = etaSec - (arrived ? 0 : walkSec);
        if (arrived) {
          verdict.className = "verdict ok";
          verdict.textContent = `Bạn đã ở trạm. Xe ${be.bus.plate} tới sau khoảng ${formatDurationVi(etaSec, true)}.`;
        } else if (margin >= 120) {
          verdict.className = "verdict ok";
          verdict.textContent = `Kịp xe: bạn tới trạm trước xe khoảng ${formatDurationVi(margin, true)}. Cứ đi bình thường.`;
        } else if (margin >= 0) {
          verdict.className = "verdict warn";
          verdict.textContent = `Nên đi nhanh: chỉ dư khoảng ${formatDurationVi(Math.max(margin, 1), true)} trước khi xe tới.`;
        } else {
          verdict.className = "verdict bad";
          verdict.textContent = `Có thể lỡ chuyến: xe tới trạm trước bạn khoảng ${formatDurationVi(-margin, true)}. Hãy đợi lượt sau hoặc chọn trạm khác.`;
        }
      }

      // Chỉ dẫn từng bước, đánh dấu bước hiện tại
      const steps = st.walk.steps;
      let cur = 0;
      steps.forEach((s, i) => {
        if (s.start <= st.progressAlong + 5) cur = i;
      });
      const stepsHtml = steps
        .map(
          (s, i) =>
            `<li class="${i < cur ? "done" : i === cur ? "current" : ""}"><span class="st-ic">${icon(s.icon || "straight")}</span><span>${esc(s.text)}</span><small>${s.distance > 0 && s.type !== "arrive" ? formatDistance(s.distance) : ""}</small></li>`
        )
        .join("");
      const stepsEl = $("nbSteps");
      if (stepsEl._html !== stepsHtml) {
        stepsEl.innerHTML = stepsHtml;
        stepsEl._html = stepsHtml;
      }
    }

    function init() {
      $("btnFindStop").addEventListener("click", () => {
        if (st.active) {
          showTab("nearby");
          fitAll();
          expandSheetOnMobile();
        } else start();
      });
      $("btnNearbyStart").addEventListener("click", start);
      $("btnNearbyPick").addEventListener("click", pickOnMap);
      $("btnNearbyStop").addEventListener("click", stopAll);
      $("btnNearbyRecenter").addEventListener("click", fitAll);
      $("nbOtherStops").addEventListener("click", (e) => {
        const li = e.target.closest("[data-stop]");
        if (!li) return;
        const [rid, idx] = li.dataset.stop.split(":");
        const stop = routeMap.get(rid)?._stops[Number(idx)];
        if (stop) routeToStop(stop);
      });
    }

    return { init, render, routeToStop, get active() { return st.active; } };
  })();

  // ==========================================================================
  // 12. GIAO DIỆN: TAB, BOTTOM SHEET, TOAST, ĐIỀU KHIỂN
  // ==========================================================================
  const isMobile = () => window.matchMedia("(max-width: 760px)").matches;

  function showTab(name) {
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.dataset.panel === name));
    if (name === "driver") renderDriverPanel();
    if (name === "nearby") Nearby.render();
  }

  function expandSheetOnMobile() {
    if (isMobile()) $("sidePanel").classList.add("expanded");
    setTimeout(() => map.invalidateSize(), 320);
  }
  function collapseSheetOnMobile() {
    if (isMobile()) $("sidePanel").classList.remove("expanded");
    setTimeout(() => map.invalidateSize(), 320);
  }

  function initSheet() {
    const panel = $("sidePanel");
    const handle = $("sheetHandle");
    let startY = 0;
    let startH = 0;
    let dragging = false;
    let moved = 0;

    handle.addEventListener("pointerdown", (e) => {
      if (!isMobile()) return;
      dragging = true;
      moved = 0;
      startY = e.clientY;
      startH = panel.getBoundingClientRect().height;
      panel.classList.add("dragging");
      handle.setPointerCapture(e.pointerId);
    });
    handle.addEventListener("pointermove", (e) => {
      if (!dragging) return;
      const dy = startY - e.clientY;
      moved = Math.max(moved, Math.abs(dy));
      const h = Math.max(window.innerHeight * 0.2, Math.min(window.innerHeight * 0.9, startH + dy));
      panel.style.height = `${h}px`;
    });
    const end = () => {
      if (!dragging) return;
      dragging = false;
      panel.classList.remove("dragging");
      const h = panel.getBoundingClientRect().height;
      panel.style.height = "";
      if (moved < 6) panel.classList.toggle("expanded");
      else panel.classList.toggle("expanded", h > window.innerHeight * 0.55);
      setTimeout(() => map.invalidateSize(), 320);
    };
    handle.addEventListener("pointerup", end);
    handle.addEventListener("pointercancel", end);
    handle.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        panel.classList.toggle("expanded");
      }
    });
  }

  let toastTimer = null;
  function toast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 3800);
  }

  function setFollow(on) {
    followSelectedBus = on;
    const btn = $("btnFollowBus");
    btn.classList.toggle("active", on);
    btn.innerHTML = `${icon("nav")}<span>${on ? "Bám theo xe" : "Xem tự do"}</span>`;
    if (on) {
      const b = getSelectedBus();
      map.panTo([b.displayLat ?? b.lat, b.displayLng ?? b.lng], { animate: true });
    }
  }

  function initControls() {
    document.querySelectorAll(".tab").forEach((t) =>
      t.addEventListener("click", () => {
        showTab(t.dataset.tab);
        expandSheetOnMobile();
      })
    );

    document.querySelectorAll(".map-style-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const style = btn.dataset.style;
        if (style === currentTileKey) return;
        map.removeLayer(TILE_LAYERS[currentTileKey]);
        TILE_LAYERS[style].addTo(map);
        currentTileKey = style;
        document.querySelectorAll(".map-style-btn").forEach((b) => b.classList.toggle("active", b === btn));
      });
    });

    $("btnFollowBus").addEventListener("click", () => setFollow(!followSelectedBus));
    map.on("dragstart", () => followSelectedBus && setFollow(false));

    $("btnToggleSim").addEventListener("click", () => {
      simEnabled = !simEnabled;
      if (simEnabled) {
        busStates.forEach((b) => {
          if (b.mode === "lost") {
            b.mode = "sim";
            b.trail = [];
            busTrails.get(b.id)?.setLatLngs([]);
            refreshBusIcon(b);
          }
        });
      }
      updateHeaderStatus();
      renderSelectedDashboard();
    });
    $("simSpeed").addEventListener("change", (e) => (simMultiplier = Number(e.target.value) || 1));

    document.querySelectorAll("[data-test]").forEach((btn) => btn.addEventListener("click", () => sendDriverTest(btn.dataset.test)));
    $("btnAlertMute").addEventListener("click", () => {
      alertMuted = !alertMuted;
      localStorage.setItem(MUTE_KEY, alertMuted ? "1" : "0");
      renderMuteBtn();
      if (!alertMuted) unlockAudio();
    });

    window.addEventListener("resize", () => map.invalidateSize());
  }

  // ==========================================================================
  // 13. KHỞI CHẠY + VÒNG LẶP
  // ==========================================================================
  renderRoutesAndStops();
  busStates.forEach((s) => updateBusSimulation(s, 0, 0));
  createBusMarkers();
  initControls();
  initSheet();
  initMqttModal();
  Nearby.init();
  renderTopicList();
  renderMuteBtn();
  selectBus(selectedBusId, true);
  updateHeaderStatus();
  renderDriverPanel();
  connectMqttBroker();

  // Mỗi giây: đồng hồ, phát hiện mất tín hiệu, thống kê, "cập nhật x giây trước"
  setInterval(() => {
    $("liveClock").textContent = timeVi();
    const now = Date.now();
    busStates.forEach((bus) => {
      if (bus.mode === "live" && now - bus.lastMsgAt > OFFLINE_AFTER_MS) markBusLost(bus);
      const ds = effectiveDriverState(bus);
      if (bus.id === selectedBusId && ALERT_STATES.includes(ds)) {
        driverStats.knownMs += 1000;
        if (ds === "AWAKE") driverStats.awakeMs += 1000;
      }
    });
    const bus = getSelectedBus();
    $("gpsAge").textContent = bus.lastMsgAt ? formatAgo(now - bus.lastMsgAt).replace(" trước", "") : "--";
    $("gpsAge").className = !bus.lastMsgAt ? "" : now - bus.lastMsgAt < 5000 ? "good" : now - bus.lastMsgAt < OFFLINE_AFTER_MS ? "warn" : "bad";
    updateHeaderStatus();
    renderDriverPanel();
    updateAlertState();
    if (Nearby.active) Nearby.render();
  }, 1000);
  $("liveClock").textContent = timeVi();

  let lastFrame = performance.now();
  let uiTick = 0;
  function tick(now) {
    const realDt = Math.min(0.25, (now - lastFrame) / 1000);
    lastFrame = now;

    busStates.forEach((bus) => {
      if (bus.mode === "sim" && simEnabled) {
        updateBusSimulation(bus, realDt * simMultiplier, now / 1000);
      } else if (bus.mode === "live" && bus.anim) {
        const a = bus.anim;
        const t = Math.min(1, (now - a.start) / a.dur);
        bus.displayLat = a.fromLat + (a.toLat - a.fromLat) * t;
        bus.displayLng = a.fromLng + (a.toLng - a.fromLng) * t;
        if (t >= 1) bus.anim = null;
      }
      const marker = busMarkers.get(bus.id);
      if (marker && bus.displayLat != null) {
        marker.setLatLng([bus.displayLat, bus.displayLng]);
        const dir = marker.getElement()?.querySelector(".bm-dir");
        if (dir) dir.style.transform = `rotate(${Math.round(bus.headingDeg)}deg)`;
      }
    });

    if (followSelectedBus) {
      const b = getSelectedBus();
      if (b.displayLat != null) map.panTo([b.displayLat, b.displayLng], { animate: false });
    }

    uiTick += realDt;
    if (uiTick >= 0.25) {
      uiTick = 0;
      renderSelectedDashboard();
    }
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
})();
