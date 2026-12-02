// JavaScript; diagnostics.js; desktop browsers; live battery and encoder panel.
"use strict";
(() => {
  const container = document.getElementById("robotDiagnostics");
  if (!container) return;
  let snapshot = null, pending = false, visible = !document.hidden;
  let statusConnected = null, generation = 0, requestSerial = 0, appliedSerial = 0;
  let statusState = null, statusVersion = 0, zeroStatusVersion = -1, telemetryVersion = 0;
  let receiptDeadline = 0, telemetryDeadline = 0, batteryDeadline = 0;
  let telemetryAge = null, telemetryReceivedAt = 0, zeroPending = false;
  const RECEIPT_TIMEOUT_MS = 2500;
  const motorDeadlines = new Map(), deviceDeadlines = new Map();
  const liveReadings = new Map();
  const cells = new Map();
  container.innerHTML = '<div class="diagnostics-head"><h2>Robot health</h2><button class="btn btn-small" id="refreshDiagnostics">Refresh</button></div>' +
    '<div class="battery-card"><span class="battery-icon" aria-hidden="true"><i id="batteryFill"></i></span>' +
    '<strong id="batteryPercent">—</strong><span id="batteryCaption">Connect to read battery</span></div>' +
    '<div class="motor-grid" id="motorGrid"></div><p class="small muted" id="diagnosticsAge" aria-live="polite">Waiting for telemetry</p>';
  const grid = document.getElementById("motorGrid");
  for (const port of "ABCDEF") {
    const card = document.createElement("div");
    card.className = "motor-card";
    const letter = document.createElement("b"); letter.textContent = port; letter.className = "motor-port";
    const role = document.createElement("span"); role.className = "motor-role";
    const reading = document.createElement("strong"); reading.textContent = "—";
    const extra = document.createElement("small"); extra.textContent = "No reading";
    const zero = document.createElement("button"); zero.className = "btn btn-small"; zero.textContent = "Zero encoder"; zero.hidden = true; zero.disabled = true;
    zero.onclick = () => window.robotDiagnostics.zero(cells.get(port).index);
    card.append(letter, role, reading, extra, zero); grid.append(card);
    cells.set(port, {card, role, reading, extra, zero, index: null});
  }
  const apiCall = (name, body) => api(name, body);
  function canZero(value) {
    return value?.connected && value.fresh && value.can_zero && zeroStatusVersion === statusVersion &&
      statusConnected !== false && !statusState?.recording && !statusState?.busy &&
      !statusState?.estop && statusState?.controls !== false;
  }
  function render(value) {
    const percentage = value.battery_percent;
    document.getElementById("batteryPercent").textContent = percentage == null ? "—" : `${percentage}%`;
    document.getElementById("batteryFill").style.width = `${percentage ?? 0}%`;
    container.classList.toggle("battery-low", percentage != null && percentage <= 20);
    document.getElementById("batteryCaption").textContent = !value.connected ? "Disconnected" :
      percentage == null ? "Battery reading unavailable" : value.battery_stale ? "Last known battery · stale" :
      value.simulated ? "Simulated battery" : percentage <= 20 ? "Low battery" : "Hub battery";
    for (const motor of value.motors) {
      const cell = cells.get(motor.port);
      if (!cell) continue;
      cell.role.textContent = motor.name;
      cell.reading.textContent = motor.present === false ? "No motor" : motor.relative_deg == null ? "—" : `${motor.relative_deg}°`;
      cell.extra.textContent = motor.absolute_deg != null ? `Absolute ${motor.absolute_deg}°${motor.device_stale ? " · stale" : ""}` :
        motor.stale && (motor.relative_deg != null || motor.present === false) ? "Last known · stale" :
        motor.relative_deg != null ? "Relative encoder" : "Awaiting reading";
      cell.card.classList.toggle("stale", motor.stale);
      cell.card.classList.toggle("unassigned", motor.role === "unassigned");
      cell.index = motor.attachment_index;
      cell.zero.hidden = cell.index == null;
      cell.zero.disabled = zeroPending || !canZero(value) || motor.stale || motor.present !== true;
      if (motor.role === "left_drive") document.getElementById("tLeftLabel").textContent = `Left · ${motor.port}`;
      if (motor.role === "right_drive") document.getElementById("tRightLabel").textContent = `Right · ${motor.port}`;
    }
    document.getElementById("diagnosticsAge").textContent = !value.connected ? "Connect to inspect motors" :
      value.telemetry_age_s == null ? "Waiting for encoder telemetry" :
      `${value.fresh ? "Live" : "Stale"} encoder readings · ${(value.telemetry_age_s * 1000).toFixed(0)} ms old`;
  }

  function expire(message, disconnected = false) {
    receiptDeadline = 0;
    if (disconnected) liveReadings.clear();
    if (!snapshot) return;
    snapshot.fresh = false; snapshot.can_zero = false; snapshot.battery_stale = true;
    if (disconnected) {
      snapshot.connected = false; snapshot.battery_percent = null;
      snapshot.battery_age_s = null; snapshot.telemetry_age_s = null;
    }
    for (const motor of snapshot.motors) {
      motor.stale = true; motor.device_stale = true;
      if (motor.present === true || disconnected) motor.present = null;
      if (disconnected) {
        motor.relative_deg = null; motor.absolute_deg = null; motor.speed_percent = null;
        motor.age_s = null; motor.device_age_s = null;
      }
    }
    render(snapshot);
    if (message) document.getElementById("diagnosticsAge").textContent = message;
  }

  function deadline(fresh, age, limit, receivedAt) {
    return fresh && Number.isFinite(age) && age >= 0 ? receivedAt + Math.max(0, limit - age) * 1000 : receivedAt;
  }

  function checkFreshness() {
    if (!snapshot || !receiptDeadline) return;
    const now = performance.now();
    if (now >= receiptDeadline) { expire("Diagnostics updates expired · stale"); return; }
    if (telemetryAge != null) snapshot.telemetry_age_s = telemetryAge + (now - telemetryReceivedAt) / 1000;
    if (now >= telemetryDeadline) { snapshot.fresh = false; snapshot.can_zero = false; }
    if (now >= batteryDeadline) snapshot.battery_stale = true;
    for (const motor of snapshot.motors) {
      if (now >= motorDeadlines.get(motor.port)) {
        motor.stale = true;
        if (motor.present === true) motor.present = null;
      }
      if (now >= deviceDeadlines.get(motor.port)) motor.device_stale = true;
    }
    render(snapshot);
  }

  function accept(value, request) {
    const {requestedAt} = request, now = performance.now();
    const newerTelemetry = telemetryVersion > request.telemetryVersion;
    snapshot = value;
    zeroStatusVersion = request.statusVersion;
    if (statusConnected === false || !value.connected) { expire(null, true); return; }
    const telemetryLimit = value.telemetry_timeout_s ?? 0.5, deviceLimit = value.device_timeout_s ?? 5;
    receiptDeadline = now + RECEIPT_TIMEOUT_MS;
    if (newerTelemetry) {
      value.fresh = now < telemetryDeadline;
    } else {
      telemetryAge = value.telemetry_age_s; telemetryReceivedAt = requestedAt;
      telemetryDeadline = deadline(value.fresh, telemetryAge, telemetryLimit, requestedAt);
    }
    batteryDeadline = deadline(!value.battery_stale, value.battery_age_s, deviceLimit, requestedAt);
    for (const motor of value.motors) {
      const age = motor.age_s === undefined ? value.telemetry_age_s : motor.age_s;
      motorDeadlines.set(motor.port, deadline(!motor.stale, age, motor.role === "unassigned" ? deviceLimit : telemetryLimit, requestedAt));
      deviceDeadlines.set(motor.port, deadline(!motor.device_stale, motor.device_age_s, deviceLimit, requestedAt));
      const live = liveReadings.get(motor.port);
      // HTTP has no shared sample sequence with websocket telemetry. Preserve
      // samples received since this request began, including their original expiry.
      if (live && live.version > request.telemetryVersion && live.role === motor.role) {
        motor.relative_deg = live.reading === -999999 ? null : live.reading;
        motor.stale = now >= live.deadline;
        motor.present = live.reading === -999999 ? false : motor.stale ? null : true;
        motor.age_s = (now - live.receivedAt) / 1000;
        motorDeadlines.set(motor.port, live.deadline);
        if (motor.present === false) {
          motor.absolute_deg = null; motor.speed_percent = null; motor.device_stale = true;
        }
      }
    }
    checkFreshness();
  }

  async function load(name, body) {
    const epoch = generation, serial = ++requestSerial;
    const request = {requestedAt: performance.now(), telemetryVersion, statusVersion};
    try {
      const value = await apiCall(name, body);
      if (epoch !== generation || serial < appliedSerial) return;
      appliedSerial = serial;
      accept(value, request);
    } catch (error) {
      if (epoch !== generation || serial < appliedSerial) return;
      appliedSerial = serial;
      expire("App connection unavailable · readings stale");
      throw error;
    }
  }

  async function poll() {
    if (pending || !visible) return;
    pending = true;
    try { await load("diagnostics"); }
    catch { /* load expires the last snapshot before reporting the failure. */ }
    finally { pending = false; }
  }
  window.robotDiagnostics = {
    async refresh() {
      const button = document.getElementById("refreshDiagnostics"); button.disabled = true;
      try { await load("refresh_diagnostics", {}); }
      catch (error) { toast(error.message, true); }
      finally { button.disabled = false; }
    },
    async zero(index) {
      checkFreshness();
      const motor = snapshot?.motors.find((item) => item.attachment_index === index);
      if (zeroPending || !canZero(snapshot) || !motor || motor.stale || motor.present !== true) {
        toast("Wait for a fresh, present attachment before zeroing", true); return;
      }
      zeroPending = true; render(snapshot);
      try { releaseAll("zero attachment"); await load("zero_motor", {index}); }
      catch (error) { toast(error.message, true); }
      finally { zeroPending = false; if (snapshot) render(snapshot); }
    },
  };
  document.getElementById("refreshDiagnostics").onclick = () => window.robotDiagnostics.refresh();
  document.addEventListener("robot-telemetry", (event) => {
    checkFreshness();
    if (!snapshot?.connected || !receiptDeadline || statusConnected === false) return;
    const t = event.detail;
    const values = {left_drive: t.left, right_drive: t.right, attachment_1: t.att?.[0], attachment_2: t.att?.[1]};
    if (!Object.values(values).some(Number.isFinite)) return;
    const now = performance.now();
    telemetryVersion++;
    telemetryAge = 0; telemetryReceivedAt = now;
    telemetryDeadline = now + (snapshot.telemetry_timeout_s ?? 0.5) * 1000;
    snapshot.telemetry_age_s = 0; snapshot.fresh = true;
    for (const motor of snapshot.motors) {
      const reading = values[motor.role];
      if (!Number.isFinite(reading)) continue;
      liveReadings.set(motor.port, {role: motor.role, reading, version: telemetryVersion,
        receivedAt: now, deadline: telemetryDeadline});
      motor.relative_deg = reading === -999999 ? null : reading;
      motor.present = reading !== -999999; motor.stale = false;
      motor.age_s = 0; motorDeadlines.set(motor.port, telemetryDeadline);
      if (!motor.present) {
        motor.absolute_deg = null; motor.speed_percent = null; motor.device_stale = true;
      }
    }
    render(snapshot);
  });
  document.addEventListener("robot-status", (event) => {
    const connected = event.detail?.status === "connected";
    const next = {connected, recording: !!event.detail?.recording, busy: event.detail?.busy || "",
      estop: !!event.detail?.estop, controls: event.detail?.controls !== false};
    // A snapshot started under another control owner cannot authorize zeroing,
    // even if that owner has released control again before the response arrives.
    if (!statusState || Object.keys(next).some((key) => next[key] !== statusState[key])) statusVersion++;
    statusState = next;
    if (connected !== statusConnected) { generation++; liveReadings.clear(); }
    statusConnected = connected;
    if (!connected) expire(null, true);
    else if (snapshot) render(snapshot);
    poll();
  });
  document.addEventListener("robot-settings", () => {
    generation++; liveReadings.clear(); expire("Refreshing motor assignments"); poll();
  });
  document.addEventListener("visibilitychange", () => { visible = !document.hidden; checkFreshness(); if (visible) poll(); });
  setInterval(checkFreshness, 100);
  setInterval(poll, 1000);
  poll();
})();
