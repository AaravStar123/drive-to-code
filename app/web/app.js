"use strict";
// FLL Drive Recorder UI. All robot logic lives in Python; this file only
// shows state and sends named control actions. Safety: held actions are re-sent
// every 100 ms; if that stops (tab hidden, crash) the server stops the robot.

const $ = (id) => document.getElementById(id);
const state = {
  status: { mode: "none", status: "disconnected", controls: false, estop: false, recording: false, speed: 25, max_speed: 100 },
  route: { movements: [], summary: {}, code: "", warnings: [] },
  tel: null, trail: [], selected: -1, tab: "route", fullProgram: "",
  preview: null, settings: null, routeGeneration: 0, fullReady: false,
  drafts: new Map(), selectedId: null,
};
let ws = null;

// ------------------------------------------------------------- websocket
function connectWs() {
  const socket = new WebSocket(`${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/ws`);
  ws = socket;
  socket.onopen = () => {
    if (socket !== ws) return;
    state.acceptedRouteVersion = null;
    releaseAll("websocket opened"); log("UI connected to app.");
  };
  socket.onmessage = (ev) => {
    if (socket !== ws) return;
    try { onMessage(JSON.parse(ev.data)); } catch (error) { log(`UI update failed: ${error.message}`, "error"); }
  };
  socket.onclose = () => {
    if (socket !== ws) return;
    state.pendingMove = null;
    releaseAll("websocket lost"); controls.setEnabled(false);
    state.status = { ...state.status, controls: false, status: "disconnected" }; renderStatus(); emitRobotEvent("robot-status", state.status);
    setBanner("err", "Lost connection to the app (is launcher still running?). Reconnecting…");
    setTimeout(connectWs, 1000);
  };
}
function send(msg) { if (ws && ws.readyState === 1) { ws.send(JSON.stringify(msg)); return true; } return false; }

function onMessage(m) {
  if (m.type === "status") {
    const old = state.status;
    if (old.estop !== m.estop || old.controls !== m.controls || old.status !== m.status) releaseAll("robot state changed");
    state.status = m; renderStatus(); emitRobotEvent("robot-status", m);
  }
  else if (m.type === "route") {
    // HTTP replacements and WS broadcasts share the server's monotonic route version.
    if (Number.isSafeInteger(m.route_version)) {
      if (state.acceptedRouteVersion != null && m.route_version <= state.acceptedRouteVersion) return;
      state.acceptedRouteVersion = m.route_version;
    }
    rememberDraft();
    const identity = state.selectedId;
    state.route = { ...m, movements: Array.isArray(m.movements) ? m.movements : [] };
    if (state.pendingMove?.matches(state.route)) state.pendingMove = null;
    state.routeReplacement?.accept(state.route);
    if (identity) state.selected = state.route.movements.findIndex((movement) => movement.id === identity);
    state.selectedId = state.route.movements[state.selected]?.id || null;
    const ids = new Set(state.route.movements.map((movement) => movement.id));
    for (const [id, draft] of state.drafts) {
      const movement = state.route.movements.find((item) => item.id === id);
      if (!ids.has(id) || (draft.pending && Object.entries(draft.pending).every(([key, value]) => String(movement[key] ?? "") === String(value)))) state.drafts.delete(id);
    }
    invalidateFull(); renderRoute(); if (state.tab === "full" && !routeLoading) loadFull();
  }
  else if (m.type === "telemetry") { onTelemetry(m); emitRobotEvent("robot-telemetry", m); }
  else if (m.type === "log") { log(m.text, m.level, m.time); }
  else if (m.type === "error") { toast(m.text, true); }
}
function emitRobotEvent(name, detail) { if (typeof CustomEvent === "function") document.dispatchEvent(new CustomEvent(name, { detail })); }
function acceptSettings(settings) { state.settings = settings; emitRobotEvent("robot-settings", settings); return settings; }

// ------------------------------------------------------------- controls
const ACTION_BUTTONS = {
  record_toggle: "btnRecord", undo: "btnUndo", redo: "btnRedo", connect: "btnConnect", disconnect: "btnDisconnect",
  settings: "btnSettings", setup: "btnSetup", controls: "btnControls", logs: "btnLogs", quit: "btnQuit",
  export: "btnExport", copy: "btnCopy", preview: "btnPreview", run: "btnRun", restart_receiver: "btnRestart",
  save_route: "btnSave", open_route: "btnOpen", new_route: "btnNew", zero_attachments: "btnZeroAtt",
  insert: "btnInsert", delete: "edDelete", duplicate: "edDup", move_up: "edUp", move_down: "edDown",
  convert: "edConvert", apply: "edApply", clear_route: "btnClearRoute", clear_trail: "btnClearTrail",
  toggle_trail: "showTrail", toggle_route: "showRoute",
  refresh_diagnostics: "refreshDiagnostics",
};
const controls = Controls.createBrowser({
  onHolds(actions) { send({ type: "actions", actions }); renderPad(); },
  onAction(action) {
    if (action === "stop") stop();
    else if (action === "estop") estop();
    else if (action === "clear_estop") clearEstop();
    else if (/^speed(25|40|60|75)$/.test(action)) setSpeed(clampSpeed(+action.slice(5)));
    else if (action === "unified_toggle") setUnified(!state.status.attachments?.unified);
    else if (action === "speed_up" || action === "speed_down") stepSpeed(action === "speed_up" ? 1 : -1);
    else if (action === "refresh_diagnostics") window.robotDiagnostics?.refresh();
    else if (action === "zero_attachment_1" || action === "zero_attachment_2") window.robotDiagnostics?.zero(action === "zero_attachment_1" ? 0 : 1);
    else {
      const button = $(ACTION_BUTTONS[action]);
      if (button && !button.disabled && !button.closest(".hidden") && button.getClientRects().length) button.click();
    }
  },
  onRelease(reason) { for (const message of releaseMessages(reason)) send(message); renderPad(); },
  onProfileChange() { renderControlLabels(); renderUnified(); if (state.status.estop) renderStatus(); },
});
window.driveControls = controls;
// Releases caused by the server's own state change (for example "preparing recording")
// only clear held actions. Sending focus_lost there would stop the robot again and
// cancel the server work that caused the change, so recording could never start.
const SERVER_STATE_RELEASES = new Set(["robot state changed", "websocket opened", "websocket lost"]);
function releaseMessages(reason) {
  const messages = [{ type: "actions", actions: [] }];
  if (!SERVER_STATE_RELEASES.has(reason)) messages.push({ type: "focus_lost", reason });
  return messages;
}
function releaseAll(reason) { controls.releaseAll(reason); }
window.addEventListener("beforeunload", () => send({ type: "stop" }));
// Mobile Safari and back/forward-cache navigations may skip beforeunload.
window.addEventListener("pagehide", () => { releaseAll("page hidden"); send({ type: "stop" }); });
setInterval(() => { if (controls.active.size) send({ type: "actions", actions: [...controls.active] }); }, 100);

const LEGACY_PAD_ACTIONS = { w: "drive_forward", s: "drive_reverse", a: "turn_left", d: "turn_right", shift: "precision", q: "attachment_1_reverse", e: "attachment_1_forward", z: "attachment_2_reverse", x: "attachment_2_forward" };
document.querySelectorAll(".key[data-keys]").forEach((element) => {
  element.dataset.actions = element.dataset.keys.split(" ").map((key) => LEGACY_PAD_ACTIONS[key]).filter(Boolean).join(" ");
  delete element.dataset.keys;
});
controls.bindPad(document.querySelectorAll(".key[data-actions]"));
$("padStop").textContent = "STOP";
$("padStop").setAttribute("role", "button"); $("padStop").tabIndex = 0;
$("padStop").onclick = stop;
$("padStop").addEventListener("keydown", (event) => { if (["Enter", "Space"].includes(event.code)) { event.preventDefault(); stop(); } });
function renderPad() {
  const active = controls.active;
  document.querySelectorAll(".key[data-actions]").forEach((el) => {
    el.classList.toggle("active", el.dataset.actions.split(" ").every((action) => active.has(action)));
  });
  $("precisionTag").classList.toggle("hidden", !active.has("precision"));
}
function stop() { releaseAll("stop"); send({ type: "stop" }); }
function estop() { releaseAll("estop"); controls.setEnabled(false); send({ type: "estop" }); }
function clearEstop() { releaseAll("rearm"); send({ type: "clear_estop" }); }
$("btnEstop").onclick = estop;
$("btnClearEstop").onclick = clearEstop;
if ($("btnControls")) $("btnControls").onclick = () => controls.open();
if ($("btnSetup")) $("btnSetup").onclick = () => { releaseAll("robot setup"); window.openRobotSetup?.(); };

function renderControlLabels() {
  document.querySelectorAll(".key[data-actions]").forEach((el) => {
    const actions = el.dataset.actions.split(" ");
    const labels = actions.map((action) => Controls.ACTIONS.find((a) => a.id === action).label);
    el.title = actions.map((action, i) => `${labels[i]}: ${controls.label(action)}`).join(" + ");
    el.setAttribute("aria-label", labels.join(" + "));
    if (actions.length === 1) el.querySelector("b").textContent = controls.label(actions[0], false);
  });
  for (const [action, id] of Object.entries(ACTION_BUTTONS)) {
    const button = $(id); if (!button) continue;
    const info = Controls.ACTIONS.find((a) => a.id === action);
    if (!info) continue;
    button.title = `${info.label} · ${controls.label(action)}`;
    if (button.tagName === "BUTTON") {
      let hint = button.querySelector("kbd");
      if (!hint && controls.profile.bindings[action].length) { hint = document.createElement("kbd"); button.append(hint); }
      if (hint) { hint.className = "control-shortcut"; hint.textContent = controls.label(action, false); hint.hidden = !controls.profile.bindings[action].length; }
    }
  }
  $("padStop").title = `Stop now · ${controls.label("stop")}`;
  $("btnEstop").querySelector("small").textContent = `${controls.label("estop")} · emergency`;
  $("btnClearEstop").textContent = `Clear E-stop (${controls.label("clear_estop")})`;
  const speedHints = $("speed").closest("label").querySelectorAll(".muted.small");
  const stepKeys = ["speed_up", "speed_down"].filter((a) => controls.profile.bindings[a].length).map((a) => controls.label(a, false)).join(" ");
  speedHints[0].textContent = `· ${[25, 40, 60, 75].map((n) => controls.label(`speed${n}`, false)).join(" / ")}${stepKeys ? ` · ${stepKeys} ±5` : ""}`;
  const precisionHint = speedHints[1].querySelector("kbd"); if (precisionHint) precisionHint.textContent = controls.label("precision");
  $("arcRatio").closest("label").querySelector(".muted.small").textContent = `· ${controls.label("drive_forward", false)} + ${controls.label("turn_left", false)} / ${controls.label("turn_right", false)}`;
  const table = document.querySelector(".help table"); table.replaceChildren();
  for (const action of Controls.ACTIONS.filter((a) => controls.profile.bindings[a.id].length)) {
    const row = document.createElement("tr"), key = document.createElement("td"), desc = document.createElement("td");
    key.textContent = controls.label(action.id); desc.textContent = `${action.label}${action.hold ? " · hold" : ""}`;
    row.append(key, desc); table.append(row);
  }
  const empty = document.querySelector("#timeline .empty"); if (empty) empty.textContent = emptyRouteHint();
  document.querySelector(".help p").textContent = "Click the field to drive with the keyboard. Focused buttons, sliders, text fields, and dialogs pause driving. Release keys and press again after a stop, profile change, or reconnect.";
  emitRobotEvent("robot-controls", controls.profile);
}
function emptyRouteHint() { return `No movements yet. Connect, record (${controls.label("record_toggle")}), then drive (${controls.label("drive_forward")}).`; }
function addPersistentStop(parent) {
  if (parent.querySelector(":scope > .stop-dock")) return;
  parent.classList.add("has-stop-dock");
  const dock = document.createElement("div"); dock.className = "stop-dock";
  const button = document.createElement("button"); button.type = "button"; button.className = "btn persistent-stop";
  button.textContent = "■ STOP"; button.title = "Emergency stop — always available"; button.setAttribute("aria-label", "Emergency stop"); button.onclick = estop;
  dock.append(button); parent.append(dock);
}
addPersistentStop(document.body);
document.querySelectorAll("dialog").forEach(addPersistentStop);
new MutationObserver((records) => {
  for (const record of records) for (const node of record.addedNodes) if (node.nodeType === 1) {
    if (node.matches("dialog")) addPersistentStop(node);
    node.querySelectorAll("dialog").forEach(addPersistentStop);
  }
}).observe(document.body, { subtree: true, childList: true });
const SPEED_STEP = 5;
function clampSpeed(v) {
  const lo = +state.status.min_speed || 5, hi = +state.status.max_speed || 100;
  return Math.max(lo, Math.min(hi, Math.round(v)));
}
// Arrow keys (speed_up / speed_down) move the drive speed in 5 % steps.
function stepSpeed(direction) {
  const current = +$("speed").value || +state.status.speed || 0;
  const target = direction > 0 ? Math.floor(current / SPEED_STEP) * SPEED_STEP + SPEED_STEP
    : Math.ceil(current / SPEED_STEP) * SPEED_STEP - SPEED_STEP;
  const next = clampSpeed(target);
  if (next !== current) setSpeed(next);
}
function setSpeed(v) { $("speed").value = v; $("speedVal").textContent = v; send({ type: "speed", value: +v }); }
$("speed").oninput = (e) => setSpeed(e.target.value);
const arcLabel = (r) => r < 0.15 ? "tight" : r < 0.45 ? "medium" : "wide";
$("arcRatio").oninput = (e) => { $("arcVal").textContent = arcLabel(+e.target.value); send({ type: "arc_ratio", value: +e.target.value }); };
$("arcRatio").onchange = saveDrivePrefs;
$("attSpeed").oninput = (e) => { $("attSpeedVal").textContent = e.target.value; send({ type: "att_speed", value: +e.target.value }); };
$("attSpeed").onchange = saveDrivePrefs;
let prefsSave = Promise.resolve();
function saveDrivePrefs() {
  const values = { arc_ratio: +$("arcRatio").value, attachment_speed: +$("attSpeed").value };
  prefsSave = prefsSave.catch(() => {}).then(() => api("save_drive_prefs", values));
  return prefsSave.catch((error) => toast(`Could not save drive preferences: ${error.message}`, true));
}
// Unified attachment motor: one set of keys drives both attachments. Turning it
// on lines attachment 2 up with attachment 1 first (the server refuses without both motors).
var unifiedRequest = null;   // var: render functions may run before this line
function setUnified(on) {
  if (unifiedRequest) return unifiedRequest;
  $("attUnified").disabled = true;
  unifiedRequest = api("unified_attachments", { on })
    .then((result) => toast(result.unified ? `Unified attachment motor on: both attachments at ${result.position ?? 0}°.` : "Unified attachment motor off."))
    .catch((error) => { $("attUnified").checked = !!state.status.attachments?.unified; toast(error.message, true); })
    .finally(() => { unifiedRequest = null; renderUnified(); });
  return unifiedRequest;
}
$("attUnified").onchange = (e) => setUnified(e.target.checked);
function renderUnified() {
  const s = state.status, on = !!s.attachments?.unified, aligning = !!s.aligning;
  if (!unifiedRequest) { $("attUnified").checked = on; $("attUnified").disabled = aligning; }
  $("attachPanel").classList.toggle("unified", on);
  const keys = (a, b) => `${controls.label(a, false)}/${controls.label(b, false)}`;
  $("attUnifiedHint").textContent = aligning ? "Lining attachment 2 up with attachment 1…"
    : on ? `On: ${keys("attachment_1_reverse", "attachment_1_forward")} and ${keys("attachment_2_reverse", "attachment_2_forward")} both move both attachments together.`
    : `Off: ${keys("attachment_1_reverse", "attachment_1_forward")} and ${keys("attachment_2_reverse", "attachment_2_forward")} move each attachment separately.`;
  const key = controls.profile.bindings.unified_toggle.length ? controls.label("unified_toggle", false) : "";
  $("attUnifiedKey").textContent = key; $("attUnifiedKey").hidden = !key;
}
$("btnZeroAtt").onclick = async () => { try { await api("zero_attachments", {}); toast("Attachment positions are now 0."); } catch (e) { toast(e.message, true); } };
$("btnRecord").onclick = toggleRecord;
function toggleRecord() {
  if (state.status.busy) { toast("Wait for the current operation to finish."); return; }
  if (!state.status.controls && !state.status.recording) { toast("Connect first (simulator or robot)."); return; }
  if (!state.status.recording && window.programRunner) { window.programRunner.requestRecording(); return; }
  if (!send({ type: "record", on: !state.status.recording })) toast("The app connection is unavailable. Reconnect before recording.", true);
}
$("btnUndo").onclick = () => routeOp("undo");
$("btnRedo").onclick = () => routeOp("redo");

// ------------------------------------------------------------- status
function setBanner(kind, text) { const b = $("banner"); b.className = `banner banner-${kind}`; b.textContent = text; b.classList.toggle("hidden", !text); }
let wasRecording = false, wasShowingRecording = false;
function renderStatus() {
  const s = state.status;
  if (s.recording && !wasRecording) {
    state.trail = []; state.preview = null;
    $("previewBadge").classList.add("hidden"); $("previewBar")?.classList.add("hidden");
  }
  wasRecording = !!s.recording;
  const badge = $("modeBadge");
  if (s.mode === "sim") { badge.className = "badge badge-sim"; badge.textContent = "SIMULATION"; }
  else if (s.mode === "real") { badge.className = "badge badge-real"; badge.textContent = "REAL ROBOT"; }
  else { badge.className = "badge badge-off"; badge.textContent = "NOT CONNECTED"; }
  const dot = $("connDot");
  dot.className = "dot" + (s.status === "connected" ? " on" : s.status === "connecting" ? " warn" : s.status === "link_lost" ? " err" : "");
  $("connText").textContent = { connected: "Connected", connecting: "Connecting…", link_lost: "LINK LOST", disconnected: "Disconnected" }[s.status] || s.status;
  $("hubName").textContent = s.hub_name ? `· ${s.hub_name}` : "";
  $("btnConnect").classList.toggle("hidden", s.status === "connected" || s.status === "link_lost");
  $("btnDisconnect").classList.toggle("hidden", !(s.status === "connected" || s.status === "link_lost"));
  $("fieldMode").textContent = s.mode === "sim" ? "· simulated robot" : s.mode === "real" ? "· position estimated from gyro + encoders" : "";
  document.querySelector(".drive").classList.toggle("disabled", !s.controls);
  $("btnEstop").classList.toggle("latched", !!s.estop);
  $("btnClearEstop").classList.toggle("hidden", !s.estop);
  $("btnRecord").classList.toggle("on", !!s.recording);
  $("recText").textContent = s.recording ? "Stop recording" : "Start recording";
  $("recBadge").classList.toggle("hidden", !s.recording);
  $("btnUndo").disabled = !s.can_undo; $("btnRedo").disabled = !s.can_redo;
  const ar = $("arcRatio");
  if (document.activeElement !== ar && s.arc_ratio != null) { ar.value = s.arc_ratio; $("arcVal").textContent = arcLabel(s.arc_ratio); }
  if (s.attachments) {
    const a = s.attachments;
    $("att1Name").textContent = a.att1_name; $("att1Port").textContent = `port ${a.att1_port}`;
    $("att2Name").textContent = a.att2_name; $("att2Port").textContent = `port ${a.att2_port}`;
    if (document.activeElement !== $("attSpeed")) { $("attSpeed").value = a.speed; $("attSpeedVal").textContent = a.speed; }
  }
  renderUnified();
  const sp = $("speed"); sp.max = s.max_speed; sp.min = s.min_speed || 5;
  if (document.activeElement !== sp) { sp.value = s.speed; $("speedVal").textContent = s.speed; }
  $("speedMax").textContent = s.max_speed;
  $("btnRun").classList.remove("hidden");
  $("btnRestart").classList.toggle("hidden", !(s.mode === "real" && s.busy && !s.receiver_active));
  controls.setEnabled(!!s.controls && !s.estop && ws?.readyState === 1 && !window.fieldWorkspace?.editing);
  if (s.estop) setBanner("err", `EMERGENCY STOP is latched. Robot stopped. Clear with ${controls.label("clear_estop")} or click 'Clear E-stop'. Release held keys before driving.`);
  else if (s.status === "link_lost") setBanner("err", "LINK LOST: no telemetry from the robot. It has been told to stop and the hub watchdog stops it. Controls disabled.");
  else if (s.busy) setBanner("warn", `Hub is ${s.busy}. Manual driving is disabled. STOP or the hub button stops it.`);
  else if (s.mode === "sim") setBanner("sim", "SIMULATION: no real robot is connected and no motor commands are sent.");
  else if (s.mode === "real") setBanner("ok", "Connected to the real robot. Test with the wheels lifted first. Release keys to stop.");
  else if (s.status === "connecting") setBanner("warn", "Connecting…");
  else setBanner("warn", "Not connected. Driving controls are disabled until you connect to the simulator or your robot.");
  const hint = $("fieldHint"); if (hint) hint.classList.toggle("hidden", s.status === "connected" || s.status === "link_lost" || s.status === "connecting" || !!state.preview);
  if (s.recording && !wasShowingRecording) setWorkTab("route");
  wasShowingRecording = !!s.recording;
  renderFlow();
}

// ------------------------------------------------------------- telemetry
function onTelemetry(t) {
  state.tel = t;
  const last = state.trail[state.trail.length - 1];
  if (!last || Math.hypot(last[0] - t.x, last[1] - t.y) > 0.3) {
    state.trail.push([t.x, t.y]);
    if (state.trail.length > 6000) state.trail.shift();
  }
  $("tHeading").textContent = `${t.heading.toFixed(1)}°`;
  $("tDist").textContent = `${t.distance.toFixed(1)} cm`;
  $("tSpeed").textContent = `${t.speed}%`;
  $("tLeft").textContent = t.left;
  $("tRight").textContent = t.right;
  $("tHub").textContent = ["idle", "driving", "watchdog", "reset"][t.hub_state] ?? t.hub_state;
  $("cmdText").textContent = t.cmd.replace(/_/g, " ").replace("arc fwd", "arc forward").replace("arc rev", "arc reverse") + (t.speed ? ` ${t.speed}%` : "");
  const NO = -999999;
  if (t.att) {
    $("att1Pos").textContent = t.att[0] === NO ? "no motor" : `${t.att[0]}°`;
    $("att2Pos").textContent = t.att[1] === NO ? "no motor" : `${t.att[1]}°`;
  }
  if (Array.isArray(t.att_moving)) document.querySelectorAll(".att-row[data-att]").forEach((row) => row.classList.toggle("moving", !!t.att_moving[+row.dataset.att]));
  if (t.battery != null) $("battery").textContent = `· battery ${t.battery}%`;
}

// ------------------------------------------------------------- route
const ICON = { forward: ["↑", "straight"], reverse: ["↓", "straight"], pivot_left: ["↺", "pivot"], pivot_right: ["↻", "pivot"],
  arc_fwd_left: ["↖", "arc"], arc_fwd_right: ["↗", "arc"], arc_rev_left: ["↙", "arc"], arc_rev_right: ["↘", "arc"], attachment: ["⚙", "att"], attachment_both: ["⚙⚙", "att"] };
const fmt = (x, d = 1) => (Math.round(x * 10 ** d) / 10 ** d).toString();
const norm = (h) => { let a = ((h % 360) + 360) % 360; if (a > 180) a -= 360; return a; };

function renderRoute() {
  const r = state.route;
  if (state.selected >= r.movements.length) state.selected = -1;
  state.selectedId = r.movements[state.selected]?.id || null;
  if (document.activeElement !== $("routeName")) $("routeName").value = r.name || "Untitled route";
  const s = r.summary || {};
  $("summary").replaceChildren();
  for (const [label, value] of [["movements", s.count ?? 0], ["straight drive", `${fmt(s.drive_cm ?? 0)} cm`],
    ["end heading", `${fmt(norm(s.final_heading ?? 0))}°`], ["turns", s.turns ?? 0],
    ["recorded time", `${fmt(s.recorded_time_s ?? 0)} s`], ["arcs · attachments", `${s.arcs ?? 0} · ${s.attachments ?? 0}`]]) {
    const tile = document.createElement("div"), number = document.createElement("b");
    tile.textContent = label; number.textContent = value; tile.append(number); $("summary").append(tile);
  }
  const ol = $("timeline");
  ol.innerHTML = "";
  if (!r.movements.length) {
    const empty = document.createElement("li"); empty.className = "empty"; empty.textContent = emptyRouteHint(); ol.append(empty);
  }
  r.movements.forEach((m, i) => {
    const [ico, cls] = ICON[m.type] || ["?", "unknown"];
    const li = document.createElement("li");
    li.className = i === state.selected ? "sel" : "";
    let detail;
    if (cls === "straight") detail = `${fmt(m.distance_cm)} cm @ ${fmt(norm(m.target_heading), 0)}°${m.slow ? " · slow" : ""}`;
    else if (cls === "pivot") detail = `to ${fmt(norm(m.target_heading), 0)}° (${m.end_heading - m.start_heading >= 0 ? "+" : ""}${fmt(m.end_heading - m.start_heading, 0)}°)`;
    else if (cls === "arc") detail = `L ${fmt(m.distance_cm)} / R ${fmt(m.right_cm)} cm → ${fmt(norm(m.target_heading), 0)}°`;
    else if (m.type === "attachment_both") detail = `both attachments → ${m.position}°`;
    else detail = `port ${m.port} → ${m.position}°`;
    const num = document.createElement("span"), icon = document.createElement("span"), main = document.createElement("span"), speed = document.createElement("span"), small = document.createElement("small");
    num.className = "num"; num.textContent = `#${i + 1}`; icon.className = `ico ${cls}`; icon.textContent = ico;
    main.className = "main"; main.textContent = m.label || m.type; small.textContent = detail; main.append(small);
    speed.className = "spd"; speed.textContent = `${fmt(m.speed, 0)}%`; li.append(num, icon, main, speed);
    li.onclick = () => { if (routeLoading) return; rememberDraft(); state.selected = i; state.selectedId = m.id; renderRoute(); };
    ol.appendChild(li);
  });
  renderEditor();
  renderWarnings(r.warnings || []);
  if (state.tab === "route") showCode(routeLoading ? "# Waiting for the new route…" : r.code);
  if (typeof renderFlow === "function") renderFlow();
}

function renderWarnings(list) {
  $("warnings").innerHTML = list.map((w) => `<div class="${/NOT in the code|spin|will turn/.test(w) ? "bad" : ""}">⚠ ${esc(w)}</div>`).join("");
  const count = $("warnCount");
  if (count) { count.textContent = String(list.length); count.classList.toggle("hidden", !list.length); }
}

const EDITOR_FIELDS = ["edType", "edDist", "edRight", "edPort", "edPos", "edHeading", "edSpeed", "edSlow", "edNotes"];
let editorIdentity = null, editorDirty = false, routeLoading = false;
function editorValues() { return Object.fromEntries(EDITOR_FIELDS.map((id) => [id, $(id).type === "checkbox" ? $(id).checked : $(id).value])); }
function rememberDraft() {
  if (!editorIdentity || !editorDirty) return;
  const previous = state.drafts.get(editorIdentity);
  state.drafts.set(editorIdentity, { values: editorValues(), pending: previous?.pending || null });
}
function editDraft() { editorDirty = true; rememberDraft(); const draft = state.drafts.get(editorIdentity); if (draft) draft.pending = null; renderDraftMarker(); }
$("editor").addEventListener("input", editDraft);
$("editor").addEventListener("change", editDraft);
function renderDraftMarker() {
  let marker = $("editorDraft");
  if (!marker) { marker = document.createElement("span"); marker.id = "editorDraft"; marker.className = "editor-draft"; $("editor").querySelector("h3").append(marker); }
  marker.textContent = state.drafts.has(editorIdentity) ? "UNAPPLIED DRAFT" : "";
}
function renderEditor() {
  const i = state.selected, m = state.route.movements[i];
  $("editor").classList.toggle("hidden", !m);
  $("edApply").disabled = !m || routeLoading || !!state.pendingMove;
  editorIdentity = m?.id || null; editorDirty = false;
  if (!m) return;
  $("edNum").textContent = `#${i + 1}`;
  $("edSource").textContent = m.source;
  $("edType").value = m.type;
  $("edDist").value = m.distance_cm;
  $("edRight").value = m.right_cm;
  $("edPort").value = m.port || "C";
  $("edPos").value = m.position;
  showEditorFields(m.type);
  $("edHeading").value = fmt(norm(m.target_heading));
  $("edSpeed").value = m.speed;
  $("edSlow").checked = !!m.slow;
  $("edNotes").value = m.notes || "";
  const e = m.encoder || {};
  $("edRecorded").textContent = (String(m.type).startsWith("attachment")
      ? `recorded: ${e.att_start ?? "?"}° → ${e.att_end ?? "?"}°, ${fmt(m.duration_s, 2)} s`
      : `recorded: heading ${fmt(m.start_heading)}° → ${fmt(m.end_heading)}°, ${fmt(m.duration_s, 2)} s` +
        (e.left_delta != null ? `\nleft port ${drivePort("left")} ${e.left_start} → ${e.left_end} (Δ ${e.left_delta}) · right port ${drivePort("right")} Δ ${e.right_delta}` : ""));
  $("edRecorded").style.whiteSpace = "pre-wrap";
  if (m.notes) { const note = document.createElement("span"); note.className = "note"; note.textContent = `\n${m.notes}`; $("edRecorded").append(note); }
  $("edConvert").classList.toggle("hidden", !String(m.type).startsWith("arc"));
  const draft = state.drafts.get(editorIdentity);
  if (draft) for (const [id, value] of Object.entries(draft.values)) { if ($(id).type === "checkbox") $(id).checked = value; else $(id).value = value; }
  showEditorFields($("edType").value); renderDraftMarker();
}
function drivePort(side) {
  const port = state.settings?.hub?.[`${side}_port`];
  return typeof port === "string" && /^[A-F]$/.test(port) ? port : side === "left" ? "F" : "E";
}
function showEditorFields(type) {
  const arc = type.startsWith("arc"), att = type.startsWith("attachment"), pivot = type.startsWith("pivot"), straight = type === "forward" || type === "reverse";
  document.querySelectorAll("#editor .f-dist").forEach((el) => el.classList.toggle("hidden", !(straight || arc)));
  document.querySelectorAll("#editor .f-arc").forEach((el) => el.classList.toggle("hidden", !arc));
  document.querySelectorAll("#editor .f-att").forEach((el) => el.classList.toggle("hidden", !att));
  document.querySelectorAll("#editor .f-port").forEach((el) => el.classList.toggle("hidden", type !== "attachment"));
  document.querySelectorAll("#editor .f-head").forEach((el) => el.classList.toggle("hidden", att));
  document.querySelectorAll("#editor .f-slow").forEach((el) => el.classList.toggle("hidden", !straight));
  $("edDistLabel").textContent = arc ? "Left wheel (cm)" : "Distance (cm)";
  $("edHeadLabel").textContent = pivot ? "Turn to heading (°)" : arc ? "End heading (°)" : "Hold heading (°)";
}
$("edType").onchange = (e) => showEditorFields(e.target.value);
$("edApply").onclick = () => {
  const i = state.selected, type = $("edType").value;
  if (state.pendingMove) { toast("Wait for the movement order to update before applying edits.", true); return; }
  if (routeLoading || !state.route.movements[i] || state.route.movements[i].id !== editorIdentity) { toast("Select a movement before applying edits.", true); return; }
  const changes = { type, speed: +$("edSpeed").value, notes: $("edNotes").value };
  if (type === "attachment") Object.assign(changes, { port: $("edPort").value, position: +$("edPos").value });
  else if (type === "attachment_both") Object.assign(changes, { port: state.settings?.attachments?.att1_port || $("edPort").value, position: +$("edPos").value });
  else {
    changes.target_heading = +$("edHeading").value;
    if (type === "forward" || type === "reverse") Object.assign(changes, { distance_cm: +$("edDist").value, slow: $("edSlow").checked });
    if (type.startsWith("arc")) Object.assign(changes, { distance_cm: +$("edDist").value, right_cm: +$("edRight").value });
  }
  if (Object.values(changes).some((value) => typeof value === "number" && !Number.isFinite(value))) { toast("Movement numbers must be finite.", true); return; }
  state.drafts.set(editorIdentity, { values: editorValues(), pending: changes }); editorDirty = false;
  routeOp("update", { index: i, changes });
};
$("edDelete").onclick = () => { routeOp("delete", { index: state.selected }); };
$("edDup").onclick = () => { if (routeOp("duplicate", { index: state.selected })) { state.selectedId = null; state.selected++; } };
$("edUp").onclick = () => { if (state.selected > 0) routeOp("move", { index: state.selected, to: state.selected - 1 }); };
$("edDown").onclick = () => { if (state.selected < state.route.movements.length - 1) routeOp("move", { index: state.selected, to: state.selected + 1 }); };
$("edConvert").onclick = () => routeOp("convert_arc", { index: state.selected });
$("btnInsert").onclick = () => {
  const idx = state.selected >= 0 ? state.selected + 1 : state.route.movements.length;
  if (routeOp("insert", { index: idx, kind: $("insertKind").value })) { state.selectedId = null; state.selected = idx; }
};
$("btnClearRoute").onclick = () => { releaseAll("clear confirmation"); if (confirm("Clear all movements? (Undo can bring them back)")) routeOp("clear"); };
$("routeName").onchange = (e) => routeOp("rename", { name: e.target.value });
function routeOp(op, args = {}) {
  if (routeLoading || state.pendingMove) return false;
  if (["update", "delete", "duplicate", "move", "convert_arc"].includes(op) && (!Number.isInteger(args.index) || !state.route.movements[args.index])) return false;
  if (op === "move") {
    if (!Number.isInteger(args.to) || args.to < 0 || args.to >= state.route.movements.length || args.to === args.index) return false;
    const order = state.route.movements.map((movement) => movement.id);
    order.splice(args.to, 0, order.splice(args.index, 1)[0]);
    rememberDraft();
    // Index-based commands must wait for the new identity order, not an unrelated broadcast.
    state.pendingMove = { matches: (route) => order.every((id, index) => route.movements[index]?.id === id) };
    $("edApply").disabled = true;
  }
  if (send({ type: "route_op", op, ...args }) === false) {
    state.pendingMove = null; $("edApply").disabled = !state.route.movements[state.selected];
    toast("The app connection is unavailable. Wait for it to reconnect before editing.", true); return false;
  }
  return true;
}

// ------------------------------------------------------------- code panel
function esc(s) { return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
function highlight(code) {
  return code.split("\n").map((line) => {
    const h = line.indexOf("#");
    let src = h >= 0 ? line.slice(0, h) : line, com = h >= 0 ? line.slice(h) : "";
    src = src.replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c])).replace(/\b(def|return|for|while|if|else|elif|import|from|in|class|pass|break|async|await|try|except|finally|raise|True|False|None)\b/g, '<span class="k">$1</span>')
      .replace(/\b(drive|turn|arc|attachment|attachment_startup|tank|stop_wheels|stop_all|get_yaw|wheel_travel|deadline_ms|clamp|wrap180)\b/g, '<span class="f">$1</span>')
      .replace(/(?<![\w.])(-?\d+(?:\.\d+)?)/g, '<span class="n">$1</span>');
    com = com ? `<span class="${/UNSUPPORTED/.test(com) ? "u" : "c"}">${esc(com)}</span>` : "";
    return src + com;
  }).join("\n");
}
function showCode(text) { $("code").innerHTML = highlight(text || ""); }
document.querySelectorAll(".tab").forEach((t) => t.onclick = () => {
  document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === t));
  state.tab = t.dataset.tab;
  if (state.tab === "full") loadFull(); else { fullRequest++; showCode(state.route.code); updateCopyState(); }
});
async function api(name, body) {
  const res = await fetch(`/api/${name}`, body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.error) throw new Error(data.error || res.statusText);
  return data;
}
let fullRequest = 0;
function updateCopyState() { $("btnCopy").disabled = !!state.routeReplacement || (state.tab === "full" && !state.fullReady); }
function invalidateFull() {
  state.routeGeneration++; fullRequest++; state.fullReady = false; state.fullProgram = "";
  state.preview = null; $("previewBadge").classList.add("hidden"); $("previewBar")?.classList.add("hidden");
  updateCopyState();
}
async function loadFull() {
  if (state.routeReplacement) return;
  const request = ++fullRequest, generation = state.routeGeneration;
  state.fullReady = false; state.fullProgram = ""; updateCopyState();
  if (state.tab === "full") showCode("# Building full program…");
  try {
    const result = await api("full_program", {});
    if (request !== fullRequest || generation !== state.routeGeneration || state.tab !== "full") return;
    if (typeof result.text !== "string") throw new Error("The server returned no program text.");
    state.fullProgram = result.text; state.fullReady = true; showCode(result.text);
  } catch (error) {
    if (request === fullRequest && generation === state.routeGeneration && state.tab === "full") {
      state.fullProgram = ""; state.fullReady = false; showCode(`# Could not build the full program:\n# ${error.message}`);
    }
  } finally { updateCopyState(); }
}
$("btnCopy").onclick = async () => {
  if (state.routeReplacement) { toast("Wait for the new route to finish loading.", true); return; }
  if (state.tab === "full" && !state.fullReady) { toast("Wait for the current full program to finish building.", true); return; }
  const text = state.tab === "full" ? state.fullProgram : state.route.code;
  try { await navigator.clipboard.writeText(text); toast("Code copied to clipboard."); }
  catch { toast("Clipboard blocked by the browser. Select the code and press Ctrl+C.", true); }
};
$("btnExport").onclick = async () => {
  try {
    const d = await api("export", {});
    download(d.filename, d.text, "text/x-python");
    toast(`Exported ${d.filename} (also saved in the exports folder). Nothing was run.`);
    state.exportedGeneration = state.routeGeneration; renderFlow();
    d.report.forEach((r) => log(`Export: ${r}`, "warn"));
  } catch (e) { toast(e.message, true); }
};
$("btnSave").onclick = async () => {
  try {
    const res = await fetch("/api/route_download"); if (!res.ok) throw new Error(res.statusText || "Route download failed.");
    const text = await res.text(), name = (state.route.name || "route").replace(/[^\w-]+/g, "_");
    download(`${name}.route.json`, text, "application/json");
  } catch (error) { toast(error.message, true); }
};
$("btnOpen").onclick = () => { releaseAll("file picker"); $("fileOpen").click(); };
function resetRouteSelection() {
  state.selected = -1; state.selectedId = null; state.drafts.clear(); editorIdentity = null; editorDirty = false;
  state.trail = []; state.preview = null; $("previewBadge").classList.add("hidden"); $("previewBar")?.classList.add("hidden"); renderRoute();
}
async function replaceRoute(endpoint, body) {
  if (routeLoading || state.pendingMove) return false;
  rememberDraft();
  const previous = { id: state.selectedId, drafts: new Map(state.drafts) };
  const fingerprint = (route) => JSON.stringify([route.name, route.movements, route.code]);
  const before = fingerprint(state.route);
  let resolveSnapshot;
  const snapshotReady = new Promise((resolve) => { resolveSnapshot = resolve; });
  state.routeReplacement = {
    accept(route) {
      if (fingerprint(route) !== before) resolveSnapshot();
    },
  };
  state.fullReady = false; state.fullProgram = ""; state.routeGeneration++;
  $("btnCopy").disabled = true; showCode("# Waiting for the new route…");
  routeLoading = true; releaseAll("route replaced"); resetRouteSelection();
  try {
    const result = await api(endpoint, body);
    if (result.route) onMessage(result.route);
    else {
      // Compatibility with older servers/fixtures that return only {ok:true}.
      if (fingerprint(state.route) !== before) resolveSnapshot();
      await snapshotReady;
    }
    resetRouteSelection(); return true;
  }
  catch (error) {
    state.drafts = previous.drafts; state.selected = state.route.movements.findIndex((m) => m.id === previous.id);
    state.selectedId = state.route.movements[state.selected]?.id || null; throw error;
  } finally {
    state.routeReplacement = null; routeLoading = false; renderRoute();
    if (state.tab === "full") loadFull();
    else $("btnCopy").disabled = false;
  }
}
$("fileOpen").onchange = async (e) => {
  const f = e.target.files[0]; if (!f) return;
  try { if (await replaceRoute("route_open", { text: await f.text() })) toast(`Opened ${f.name}`); }
  catch (err) { toast(err.message, true); }
  e.target.value = "";
};
$("btnNew").onclick = async () => {
  releaseAll("new route confirmation");
  if (state.route.movements.length && !confirm("Start a new empty route? Save first if you want to keep this one.")) return;
  try { await replaceRoute("route_new", {}); } catch (e) { toast(e.message, true); }
};
function download(name, text, type) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type }));
  a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
$("btnPreview").onclick = async () => {
  $("btnPreview").disabled = true;
  try {
    const payload = window.programRunner?.payload() || {};
    const generation = state.routeGeneration;
    window.programRunner?.setPending("sim");
    const r = await api("preview", payload);
    if (!("source" in payload) && generation !== state.routeGeneration) { toast("The route changed while simulating. Run the current route again."); return; }
    if (r.status !== "finished") toast(`Preview ${r.status}: ${r.error}`, true);
    startPreview(r, !("source" in payload));
    window.programRunner?.showPreview(r);
  } catch (e) { toast(e.message, true); window.programRunner?.showError(e.message); }
  finally { $("btnPreview").disabled = false; window.programRunner?.setPending(null); }
};
let confirmedRunSlot = null;
let confirmedRunPayload = {}, confirmedRunGeneration = null;
$("btnRun").onclick = async () => {
  releaseAll("run confirmation"); $("btnRun").disabled = true;
  try {
    confirmedRunPayload = window.programRunner?.payload() || {};
    confirmedRunGeneration = state.routeGeneration;
    const programLabel = window.programRunner?.label() || "Recorded route";
    window.programRunner?.setPending("destination");
    const settings = acceptSettings(await api("settings"));
    confirmedRunSlot = settings.hub.run_slot; $("runSlot").textContent = confirmedRunSlot;
    $("runProgramName").textContent = programLabel;
    $("runLiveDetails").hidden = "source" in confirmedRunPayload;
    $("runUploadDetails").hidden = !("source" in confirmedRunPayload);
    $("runConfirm").checked = false; $("btnRunGo").disabled = true; $("dlgRun").showModal();
  } catch (error) { toast(`Could not load the run destination: ${error.message}`, true); }
  finally { $("btnRun").disabled = false; window.programRunner?.setPending(null); }
};
$("runConfirm").onchange = (e) => $("btnRunGo").disabled = !e.target.checked;
$("btnRunGo").onclick = async () => {
  if (!$("runConfirm").checked || confirmedRunSlot == null) return;
  releaseAll("run robot"); $("btnRunGo").disabled = true;
  try {
    const settings = acceptSettings(await api("settings"));
    if (settings.hub.run_slot !== confirmedRunSlot) {
      confirmedRunSlot = settings.hub.run_slot; $("runSlot").textContent = confirmedRunSlot; $("runConfirm").checked = false;
      toast("The destination slot changed. Review the new slot and confirm again.", true); return;
    }
    if (!("source" in confirmedRunPayload) && confirmedRunGeneration !== state.routeGeneration) {
      $("dlgRun").close(); toast("The recorded route changed. Choose Run on hub again to use the latest route.", true); return;
    }
    // The server rejects a slot that differs from its current run destination.
    window.programRunner?.setPending("hub");
    const r = await api("run_on_robot", { confirm: true, slot: confirmedRunSlot, ...confirmedRunPayload });
    $("dlgRun").close(); toast(r.persistent ? "Recorded route running. The hub link stays active." : `Python started from slot ${r.slot}.`);
    window.programRunner?.showHub(r.slot);
  }
  catch (e) { toast(e.message, true); window.programRunner?.showError(e.message); }
  finally { $("btnRunGo").disabled = !$("runConfirm").checked; window.programRunner?.setPending(null); }
};
$("btnRestart").onclick = async () => { try { await api("restart_receiver", {}); } catch (e) { toast(e.message, true); } };

// ------------------------------------------------------------- connect / settings / quit
document.querySelectorAll("[data-close]").forEach((b) => b.onclick = () => b.closest("dialog").close());
$("btnConnect").onclick = () => { releaseAll("connect dialog"); $("hubList").innerHTML = ""; $("scanState").textContent = ""; $("dlgConnect").showModal(); };
$("btnDisconnect").onclick = () => { releaseAll("disconnect"); controls.setEnabled(false); return api("disconnect", {}).catch((e) => toast(e.message, true)); };
$("connSim").onclick = () => doConnect("sim", "");
$("btnUsb").onclick = () => doConnect("real", $("usbPort").value.trim());
$("btnScan").onclick = async () => {
  $("scanState").textContent = "scanning 5 s…"; $("btnScan").disabled = true;
  try {
    const d = await api("scan", {});
    $("hubList").innerHTML = d.hubs.length ? "" : `<li class="muted small">No hubs found. Press the hub's Bluetooth button and scan again.</li>`;
    d.hubs.forEach((h) => {
      const li = document.createElement("li");
      li.innerHTML = `<button class="btn"><b>${esc(h.name)}</b><span class="muted small">${esc(h.address)} · ${esc(h.rssi ?? "?")} dBm</span></button>`;
      li.firstChild.onclick = () => doConnect("real", h.address);
      $("hubList").appendChild(li);
    });
    $("scanState").textContent = "";
  } catch (e) { $("scanState").textContent = e.message; }
  $("btnScan").disabled = false;
};
async function doConnect(mode, address) {
  releaseAll("connecting"); controls.setEnabled(false);
  $("dlgConnect").close();
  try { const d = await api("connect", { mode, address }); if (!d.ok) toast("Connection failed. See the log.", true); }
  catch (e) { toast(e.message, true); }
}
$("btnQuit").onclick = async () => {
  releaseAll("quit confirmation");
  if (!confirm("Quit FLL Drive Recorder? The robot is stopped and disconnected.")) return;
  try { await api("quit", {}); } catch {}
  document.body.innerHTML = "<p style='padding:40px'>FLL Drive Recorder has stopped. You can close this tab.</p>";
};

// Ports live in Robot setup. Settings holds the remaining robot and app values.
// There is no PID code or PID tuning anywhere in the app.
const SETTINGS_LAYOUT = {
  calibration: ["DEG_PER_CM", "MAX_DRIVE_PCT", "MAX_DEG"],
  driving: ["default_speed", "accel", "arc_inner_ratio", "turn_factor", "precision_factor", "ui_watchdog_ms", "link_timeout_ms"],
  attachments: ["speed", "att_max_deg"],
  hub: ["receiver_slot", "run_slot", "upload_receiver_on_connect", "watchdog_ms", "telemetry_ms"],
  recording: ["heading_snap_deg", "distance_decimals", "min_distance_cm", "min_turn_deg", "merge_repeated", "straight_warn_deg", "wrap_warn_deg"],
  codegen: ["function_name", "reset_gyro_at_start", "inline_comments", "settle_ms"],
  simulator: ["track_cm"],
  field: ["start_x_cm", "start_y_cm"],
};
const SETTINGS_LABELS = {
  calibration: "Wheels", driving: "Driving", attachments: "Attachments", hub: "Hub", recording: "Recording", codegen: "Generated code", simulator: "Simulator", field: "Field",
  DEG_PER_CM: "Encoder degrees per cm", MAX_DRIVE_PCT: "Top drive speed (%)", MAX_DEG: "Wheel speed at 100% (°/s)", default_speed: "Starting speed (%)", accel: "Acceleration",
  arc_inner_ratio: "Arc inner-wheel ratio", turn_factor: "Spin speed factor", precision_factor: "Precision (Shift) factor", ui_watchdog_ms: "Browser watchdog (ms)",
  link_timeout_ms: "Link timeout (ms)", speed: "Attachment speed (%)", att_max_deg: "Attachment travel limit (°)", receiver_slot: "Receiver program slot",
  run_slot: "Run-route program slot", upload_receiver_on_connect: "Upload receiver on connect", watchdog_ms: "Hub watchdog (ms)", telemetry_ms: "Telemetry interval (ms)",
  heading_snap_deg: "Snap heading to (°)", distance_decimals: "Distance decimals", min_distance_cm: "Ignore drives under (cm)", min_turn_deg: "Ignore turns under (°)",
  merge_repeated: "Merge repeated moves", straight_warn_deg: "Warn if straight drifts (°)", wrap_warn_deg: "Warn on turns over (°)", function_name: "Function name",
  reset_gyro_at_start: "Reset gyro at start", inline_comments: "Inline comments", settle_ms: "Pause between moves (ms)", track_cm: "Wheel track (cm)",
  start_x_cm: "Start X (cm)", start_y_cm: "Start Y (cm)",
};
$("btnSettings").onclick = async () => {
  releaseAll("settings dialog");
  try { await loadSettings(); $("settingsMsg").textContent = ""; $("dlgSettings").showModal(); }
  catch (error) { toast(`Could not load settings: ${error.message}`, true); }
};
async function loadSettings() {
  const s = acceptSettings(await api("settings"));
  const form = $("settingsForm"); form.replaceChildren();
  for (const [sec, keys] of Object.entries(SETTINGS_LAYOUT)) {
    const section = s && typeof s[sec] === "object" && s[sec] ? s[sec] : null;
    if (!section) continue;
    const fs = document.createElement("fieldset"), legend = document.createElement("legend");
    legend.textContent = SETTINGS_LABELS[sec] || sec; fs.append(legend);
    keys.forEach((k) => {
      if (!(k in section)) return;
      const v = section[k], lab = document.createElement("label"), name = document.createElement("span");
      const input = document.createElement("input"); input.dataset.sec = sec; input.dataset.key = k;
      if (typeof v === "boolean") { input.type = "checkbox"; input.checked = v; }
      else { input.type = typeof v === "number" ? "number" : "text"; if (typeof v === "number") input.step = "any"; input.value = v ?? ""; }
      name.textContent = SETTINGS_LABELS[k] || k; name.title = `${sec}.${k}`;
      lab.append(name, input); fs.append(lab);
    });
    form.append(fs);
  }
}
$("btnSaveSettings").onclick = async () => {
  const values = {};
  $("settingsForm").querySelectorAll("input").forEach((i) => {
    (values[i.dataset.sec] ??= {})[i.dataset.key] = i.type === "checkbox" ? i.checked : i.type === "number" ? +i.value : i.value;
  });
  try {
    const d = await api("settings", { values });
    invalidateFull(); if (state.tab === "full") loadFull();
    $("settingsMsg").textContent = d.changes.length ? `Saved: ${d.changes.join(" · ")}` : "No changes.";
    await loadSettings();
  } catch (e) { $("settingsMsg").textContent = e.message; $("settingsMsg").className = "small error-text"; return; }
  $("settingsMsg").className = "small";
};

// ------------------------------------------------------------- log / toast
let logDialogSession = 0;
function openLogs() {
  if ($("dlgLogs").open) return;
  releaseAll("log dialog"); logDialogSession++;
  $("dialogLog").replaceChildren(...Array.from($("log").children, (entry) => entry.cloneNode(true)));
  $("logsEmpty").hidden = !!$("log").children.length;
  $("btnCopyLogs").disabled = !$("log").children.length;
  $("logsStatus").textContent = ""; $("logsCopyFallback").hidden = true;
  $("dlgLogs").showModal(); $("dialogLog").scrollTop = $("dialogLog").scrollHeight;
}
$("btnLogs").onclick = openLogs;
$("dlgLogs").addEventListener("close", () => { logDialogSession++; });
$("dlgLogs").addEventListener("keydown", (event) => {
  // The controls layer also handles Escape as STOP and prevents its native default.
  if (event.code === "Escape" && !event.repeat) { event.preventDefault(); $("dlgLogs").close(); }
});
$("btnCopyLogs").onclick = async () => {
  const session = logDialogSession;
  const text = Array.from($("log").children, (entry) => {
    const message = Array.from(entry.childNodes).slice(1).map((node) => node.textContent).join("");
    return `${entry.firstChild.textContent} [${entry.className.toUpperCase()}] ${message}`;
  }).join("\n");
  try {
    await navigator.clipboard.writeText(text);
    if (session === logDialogSession) $("logsStatus").textContent = "Log copied to clipboard.";
  } catch {
    if (session !== logDialogSession) return;
    $("logsStatus").textContent = "Clipboard unavailable. Select and copy the messages below.";
    $("logsCopyFallback").hidden = false; $("logsCopyText").value = text;
    $("logsCopyText").focus(); $("logsCopyText").select();
  }
};
function log(text, level = "info", time) {
  const el = $("log"); const d = document.createElement("div");
  d.className = ["info", "warn", "error"].includes(level) ? level : "info";
  const stamp = document.createElement("time"); stamp.textContent = time || new Date().toLocaleTimeString();
  d.append(stamp, document.createTextNode(String(text)));
  el.appendChild(d); while (el.children.length > 200) el.firstChild.remove();
  el.scrollTop = el.scrollHeight;
  if ($("dlgLogs").open) {
    const live = $("dialogLog"), follow = live.scrollHeight - live.scrollTop - live.clientHeight < 24;
    live.append(d.cloneNode(true)); while (live.children.length > 200) live.firstChild.remove();
    if (follow) live.scrollTop = live.scrollHeight;
    $("logsEmpty").hidden = true; $("btnCopyLogs").disabled = false;
  }
}
let toastTimer;
function toast(text, bad = false) {
  const t = $("toast"); t.textContent = text; t.className = "toast" + (bad ? " err" : "");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.add("hidden"), 4500);
}

// ------------------------------------------------------------- workflow, workspace tabs, theme
// The header shows the four-step flow (connect → record → edit → export) and
// where the user is in it. Steps are derived from server state only.
function flowStates(status, route, ui = {}) {
  const connected = status.status === "connected", recording = !!status.recording;
  const moves = Array.isArray(route?.movements) ? route.movements.length : 0;
  const plural = (n) => `${n} move${n === 1 ? "" : "s"}`;
  const connectHint = { connected: status.mode === "sim" ? "Simulator" : status.hub_name || "Robot", connecting: "Connecting…", link_lost: "Link lost" }[status.status] || "Simulator or robot";
  const editable = moves > 0 && !recording;
  return [
    { id: "connect", state: connected ? "done" : "current", hint: connectHint },
    { id: "record", state: recording ? "recording" : moves ? "done" : connected ? "current" : "todo", hint: recording ? "Recording · R to stop" : moves ? `${plural(moves)} recorded` : "Press R, then drive" },
    { id: "edit", state: editable ? "ready" : "todo", hint: editable ? "Optional · tidy moves" : "Tidy each move" },
    { id: "export", state: !editable ? "todo" : ui.exported ? "done" : "current", hint: !editable ? "Record, then run" : ui.exported ? "Exported · ready to run" : "Run on hub or in simulator" },
  ];
}
function renderFlow() {
  const nav = $("flowSteps"); if (!nav) return;
  const steps = flowStates(state.status, state.route, { exported: state.exportedGeneration != null && state.exportedGeneration === state.routeGeneration });
  for (const step of steps) {
    const el = nav.querySelector(`[data-step="${step.id}"]`); if (!el) continue;
    for (const name of ["current", "done", "ready", "todo", "recording"]) el.classList.toggle(`is-${name}`, step.state === name);
    el.querySelector(".flow-hint").textContent = step.hint;
    el.setAttribute("aria-current", step.state === "current" || step.state === "recording" ? "step" : "false");
    el.title = `${el.querySelector("b").textContent}: ${step.hint}`;
  }
}
function setWorkTab(name) {
  const tab = ["code", "python"].includes(name) ? name : "route";
  document.querySelectorAll(".seg-tab[data-work]").forEach((button) => {
    const on = button.dataset.work === tab;
    button.classList.toggle("active", on); button.setAttribute("aria-selected", String(on));
  });
  $("workRoute")?.classList.toggle("hidden", tab !== "route");
  $("workCode")?.classList.toggle("hidden", tab !== "code");
  $("workPython")?.classList.toggle("hidden", tab !== "python");
  state.workTab = tab;
  if (tab === "python") window.programRunner?.selectPython();
}
document.querySelectorAll(".seg-tab[data-work]").forEach((button) => { button.onclick = () => setWorkTab(button.dataset.work); });
function onFlowStep(id) {
  if (id === "connect") {
    if (state.status.status === "connected") toast(`Connected${state.status.hub_name ? ` to ${state.status.hub_name}` : ""}. Use Disconnect to switch robots.`);
    else $("btnConnect").click();
  } else if (id === "record") {
    canvas.focus({ preventScroll: true });
    if (!state.status.controls && !state.status.recording) toast("Connect first (simulator or robot).");
    else if (state.status.recording) toast(`Recording. Drive with ${controls.label("drive_forward", false)} ${controls.label("turn_left", false)} ${controls.label("drive_reverse", false)} ${controls.label("turn_right", false)}; press ${controls.label("record_toggle")} to stop.`);
    else toggleRecord();
  } else if (id === "edit") {
    setWorkTab("route");
    if (state.selected < 0 && state.route.movements.length && !routeLoading) { rememberDraft(); state.selected = 0; renderRoute(); }
  } else if (id === "export") { setWorkTab("code"); $("runSource")?.focus(); }
}
document.querySelectorAll("#flowSteps [data-step]").forEach((button) => { button.onclick = () => onFlowStep(button.dataset.step); });
if ($("fieldConnect")) $("fieldConnect").onclick = () => $("btnConnect").click();
const THEME_KEY = "drive-recorder.theme";
function applyTheme(theme, persist = false) {
  const value = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = value;
  if (persist) { try { localStorage.setItem(THEME_KEY, value); } catch {} }
  const button = $("btnTheme");
  if (button) { button.textContent = value === "light" ? "☾" : "☀"; button.title = value === "light" ? "Switch to dark theme" : "Switch to light theme"; }
  fieldPalette = null;
}
if ($("btnTheme")) $("btnTheme").onclick = () => applyTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light", true);

// ------------------------------------------------------------- field drawing
const FIELD = { w: 236.2, h: 114.3 };
const DARK_FIELD = { mat: "#10180f", grid: "#1e2b1f", border: "#3d5a44", text: "#5d7a64", label: "#cfd6e2", start: "#ffcc1a88", trail: "#ffcc1a" };
var fieldPalette = null;
function fieldColors() {
  if (fieldPalette) return fieldPalette;
  const palette = { ...DARK_FIELD };
  if (typeof getComputedStyle === "function" && typeof document !== "undefined" && document.documentElement) {
    const css = getComputedStyle(document.documentElement);
    for (const key of Object.keys(palette)) { const value = css.getPropertyValue(`--field-${key}`).trim(); if (value) palette[key] = value; }
  }
  return (fieldPalette = palette);
}
const canvas = $("canvas");
canvas.tabIndex = 0; canvas.setAttribute("aria-label", "Robot field. Click to enable keyboard focus for driving.");
canvas.addEventListener("pointerdown", () => canvas.focus({ preventScroll: true }));
let ctx = canvas.getContext("2d"), canvasError = false, contextLost = false;
canvas.addEventListener("contextlost", (event) => { event.preventDefault(); contextLost = true; });
canvas.addEventListener("contextrestored", () => { ctx = canvas.getContext("2d"); contextLost = false; canvasError = false; });
$("btnClearTrail").onclick = () => { state.trail = []; };
// Preview playback: time comes from a pausable clock so students can scrub,
// replay and slow down the simulated run of the generated code.
function previewNow(preview, now) {
  const end = preview.trace.length ? preview.trace[preview.trace.length - 1][0] : 0;
  const t = preview.paused ? preview.offset : preview.offset + Math.max(0, now - preview.t0) / 1000 * preview.rate;
  return Math.max(0, Math.min(end, t));
}
// How far the simulated run ends from where the recording ended. A large gap means
// the generated code will not retrace the recorded drive on the real robot either.
function previewGap(route, trace) {
  const moves = (route?.movements || []).filter((m) => Array.isArray(m.end_xy) && m.end_xy.length === 2 && m.end_xy.every(Number.isFinite));
  const last = moves[moves.length - 1], end = trace[trace.length - 1];
  if (!last || !end) return null;
  const heading = Number.isFinite(last.end_heading) ? last.end_heading : last.target_heading;
  const turn = Number.isFinite(heading) ? Math.abs(((end[3] - heading) % 360 + 540) % 360 - 180) : null;
  return { cm: Math.hypot(end[1] - last.end_xy[0], end[2] - last.end_xy[1]), deg: turn };
}
function startPreview(r, compareRoute = true) {
  const trace = Array.isArray(r.trace) ? r.trace.filter((point) => Array.isArray(point) && point.length >= 4 && point.slice(0, 4).every(Number.isFinite)) : [];
  if (!trace.length) { stopPreview(); toast("Preview returned no valid positions.", true); return; }
  state.preview = { trace, t0: performance.now(), offset: 0, rate: +($("previewSpeed")?.value || 1) || 1, paused: false, status: r.status, compareRoute };
  if ($("previewCompare")) { $("previewCompare").checked = false; $("previewCompare").disabled = !compareRoute; }
  $("previewBadge").classList.remove("hidden");
  $("fieldHint")?.classList.add("hidden");
  $("previewBar")?.classList.remove("hidden");
  const gap = compareRoute ? previewGap(state.route, trace) : null, label = $("previewGap");
  if (label) {
    label.textContent = gap ? `ends ${fmt(gap.cm)} cm${gap.deg == null ? "" : ` · ${fmt(gap.deg)}°`} from recording` : "";
    label.className = `preview-gap${gap && (gap.cm > 3 || (gap.deg ?? 0) > 5) ? " is-off" : ""}`;
    label.title = "Distance between where the simulated code ends and where your recorded drive ended.";
  }
  if (gap) log(`Preview ends ${fmt(gap.cm)} cm${gap.deg == null ? "" : ` and ${fmt(gap.deg)}°`} from the recorded end.`, gap.cm > 3 ? "warn" : "info");
  renderPreviewBar();
}
function stopPreview() {
  state.preview = null;
  $("previewBadge").classList.add("hidden"); $("previewBar")?.classList.add("hidden");
  if (typeof renderStatus === "function") renderStatus();
}
function setPreviewTime(t, paused) {
  const p = state.preview; if (!p) return;
  p.offset = t; p.t0 = performance.now(); if (paused != null) p.paused = paused; renderPreviewBar();
}
function renderPreviewBar() {
  const p = state.preview; if (!p || !$("previewBar")) return;
  const end = p.trace[p.trace.length - 1][0], t = previewNow(p, performance.now());
  const done = !p.paused && t >= end;
  $("previewPlay").textContent = p.paused || done ? "▶" : "❚❚";
  $("previewPlay").setAttribute("aria-label", p.paused || done ? "Play preview" : "Pause preview");
  if (document.activeElement !== $("previewScrub")) $("previewScrub").value = String(end ? Math.round(t / end * 1000) : 0);
  $("previewTime").textContent = `${t.toFixed(1)} / ${end.toFixed(1)} s`;
}
if ($("previewBar")) {
  $("previewPlay").onclick = () => {
    const p = state.preview; if (!p) return;
    const end = p.trace[p.trace.length - 1][0], t = previewNow(p, performance.now());
    if (!p.paused && t < end) setPreviewTime(t, true);
    else setPreviewTime(t >= end ? 0 : t, false);
  };
  $("previewReplay").onclick = () => setPreviewTime(0, false);
  $("previewClose").onclick = stopPreview;
  $("previewScrub").oninput = (event) => {
    const p = state.preview; if (!p) return;
    setPreviewTime(+event.target.value / 1000 * p.trace[p.trace.length - 1][0], true);
  };
  $("previewSpeed").onchange = (event) => {
    const p = state.preview, rate = +event.target.value || 1;
    if (!p) return;
    const t = previewNow(p, performance.now()); p.rate = rate; setPreviewTime(t);
  };
}
function draw() {
  try { window.fieldWorkspace?.tick(); if (!window.fieldWorkspace?.rendererActive) drawFrame(); canvasError = false; }
  catch (error) { if (!canvasError) { log(`Field drawing skipped a frame: ${error.message}`, "warn"); canvasError = true; } }
  finally { requestAnimationFrame(draw); }
}
function drawFrame() {
  if (contextLost) return;
  if (!ctx) ctx = canvas.getContext("2d");
  if (!ctx) return;
  const wrap = canvas.parentElement, dpr = window.devicePixelRatio || 1;
  const W = wrap.clientWidth, H = wrap.clientHeight;
  if (W <= 28 || H <= 28) return;
  const width = Math.round(W * dpr), height = Math.round(H * dpr);
  if (canvas.width !== width || canvas.height !== height) { canvas.width = width; canvas.height = height; }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.globalAlpha = 1; ctx.setLineDash([]);
  ctx.clearRect(0, 0, W, H);
  const matView = window.fieldMatView, field = matView?.dimensions() || FIELD;
  const pad = 14, sc = Math.min((W - 2 * pad) / field.w, (H - 2 * pad) / field.h);
  const ox = (W - field.w * sc) / 2, oy = (H - field.h * sc) / 2;
  const P = (x, y) => [ox + x * sc, oy + (field.h - y) * sc];
  // mat
  const colors = { ...fieldColors() };
  ctx.shadowBlur = 0;
  ctx.fillStyle = colors.mat; ctx.fillRect(ox, oy, field.w * sc, field.h * sc);
  const hasMat = matView?.draw(ctx, ox, oy, field.w * sc, field.h * sc) || false;
  if (hasMat) Object.assign(colors, { grid: "#18304426", border: "#667080", label: "#172432", start: "#a66b00", trail: "#b77900" });
  if (!matView || matView.showGrid()) {
    ctx.strokeStyle = colors.grid; ctx.lineWidth = 1;
    for (let x = 0; x <= field.w; x += 10) { const [a, b] = P(x, 0), [, d] = P(x, field.h); ctx.beginPath(); ctx.moveTo(a, b); ctx.lineTo(a, d); ctx.stroke(); }
    for (let y = 0; y <= field.h; y += 10) { const [a, b] = P(0, y), [c] = P(field.w, y); ctx.beginPath(); ctx.moveTo(a, b); ctx.lineTo(c, b); ctx.stroke(); }
  }
  ctx.strokeStyle = colors.border; ctx.lineWidth = 2; ctx.strokeRect(ox, oy, field.w * sc, field.h * sc);
  ctx.fillStyle = colors.text; ctx.font = "11px Segoe UI, sans-serif";
  if (!hasMat) ctx.fillText(`${field.w} × ${field.h} cm · grid 10 cm`, ox + 6, oy + field.h * sc - 6);
  ctx.shadowColor = hasMat ? "#ffffff" : "transparent"; ctx.shadowBlur = hasMat ? 3 : 0;
  // start marker
  const draftStart = window.fieldWorkspace?.startPosition();
  const st = draftStart ? { start_x_cm: draftStart.x, start_y_cm: draftStart.y } : state.settings?.field || { start_x_cm: 30, start_y_cm: 25 };
  const [sx, sy] = P(st.start_x_cm, st.start_y_cm);
  const footprint = window.fieldWorkspace?.robotSize() || state.settings?.robot || { width_cm: 16, length_cm: 20 };
  ctx.strokeStyle = colors.start; ctx.setLineDash([4, 4]); ctx.strokeRect(sx - footprint.width_cm / 2 * sc, sy - footprint.length_cm / 2 * sc, footprint.width_cm * sc, footprint.length_cm * sc); ctx.setLineDash([]);
  ctx.fillStyle = colors.start; ctx.fillText("start", sx - 12, sy + footprint.length_cm / 2 * sc + 13);
  // recorded route
  if ($("showRoute").checked && (!state.preview || (state.preview.compareRoute && $("previewCompare")?.checked))) {
    state.route.movements.forEach((m, i) => {
      if (![m.start_xy, m.end_xy].every((point) => Array.isArray(point) && point.length === 2 && point.every(Number.isFinite))) return;
      if (typeof m.type !== "string" || (m.type.startsWith("arc") && !Number.isFinite(m.start_heading))) return;
      const [x1, y1] = P(...m.start_xy), [x2, y2] = P(...m.end_xy);
      if (String(m.type).startsWith("attachment")) {
        ctx.fillStyle = "#35d07f"; ctx.fillRect(x2 - 4, y2 - 4, 8, 8);
        ctx.fillStyle = colors.label; ctx.fillText(`${i + 1}`, x2 + 6, y2 + 12); return;
      }
      const col = m.type.startsWith("arc") ? (hasMat ? "#a85800" : "#ffa62b") : m.type.startsWith("pivot") ? (hasMat ? "#7042bd" : "#b18cff") : (hasMat ? "#007d9d" : "#4cc9f0");
      ctx.strokeStyle = col; ctx.lineWidth = i === state.selected ? 4 : 2;
      ctx.beginPath(); ctx.moveTo(x1, y1);
      if (m.type.startsWith("arc")) {
        const ch = Math.hypot(m.end_xy[0] - m.start_xy[0], m.end_xy[1] - m.start_xy[1]) / 2;
        const dir = m.type.startsWith("arc_rev") ? -1 : 1, h = m.start_heading * Math.PI / 180;
        const [cx, cy] = P(m.start_xy[0] + dir * ch * Math.sin(h), m.start_xy[1] + dir * ch * Math.cos(h));
        ctx.quadraticCurveTo(cx, cy, x2, y2);
      } else ctx.lineTo(x2, y2);
      ctx.stroke();
      ctx.fillStyle = col; ctx.beginPath(); ctx.arc(x2, y2, 3, 0, 7); ctx.fill();
      ctx.fillStyle = colors.label; ctx.fillText(`${i + 1}`, x2 + 5, y2 - 5);
    });
  }
  // live trail
  if (!state.preview && $("showTrail").checked && state.trail.length > 1) {
    ctx.strokeStyle = colors.trail; ctx.lineWidth = 1.5; ctx.globalAlpha = .6; ctx.beginPath();
    state.trail.forEach(([x, y], i) => { const [a, b] = P(x, y); i ? ctx.lineTo(a, b) : ctx.moveTo(a, b); });
    ctx.stroke(); ctx.globalAlpha = 1;
  }
  // preview ghost
  if (state.preview) {
    const tr = state.preview.trace, t = previewNow(state.preview, performance.now());
    if (!tr.length) { state.preview = null; $("previewBadge").classList.add("hidden"); return; }
    if (typeof renderPreviewBar === "function") renderPreviewBar();
    const previewColor = hasMat ? "#7042bd" : "#b18cff";
    ctx.strokeStyle = previewColor; ctx.lineWidth = 2; ctx.setLineDash([6, 4]); ctx.beginPath();
    let cur = tr[0];
    for (const p of tr) { if (p[0] > t) break; cur = p; const [a, b] = P(p[1], p[2]); p === tr[0] ? ctx.moveTo(a, b) : ctx.lineTo(a, b); }
    ctx.stroke(); ctx.setLineDash([]);
    if (cur) drawRobot(P, cur[1], cur[2], cur[3], sc, previewColor, true);
  }
  // robot
  if (state.tel && !state.preview) drawRobot(P, state.tel.x, state.tel.y, state.tel.heading, sc, state.status.mode === "sim" ? "#ffa62b" : "#35d07f", false);
}
function drawRobot(P, x, y, heading, sc, color, ghost) {
  if (![x, y, heading, sc].every(Number.isFinite) || sc <= 0) return;
  const [cx, cy] = P(x, y);
  ctx.save();
  try {
    ctx.translate(cx, cy); ctx.rotate(heading * Math.PI / 180);
    const size = window.fieldWorkspace?.robotSize() || state.settings?.robot || { width_cm: 16, length_cm: 20 };
    const w = size.width_cm * sc, l = size.length_cm * sc;
    ctx.fillStyle = ghost ? "transparent" : color + "33"; ctx.strokeStyle = color; ctx.lineWidth = 2;
    if (ghost) ctx.setLineDash([4, 3]);
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(-w / 2, -l / 2, w, l, 3 * sc); else ctx.rect(-w / 2, -l / 2, w, l);
    ctx.fill(); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = color; ctx.fillRect(-w / 2 - 2 * sc, -3 * sc, 2 * sc, 6 * sc); ctx.fillRect(w / 2, -3 * sc, 2 * sc, 6 * sc);
    ctx.beginPath(); ctx.moveTo(0, -l / 2 - 5 * sc); ctx.lineTo(-4 * sc, -l / 2 + 1 * sc); ctx.lineTo(4 * sc, -l / 2 + 1 * sc); ctx.closePath(); ctx.fill();
  } finally { ctx.restore(); }
}

// ------------------------------------------------------------- start
applyTheme(document.documentElement.dataset.theme);
connectWs();
renderControlLabels(); renderRoute(); renderStatus();
api("settings").then(acceptSettings).catch(() => {});
requestAnimationFrame(draw);
