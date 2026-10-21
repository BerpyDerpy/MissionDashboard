/*
  Rendering only.

  This file makes no decisions. It does not work out whether telemetry is stale,
  what the mission state is, or whether a packet was valid. Python decided all of
  that and sent the answers. Everything here is painting.

  Charts are drawn on a canvas rather than with a library, because a ground
  station must work with no internet and no package install.
*/

// State names come from Python in every payload. Keeping a copy here is how a
// rename on the server quietly leaves the display showing the old name.
let STATES = [];

// A status is never colour alone. Each carries a glyph and a word, and each
// glyph is a different shape.
const STATUS_GLYPH = {
  NOMINAL: "●", STALE: "▲", LOST: "✕", NO_DATA: "–", DISABLED: "○",
  ACKED: "●", PENDING: "▲", TIMEOUT: "◆", FAILED: "✕", UNCONFIRMABLE: "○"
};

const charts = {};
let latest = null;

/* ----------------------------------------------------------------- helpers */

function el(id) { return document.getElementById(id); }

function escapeHtml(text) {
  return String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function missingValue(value) { return value === null || value === undefined || value === ""; }

// Grouped thousands and a true minus sign, so long numbers read at a glance.
function num(value, digits) {
  if (missingValue(value)) return null;
  if (typeof value !== "number") return String(value);
  const d = digits === undefined ? 1 : digits;
  return value.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d })
    .replace("-", "−");
}

function clock(seconds) {
  if (seconds === null || seconds === undefined) return "--:--";
  const sign = seconds < 0 ? "−" : "";
  const total = Math.abs(Math.floor(seconds));
  const m = String(Math.floor(total / 60)).padStart(2, "0");
  const s = String(total % 60).padStart(2, "0");
  return sign + m + ":" + s;
}

function words(status) {
  const text = status.replace(/_/g, " ").toLowerCase();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function shown(value, unit) {
  if (missingValue(value)) return "—";
  return value + (unit ? '<span class="u">' + unit + "</span>" : "");
}

function vital(label, value, unit, quiet) {
  const missing = missingValue(value) && !quiet;
  return '<div class="vital' + (missing ? " missing" : "") + '">' +
    '<span class="vital-label">' + label + "</span>" +
    '<span class="value">' + shown(value, unit) + "</span></div>";
}

function reading(label, value, unit) {
  return '<div class="reading' + (missingValue(value) ? " missing" : "") + '">' +
    '<span class="reading-label">' + label + "</span>" +
    '<span class="value">' + shown(value, unit) + "</span></div>";
}

function row(label, value, unit) {
  return '<div class="row' + (missingValue(value) ? " missing" : "") + '">' +
    "<dt>" + label + '</dt><dd class="value">' + shown(value, unit) + "</dd></div>";
}

function badge(status) {
  return '<span class="badge" data-status="' + status + '">' +
    '<span class="glyph">' + (STATUS_GLYPH[status] || "?") + "</span>" +
    words(status) + "</span>";
}

function storageGet(key) {
  try { return localStorage.getItem(key); } catch (e) { return null; }
}

function storageSet(key, value) {
  try { localStorage.setItem(key, value); } catch (e) { /* private mode */ }
}

/* ------------------------------------------------------------------ theme */

let PALETTE = {};

function readPalette() {
  const style = getComputedStyle(document.documentElement);
  const get = function (name) { return style.getPropertyValue(name).trim(); };
  PALETTE = {
    series: [get("--series-1"), get("--series-2"), get("--series-3")],
    axis: get("--muted"),
    label: get("--ink-2"),
    grid: get("--grid"),
    edge: get("--edge"),
    panel: get("--panel")
  };
}

function redrawCharts() {
  Object.keys(charts).forEach(function (key) { charts[key].draw(); });
}

// The remembered choice is "dark", "light" or "auto"; what is painted is
// always dark or light.
const systemLight = window.matchMedia("(prefers-color-scheme: light)");

function themePreference() { return storageGet("arka-theme") || "dark"; }

function resolveTheme(preference) {
  if (preference === "auto") return systemLight.matches ? "light" : "dark";
  return preference === "light" ? "light" : "dark";
}

function applyTheme(theme) {
  if (theme === "light") document.documentElement.dataset.theme = "light";
  else delete document.documentElement.dataset.theme;
  el("themeButton").textContent = theme === "light" ? "Night mode" : "Day mode";
  readPalette();
  redrawCharts();
}

function setThemePreference(preference) {
  storageSet("arka-theme", preference);
  applyTheme(resolveTheme(preference));
  syncPreferences();
}

el("themeButton").addEventListener("click", function () {
  setThemePreference(document.documentElement.dataset.theme === "light" ? "dark" : "light");
});

systemLight.addEventListener("change", function () {
  if (themePreference() === "auto") applyTheme(resolveTheme("auto"));
});

applyTheme(document.documentElement.dataset.theme === "light" ? "light" : "dark");

/* ------------------------------------------------------------------- tabs */

function setupTabs() {
  document.querySelectorAll("[data-tabs]").forEach(function (box) {
    const key = "arka-tab-" + box.dataset.tabs;
    const tabs = box.querySelectorAll('[role="tab"]');
    const panes = box.querySelectorAll("[data-pane]");

    function select(name) {
      tabs.forEach(function (tab) {
        tab.setAttribute("aria-selected", tab.dataset.tab === name ? "true" : "false");
      });
      panes.forEach(function (pane) { pane.hidden = pane.dataset.pane !== name; });
      storageSet(key, name);
      // A chart in a hidden pane has no size, so draw it now it can be seen.
      requestAnimationFrame(redrawCharts);
    }

    tabs.forEach(function (tab) {
      tab.addEventListener("click", function () { select(tab.dataset.tab); });
    });
    const saved = storageGet(key);
    const known = Array.prototype.some.call(tabs, function (t) { return t.dataset.tab === saved; });
    select(known ? saved : tabs[0].dataset.tab);
  });
}

setupTabs();

/* ------------------------------------------------------------- freshness */

function renderFreshness(data) {
  const telemetry = data.telemetry;
  const age = telemetry.age;
  const box = el("freshness");

  let level, text, glyph, detail;
  if (age === null) {
    level = "nodata"; glyph = "○"; text = "Awaiting telemetry";
    detail = "No packets received yet";
  } else if (telemetry.current) {
    level = "live"; glyph = "●"; text = "Telemetry live";
    detail = "Last packet " + age.toFixed(1) + " s ago";
  } else if (!telemetry.lost) {
    level = "stale"; glyph = "▲"; text = "Telemetry stale";
    detail = "Values are not current · " + age.toFixed(1) + " s old";
  } else {
    level = "lost"; glyph = "✕"; text = "Telemetry lost";
    detail = "Values are history, not live · " + age.toFixed(1) + " s old";
  }

  box.dataset.level = level;
  el("freshnessGlyph").textContent = glyph;
  el("freshnessText").textContent = text;
  el("freshnessAge").textContent = detail;

  document.body.dataset.fresh =
    level === "live" ? "live" : (level === "nodata" ? "nodata" : level);
}

/* ------------------------------------------------------------- state rail */

function renderStateRail(data) {
  const rail = el("stateRail");
  const mission = data.mission;

  if (data.states && data.states.length) STATES = data.states;
  if (!STATES.length) return;

  let steps = rail.querySelectorAll(".phase-step");
  if (steps.length !== STATES.length) {
    rail.innerHTML = '<div class="phase-line"></div><div class="phase-progress"></div>' +
      STATES.map(function (name, index) {
        return '<div class="phase-step" title="State ' + index + ": " + name + '">' +
          '<span class="phase-dot"></span>' +
          '<span class="phase-name">' + words(name) + "</span>" +
          '<span class="phase-note">unconfirmed</span></div>';
      }).join("");
    steps = rail.querySelectorAll(".phase-step");
  }

  // The track runs between the centres of the first and last steps.
  const half = 50 / STATES.length;
  const line = rail.querySelector(".phase-line");
  const progress = rail.querySelector(".phase-progress");
  line.style.left = half + "%";
  line.style.right = half + "%";
  const reached = mission.highest_reached !== null && mission.highest_reached !== undefined
    ? mission.highest_reached
    : (mission.code === null || mission.code === undefined ? 0 : mission.code);
  progress.style.left = half + "%";
  progress.style.width = (reached * 2 * half) + "%";

  for (let index = 0; index < STATES.length; index++) {
    const step = steps[index];
    const isActive = mission.code === index;
    step.classList.toggle("active", isActive);
    step.classList.toggle(
      "passed", mission.highest_reached !== null && index < mission.highest_reached
    );
    // A state confirmed only by an old packet is drawn hatched, so a stale
    // state can never be mistaken for a live one.
    step.classList.toggle("unconfirmed", isActive && !mission.confirmed);
  }
}

/* --------------------------------------------------------------- readouts */

function renderReadouts(data) {
  const packet = data.telemetry.packet;
  const p = packet || {};
  const optional = p.optional || {};

  el("vitals").innerHTML =
    vital("Altitude", num(p.altitude, 1), "m") +
    vital("Apogee", num(data.telemetry.max_altitude, 1), "m", true) +
    vital("Velocity", num(optional.VEL, 1), "m/s") +
    vital("Battery", num(p.voltage, 2), "V") +
    vital("GNSS satellites", num(p.gnss_sats, 0));

  el("now-pressure").innerHTML = shown(num(p.pressure, 0), "Pa");
  el("now-temperature").innerHTML = shown(num(p.temperature, 1), "°C");
  el("now-gyro").innerHTML = shown(num(p.gyro_spin_rate, 1), "°/s");
  el("now-accel").innerHTML = ["x", "y", "z"].map(function (axis) {
    return '<span><span class="axis">' + axis.toUpperCase() + "</span>" +
      shown(num(p["accel_" + axis], 2)) + "</span>";
  }).join("") + '<span class="u">m/s²</span>';

  function degrees(value) { return missingValue(value) ? null : num(value, 1) + "°"; }
  el("attitudeTiles").innerHTML =
    reading("Pitch", degrees(p.pitch)) +
    reading("Roll", degrees(p.roll)) +
    reading("Yaw", degrees(p.yaw));

  el("positionTiles").innerHTML =
    row("Latitude", missingValue(p.gnss_lat) ? null : p.gnss_lat.toFixed(6) + "°") +
    row("Longitude", missingValue(p.gnss_lon) ? null : p.gnss_lon.toFixed(6) + "°") +
    row("GNSS altitude", num(p.gnss_alt, 1), "m") +
    row("Satellites", num(p.gnss_sats, 0));

  el("navTiles").innerHTML =
    row("Kalman altitude", num(optional.KALT, 1), "m") +
    row("Velocity", num(optional.VEL, 1), "m/s") +
    row("Battery", num(p.voltage, 2), "V");

  const link1 = data.aggregators.LINK1;
  el("integrityTiles").innerHTML =
    reading("Accepted", num(link1.accepted, 0)) +
    reading("Duplicates", num(link1.duplicates, 0)) +
    reading("Rejected", num(link1.rejected, 0)) +
    reading("Missing", num(link1.missing, 0));

  const flag = el("qualityFlag");
  flag.hidden = !link1.rejected;
  flag.textContent = link1.rejected ? link1.rejected + " rejected" : "";
}

/* ------------------------------------------------------------------ links */

function renderLinks(data) {
  const order = ["LINK1", "LINK2", "LINK3"];
  el("links").innerHTML = order.map(function (id) {
    const link = data.links[id];
    if (!link) return "";

    const paths = link.paths.map(function (path) {
      return '<div class="path" data-status="' + path.data_status + '">' +
        '<span class="path-glyph">' + (STATUS_GLYPH[path.data_status] || "?") + "</span>" +
        '<span class="path-id">' + path.path_id + "</span>" +
        '<span class="path-status">' + words(path.data_status) + "</span>" +
        '<span class="path-rate">' + path.rate.toFixed(1) + " Hz</span></div>";
    }).join("");

    // Losing redundancy is not a failure yet, but it is the last warning
    // before one, so it is called out explicitly.
    const warn = link.carrying_alone
      ? '<div class="link-warn">▲ Redundancy lost: ' + link.carrying_alone + " carrying alone</div>"
      : "";

    return '<div class="link"><div class="link-head">' +
      badge(link.status) +
      '<span class="link-name">' + link.name + "</span></div>" +
      (paths ? '<div class="link-paths">' + paths + "</div>" : "") +
      warn + "</div>";
  }).join("");
}

/* ----------------------------------------------------------------- charts */

// Round axis steps (1, 2, 5 x 10^n) so tick labels are numbers a person
// would write down, not 914 and 579.
function niceStep(range, count) {
  const raw = range / count;
  const power = Math.pow(10, Math.floor(Math.log10(raw)));
  const fraction = raw / power;
  const nice = fraction <= 1 ? 1 : fraction <= 2 ? 2 : fraction <= 5 ? 5 : 10;
  return nice * power;
}

function Chart(canvasId) {
  this.canvas = el(canvasId);
  this.data = null;
  this.hover = null;
  const self = this;

  this.canvas.addEventListener("mousemove", function (event) {
    const box = self.canvas.getBoundingClientRect();
    self.hover = { x: event.clientX - box.left, clientX: event.clientX, clientY: event.clientY };
    self.draw();
  });
  this.canvas.addEventListener("mouseleave", function () {
    self.hover = null;
    el("tooltip").hidden = true;
    self.draw();
  });
}

Chart.prototype.set = function (chartData) {
  this.data = chartData;
  this.draw();
};

Chart.prototype.draw = function () {
  const canvas = this.canvas;
  const ratio = window.devicePixelRatio || 1;
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;

  canvas.width = width * ratio;
  canvas.height = height * ratio;
  const ctx = canvas.getContext("2d");
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);

  if (!this.data) return;

  const font = "12px ui-monospace, 'SF Mono', Menlo, monospace";
  const series = this.data.series.filter(function (s) { return s.points.length > 0; });
  if (!series.length) {
    ctx.fillStyle = PALETTE.axis;
    ctx.font = "13px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("No data yet", width / 2, height / 2);
    return;
  }

  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
  series.forEach(function (s) {
    s.points.forEach(function (point) {
      if (point[0] < minX) minX = point[0];
      if (point[0] > maxX) maxX = point[0];
      if (point[1] < minY) minY = point[1];
      if (point[1] > maxY) maxY = point[1];
    });
  });
  if (maxX === minX) maxX = minX + 1;
  if (maxY === minY) { maxY = minY + 1; minY -= 1; }

  const tickCount = height < 140 ? 2 : 4;
  const stepY = niceStep(maxY - minY, tickCount);
  minY = Math.floor(minY / stepY) * stepY;
  maxY = Math.ceil(maxY / stepY) * stepY;
  const digitsY = Math.max(0, -Math.floor(Math.log10(stepY)));
  const yTicks = [];
  for (let v = minY; v <= maxY + stepY / 2; v += stepY) yTicks.push(v);

  ctx.font = font;
  const labels = yTicks.map(function (v) { return num(v, digitsY); });
  const labelW = Math.max.apply(null, labels.map(function (t) { return ctx.measureText(t).width; }));

  // Multi-series charts carry direct labels at the right end of each line.
  const direct = series.length > 1;
  const padLeft = Math.ceil(labelW) + 10, padRight = direct ? 22 : 8, padTop = 8, padBottom = 22;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;

  function sx(value) { return padLeft + ((value - minX) / (maxX - minX)) * plotW; }
  function sy(value) { return padTop + plotH - ((value - minY) / (maxY - minY)) * plotH; }

  // Recessive grid and axis labels.
  ctx.lineWidth = 1;
  ctx.fillStyle = PALETTE.axis;
  yTicks.forEach(function (value, i) {
    const y = Math.round(sy(value)) + 0.5;
    ctx.strokeStyle = i === 0 ? PALETTE.edge : PALETTE.grid;
    ctx.beginPath();
    ctx.moveTo(padLeft, y);
    ctx.lineTo(width - padRight, y);
    ctx.stroke();
    ctx.textAlign = "right";
    ctx.fillText(labels[i], padLeft - 8, y + 4);
  });

  const stepX = niceStep(maxX - minX, Math.max(2, Math.floor(plotW / 90)));
  for (let v = Math.ceil(minX / stepX) * stepX; v <= maxX; v += stepX) {
    const text = num(v, stepX < 1 ? 1 : 0) + " s";
    const half = ctx.measureText(text).width / 2;
    // Labels near either edge are pulled inside the canvas instead of clipped.
    const x = Math.min(Math.max(sx(v), padLeft + half), width - half - 2);
    ctx.textAlign = "center";
    ctx.fillText(text, x, height - 5);
  }

  // 2px lines, no per point markers.
  const ends = [];
  series.forEach(function (s, index) {
    ctx.strokeStyle = PALETTE.series[index % PALETTE.series.length];
    ctx.lineWidth = 2;
    ctx.lineJoin = "round";
    ctx.beginPath();
    s.points.forEach(function (point, i) {
      const x = sx(point[0]), y = sy(point[1]);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
    const last = s.points[s.points.length - 1];
    ends.push({ label: s.label, x: sx(last[0]), y: sy(last[1]) });
  });

  if (direct) {
    // Nudge end labels apart so overlapping lines still get readable labels.
    ends.sort(function (a, b) { return a.y - b.y; });
    for (let i = 1; i < ends.length; i++) {
      if (ends[i].y - ends[i - 1].y < 13) ends[i].y = ends[i - 1].y + 13;
    }
    // If the stack ran off the bottom of the plot, push it back up.
    const floor = padTop + plotH;
    for (let i = ends.length - 1; i >= 0; i--) {
      ends[i].y = Math.min(ends[i].y, floor - (ends.length - 1 - i) * 13);
    }
    ctx.fillStyle = PALETTE.label;
    ctx.textAlign = "left";
    ends.forEach(function (end) {
      ctx.fillText(end.label, end.x + 5, Math.max(end.y, padTop + 8) + 4);
    });
  }

  if (this.hover && this.hover.x >= padLeft && this.hover.x <= width - padRight) {
    this.drawCrosshair(ctx, padTop, plotH, minX, maxX, sx, sy, series);
  }
};

Chart.prototype.drawCrosshair = function (ctx, padTop, plotH, minX, maxX, sx, sy, series) {
  const targetX = minX + ((this.hover.x - sx(minX)) / (sx(maxX) - sx(minX))) * (maxX - minX);

  const readings = [];
  series.forEach(function (s, index) {
    let best = null, bestGap = Infinity;
    s.points.forEach(function (point) {
      const gap = Math.abs(point[0] - targetX);
      if (gap < bestGap) { bestGap = gap; best = point; }
    });
    if (best) readings.push({ label: s.label, point: best, color: PALETTE.series[index % PALETTE.series.length] });
  });
  if (!readings.length) return;

  const x = sx(readings[0].point[0]);
  ctx.strokeStyle = PALETTE.edge;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(x, padTop);
  ctx.lineTo(x, padTop + plotH);
  ctx.stroke();

  readings.forEach(function (r) {
    ctx.fillStyle = r.color;
    ctx.beginPath();
    ctx.arc(x, sy(r.point[1]), 4, 0, Math.PI * 2);
    ctx.fill();
    // 2px surface ring so overlapping marks stay separable.
    ctx.strokeStyle = PALETTE.panel;
    ctx.lineWidth = 2;
    ctx.stroke();
  });

  const tip = el("tooltip");
  const lines = ["t = " + readings[0].point[0].toFixed(1) + " s"];
  readings.forEach(function (r) {
    lines.push(r.label + "  " + num(r.point[1], 2));
  });
  tip.textContent = lines.join("\n");
  tip.hidden = false;
  // Keep the tooltip on screen near the right and bottom edges.
  const tipW = tip.offsetWidth, tipH = tip.offsetHeight;
  const left = this.hover.clientX + 14 + tipW > window.innerWidth
    ? this.hover.clientX - 14 - tipW : this.hover.clientX + 14;
  const top = this.hover.clientY + 14 + tipH > window.innerHeight
    ? this.hover.clientY - 14 - tipH : this.hover.clientY + 14;
  tip.style.left = left + "px";
  tip.style.top = top + "px";
};

function renderThrustExtras(chartData) {
  const summary = chartData.summary || {};
  const chips = el("thrustChips");
  const note = el("thrustNote");
  if (!chips || !note) return;

  if (summary.peak_n === null || summary.peak_n === undefined) {
    chips.innerHTML = '<span class="chip">Awaiting launch</span>';
  } else {
    chips.innerHTML =
      '<span class="chip">Peak <b>' + num(summary.peak_n, 0) + "</b> N</span>" +
      '<span class="chip">Impulse <b>' + num(summary.impulse_ns, 0) + "</b> Ns</span>" +
      (summary.burn_s
        ? '<span class="chip">Burn <b>' + num(summary.burn_s, 1) + "</b> s</span>"
        : "");
  }

  const baseline = chartData.pad_baseline_n;
  note.innerHTML =
    "Derived, not measured: " + (chartData.derived_from || "") + "." +
    (baseline
      ? " Before ignition the trace should sit at " + baseline.toFixed(0) +
        " N, which is the rail holding the vehicle, not thrust. A different " +
        "baseline means the accelerometer needs zeroing."
      : "");
}

function renderCharts(chartList) {
  chartList.forEach(function (chartData) {
    if (!charts[chartData.key]) charts[chartData.key] = new Chart("chart-" + chartData.key);
    charts[chartData.key].set(chartData);
    if (chartData.key === "thrust") renderThrustExtras(chartData);

    if (chartData.series.length > 1) {
      const holder = el("legend-" + chartData.key);
      if (holder && !holder.children.length) {
        holder.innerHTML = chartData.series.map(function (s, index) {
          return '<span class="legend-item">' +
            '<span class="legend-swatch" style="background:var(--series-' + (index % 3 + 1) +
            ')"></span>' + s.label + "</span>";
        }).join("");
      }
    }
  });
}

/* ---------------------------------------------------------------- commands */

// Which tab each command category lives on, in the order groups appear.
const CATEGORIES = [
  ["telemetry", "Telemetry", "cmdTelemetry"],
  ["calibration", "Calibration", "cmdTelemetry"],
  ["radio", "Radio", "cmdRadio"],
  ["launch", "Launch control", "cmdLaunch"],
  ["simulation", "Simulation mode", "cmdLaunch"]
];

// Presentation only: commands that are two halves of one switch are drawn as
// one segmented control. Any command not listed here still appears, as its
// own row, so a command added on the server is never hidden.
const COMMAND_ROWS = [
  { category: "telemetry", label: "Start telemetry", keys: [["START_TELEM", "Send"]] },
  { category: "telemetry", label: "Rocket telemetry", seg: true, keys: [["ROCKET_TELEM_ON", "On"], ["ROCKET_TELEM_OFF", "Off"]] },
  { category: "telemetry", label: "CAN-7USAT telemetry", seg: true, keys: [["CAN7U_TELEM_ON", "On"], ["CAN7U_TELEM_OFF", "Off"]] },
  { category: "calibration", spread: true, keys: [["ZERO_BARO", "Zero barometer"], ["ZERO_ACCEL", "Zero accelerometer"]] },
  { category: "launch", spread: true, keys: [["GCU_ARM", "Arm"], ["GCU_DISARM", "Disarm"], ["GCU_FIRE", "Fire"]] },
  { category: "radio", label: "868 MHz LoRa", seg: true, keys: [["LORA_TELEM_ON", "On"], ["LORA_TELEM_OFF", "Off"]] },
  { category: "radio", label: "2.4 GHz XBee", seg: true, keys: [["XBEE_TELEM_ON", "On"], ["XBEE_TELEM_OFF", "Off"]] },
  { category: "radio", label: "LoRa channel", seg: true, keys: [["LORA_CH_MAIN", "Main"], ["LORA_CH_BACKUP", "Backup"]] },
  { category: "radio", label: "XBee channel", seg: true, keys: [["XBEE_CH_MAIN", "Main"], ["XBEE_CH_BACKUP", "Backup"]] },
  { category: "simulation", spread: true, seg: true, keys: [["SIM_ENABLE", "Enable"], ["SIM_ACTIVATE", "Activate"], ["SIM_DISABLE", "Disable"]] }
];

let commandTable = [];
let pendingConfirm = null;

function post(path, body) {
  return fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {})
  }).then(function (response) { return response.json(); });
}

function commandButton(spec, text) {
  const classes = ["cmd"];
  if (spec.danger) classes.push("danger");
  if (spec.provisional) classes.push("provisional");
  const title = spec.label + (spec.description ? ": " + spec.description : "") +
    "  [" + spec.text + "]" + (spec.provisional ? "  (provisional)" : "");
  return '<button type="button" class="' + classes.join(" ") +
    '" data-key="' + spec.key + '" title="' + escapeHtml(title).replace(/"/g, "&quot;") +
    '">' + escapeHtml(text) + "</button>";
}

function commandRow(layout) {
  const specs = layout.keys
    .map(function (pair) { return [specOf(pair[0]), pair[1]]; })
    .filter(function (pair) { return pair[0]; });
  if (!specs.length) return "";
  const buttons = specs.map(function (pair) { return commandButton(pair[0], pair[1]); }).join("");
  return '<div class="cmd-row' + (layout.spread ? " spread" : "") + '">' +
    (layout.label ? '<span class="cmd-row-label">' + layout.label + "</span>" : "") +
    (layout.seg && specs.length > 1 ? '<span class="seg">' + buttons + "</span>" : buttons) +
    "</div>";
}

function buildCommandPanel() {
  const placed = {};
  COMMAND_ROWS.forEach(function (layout) {
    layout.keys.forEach(function (pair) { placed[pair[0]] = true; });
  });

  const html = { cmdTelemetry: "", cmdRadio: "", cmdLaunch: "" };
  const knownCategories = CATEGORIES.map(function (entry) { return entry[0]; });

  CATEGORIES.forEach(function (entry) {
    const rows = COMMAND_ROWS
      .filter(function (layout) { return layout.category === entry[0]; })
      .map(commandRow);
    commandTable.forEach(function (spec) {
      if (spec.category === entry[0] && !placed[spec.key]) {
        rows.push(commandRow({ label: spec.label, keys: [[spec.key, "Send"]] }));
      }
    });
    const body = rows.join("");
    if (body) {
      html[entry[2]] += '<div class="cmd-group"><div class="cmd-group-title">' + entry[1] +
        "</div>" + body + "</div>";
    }
  });

  const others = commandTable.filter(function (spec) {
    return knownCategories.indexOf(spec.category) < 0 && !placed[spec.key];
  });
  if (others.length) {
    html.cmdTelemetry += '<div class="cmd-group"><div class="cmd-group-title">Other</div>' +
      others.map(function (spec) {
        return commandRow({ label: spec.label, keys: [[spec.key, "Send"]] });
      }).join("") + "</div>";
  }

  Object.keys(html).forEach(function (id) { el(id).innerHTML = html[id]; });

  document.querySelectorAll(".cmd-pane .cmd").forEach(function (button) {
    button.addEventListener("click", function () {
      askThenSend(button.dataset.key);
    });
  });
}

function specOf(key) {
  return commandTable.filter(function (c) { return c.key === key; })[0];
}

// One confirmation dialog for everything drastic: commands, and restarting the
// station from settings. options: title, body, wire, phrase, go, danger, run.
function openConfirm(options) {
  pendingConfirm = options;
  el("modalTitle").textContent = options.title;
  document.querySelector(".modal-box").classList.toggle("danger", !!options.danger);
  el("modalBody").textContent = options.body;

  el("modalWireLabel").hidden = !options.wire;
  el("modalWire").hidden = !options.wire;
  el("modalWire").textContent = options.wire || "";

  const needsPhrase = !!options.phrase;
  el("modalPhraseRow").hidden = !needsPhrase;
  el("modalPhraseWord").textContent = options.phrase || "";
  el("modalPhrase").value = "";
  el("modalGo").disabled = needsPhrase;
  el("modalGo").textContent = options.go;

  el("modal").hidden = false;
  if (needsPhrase) el("modalPhrase").focus(); else el("modalCancel").focus();
}

function askThenSend(key) {
  const spec = specOf(key);
  if (!spec) return;

  let body = spec.description || "This command will be transmitted now.";
  if (spec.provisional) {
    body += "  This wire format is provisional and still has to be agreed " +
      "with the avionics team.";
  }
  if (spec.unconfirmable) {
    body += "  The result cannot be verified from the ground.";
  }

  openConfirm({
    title: spec.label,
    body: body,
    wire: spec.text,
    phrase: spec.confirm_phrase,
    danger: spec.danger,
    go: "Send " + spec.label,
    run: function (confirm) { post("/command", { key: spec.key, confirm: confirm }); }
  });
}

function closeModal() {
  el("modal").hidden = true;
  pendingConfirm = null;
}

el("modalCancel").addEventListener("click", closeModal);

el("modal").addEventListener("keydown", function (event) {
  if (event.key === "Escape") {
    // Only the dialog closes, not the settings drawer underneath it.
    event.stopPropagation();
    closeModal();
  }
});

el("modalPhrase").addEventListener("input", function () {
  if (!pendingConfirm) return;
  el("modalGo").disabled =
    el("modalPhrase").value.trim().toUpperCase() !== pendingConfirm.phrase;
});

el("modalGo").addEventListener("click", function () {
  if (!pendingConfirm) return;
  const run = pendingConfirm.run;
  const confirm = pendingConfirm.phrase
    ? el("modalPhrase").value.trim().toUpperCase()
    : null;
  closeModal();
  run(confirm);
});

el("txButton").addEventListener("click", function () {
  const inhibited = el("txGate").dataset.armed !== "yes";
  post("/transmit", { enabled: inhibited });
});

function renderControl(data) {
  const control = data.control;
  const gate = el("txGate");
  const armed = !control.transmit_inhibited;

  gate.dataset.armed = armed ? "yes" : "no";
  el("txTitle").textContent = armed ? "● Uplink armed" : "✕ Uplink inhibited";
  el("txButton").textContent = armed ? "Inhibit uplink" : "Arm uplink";

  let sub = armed
    ? "Commands will be transmitted. Inhibit when the slot ends."
    : "No command can be sent until the uplink is armed.";
  if (control.armed) {
    sub += "  Launch control ARMED, expires in " +
      control.arm_remaining.toFixed(0) + " s.";
  }
  const sim = control.simulation;
  if (sim.state !== "OFF") {
    sub += "  SIM " + sim.state + ", " + sim.index + "/" + sim.points + " sent.";
  }
  el("txSub").textContent = sub;

  document.querySelectorAll(".cmd-pane .cmd").forEach(function (button) {
    const spec = specOf(button.dataset.key);
    // Disabled reflects what the server would refuse anyway. The page makes it
    // obvious; the server is what actually enforces it.
    button.disabled = !armed || (spec && spec.requires_armed && !control.armed);
  });
}

function renderShutoff(data) {
  const shutoff = data.shutoff;
  const chip = el("shutoffChip");

  if (!shutoff.armed) {
    chip.innerHTML = "Transmit deadline not running";
  } else if (shutoff.expired) {
    chip.innerHTML = '<span class="late">✕ Transmit deadline passed</span>';
  } else {
    chip.innerHTML = "Radio silence in <b>" + clock(shutoff.remaining) + "</b>";
  }
}

function renderCommandLog(data) {
  const rows = data.commands.slice().reverse();
  el("logCount").textContent = rows.length ? String(rows.length) : "";
  el("cmdLog").innerHTML = rows.length === 0
    ? '<div class="empty">No commands sent yet</div>'
    : rows.map(function (item) {
        const note = item.confirmation
          ? item.confirmation.toLowerCase()
          : (item.detail || "");
        return '<div class="cmd-log-row" data-status="' + item.status + '">' +
          '<span class="cmd-log-name">' + escapeHtml(item.label) + "</span>" +
          '<span class="cmd-log-status">' + (STATUS_GLYPH[item.status] || "") + " " +
          words(item.status) + "</span>" +
          '<span class="cmd-log-detail">' + escapeHtml(note) + "</span></div>";
      }).join("");
}

function renderRejects(data) {
  const rejects = data.rejects || [];
  el("rejects").innerHTML = rejects.length === 0
    ? '<div class="empty">No rejected packets</div>'
    : rejects.map(function (item) {
        return '<div class="reject"><div class="reject-head">✕ ' +
          escapeHtml(item.path_id) + "  " + escapeHtml(item.reasons.join("; ")) + "</div>" +
          '<div class="reject-raw">' + escapeHtml(item.raw) + "</div></div>";
      }).join("");
}

/* --------------------------------------------------------------- settings */

/*
  The settings drawer. As everywhere else on this page, the browser decides
  nothing about the station: the server says which settings apply now and which
  need a restart, checks every change, and refuses the ones that would not
  work. Display preferences are the exception. They concern only this screen,
  so they live in this browser.
*/

const SETTING_GROUPS = [
  { pane: "setTelemetry", title: "Freshness", fields: [
    { key: "stale_after_s", label: "Stale after", unit: "s", step: 0.1, min: 0.1,
      hint: "Readings grey out when no good packet has arrived for this long. 1 s is ten missed packets at 10 Hz." },
    { key: "lost_after_s", label: "Lost after", unit: "s", step: 0.5, min: 0.2,
      hint: "Readings are struck through and the banner turns red. Must be longer than Stale after." }
  ]},
  { pane: "setTelemetry", title: "Packet checks", fields: [
    { key: "require_crc", label: "Require a checksum", type: "bool",
      hint: "Reject packets that carry no CRC. Turn on only once the flight software is known to send one." },
    { key: "dedup_window", label: "Duplicate window", unit: "packets", step: 50, min: 1,
      hint: "How many recent packet counts are remembered, so the copy arriving on the second radio is dropped." }
  ]},
  { pane: "setTelemetry", title: "Thrust curve", fields: [
    { key: "vehicle_mass_kg", label: "Lift-off mass", unit: "kg", step: 0.01, min: 0.01, warn: true,
      hint: "Thrust is this mass times axial acceleration. A wrong mass draws a believable curve that is simply untrue." },
    { key: "thrust_window_s", label: "Plot window after launch", unit: "s", step: 0.5, min: 0.5,
      hint: "How long after launch the thrust plot keeps showing." }
  ]},
  { pane: "setCommands", title: "Commands", fields: [
    { key: "command_timeout_s", label: "Acknowledgement timeout", unit: "s", step: 0.5, min: 0.5,
      hint: "A command with no acknowledgement after this long is marked Timeout." },
    { key: "arm_expiry_s", label: "Launch arm expires after", unit: "s", step: 10, min: 1,
      hint: "Fire is refused once the arm is this old. Arm again to fire." }
  ]},
  { pane: "setCommands", title: "Simulation mode", profile: true, fields: [
    { key: "sim_pressure_rate_hz", label: "Pressure feed rate", unit: "Hz", step: 0.5, min: 0.1,
      hint: "How often a SIMP pressure value goes to the flight computer while simulation mode is active." }
  ]},
  { pane: "setStation", title: "Identity and logging", fields: [
    { key: "team_id", label: "Team ID", type: "text",
      hint: "Packets carrying any other team ID are rejected. Also names the log files." },
    { key: "log_directory", label: "Log folder", type: "text",
      hint: "Where the flight, ground and event logs are written." },
    { key: "history_capacity", label: "Chart history", unit: "packets", step: 500, min: 100,
      hint: "Packets kept for the charts. 6,000 is ten minutes at 10 Hz." }
  ]},
  { pane: "setStation", title: "Performance", fields: [
    { key: "poll_hz", label: "Radio read rate", unit: "Hz", step: 1, min: 1,
      hint: "How often the radios are read. Keep it at least the screen update rate." },
    { key: "push_hz", label: "Screen update rate", unit: "Hz", step: 1, min: 1,
      hint: "How often every connected screen is refreshed." },
    { key: "chart_every", label: "Redraw charts every", unit: "updates", step: 1, min: 1,
      hint: "Charts are heavier than numbers, so they ride along on every Nth update." },
    { key: "max_chart_points", label: "Points per chart", unit: "points", step: 100, min: 100,
      hint: "Longer series are thinned to this. A whole flight fits without thinning." }
  ]}
];

// Names for settings that have no field of their own, for error messages.
const SETTING_NAMES = { sources: "Links", transmit_inhibited: "Uplink at power up" };

const LINK_CHOICES = [["LINK1", "Link 1 · Rocket"], ["LINK2", "Link 2 · CAN-7USAT"], ["LINK3", "Link 3 · GCU"]];
const BAUD_RATES = [9600, 19200, 38400, 57600, 115200];
const REPLAY_SPEEDS = [0.5, 1, 2, 5, 10];
const SIM_KINDS = ["simulator", "sim"];
const OTHER_PATH = "__other__";

// Paths the Links tab suggests when a radio is added, with the link each uses.
const RADIO_SUGGESTIONS = [
  ["LORA", "LINK1", "868 MHz LoRa"], ["XBEE", "LINK1", "2.4 GHz XBee"],
  ["CAN7U", "LINK2", "CAN-7USAT secondary telemetry"], ["GCU", "LINK3", "Ground Control Unit link"]
];

let settingsInfo = null;
let draft = null;
let linkDrafts = {};
let foundFiles = { serial_ports: [], data_files: [] };
let settingsReturnFocus = null;

function copyOf(value) { return JSON.parse(JSON.stringify(value)); }
function attr(text) { return escapeHtml(text).replace(/"/g, "&quot;"); }

function allFields() {
  return SETTING_GROUPS.reduce(function (list, group) { return list.concat(group.fields); }, []);
}

function settingName(key) {
  const spec = allFields().filter(function (f) { return f.key === key; })[0];
  return spec ? spec.label : (SETTING_NAMES[key] || key);
}

// Server messages name settings by their keys. Say them the way the form does.
function humanise(problem) {
  const keys = allFields().map(function (f) { return f.key; }).concat(Object.keys(SETTING_NAMES));
  return keys.reduce(function (text, key) {
    return text.replace(new RegExp("\\b" + key + "\\b", "g"), settingName(key));
  }, problem);
}

function isDirty(key) {
  return JSON.stringify(draft[key]) !== JSON.stringify(settingsInfo.values[key]);
}

function dirtyKeys() {
  return draft ? Object.keys(draft).filter(isDirty) : [];
}

function whenBadge(when) {
  const text = { live: "● Applies now", restart: "↻ Needs restart", fixed: "Read only" }[when];
  return '<span class="when" data-when="' + when + '">' + text + "</span>";
}

function groupWhen(keys) {
  return keys.every(function (key) { return settingsInfo.live.indexOf(key) >= 0; }) ? "live" : "restart";
}

/* Display preferences */

function syncPreferences() {
  const current = {
    theme: themePreference(),
    mode: document.documentElement.dataset.mode === "display" ? "display" : "control",
    intro: storageGet("arka-intro") === "off" ? "off" : "on"
  };
  Object.keys(current).forEach(function (name) {
    document.querySelectorAll('input[name="pref-' + name + '"]').forEach(function (input) {
      input.checked = input.value === current[name];
    });
  });
}

function setMode(mode) {
  storageSet("arka-mode", mode);
  if (mode === "display") document.documentElement.dataset.mode = "display";
  else delete document.documentElement.dataset.mode;
  requestAnimationFrame(redrawCharts);
}

document.querySelectorAll('input[name^="pref-"]').forEach(function (input) {
  input.addEventListener("change", function () {
    if (input.name === "pref-theme") setThemePreference(input.value);
    if (input.name === "pref-mode") setMode(input.value);
    if (input.name === "pref-intro") storageSet("arka-intro", input.value);
  });
});

syncPreferences();

/* Station settings: plain fields */

function fieldHtml(spec) {
  const id = "set-" + spec.key;
  const fallback = settingsInfo.defaults[spec.key];
  let control, fallbackText;

  if (spec.type === "bool") {
    control = '<label class="switch"><input type="checkbox" id="' + id + '" data-key="' + spec.key + '">' +
      '<span class="switch-track"></span><span class="switch-text"></span></label>';
    fallbackText = fallback ? "on" : "off";
  } else if (spec.type === "text") {
    control = '<input type="text" class="text-in" id="' + id + '" data-key="' + spec.key +
      '" spellcheck="false" autocomplete="off">';
    fallbackText = fallback;
  } else {
    control = '<span class="num"><input type="number" inputmode="decimal" id="' + id + '" data-key="' + spec.key +
      '" step="' + spec.step + '" min="' + spec.min + '"><span class="num-unit">' + spec.unit + "</span></span>";
    fallbackText = num(fallback, String(spec.step).indexOf(".") >= 0 ? String(spec.step).split(".")[1].length : 0) +
      "\u00a0" + spec.unit;
  }

  return '<div class="field' + (spec.warn ? " field-warn" : "") + '" data-field="' + spec.key + '">' +
    '<div class="field-text"><label class="field-label" for="' + id + '">' + spec.label + "</label>" +
    '<span class="field-hint">' + spec.hint +
    ' <span class="field-default">Default ' + escapeHtml(fallbackText) + ".</span></span></div>" +
    '<div class="field-control">' + control + "</div></div>";
}

function profileHtml() {
  return '<div class="field field-action">' +
    '<div class="field-text"><label class="field-label" for="profileSelect">Pressure profile</label>' +
    '<span class="field-hint">The CSV of pressure values fed to the flight computer. Loads straight away; it is not a saved setting.</span>' +
    '<span class="field-hint field-now" id="profileNow">No profile loaded</span></div>' +
    '<div class="field-control field-control-wide">' +
    '<div class="path-pick" id="profilePick"></div>' +
    '<button type="button" class="ghost-btn" id="profileLoad">Load</button></div></div>';
}

function aboutHtml() {
  const info = settingsInfo;
  function line(label, value) {
    return '<div class="about-row"><span>' + label + "</span><b>" + escapeHtml(value) + "</b></div>";
  }
  return '<section class="set-group"><div class="set-group-head"><h3>This ground station</h3>' +
    whenBadge("fixed") + "</div>" +
    line("Address", info.address) +
    line("Settings file", info.settings_file || "None. Changes last until the station stops.") +
    line("Uplink at power up", "Inhibited") +
    '<p class="set-hint">The address is chosen with --host and --port when the station starts. ' +
    "The uplink always powers up inhibited and is armed from the main screen.</p></section>";
}

function buildSettingFields() {
  const html = { setTelemetry: "", setCommands: "", setStation: "" };
  SETTING_GROUPS.forEach(function (group) {
    const keys = group.fields.map(function (f) { return f.key; });
    html[group.pane] += '<section class="set-group"><div class="set-group-head"><h3>' + group.title + "</h3>" +
      whenBadge(groupWhen(keys)) + "</div>" + group.fields.map(fieldHtml).join("") +
      (group.profile ? profileHtml() : "") + "</section>";
  });
  html.setStation += aboutHtml();
  Object.keys(html).forEach(function (id) { el(id).innerHTML = html[id]; });

  document.querySelectorAll("#settings [data-key]").forEach(function (input) {
    input.addEventListener(input.type === "checkbox" ? "change" : "input", function () {
      if (input.type === "checkbox") draft[input.dataset.key] = input.checked;
      else if (input.type === "number") {
        const text = input.value.trim();
        draft[input.dataset.key] = text === "" ? null : Number(text);
      } else draft[input.dataset.key] = input.value;
      if (input.type === "checkbox") input.parentNode.querySelector(".switch-text").textContent = input.checked ? "On" : "Off";
      settingsChanged();
    });
  });

  el("profileLoad").addEventListener("click", loadProfile);
  renderProfilePick();
  if (latest) renderProfileNow(latest);
}

function fillSettingFields() {
  document.querySelectorAll("#settings [data-key]").forEach(function (input) {
    const value = draft[input.dataset.key];
    if (input.type === "checkbox") {
      input.checked = !!value;
      input.parentNode.querySelector(".switch-text").textContent = value ? "On" : "Off";
    } else {
      input.value = value === null || value === undefined ? "" : value;
    }
  });
}

/* Station settings: links */

function sourceMode(sources) {
  if (sources.every(function (s) { return SIM_KINDS.indexOf(s.kind) >= 0; })) return "sim";
  if (sources.some(function (s) { return s.kind === "replay"; })) return "replay";
  return "radios";
}

function resetLinkDrafts() {
  linkDrafts = {
    sim: copyOf(settingsInfo.default_sim_sources),
    radios: RADIO_SUGGESTIONS.slice(0, 2).map(function (s) {
      return { kind: "serial", link: s[1], path_id: s[0], description: s[2], port: "", baud: 9600 };
    }),
    replay: [{ kind: "replay", link: "LINK1", path_id: "REPLAY", description: "replayed log", path: "", speed: 1, loop: false }]
  };
  linkDrafts[sourceMode(draft.sources)] = draft.sources;
}

function choiceHtml(name, label, options, current) {
  return '<div class="choice" role="radiogroup" aria-label="' + attr(label) + '">' +
    options.map(function (option) {
      return '<label class="choice-opt"><input type="radio" name="' + name + '" value="' + option[0] + '"' +
        (option[0] === current ? " checked" : "") + "><span>" + option[1] + "</span></label>";
    }).join("") + "</div>";
}

function optionsHtml(options, current) {
  return options.map(function (option) {
    return '<option value="' + attr(option[0]) + '"' + (String(option[0]) === String(current) ? " selected" : "") +
      ">" + escapeHtml(option[1]) + "</option>";
  }).join("");
}

function fileSize(bytes) {
  return bytes < 1024 ? bytes + " B" : bytes < 1048576 ? Math.round(bytes / 1024) + " KB" : (bytes / 1048576).toFixed(1) + " MB";
}

// A picker for a path on this machine: whatever the station found, the current
// value even if it has gone missing, and a way to type one by hand.
function pathPickHtml(field, current, groups, placeholder, emptyText) {
  const known = groups.some(function (group) {
    return group.items.some(function (item) { return item[0] === current; });
  });
  let html = '<select class="set-select" data-path="' + field + '">';
  if (!current) html += '<option value="" selected>' + emptyText + "</option>";
  if (current && !known) html += '<option value="' + attr(current) + '" selected>' + escapeHtml(current) + " (not found)</option>";
  groups.forEach(function (group) {
    if (group.items.length) html += '<optgroup label="' + attr(group.label) + '">' + optionsHtml(group.items, current) + "</optgroup>";
  });
  html += '<option value="' + OTHER_PATH + '">Type a path…</option></select>' +
    '<input type="text" class="text-in" data-path-typed="' + field + '" placeholder="' + attr(placeholder) +
    '" spellcheck="false" autocomplete="off" hidden>';
  return html;
}

function portGroups() {
  return [{ label: "Detected", items: foundFiles.serial_ports.map(function (port) {
    return [port.path, port.path + (port.description ? " · " + port.description : "")];
  }) }];
}

function csvGroups(first) {
  function items(kind) {
    return foundFiles.data_files.filter(function (f) { return f.kind === kind; }).map(function (f) {
      return [f.path, f.path + " · " + fileSize(f.size)];
    });
  }
  const logs = { label: "Flight logs", items: items("flight_log") };
  const other = { label: "Other CSV files", items: items("csv") };
  return first === "csv" ? [other, logs] : [logs, other];
}

function radioRowHtml(entry, index, count) {
  const simulated = SIM_KINDS.indexOf(entry.kind) >= 0;
  const name = entry.path_id || "radio";
  let html = '<div class="src" data-index="' + index + '">' +
    '<label class="src-cell"><span>Name</span><input type="text" class="text-in" data-src="path_id" value="' +
    attr(entry.path_id || "") + '" spellcheck="false" autocomplete="off"></label>' +
    '<label class="src-cell"><span>Link</span><select class="set-select" data-src="link">' +
    optionsHtml(LINK_CHOICES, entry.link || "LINK1") + "</select></label>" +
    '<label class="src-cell"><span>Type</span><select class="set-select" data-src="kind">' +
    optionsHtml([["serial", "Serial radio"], ["simulator", "Simulated"]], simulated ? "simulator" : "serial") +
    "</select></label>" +
    '<button type="button" class="src-remove" data-remove="' + index + '" aria-label="Remove ' + attr(name) +
    '" title="Remove"' + (count < 2 ? " disabled" : "") + ">✕</button>";

  if (simulated) {
    html += '<p class="src-note">Simulated. Shares the simulated rocket with every other simulated radio on its link.</p>';
  } else {
    html += '<div class="src-cell src-port"><span>Serial port</span>' +
      pathPickHtml("port", entry.port || "", portGroups(), "/dev/tty.usbserial-…", "Choose a port…") + "</div>" +
      '<label class="src-cell src-baud"><span>Baud</span><select class="set-select" data-src="baud">' +
      optionsHtml(BAUD_RATES.map(function (b) { return [b, String(b)]; }), entry.baud || 9600) + "</select></label>";
  }
  return html + "</div>";
}

function referenceHtml() {
  const reference = settingsInfo.reference;
  const cards = reference.radios.map(function (radio) {
    return '<div class="ref-card"><h4>' + escapeHtml(radio.name) + "</h4>" +
      radio.rows.map(function (pair) {
        const unset = pair[1] === null || pair[1] === undefined;
        return '<div class="ref-row' + (unset ? " unset" : "") + '"><span>' + pair[0] + "</span><b>" +
          (unset ? "not assigned" : escapeHtml(pair[1])) + "</b></div>";
      }).join("") + "</div>";
  }).join("");
  const unresolved = reference.unresolved.length
    ? '<p class="ref-warn">▲ Still unresolved: ' + reference.unresolved.join(", ") +
      ". Set them in groundstation/radio_config.py.</p>"
    : "";
  return '<section class="set-group"><details class="ref"><summary><span class="ref-title">Assigned radio settings</span>' +
    whenBadge("fixed") + "</summary>" + unresolved + '<div class="ref-grid">' + cards + "</div>" +
    '<p class="set-hint">From the official assignment row, and deliberately not editable. A radio set from the ' +
    "formula instead of these values hears nothing while looking healthy. Transmit power " +
    reference.tx_power_dbm.pad + " dBm on the pad, " + reference.tx_power_dbm.flight + " dBm in flight.</p></details></section>";
}

function renderLinkSettings() {
  if (!settingsInfo) return;
  const sources = draft.sources;
  const mode = sourceMode(sources);
  let body;

  if (mode === "sim") {
    body = '<p class="mode-note">Two simulated radios, LoRa and XBee, carry one simulated rocket. ' +
      "Nothing reaches real hardware, and telemetry starts by itself.</p>";
  } else if (mode === "radios") {
    const ports = foundFiles.serial_ports.length;
    body = '<div class="src-list">' + sources.map(function (entry, index) {
      return radioRowHtml(entry, index, sources.length);
    }).join("") + "</div>" +
      '<div class="src-tools"><button type="button" class="ghost-btn" id="addRadio">+ Add radio</button>' +
      '<button type="button" class="ghost-btn" id="rescanFiles">↻ Rescan ports</button>' +
      '<span class="scan-note">' + (ports
        ? ports + (ports === 1 ? " serial port" : " serial ports") + " found"
        : "No USB serial adapters found. Plug one in and rescan.") + "</span></div>";
  } else {
    const entry = sources.filter(function (s) { return s.kind === "replay"; })[0];
    const index = sources.indexOf(entry);
    body = '<div class="src replay-form" data-index="' + index + '">' +
      '<div class="src-cell src-wide"><span>Recorded log</span>' +
      pathPickHtml("path", entry.path || "", csvGroups("flight_log"), "logs/Flight_055.csv", "Choose a log…") + "</div>" +
      '<label class="src-cell"><span>Speed</span><select class="set-select" data-src="speed">' +
      optionsHtml(REPLAY_SPEEDS.map(function (s) { return [s, s + "×"]; }), entry.speed || 1) + "</select></label>" +
      '<label class="src-cell src-loop"><span>At the end</span><select class="set-select" data-src="loop">' +
      optionsHtml([["false", "Stop"], ["true", "Start again"]], String(!!entry.loop)) + "</select></label>" +
      "</div>" +
      '<div class="src-tools"><button type="button" class="ghost-btn" id="rescanFiles">↻ Rescan files</button>' +
      '<span class="scan-note">Replays exactly what was received, corrupt rows included.</span></div>';
  }

  el("setLinks").innerHTML =
    '<section class="set-group' + (isDirty("sources") ? " dirty" : "") + '" id="linkGroup">' +
    '<div class="set-group-head"><h3>Data source</h3>' + whenBadge("restart") + "</div>" +
    '<p class="set-hint">Where telemetry comes from. Saved straight away, used from the next restart.</p>' +
    choiceHtml("linkMode", "Data source", [["sim", "Simulator"], ["radios", "Radios"], ["replay", "Replay a log"]], mode) +
    '<div class="mode-body">' + body + "</div></section>" + referenceHtml();
}

function sourceAt(node) {
  const row = node.closest("[data-index]");
  return row ? draft.sources[Number(row.dataset.index)] : null;
}

function nextRadio() {
  const used = draft.sources.map(function (s) { return s.path_id; });
  const free = RADIO_SUGGESTIONS.filter(function (s) { return used.indexOf(s[0]) < 0; })[0];
  if (free) return { kind: "serial", link: free[1], path_id: free[0], description: free[2], port: "", baud: 9600 };
  let n = 1;
  while (used.indexOf("RADIO" + n) >= 0) n++;
  return { kind: "serial", link: "LINK1", path_id: "RADIO" + n, port: "", baud: 9600 };
}

el("setLinks").addEventListener("change", function (event) {
  const target = event.target;
  if (target.name === "linkMode") {
    draft.sources = linkDrafts[target.value];
    renderLinkSettings();
    settingsChanged();
    return;
  }

  const entry = sourceAt(target);
  if (!entry) return;

  if (target.dataset.path) {
    const typed = target.parentNode.querySelector('[data-path-typed="' + target.dataset.path + '"]');
    if (target.value === OTHER_PATH) {
      typed.hidden = false;
      typed.value = entry[target.dataset.path] || "";
      typed.focus();
      return;
    }
    typed.hidden = true;
    entry[target.dataset.path] = target.value;
  } else if (target.dataset.src === "kind") {
    const index = draft.sources.indexOf(entry);
    const fresh = { kind: target.value, link: entry.link || "LINK1", path_id: entry.path_id, description: entry.description || "" };
    if (target.value === "serial") { fresh.port = ""; fresh.baud = 9600; } else { fresh.seed = 11 + index; }
    draft.sources[index] = fresh;
    renderLinkSettings();
  } else if (target.dataset.src === "link") {
    entry.link = target.value;
  } else if (target.dataset.src === "baud" || target.dataset.src === "speed") {
    entry[target.dataset.src] = Number(target.value);
  } else if (target.dataset.src === "loop") {
    entry.loop = target.value === "true";
  }
  settingsChanged();
});

el("setLinks").addEventListener("input", function (event) {
  const target = event.target;
  const entry = sourceAt(target);
  if (!entry) return;
  if (target.dataset.src === "path_id") {
    // Path names appear in logs and on the links panel, so keep them plain.
    const clean = target.value.toUpperCase().replace(/[^A-Z0-9_]/g, "");
    if (clean !== target.value) target.value = clean;
    entry.path_id = clean;
  } else if (target.dataset.pathTyped) {
    entry[target.dataset.pathTyped] = target.value.trim();
  } else {
    return;
  }
  settingsChanged();
});

el("setLinks").addEventListener("click", function (event) {
  const target = event.target.closest("button");
  if (!target) return;
  if (target.id === "addRadio") {
    draft.sources.push(nextRadio());
    renderLinkSettings();
    settingsChanged();
  } else if (target.id === "rescanFiles") {
    target.disabled = true;
    loadFiles();
  } else if (target.dataset.remove !== undefined) {
    draft.sources.splice(Number(target.dataset.remove), 1);
    renderLinkSettings();
    settingsChanged();
  }
});

/* Pressure profile, an action rather than a setting */

function renderProfilePick() {
  const holder = el("profilePick");
  if (!holder) return;
  const chosen = holder.querySelector("select");
  const current = chosen && chosen.value !== OTHER_PATH ? chosen.value : "";
  holder.innerHTML = pathPickHtml("profile", current, csvGroups("csv"), "profiles/pressure.csv", "Choose a CSV…");
  holder.querySelector("select").addEventListener("change", function (event) {
    const typed = holder.querySelector("[data-path-typed]");
    typed.hidden = event.target.value !== OTHER_PATH;
    if (!typed.hidden) typed.focus();
  });
}

function renderProfileNow(data) {
  const now = el("profileNow");
  if (!now) return;
  const sim = data.control.simulation;
  now.textContent = sim.profile
    ? "Loaded: " + sim.profile + " · " + num(sim.points, 0) + " values"
    : "No profile loaded";
}

function loadProfile() {
  const holder = el("profilePick");
  const select = holder.querySelector("select");
  const path = select.value === OTHER_PATH
    ? holder.querySelector("[data-path-typed]").value.trim()
    : select.value;
  if (!path) { showProblems(["Choose a pressure profile to load."], "Not loaded"); return; }
  post("/sim/profile", { path: path }).then(function (result) {
    if (result.error) { showProblems([result.error], "Not loaded"); return; }
    showProblems([]);
    setSaveStatus("✓ Pressure profile loaded, " + num(result.points, 0) + " values", "ok");
  });
}

/* Saving, discarding and restarting */

function setSaveStatus(text, tone) {
  el("saveStatus").textContent = text;
  el("saveStatus").dataset.tone = tone || "";
}

function showProblems(problems, title) {
  const box = el("setProblems");
  box.hidden = !problems.length;
  box.innerHTML = problems.length
    ? "<b>✕ " + (title || "Not saved") + "</b><ul>" + problems.map(function (p) { return "<li>" + escapeHtml(humanise(p)) + "</li>"; }).join("") + "</ul>"
    : "";
}

function settingsChanged() {
  if (!settingsInfo) return;
  document.querySelectorAll("#settings [data-field]").forEach(function (field) {
    field.classList.toggle("dirty", isDirty(field.dataset.field));
  });
  const group = el("linkGroup");
  if (group) group.classList.toggle("dirty", isDirty("sources"));

  const count = dirtyKeys().length;
  el("saveButton").disabled = count === 0;
  el("discardButton").disabled = count === 0;
  if (count) setSaveStatus(count + (count === 1 ? " unsaved change" : " unsaved changes"), "dirty");
  else if (el("saveStatus").dataset.tone === "dirty") setSaveStatus("No unsaved changes");
}

function renderRestartBand() {
  const pending = settingsInfo.pending_restart;
  el("settingsDot").hidden = !pending.length;
  el("restartBand").hidden = !pending.length;
  if (!pending.length) return;
  el("restartWhat").textContent = "Saved but not running yet: " + pending.map(settingName).join(", ") + "." +
    (settingsInfo.can_restart ? "" : " Restart the ground station from the terminal.");
  el("restartButton").hidden = !settingsInfo.can_restart;
}

function loadSettings(keepDraft) {
  return fetch("/settings").then(function (response) { return response.json(); })
    .then(function (info) {
      const first = !settingsInfo;
      settingsInfo = info;
      if (!keepDraft || !draft) {
        draft = copyOf(info.values);
        resetLinkDrafts();
      }
      if (first) buildSettingFields();
      fillSettingFields();
      renderLinkSettings();
      renderRestartBand();
      settingsChanged();
    });
}

function loadFiles() {
  return fetch("/settings/files").then(function (response) { return response.json(); })
    .then(function (found) {
      foundFiles = found;
      if (settingsInfo) { renderLinkSettings(); renderProfilePick(); }
    });
}

el("saveButton").addEventListener("click", function () {
  const values = {};
  dirtyKeys().forEach(function (key) { values[key] = draft[key]; });
  el("saveButton").disabled = true;
  setSaveStatus("Saving…");

  post("/settings", { values: values }).then(function (result) {
    if (result.problems || result.error) {
      showProblems(result.problems || [result.error]);
      settingsChanged();
      return;
    }
    showProblems([]);
    let message = "✓ Saved.";
    if (result.applied.length) message += " Applied now: " + result.applied.map(settingName).join(", ") + ".";
    if (result.pending_restart.length) message += " Restart to use the rest.";
    if (!result.saved_to) message += " Not written to a file.";
    return loadSettings(false).then(function () { setSaveStatus(message, "ok"); });
  }).catch(function () {
    showProblems(["Could not reach the ground station. Nothing was saved."]);
    settingsChanged();
  });
});

el("discardButton").addEventListener("click", function () {
  draft = copyOf(settingsInfo.values);
  resetLinkDrafts();
  fillSettingFields();
  renderLinkSettings();
  showProblems([]);
  settingsChanged();
  setSaveStatus("Changes discarded");
});

el("restartButton").addEventListener("click", function () {
  const phrase = settingsInfo.restart_phrase;
  const waiting = settingsInfo.pending_restart.map(settingName).join(", ");
  openConfirm({
    title: "Restart the ground station",
    body: "Rebuilds the station with the saved settings (" + waiting + "). The charts and on-screen " +
      "history start again from empty. Log files are added to, never replaced. The uplink comes back " +
      "inhibited unless only the simulator is configured." +
      (phrase ? "  A flight log is open on real radios." : ""),
    phrase: phrase,
    danger: !!phrase,
    go: "Restart station",
    run: function (confirm) {
      setSaveStatus("Restarting…");
      post("/settings/restart", { confirm: confirm }).then(function (result) {
        if (result.error) { showProblems([result.error], "Not restarted"); setSaveStatus(""); return; }
        showProblems([]);
        return loadSettings(true).then(function () {
          setSaveStatus("✓ Station restarted with the saved settings", "ok");
        });
      });
    }
  });
});

/* Opening and closing */

function settingsOpen() { return el("settings").classList.contains("open"); }

function openSettings() {
  settingsReturnFocus = document.activeElement;
  el("settings").classList.add("open");
  el("settingsScrim").classList.add("open");
  // The page behind is out of reach while the drawer is open.
  document.querySelectorAll(".topbar, .status-band, .main").forEach(function (part) { part.inert = true; });
  syncPreferences();
  loadSettings(dirtyKeys().length > 0);
  loadFiles();
  el("settingsClose").focus();
}

function closeSettings() {
  el("settings").classList.remove("open");
  el("settingsScrim").classList.remove("open");
  document.querySelectorAll(".topbar, .status-band, .main").forEach(function (part) { part.inert = false; });
  if (settingsReturnFocus) settingsReturnFocus.focus();
}

el("settingsButton").addEventListener("click", openSettings);
el("settingsClose").addEventListener("click", closeSettings);
el("settingsScrim").addEventListener("click", closeSettings);
document.addEventListener("keydown", function (event) {
  if (event.key === "Escape" && settingsOpen() && el("modal").hidden) closeSettings();
});

// Fetched once up front so a restart left pending shows on the button.
loadSettings(false);

/* ------------------------------------------------------------------ render */

function render(data) {
  latest = data;
  const packet = data.telemetry.packet;
  const met = data.telemetry.met;

  el("teamId").textContent = data.team_id;
  el("met").textContent = met === null || met === undefined
    ? "--:--"
    : (met < 0 ? "T" : "T+") + clock(met);
  el("packets").textContent = num(data.telemetry.packets, 0);
  el("packetCount").textContent = packet ? "#" + packet.packet_count : "--";
  el("gnssTime").textContent = packet && packet.gnss_time ? packet.gnss_time : "--:--:--";

  renderFreshness(data);
  renderStateRail(data);
  renderReadouts(data);
  renderLinks(data);
  renderControl(data);
  renderShutoff(data);
  renderCommandLog(data);
  renderRejects(data);
  renderProfileNow(data);
  if (data.charts) renderCharts(data.charts);

  // The startup animation may now lift: there is real data underneath it.
  if (window.ArkaIntro) window.ArkaIntro.ready();
}

fetch("/commands").then(function (response) { return response.json(); })
  .then(function (data) {
    commandTable = data.commands;
    buildCommandPanel();
    if (latest) renderControl(latest);
  });

/* ------------------------------------------------------------------ stream */

if (location.search.indexOf("once") >= 0) {
  // Single frame, no stream. Used by tests and headless screenshots, which
  // cannot work while a connection is held open forever.
  fetch("/snapshot").then(function (response) { return response.json(); })
    .then(function (data) {
      document.body.dataset.link = "up";
      el("feedText").textContent = "Snapshot";
      render(data);
    });
} else {
  const stream = new EventSource("/events");

  stream.onopen = function () {
    document.body.dataset.link = "up";
    el("feedText").textContent = "Connected";
  };

  stream.onmessage = function (event) {
    render(JSON.parse(event.data));
  };

  stream.onerror = function () {
    // The browser reconnects on its own. What matters is that the operator can
    // see that this page is no longer being fed, separately from whether the
    // rocket's radio link is alive.
    document.body.dataset.link = "down";
    el("feedText").textContent = "Reconnecting";
    if (window.ArkaIntro) window.ArkaIntro.status("Waiting for the ground station");
  };
}

window.addEventListener("resize", redrawCharts);
