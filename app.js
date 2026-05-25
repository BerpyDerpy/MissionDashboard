

const TEAM_ID = "ARKA";

const STATES = ["BOOT", "READY", "LAUNCH", "ASCENT", "APOGEE", "CANSAT_DEPLOY", "DESCENT", "LANDED"];

// Display labels for states (used in state pills + sim buttons)
const STATE_LABELS = {
  BOOT: "BOOT",
  READY: "READY",
  LAUNCH: "LAUNCH",
  ASCENT: "ASCENT",
  APOGEE: "APOGEE",
  CANSAT_DEPLOY: "CANSAT DEPLOY",
  DESCENT: "DESCENT",
  LANDED: "LANDED",
};

const WARN_LABELS = {
  GPS_DROPOUT:       "GPS DROPOUT · NO FIX",
  LOW_BATTERY:       "LOW BATTERY · BUS < 6.8V",
  ABNORMAL_ACCEL:    "ABNORMAL ACCELERATION",
  TELEMETRY_TIMEOUT: "TELEMETRY TIMEOUT · 1.2s",
  BARO_SPIKE:        "BAROMETRIC SPIKE",
};

const PAD_LAT = 17.39000;
const PAD_LON = 78.31000;

// ============== STATE ==============
const state = {
  packet: 0,
  startedAt: Date.now(),
  metBase: 0,           // seconds since launch
  launchedAt: null,

  // telemetry
  altitude: 0,
  pressure: 1013.25,
  temp: 25.0,
  voltage: 7.40,
  lat: PAD_LAT,
  lon: PAD_LON,
  gpsAlt: 0,
  roll: 0, pitch: 0, yaw: 0,
  velocity: 0,
  prevAltitude: 0,
  prevVelocity: 0,
  accel: 0,                 // m/s² (filtered, includes 1g static when stationary)
  peakAccel: 0,             // peak |g|

  apogee: 0,
  peakVel: 0,

  missionState: "BOOT",
  prevMissionState: null,

  // history buffers
  altHist: [],
  velHist: [],
  accelHist: [],
  voltHist: [],
  pathPoints: [],

  // warnings
  warnings: new Set(),

  // packets
  packetsReceived: 0,
  packetsDropped: 0,

  // simulation
  autoFlight: false,
  autoT: 0,             // seconds into auto flight
  manualOverride: { alt: false, roll: false, pitch: false, yaw: false, volt: false, temp: false },

  rssi: -58,
  rateHz: 10.0,
};

// ============== DOM ==============
const $ = (id) => document.getElementById(id);

// ============== STATE TRACK ==============
function buildStateTrack() {
  const track = $("stateTrack");
  track.innerHTML = "";
  STATES.forEach((s, i) => {
    const pill = document.createElement("div");
    pill.className = "state-pill";
    pill.dataset.state = s;
    pill.textContent = STATE_LABELS[s] || s;
    track.appendChild(pill);
    if (i < STATES.length - 1) {
      const arr = document.createElement("span");
      arr.className = "state-arrow";
      arr.textContent = "›";
      track.appendChild(arr);
    }
  });
  // build sim state buttons too
  const stateBtns = $("stateButtons");
  stateBtns.innerHTML = "";
  STATES.forEach((s) => {
    const b = document.createElement("button");
    b.className = "sim-btn small";
    b.textContent = STATE_LABELS[s] || s;
    b.dataset.state = s;
    b.addEventListener("click", () => setMissionState(s, /*manual*/true));
    stateBtns.appendChild(b);
  });
}

function refreshStateTrack() {
  const idx = STATES.indexOf(state.missionState);
  document.querySelectorAll(".state-pill").forEach((el) => {
    const i = STATES.indexOf(el.dataset.state);
    el.classList.toggle("done", i < idx);
    el.classList.toggle("active", i === idx);
  });
  document.querySelectorAll("#stateButtons .sim-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.state === state.missionState);
  });
}

function setMissionState(s, manual = false) {
  if (state.missionState === s) return;
  state.prevMissionState = state.missionState;
  state.missionState = s;
  refreshStateTrack();
  log("STATE", `MISSION STATE → ${STATE_LABELS[s] || s}`);

  // side effects per state
  if (s === "LAUNCH") {
    state.launchedAt = Date.now();
    state.metBase = 0;
    $("rocketModel").classList.add("thrust");
    log("OK", "IGNITION CONFIRMED · LIFTOFF");
  } else if (s === "ASCENT") {
    $("rocketModel").classList.add("thrust");
  } else if (s === "APOGEE") {
    $("rocketModel").classList.remove("thrust");
    log("INFO", `APOGEE DETECTED · ${state.apogee.toFixed(1)} m AGL`);
  } else if (s === "CANSAT_DEPLOY") {
    log("OK", "CANSAT EJECTED · PAYLOAD SEPARATION CONFIRMED");
  } else if (s === "DESCENT") {
    log("INFO", "DROGUE DEPLOY · CHUTE NOMINAL");
  } else if (s === "LANDED") {
    log("OK", "TOUCHDOWN CONFIRMED · RECOVERY ARMED");
    $("rocketModel").classList.remove("thrust");
  } else if (s === "READY") {
    log("OK", "ALL SYSTEMS NOMINAL · ARMED FOR LAUNCH");
  } else if (s === "BOOT") {
    state.launchedAt = null;
  }
}

// CHECKLIST 
function initChecklist() {
  const items = document.querySelectorAll("#checklist li");
  items.forEach((li) => {
    li.addEventListener("click", () => {
      li.classList.toggle("checked");
      updateChecklistBadge();
    });
  });
  // pre-check first few to feel realistic
  ["power", "telemetry"].forEach(k => {
    const li = document.querySelector(`#checklist li[data-key="${k}"]`);
    if (li) li.classList.add("checked");
  });
  updateChecklistBadge();
}
function updateChecklistBadge() {
  const items = document.querySelectorAll("#checklist li");
  const checked = document.querySelectorAll("#checklist li.checked").length;
  $("checklistBadge").textContent = `${checked} / ${items.length}`;
}

// WARNINGS
function addWarning(key) {
  if (state.warnings.has(key)) return;
  state.warnings.add(key);
  log("WARN", WARN_LABELS[key] || key);
  refreshWarnings();
}
function removeWarning(key) {
  if (state.warnings.delete(key)) {
    refreshWarnings();
  }
}
function refreshWarnings() {
  const list = $("warnList");
  list.innerHTML = "";
  if (state.warnings.size === 0) {
    const li = document.createElement("li");
    li.className = "empty";
    li.textContent = "NOMINAL · NO ACTIVE WARNINGS";
    list.appendChild(li);
  } else {
    state.warnings.forEach((k) => {
      const li = document.createElement("li");
      li.textContent = `▲ ${WARN_LABELS[k] || k}`;
      list.appendChild(li);
    });
  }
  const badge = $("warnBadge");
  badge.textContent = state.warnings.size;
  badge.classList.toggle("active", state.warnings.size > 0);

  // subsystem dots
  setDot("ssGps", state.warnings.has("GPS_DROPOUT") ? "err" : "ok");
  setDot("ssPwr", state.warnings.has("LOW_BATTERY") ? "warn" : "ok");
  setDot("ssTlm", state.warnings.has("TELEMETRY_TIMEOUT") ? "err" : "ok");
  setDot("ssBaro", state.warnings.has("BARO_SPIKE") ? "warn" : "ok");
  setDot("ssImu", state.warnings.has("ABNORMAL_ACCEL") ? "warn" : "ok");

  // link indicator
  const linkOk = !state.warnings.has("TELEMETRY_TIMEOUT");
  setDot("linkDot", linkOk ? "ok" : "err");
  $("linkStatus").textContent = linkOk ? "LINK NOMINAL" : "LINK DEGRADED";
}
function setDot(id, kind) {
  const el = $(id);
  if (!el) return;
  el.classList.remove("ok", "warn", "err");
  el.classList.add(kind);
}

// CONSOLE / LOG 
function log(tag, msg) {
  const cb = $("consoleBody");
  const line = document.createElement("div");
  line.className = "log-line";
  const t = document.createElement("span"); t.className = "log-time";
  t.textContent = nowHHMMSS();
  const g = document.createElement("span"); g.className = `log-tag ${tag}`;
  g.textContent = tag;
  const m = document.createElement("span"); m.className = "log-msg";
  m.textContent = msg;
  line.append(t, g, m);
  cb.appendChild(line);
  // cap entries
  while (cb.childNodes.length > 250) cb.removeChild(cb.firstChild);
  cb.scrollTop = cb.scrollHeight;
}
function nowHHMMSS() {
  const d = new Date();
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}
function pad2(n) { return String(n).padStart(2, "0"); }

// AUTO FLIGHT PROFILE 
// Returns { altitude, vel, mState } based on autoT in seconds.
// Profile targets a ~1100m apogee.
function autoFlightProfile(t) {
  const BOOST_END = 3;           // motor burn end
  const APOGEE_T = 15;           // coast peak time
  const APOGEE_ALT = 1100;       // peak altitude (m)
  const APOGEE_HOLD = 1.0;       // float at apogee
  const CANSAT_T = APOGEE_T + APOGEE_HOLD;          // 16.0s
  const CANSAT_DUR = 2.0;        // ejection event window
  const DESCENT_START = CANSAT_T + CANSAT_DUR;      // 18.0s
  const LAND_T = 78;             // touchdown

  const BOOST_ALT = 400;         // altitude reached at end of boost (~400m)
  const BOOST_VPK = 220;         // peak velocity at burnout (~220 m/s)

  let altitude, vel, ms;

  if (t < 0) { altitude = 0; vel = 0; ms = "READY"; }
  else if (t < BOOST_END) {
    // Boost phase: accelerate quadratically up to BOOST_ALT/BOOST_VPK
    const f = t / BOOST_END;
    altitude = BOOST_ALT * f * f;
    vel = BOOST_VPK * f;
    ms = t < 0.6 ? "LAUNCH" : "ASCENT";
  } else if (t < APOGEE_T) {
    // Coast up — decelerating to apogee
    const tau = (t - BOOST_END) / (APOGEE_T - BOOST_END);
    altitude = BOOST_ALT + (APOGEE_ALT - BOOST_ALT) * (1 - Math.pow(1 - tau, 2));
    vel = BOOST_VPK * (1 - tau);
    ms = "ASCENT";
  } else if (t < CANSAT_T) {
    altitude = APOGEE_ALT;
    vel = 0;
    ms = "APOGEE";
  } else if (t < DESCENT_START) {
    // CanSat deployment -> slight altitude dip from ejection impulse
    const dt = t - CANSAT_T;
    altitude = APOGEE_ALT - 2 * dt;
    vel = -2 - 3 * dt;
    ms = "CANSAT_DEPLOY";
  } else if (t < LAND_T) {
    // Descent under chute (terminal ~ -12 m/s)
    const dt = t - DESCENT_START;
    altitude = Math.max(0, APOGEE_ALT - 8 - 12 * dt - 0.15 * dt * dt);
    vel = -12 - 0.15 * dt;
    ms = "DESCENT";
  } else {
    altitude = 0; vel = 0; ms = "LANDED";
  }

  // add a bit of noise
  altitude += (Math.random() - 0.5) * 0.6;
  return { altitude: Math.max(0, altitude), vel, ms };
}

// MAIN TICK (10 Hz) 
const TICK_MS = 100;
let lastTick = performance.now();

function tick() {
  const now = performance.now();
  const dt = (now - lastTick) / 1000;
  lastTick = now;

  state.packet += 1;
  state.packetsReceived += 1;

  // --- Auto-flight updates (drives altitude & state) ---
  if (state.autoFlight) {
    state.autoT += dt;
    const p = autoFlightProfile(state.autoT);
    if (!state.manualOverride.alt) state.altitude = p.altitude;
    state.velocity = p.vel;
    setMissionState(p.ms);

    // Auto orientation: a slow drift on ascent, a tumble on descent
    if (!state.manualOverride.roll && !state.manualOverride.pitch && !state.manualOverride.yaw) {
      if (state.missionState === "ASCENT") {
        state.pitch = Math.sin(state.autoT * 0.5) * 8;
        state.roll = Math.cos(state.autoT * 0.6) * 6;
        state.yaw = (state.yaw + 12 * dt) % 360;
      } else if (state.missionState === "DESCENT") {
        state.pitch = Math.sin(state.autoT * 1.5) * 25;
        state.roll = Math.cos(state.autoT * 1.7) * 30;
        state.yaw = (state.yaw + 40 * dt) % 360;
      } else if (state.missionState === "LANDED") {
        state.pitch = 75;
        state.roll = -25;
      }
    }
  } else {
    // Manual mode: derive velocity from altitude delta
    state.velocity = (state.altitude - state.prevAltitude) / Math.max(dt, 0.001);
  }
  state.prevAltitude = state.altitude;

  // --- Derived telemetry ---
  // Pressure ~ ISA approx for altitude AGL (assume pad at sea level)
  state.pressure = 1013.25 * Math.pow(1 - 2.25577e-5 * state.altitude, 5.25588);
  state.gpsAlt = Math.round(state.altitude);

  // Apogee tracking
  if (state.altitude > state.apogee) state.apogee = state.altitude;
  if (Math.abs(state.velocity) > state.peakVel) state.peakVel = Math.abs(state.velocity);

  // Acceleration (m/s²): derive from velocity delta, plus static 1g when on the pad / landed.
  // Low-pass filter for smoother trace.
  const rawAccel = (state.velocity - state.prevVelocity) / Math.max(dt, 0.001);
  state.accel = state.accel * 0.6 + rawAccel * 0.4;
  state.prevVelocity = state.velocity;
  // Total felt-g (vertical acceleration + 1g gravity when not in free-fall)
  const inFlight = (state.missionState === "LAUNCH" || state.missionState === "ASCENT" ||
                    state.missionState === "APOGEE" || state.missionState === "CANSAT_DEPLOY" ||
                    state.missionState === "DESCENT");
  const gForce = inFlight ? (state.accel / 9.81) : 1.0 + (Math.random() - 0.5) * 0.02;
  if (Math.abs(gForce) > state.peakAccel) state.peakAccel = Math.abs(gForce);

  // GPS drift: small lateral drift driven by velocity & wind
  if (!state.warnings.has("GPS_DROPOUT") && state.missionState !== "BOOT") {
    const driftScale = 0.0000015 * (state.altitude / 1500 + 0.2);
    state.lat += driftScale * Math.cos(state.packet * 0.04);
    state.lon += driftScale * Math.sin(state.packet * 0.04) + driftScale * 0.6;
  }

  // Battery sag with use
  if (!state.manualOverride.volt) {
    if (state.autoFlight && (state.missionState === "ASCENT" || state.missionState === "LAUNCH")) {
      state.voltage = Math.max(7.0, state.voltage - 0.0008);
    }
  }

  // Battery warning auto-trigger
  if (state.voltage < 6.8) addWarning("LOW_BATTERY");
  else if (state.voltage > 7.1) removeWarning("LOW_BATTERY");

  // --- History buffers (cap length ~600 = 60s at 10Hz) ---
  const MAX_HIST = 600;
  const tMet = getMETSeconds();
  state.altHist.push({ t: tMet, v: state.altitude });
  state.velHist.push({ t: tMet, v: state.velocity });
  state.accelHist.push({ t: tMet, v: gForce });
  state.voltHist.push({ t: tMet, v: state.voltage });
  if (state.altHist.length > MAX_HIST) state.altHist.shift();
  if (state.velHist.length > MAX_HIST) state.velHist.shift();
  if (state.accelHist.length > MAX_HIST) state.accelHist.shift();
  if (state.voltHist.length > MAX_HIST) state.voltHist.shift();

  // ground track point (only if moving)
  if (state.altitude > 1 && state.pathPoints.length < 400) {
    state.pathPoints.push({ lat: state.lat, lon: state.lon });
  }

  // Telemetry timeout simulation: small random packet drops
  if (Math.random() < 0.005 && !state.warnings.has("TELEMETRY_TIMEOUT")) {
    state.packetsDropped += 1;
  }

  // RSSI wander
  state.rssi = Math.round(-58 + Math.sin(state.packet * 0.02) * 5 - state.altitude * 0.002);

  render();
}

function getMETSeconds() {
  if (!state.launchedAt) return 0;
  return (Date.now() - state.launchedAt) / 1000;
}


function render() {
  // Big numbers
  $("bigAlt").textContent = state.altitude < 100
    ? state.altitude.toFixed(1)
    : Math.round(state.altitude).toLocaleString();
  $("apogeeLabel").textContent = `APOGEE ${state.apogee.toFixed(1)} m`;
  $("vspeedLabel").textContent = `V/S ${state.velocity >= 0 ? "+" : ""}${state.velocity.toFixed(1)} m/s`;

  $("tPressure").textContent = state.pressure.toFixed(2);
  $("tTemp").textContent = state.temp.toFixed(1);
  $("tVoltage").textContent = state.voltage.toFixed(2);
  $("tVel").textContent = state.velocity.toFixed(1);
  $("tLat").textContent = state.lat.toFixed(5);
  $("tLon").textContent = state.lon.toFixed(5);
  $("tGpsAlt").textContent = state.gpsAlt;
  $("tPackets").textContent = state.packetsReceived.toLocaleString();
  const lossPct = state.packetsReceived === 0 ? 0
    : (state.packetsDropped / (state.packetsReceived + state.packetsDropped)) * 100;
  $("tLoss").textContent = `${lossPct.toFixed(1)}%`;

  // Battery bar
  const battPct = clamp((state.voltage - 6.0) / (8.4 - 6.0), 0, 1);
  const bf = $("battBar");
  bf.style.width = (battPct * 100) + "%";
  bf.classList.toggle("low", state.voltage < 6.8);

  // Orientation readouts + rocket transform
  $("orRoll").textContent  = fmtAngle(state.roll);
  $("orPitch").textContent = fmtAngle(state.pitch);
  $("orYaw").textContent   = fmtAngle(state.yaw);
  const rocket = $("rocketModel");
  rocket.style.transform =
    `translate(-50%, -50%) rotateX(${-state.pitch}deg) rotateY(${state.yaw}deg) rotateZ(${state.roll}deg)`;

  // Clocks
  $("metClock").textContent = formatMET(getMETSeconds());
  const d = new Date();
  $("utcClock").textContent = `${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}:${pad2(d.getUTCSeconds())}Z`;

  // Footer
  $("rssi").textContent = `${state.rssi} dBm`;
  $("rateHz").textContent = `${state.rateHz.toFixed(1)} Hz`;
  $("footPkt").textContent = state.packet.toLocaleString();

  // Charts
  drawLineChart($("altChart"), state.altHist, { color: "#ff5a1f", fill: "rgba(255,90,31,0.15)", unit: "m" });
  drawLineChart($("velChart"), state.velHist, { color: "#6ec3ff", fill: "rgba(110,195,255,0.12)", unit: "m/s", zeroLine: true });
  drawLineChart($("accelChart"), state.accelHist, { color: "#facc15", fill: "rgba(250,204,21,0.12)", unit: "g", zeroLine: true });
  drawLineChart($("voltChart"), state.voltHist, { color: "#4ade80", fill: "rgba(74,222,128,0.10)", unit: "V", yMin: 6.0, yMax: 8.4 });

  $("altPeak").textContent = `PEAK ${state.apogee.toFixed(1)} m`;
  $("velPeak").textContent = `PEAK ${state.peakVel.toFixed(1)} m/s`;
  $("accelPeak").textContent = `PEAK ${state.peakAccel.toFixed(2)} g`;
  $("voltHint").textContent = `${state.voltage.toFixed(2)} V`;

  // Map
  updateMap();
}

function fmtAngle(a) {
  const sign = a >= 0 ? "+" : "";
  return `${sign}${a.toFixed(1)}°`;
}
function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }
function formatMET(s) {
  const sign = s < 0 ? "-" : "+";
  const a = Math.abs(s);
  const hh = Math.floor(a / 3600);
  const mm = Math.floor((a % 3600) / 60);
  const ss = Math.floor(a % 60);
  return `T${sign}${pad2(hh)}:${pad2(mm)}:${pad2(ss)}`;
}

// CANVAS CHART 
function drawLineChart(canvas, data, opts) {
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  const w = rect.width, h = rect.height;
  if (canvas.width !== w * dpr || canvas.height !== h * dpr) {
    canvas.width = w * dpr;
    canvas.height = h * dpr;
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  // background grid
  ctx.strokeStyle = "rgba(255,255,255,0.04)";
  ctx.lineWidth = 1;
  for (let i = 1; i < 4; i++) {
    const y = (h / 4) * i;
    ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
  }
  for (let i = 1; i < 6; i++) {
    const x = (w / 6) * i;
    ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, h); ctx.stroke();
  }

  if (data.length < 2) {
    ctx.fillStyle = "rgba(255,255,255,0.2)";
    ctx.font = "10px JetBrains Mono, monospace";
    ctx.fillText("AWAITING DATA…", 10, h / 2);
    return;
  }

  // y-bounds
  let yMin = opts.yMin, yMax = opts.yMax;
  if (yMin === undefined || yMax === undefined) {
    let mn = Infinity, mx = -Infinity;
    for (const p of data) { if (p.v < mn) mn = p.v; if (p.v > mx) mx = p.v; }
    if (mn === mx) { mn -= 1; mx += 1; }
    const pad = (mx - mn) * 0.15;
    yMin = yMin ?? (mn - pad);
    yMax = yMax ?? (mx + pad);
  }
  const xMin = data[0].t, xMax = data[data.length - 1].t;
  const xRange = Math.max(0.001, xMax - xMin);
  const yRange = Math.max(0.001, yMax - yMin);

  const padL = 36, padR = 8, padT = 8, padB = 16;
  const plotW = w - padL - padR, plotH = h - padT - padB;

  const x = (t) => padL + ((t - xMin) / xRange) * plotW;
  const y = (v) => padT + plotH - ((v - yMin) / yRange) * plotH;

  // zero line for velocity-style
  if (opts.zeroLine && yMin < 0 && yMax > 0) {
    ctx.strokeStyle = "rgba(255,255,255,0.15)";
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(padL, y(0)); ctx.lineTo(w - padR, y(0));
    ctx.stroke();
    ctx.setLineDash([]);
  }

  // fill
  ctx.beginPath();
  ctx.moveTo(x(data[0].t), y(data[0].v));
  for (const p of data) ctx.lineTo(x(p.t), y(p.v));
  ctx.lineTo(x(data[data.length - 1].t), y(yMin));
  ctx.lineTo(x(data[0].t), y(yMin));
  ctx.closePath();
  ctx.fillStyle = opts.fill;
  ctx.fill();

  // line
  ctx.beginPath();
  ctx.moveTo(x(data[0].t), y(data[0].v));
  for (const p of data) ctx.lineTo(x(p.t), y(p.v));
  ctx.strokeStyle = opts.color;
  ctx.lineWidth = 1.6;
  ctx.stroke();

  // current point
  const last = data[data.length - 1];
  ctx.fillStyle = opts.color;
  ctx.beginPath(); ctx.arc(x(last.t), y(last.v), 2.6, 0, Math.PI * 2); ctx.fill();
  ctx.strokeStyle = opts.color + "";
  ctx.lineWidth = 1;
  ctx.beginPath(); ctx.arc(x(last.t), y(last.v), 6, 0, Math.PI * 2); ctx.stroke();

  // y axis labels
  ctx.fillStyle = "rgba(255,255,255,0.4)";
  ctx.font = "9.5px JetBrains Mono, monospace";
  ctx.textAlign = "right";
  ctx.fillText(yMax.toFixed(yMax > 100 ? 0 : 1), padL - 4, padT + 8);
  ctx.fillText(yMin.toFixed(yMin > 100 ? 0 : 1), padL - 4, h - padB);
  ctx.textAlign = "left";
  ctx.fillText(opts.unit, 4, padT + 8);

  // x axis label (time)
  ctx.textAlign = "right";
  ctx.fillStyle = "rgba(255,255,255,0.3)";
  ctx.fillText(`${(xMax - xMin).toFixed(1)}s`, w - padR, h - 3);
}

// MAP 
function updateMap() {
  const mapEl = $("map");
  if (!mapEl) return;
  const rect = mapEl.getBoundingClientRect();
  // map: center on launchpad. scale: 1 deg ~ 111km. Use ±0.005° window = ~555m radius
  const range = 0.005;
  const project = (lat, lon) => {
    const nx = (lon - PAD_LON) / range;     // -1..1
    const ny = -(lat - PAD_LAT) / range;    // invert: north is up
    return {
      x: 50 + nx * 45,
      y: 75 + ny * 65,    // launch pad sits at 75% from top
    };
  };

  const pos = project(state.lat, state.lon);
  const mr = $("mapRocket");
  mr.style.left = `${clamp(pos.x, 2, 98)}%`;
  mr.style.top = `${clamp(pos.y, 2, 98)}%`;

  const poly = $("mapPath").querySelector("polyline");
  const pts = state.pathPoints.map(p => {
    const pr = project(p.lat, p.lon);
    return `${pr.x * rect.width / 100},${pr.y * rect.height / 100}`;
  }).join(" ");
  poly.setAttribute("points", pts);

  // distance from pad
  const dLat = (state.lat - PAD_LAT) * 111000;
  const dLon = (state.lon - PAD_LON) * 111000 * Math.cos(PAD_LAT * Math.PI / 180);
  const dist = Math.sqrt(dLat * dLat + dLon * dLon);
  $("trackDist").textContent = `${dist.toFixed(0)} m from pad`;
}

// SIM PANEL 
function initSimPanel() {
  const panel = $("simPanel");
  const open = () => { panel.classList.add("open"); panel.setAttribute("aria-hidden", "false"); };
  const close = () => { panel.classList.remove("open"); panel.setAttribute("aria-hidden", "true"); };
  const toggle = () => panel.classList.contains("open") ? close() : open();

  $("simToggleBtn").addEventListener("click", toggle);
  $("simCloseBtn").addEventListener("click", close);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") close();
    if (e.key === "s" || e.key === "S") {
      if (e.target.tagName === "INPUT") return;
      toggle();
    }
  });

  // Sliders
  bindSlider("altSlider", "altVal", (v) => {
    state.altitude = +v;
    state.manualOverride.alt = true;
    return `${v} m`;
  });
  bindSlider("rollSlider", "rollVal", (v) => {
    state.roll = +v; state.manualOverride.roll = true; return `${v}°`;
  });
  bindSlider("pitchSlider", "pitchVal", (v) => {
    state.pitch = +v; state.manualOverride.pitch = true; return `${v}°`;
  });
  bindSlider("yawSlider", "yawVal", (v) => {
    state.yaw = +v; state.manualOverride.yaw = true; return `${v}°`;
  });
  bindSlider("voltSlider", "voltVal", (v) => {
    state.voltage = v / 10; state.manualOverride.volt = true;
    return `${state.voltage.toFixed(2)} V`;
  });
  bindSlider("tempSlider", "tempVal", (v) => {
    state.temp = +v; state.manualOverride.temp = true;
    return `${v} °C`;
  });

  // Warning inject buttons
  document.querySelectorAll(".warn-buttons [data-warn]").forEach((b) => {
    b.addEventListener("click", () => {
      const k = b.dataset.warn;
      if (state.warnings.has(k)) removeWarning(k);
      else addWarning(k);
    });
  });
  $("clearWarnBtn").addEventListener("click", () => {
    state.warnings.forEach(k => removeWarning(k));
  });

  // Auto flight
  const autoBtn = $("autoFlightBtn");
  autoBtn.addEventListener("click", () => {
    state.autoFlight = !state.autoFlight;
    if (state.autoFlight) {
      // reset manual overrides so the profile drives
      state.manualOverride = { alt: false, roll: false, pitch: false, yaw: false, volt: false, temp: false };
      state.autoT = -1.5;          // small countdown
      state.apogee = 0; state.peakVel = 0; state.peakAccel = 0;
      state.prevVelocity = 0; state.accel = 0;
      state.altHist = []; state.velHist = []; state.accelHist = []; state.voltHist = [];
      state.pathPoints = [];
      setMissionState("READY");
      log("INFO", "AUTO FLIGHT ARMED · T-1.5s");
      autoBtn.textContent = "■ ABORT FLIGHT";
      autoBtn.classList.add("running");
    } else {
      log("INFO", "AUTO FLIGHT ABORTED");
      autoBtn.textContent = "▶ AUTO FLIGHT";
      autoBtn.classList.remove("running");
    }
  });

  // Reset
  $("resetBtn").addEventListener("click", () => {
    Object.assign(state, {
      packet: 0, altitude: 0, pressure: 1013.25, temp: 25.0, voltage: 7.40,
      lat: PAD_LAT, lon: PAD_LON, gpsAlt: 0,
      roll: 0, pitch: 0, yaw: 0, velocity: 0, prevAltitude: 0,
      prevVelocity: 0, accel: 0,
      apogee: 0, peakVel: 0, peakAccel: 0,
      altHist: [], velHist: [], accelHist: [], voltHist: [], pathPoints: [],
      packetsReceived: 0, packetsDropped: 0,
      autoFlight: false, autoT: 0,
      launchedAt: null,
      manualOverride: { alt: false, roll: false, pitch: false, yaw: false, volt: false, temp: false },
    });
    state.warnings.clear();
    refreshWarnings();
    setMissionState("BOOT");
    ["altSlider", "rollSlider", "pitchSlider", "yawSlider"].forEach(id => $(id).value = 0);
    $("voltSlider").value = 74;
    $("tempSlider").value = 25;
    $("altVal").textContent = "0 m";
    $("rollVal").textContent = "0°";
    $("pitchVal").textContent = "0°";
    $("yawVal").textContent = "0°";
    $("voltVal").textContent = "7.40 V";
    $("tempVal").textContent = "25 °C";
    $("autoFlightBtn").textContent = "▶ AUTO FLIGHT";
    $("autoFlightBtn").classList.remove("running");
    log("INFO", "DASHBOARD RESET · ALL TELEMETRY CLEARED");
  });
}

function bindSlider(id, valId, onChange) {
  const s = $(id);
  const v = $(valId);
  s.addEventListener("input", () => {
    v.textContent = onChange(s.value);
  });
}

// BOOT SEQUENCE 
function bootSequence() {
  const seq = [
    [0,    "INFO", `${TEAM_ID} GROUND STATION INITIALIZED`],
    [300,  "OK",   "SERIAL PORT /dev/ttyUSB0 · 57600 baud"],
    [700,  "INFO", "XBEE RECEIVER LINK ESTABLISHED"],
    [1100, "OK",   "TELEMETRY STREAM · 10 Hz NOMINAL"],
    [1400, "INFO", "BMP581 · MS5611 BAROMETERS CALIBRATED"],
    [1700, "INFO", "ICM20948 IMU CALIBRATED · BIAS WITHIN SPEC"],
    [2000, "INFO", "NEO-M9N · 9 SATELLITES · HDOP 0.8"],
    [2300, "OK",   "ALL SUBSYSTEMS NOMINAL"],
    [2700, "INFO", "AWAITING ARM COMMAND · PRESS [S] FOR SIM CONTROL"],
  ];
  seq.forEach(([delay, tag, msg]) => setTimeout(() => log(tag, msg), delay));
  setTimeout(() => setMissionState("READY"), 2400);
}

// ============== START ==============
function start() {
  buildStateTrack();
  initChecklist();
  refreshStateTrack();
  refreshWarnings();
  initSimPanel();
  bootSequence();
  setInterval(tick, TICK_MS);

  // initial render
  render();

  // Refresh map / charts on resize
  window.addEventListener("resize", render);
}

document.addEventListener("DOMContentLoaded", start);
