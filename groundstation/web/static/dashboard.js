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

const SERIES_COLORS = ["#3987e5", "#d95926", "#199e70"];
const AXIS_COLOR = "#7a8ba0";
const GRID_COLOR = "rgba(255,255,255,0.05)";

// A status is never colour alone. Each carries a glyph and a word.
const STATUS_GLYPH = {
  NOMINAL: "+", STALE: "!", LOST: "x", NO_DATA: "-", DISABLED: "o"
};

const charts = {};
let latest = null;

/* ----------------------------------------------------------------- helpers */

function el(id) { return document.getElementById(id); }

function num(value, digits) {
  if (value === null || value === undefined) return null;
  return value.toFixed(digits === undefined ? 1 : digits);
}

function clock(seconds) {
  if (seconds === null || seconds === undefined) return "--:--";
  const sign = seconds < 0 ? "-" : "";
  const total = Math.abs(Math.floor(seconds));
  const m = String(Math.floor(total / 60)).padStart(2, "0");
  const s = String(total % 60).padStart(2, "0");
  return sign + m + ":" + s;
}

function tile(label, value, unit) {
  const missing = value === null || value === undefined;
  const shown = missing ? "--" : value;
  const suffix = unit && !missing ? '<span class="u">' + unit + "</span>" : "";
  return (
    '<div class="tile' + (missing ? " missing" : "") + '">' +
    '<span class="tile-label">' + label + "</span>" +
    '<span class="tile-value">' + shown + suffix + "</span></div>"
  );
}

/* ------------------------------------------------------------- freshness */

function renderFreshness(data) {
  const telemetry = data.telemetry;
  const age = telemetry.age;
  const box = el("freshness");

  let level, text, glyph;
  if (age === null) {
    level = "nodata"; glyph = "o"; text = "Awaiting telemetry";
  } else if (telemetry.current) {
    level = "live"; glyph = "+"; text = "Telemetry live";
  } else if (age <= 3.0) {
    level = "stale"; glyph = "!"; text = "TELEMETRY STALE: values below are not current";
  } else {
    level = "lost"; glyph = "x"; text = "TELEMETRY LOST: values below are history, not live";
  }

  box.dataset.level = level;
  el("freshnessGlyph").textContent = glyph;
  el("freshnessText").textContent = text;
  el("freshnessAge").textContent =
    age === null ? "" : "last packet " + age.toFixed(1) + " s ago";

  document.body.dataset.fresh =
    level === "live" ? "live" : (level === "nodata" ? "nodata" : level);
}

/* ------------------------------------------------------------- state rail */

function renderStateRail(data) {
  const rail = el("stateRail");
  const mission = data.mission;

  if (data.states && data.states.length) STATES = data.states;
  if (!STATES.length) return;

  if (rail.children.length !== STATES.length) {
    rail.innerHTML = STATES.map(function (name, index) {
      return '<div class="state-step" data-code="' + index + '">' +
        '<span class="code">' + index + "</span>" +
        '<span class="name">' + name + "</span></div>";
    }).join("");
  }

  for (let index = 0; index < STATES.length; index++) {
    const step = rail.children[index];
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

/* ------------------------------------------------------------------ tiles */

function renderTiles(data) {
  const packet = data.telemetry.packet;
  const p = packet || {};

  el("tiles").innerHTML =
    tile("Altitude", num(p.altitude, 1), "m") +
    tile("Pressure", num(p.pressure, 0), "Pa") +
    tile("Temperature", num(p.temperature, 1), "C") +
    tile("Battery", num(p.voltage, 2), "V") +
    tile("Accel Z", num(p.accel_z, 2), "m/s2") +
    tile("Spin rate", num(p.gyro_spin_rate, 1), "deg/s");

  el("attitudeTiles").innerHTML =
    tile("Pitch", num(p.pitch, 1), "deg") +
    tile("Roll", num(p.roll, 1), "deg") +
    tile("Yaw", num(p.yaw, 1), "deg");

  const optional = p.optional || {};
  el("positionTiles").innerHTML =
    tile("Latitude", p.gnss_lat === null || p.gnss_lat === undefined ? null : p.gnss_lat.toFixed(6)) +
    tile("Longitude", p.gnss_lon === null || p.gnss_lon === undefined ? null : p.gnss_lon.toFixed(6)) +
    tile("GNSS alt", num(p.gnss_alt, 1), "m") +
    tile("Satellites", p.gnss_sats === null || p.gnss_sats === undefined ? null : p.gnss_sats) +
    tile("Kalman alt", optional.KALT === undefined ? null : optional.KALT, "m") +
    tile("Velocity", optional.VEL === undefined ? null : optional.VEL, "m/s");

  const link1 = data.aggregators.LINK1;
  el("integrityTiles").innerHTML =
    tile("Accepted", link1.accepted) +
    tile("Duplicates", link1.duplicates) +
    tile("Rejected", link1.rejected) +
    tile("Missing", link1.missing);
}

/* ------------------------------------------------------------------ links */

function badge(status) {
  return '<span class="badge" data-status="' + status + '">' +
    '<span class="glyph">' + (STATUS_GLYPH[status] || "?") + "</span>" +
    status.replace("_", " ") + "</span>";
}

function renderLinks(data) {
  const order = ["LINK1", "LINK2", "LINK3"];
  el("links").innerHTML = order.map(function (id) {
    const link = data.links[id];
    if (!link) return "";

    const paths = link.paths.map(function (path) {
      return '<div class="path">' +
        '<span class="path-id">' + path.path_id + "</span>" +
        badge(path.data_status) +
        '<span class="path-rate">' + path.rate.toFixed(1) + " Hz</span></div>";
    }).join("");

    // Losing redundancy is not a failure yet, but it is the last warning
    // before one, so it is called out explicitly.
    const warn = link.carrying_alone
      ? '<div class="link-warn">! redundancy lost, ' + link.carrying_alone + " carrying alone</div>"
      : "";

    return '<div class="link"><div class="link-head">' +
      '<span class="link-name">' + link.name + "</span>" +
      badge(link.status) + "</div>" +
      (paths ? '<div class="link-paths">' + paths + "</div>" : "") +
      warn + "</div>";
  }).join("");
}

/* ----------------------------------------------------------------- charts */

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

  const series = this.data.series.filter(function (s) { return s.points.length > 0; });
  if (!series.length) {
    ctx.fillStyle = AXIS_COLOR;
    ctx.font = "11px ui-monospace, monospace";
    ctx.fillText("no data yet", 10, height / 2);
    return;
  }

  const padLeft = 44, padRight = 10, padTop = 8, padBottom = 20;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;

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
  const span = maxY - minY;
  minY -= span * 0.08;
  maxY += span * 0.08;

  function sx(value) { return padLeft + ((value - minX) / (maxX - minX)) * plotW; }
  function sy(value) { return padTop + plotH - ((value - minY) / (maxY - minY)) * plotH; }

  // Recessive grid and axis labels.
  ctx.font = "10px ui-monospace, monospace";
  ctx.fillStyle = AXIS_COLOR;
  ctx.strokeStyle = GRID_COLOR;
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const value = minY + ((maxY - minY) * i) / 4;
    const y = Math.round(sy(value)) + 0.5;
    ctx.beginPath();
    ctx.moveTo(padLeft, y);
    ctx.lineTo(width - padRight, y);
    ctx.stroke();
    ctx.textAlign = "right";
    ctx.fillText(value.toFixed(Math.abs(maxY) < 10 ? 1 : 0), padLeft - 6, y + 3);
  }
  ctx.textAlign = "center";
  for (let i = 0; i <= 4; i++) {
    const value = minX + ((maxX - minX) * i) / 4;
    ctx.fillText(value.toFixed(0) + "s", sx(value), height - 6);
  }

  // 2px lines, no per point markers.
  series.forEach(function (s, index) {
    ctx.strokeStyle = SERIES_COLORS[index % SERIES_COLORS.length];
    ctx.lineWidth = 2;
    ctx.lineJoin = "round";
    ctx.beginPath();
    s.points.forEach(function (point, i) {
      const x = sx(point[0]), y = sy(point[1]);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
  });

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
    if (best) readings.push({ label: s.label, point: best, color: SERIES_COLORS[index % SERIES_COLORS.length] });
  });
  if (!readings.length) return;

  const x = sx(readings[0].point[0]);
  ctx.strokeStyle = "rgba(255,255,255,0.28)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(x, padTop);
  ctx.lineTo(x, padTop + plotH);
  ctx.stroke();

  readings.forEach(function (reading) {
    ctx.fillStyle = reading.color;
    ctx.beginPath();
    ctx.arc(x, sy(reading.point[1]), 3.5, 0, Math.PI * 2);
    ctx.fill();
    // 2px surface ring so overlapping marks stay separable.
    ctx.strokeStyle = "#0d1120";
    ctx.lineWidth = 2;
    ctx.stroke();
  });

  const tip = el("tooltip");
  const lines = [readings[0].point[0].toFixed(1) + " s"];
  readings.forEach(function (reading) {
    lines.push(reading.label + "  " + reading.point[1].toFixed(2));
  });
  tip.textContent = lines.join("\n");
  tip.hidden = false;
  tip.style.left = (this.hover.clientX + 14) + "px";
  tip.style.top = (this.hover.clientY + 14) + "px";
};

function renderThrustExtras(chartData) {
  const summary = chartData.summary || {};
  const chips = el("thrustChips");
  const note = el("thrustNote");
  if (!chips || !note) return;

  if (summary.peak_n === null || summary.peak_n === undefined) {
    chips.innerHTML = '<span class="chip">awaiting launch</span>';
  } else {
    chips.innerHTML =
      '<span class="chip">Peak <b>' + summary.peak_n.toFixed(0) + "</b> N</span> " +
      '<span class="chip">Impulse <b>' + summary.impulse_ns.toFixed(0) + "</b> Ns</span>" +
      (summary.burn_s
        ? ' <span class="chip">Burn <b>' + summary.burn_s.toFixed(1) + "</b> s</span>"
        : "");
  }

  const baseline = chartData.pad_baseline_n;
  note.innerHTML =
    "<b>derived, not measured:</b> " + (chartData.derived_from || "") + "." +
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
            '<span class="legend-swatch" style="background:' +
            SERIES_COLORS[index % SERIES_COLORS.length] + '"></span>' + s.label + "</span>";
        }).join("");
      }
    }
  });
}

/* ---------------------------------------------------------------- commands */

const CATEGORIES = [
  ["telemetry", "Telemetry"],
  ["calibration", "Calibration"],
  ["radio", "Radio"],
  ["simulation", "Simulation mode"],
  ["launch", "Launch control"]
];

let commandTable = [];
let pendingCommand = null;

function post(path, body) {
  return fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {})
  }).then(function (response) { return response.json(); });
}

function buildCommandPanel() {
  const holder = el("cmdGroups");
  holder.innerHTML = CATEGORIES.map(function (entry) {
    const group = commandTable.filter(function (c) { return c.category === entry[0]; });
    if (!group.length) return "";
    const buttons = group.map(function (spec) {
      const classes = ["cmd"];
      if (spec.danger) classes.push("danger");
      if (spec.provisional) classes.push("provisional");
      const title = spec.description
        ? spec.description + "  [" + spec.text + "]"
        : spec.text;
      return '<button type="button" class="' + classes.join(" ") +
        '" data-key="' + spec.key + '" title="' + title.replace(/"/g, "&quot;") +
        '">' + spec.label + "</button>";
    }).join("");
    return '<div class="cmd-group"><div class="cmd-group-title">' + entry[1] +
      "</div>" + '<div class="cmd-row">' + buttons + "</div></div>";
  }).join("");

  holder.querySelectorAll(".cmd").forEach(function (button) {
    button.addEventListener("click", function () {
      askThenSend(button.dataset.key);
    });
  });
}

function specOf(key) {
  return commandTable.filter(function (c) { return c.key === key; })[0];
}

function askThenSend(key) {
  const spec = specOf(key);
  if (!spec) return;

  pendingCommand = spec;
  el("modalTitle").textContent = spec.label;

  let body = spec.description || "This command will be transmitted now.";
  if (spec.provisional) {
    body += "  This wire format is provisional and still has to be agreed " +
      "with the avionics team.";
  }
  if (spec.unconfirmable) {
    body += "  The result cannot be verified from the ground.";
  }
  el("modalBody").textContent = body;
  el("modalWire").textContent = spec.text;

  const needsPhrase = !!spec.confirm_phrase;
  el("modalPhraseRow").hidden = !needsPhrase;
  el("modalPhraseWord").textContent = spec.confirm_phrase;
  el("modalPhrase").value = "";
  el("modalGo").disabled = needsPhrase;

  el("modal").hidden = false;
  if (needsPhrase) el("modalPhrase").focus();
}

function closeModal() {
  el("modal").hidden = true;
  pendingCommand = null;
}

el("modalCancel").addEventListener("click", closeModal);

el("modalPhrase").addEventListener("input", function () {
  if (!pendingCommand) return;
  el("modalGo").disabled =
    el("modalPhrase").value.trim().toUpperCase() !== pendingCommand.confirm_phrase;
});

el("modalGo").addEventListener("click", function () {
  if (!pendingCommand) return;
  const key = pendingCommand.key;
  const confirm = pendingCommand.confirm_phrase
    ? el("modalPhrase").value.trim().toUpperCase()
    : null;
  closeModal();
  post("/command", { key: key, confirm: confirm });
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
  el("txTitle").textContent = armed ? "UPLINK ARMED" : "UPLINK INHIBITED";
  el("txButton").textContent = armed ? "INHIBIT" : "ARM UPLINK";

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

  el("cmdGroups").querySelectorAll(".cmd").forEach(function (button) {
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
    chip.innerHTML = '<span class="chip">TX deadline idle</span>';
    return;
  }
  const remaining = shutoff.remaining;
  const label = shutoff.expired
    ? "TX DEADLINE PASSED"
    : "Silence in " + clock(remaining);
  chip.innerHTML = '<span class="chip"><b>' + label + "</b></span>";
}

function renderCommandLog(data) {
  const rows = data.commands.slice().reverse();
  el("cmdLog").innerHTML = rows.length === 0
    ? '<div class="rejects-empty">no commands sent</div>'
    : rows.map(function (row) {
        const note = row.confirmation
          ? row.confirmation.toLowerCase()
          : (row.detail || "");
        return '<div class="cmd-log-row" data-status="' + row.status + '">' +
          '<span class="cmd-log-name">' + row.label + "</span>" +
          '<span class="cmd-log-status">' + row.status + "</span>" +
          '<span class="cmd-log-detail">' + note + "</span></div>";
      }).join("");
}

function renderRejects(data) {
  const rejects = data.rejects || [];
  el("rejects").innerHTML = rejects.length === 0
    ? '<div class="rejects-empty">no rejected packets</div>'
    : rejects.map(function (item) {
        return '<div class="reject"><div class="reject-head">' +
          item.path_id + "  " + item.reasons.join("; ") + "</div>" +
          '<div class="reject-raw">' + item.raw
            .replace(/&/g, "&amp;").replace(/</g, "&lt;") + "</div></div>";
      }).join("");
}

/* ------------------------------------------------------------------ render */

function render(data) {
  latest = data;
  const packet = data.telemetry.packet;

  el("teamId").textContent = data.team_id;
  el("met").textContent = clock(data.telemetry.met);
  el("packets").textContent = data.telemetry.packets;
  el("packetCount").textContent = packet ? packet.packet_count : "--";
  el("gnssTime").textContent = packet && packet.gnss_time ? packet.gnss_time : "--:--:--";
  el("maxAlt").textContent =
    data.telemetry.max_altitude === null ? "--" : data.telemetry.max_altitude.toFixed(1);

  renderFreshness(data);
  renderStateRail(data);
  renderTiles(data);
  renderLinks(data);
  renderControl(data);
  renderShutoff(data);
  renderCommandLog(data);
  renderRejects(data);
  if (data.charts) renderCharts(data.charts);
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
      el("feedText").textContent = "SNAPSHOT";
      render(data);
    });
} else {
  const stream = new EventSource("/events");

  stream.onopen = function () {
    document.body.dataset.link = "up";
    el("feedText").textContent = "CONNECTED";
  };

  stream.onmessage = function (event) {
    render(JSON.parse(event.data));
  };

  stream.onerror = function () {
    // The browser reconnects on its own. What matters is that the operator can
    // see that this page is no longer being fed, separately from whether the
    // rocket's radio link is alive.
    document.body.dataset.link = "down";
    el("feedText").textContent = "RECONNECTING";
  };
}

window.addEventListener("resize", function () {
  Object.keys(charts).forEach(function (key) { charts[key].draw(); });
});
