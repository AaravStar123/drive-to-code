"use strict";
// FLL Drive Recorder UI. All robot logic lives in Python; this file only
// shows state and sends named control actions. Safety: held actions are re-sent
// every 100 ms; if that stops (tab hidden, crash) the server stops the robot.

const $ = (id) => document.getElementById(id);
const state = {
  status: { mode: "none", status: "disconnected", controls: false, estop: false, recording: false, speed: 25, max_speed: 40 },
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
    else if (/^speed(10|20|30|40)$/.test(action)) setSpeed(Math.min(+action.slice(5), state.status.max_speed));
    else if (action === "refresh_diagnostics") window.robotDiagnostics?.refresh();
    else if (action === "zero_attachment_1" || action === "zero_attachment_2") window.robotDiagnostics?.zero(action === "zero_attachment_1" ? 0 : 1);
    else {
      const button = $(ACTION_BUTTONS[action]);
      if (button && !button.disabled && !button.closest(".hidden") && button.getClientRects().length) button.click();
    }
  },
  onRelease(reason) { send({ type: "actions", actions: [] }); send({ type: "focus_lost", reason }); renderPad(); },
  onProfileChange() { renderControlLabels(); if (state.status.estop) renderStatus(); },
});
window.driveControls = controls;
function releaseAll(reason) { controls.releaseAll(reason); }
window.addEventListener("beforeunload", () => send({ type: "stop" }));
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
  speedHints[0].textContent = `· ${[10, 20, 30, 40].map((n) => controls.label(`speed${n}`, false)).join(" / ")}`;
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
$("btnZeroAtt").onclick = async () => { try { await api("zero_attachments", {}); toast("Attachment positions are now 0."); } catch (e) { toast(e.message, true); } };
$("btnRecord").onclick = toggleRecord;
function toggleRecord() {
  if (!state.status.controls && !state.status.recording) { toast("Connect first (simulator or robot)."); return; }
  send({ type: "record", on: !state.status.recording });
}
$("btnUndo").onclick = () => routeOp("undo");
$("btnRedo").onclick = () => routeOp("redo");

// ------------------------------------------------------------- status
function setBanner(kind, text) { const b = $("banner"); b.className = `banner banner-${kind}`; b.textContent = text; b.classList.toggle("hidden", !text); }
let wasRecording = false;
function renderStatus() {
  const s = state.status;
  if (s.recording && !wasRecording) state.trail = [];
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
  const sp = $("speed"); sp.max = s.max_speed; sp.min = s.min_speed || 5;
  if (document.activeElement !== sp) { sp.value = s.speed; $("speedVal").textContent = s.speed; }
  $("speedMax").textContent = s.max_speed;
  $("btnRun").classList.toggle("hidden", s.mode !== "real");
  $("btnRestart").classList.toggle("hidden", !(s.mode === "real" && s.busy));
  controls.setEnabled(!!s.controls && !s.estop && ws?.readyState === 1);
  if (s.estop) setBanner("err", `EMERGENCY STOP is latched. Robot stopped. Clear with ${controls.label("clear_estop")} or click 'Clear E-stop'. Release held keys before driving.`);
  else if (s.status === "link_lost") setBanner("err", "LINK LOST: no telemetry from the robot. It has been told to stop and the hub watchdog stops it. Controls disabled.");
  else if (s.busy) setBanner("warn", `Hub is ${s.busy}. Manual driving is disabled. STOP or the hub button stops it.`);
  else if (s.mode === "sim") setBanner("sim", "SIMULATION: no real robot is connected and no motor commands are sent.");
  else if (s.mode === "real") setBanner("ok", "Connected to the real robot. Test with the wheels lifted first. Release keys to stop.");
  else if (s.status === "connecting") setBanner("warn", "Connecting…");
  else setBanner("warn", "Not connected. Driving controls are disabled until you connect to the simulator or your robot.");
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
  if (t.battery != null) $("battery").textContent = `· battery ${t.battery}%`;
}

// ------------------------------------------------------------- route
const ICON = { forward: ["↑", "straight"], reverse: ["↓", "straight"], pivot_left: ["↺", "pivot"], pivot_right: ["↻", "pivot"],
  arc_fwd_left: ["↖", "arc"], arc_fwd_right: ["↗", "arc"], arc_rev_left: ["↙", "arc"], arc_rev_right: ["↘", "arc"], attachment: ["⚙", "att"] };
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
}

function renderWarnings(list) {
  $("warnings").innerHTML = list.map((w) => `<div class="${/NOT in the code|spin|will turn/.test(w) ? "bad" : ""}">⚠ ${esc(w)}</div>`).join("");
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
  $("edRecorded").textContent = (m.type === "attachment"
      ? `recorded: ${e.att_start ?? "?"}° → ${e.att_end ?? "?"}°, ${fmt(m.duration_s, 2)} s`
      : `recorded: heading ${fmt(m.start_heading)}° → ${fmt(m.end_heading)}°, ${fmt(m.duration_s, 2)} s` +
        (e.left_delta != null ? `\nport F ${e.left_start} → ${e.left_end} (Δ ${e.left_delta}) · port E Δ ${e.right_delta}` : ""));
  $("edRecorded").style.whiteSpace = "pre-wrap";
  if (m.notes) { const note = document.createElement("span"); note.className = "note"; note.textContent = `\n${m.notes}`; $("edRecorded").append(note); }
  $("edConvert").classList.toggle("hidden", !String(m.type).startsWith("arc"));
  const draft = state.drafts.get(editorIdentity);
  if (draft) for (const [id, value] of Object.entries(draft.values)) { if ($(id).type === "checkbox") $(id).checked = value; else $(id).value = value; }
  showEditorFields($("edType").value); renderDraftMarker();
}
function showEditorFields(type) {
  const arc = type.startsWith("arc"), att = type === "attachment", pivot = type.startsWith("pivot"), straight = type === "forward" || type === "reverse";
  document.querySelectorAll("#editor .f-dist").forEach((el) => el.classList.toggle("hidden", !(straight || arc)));
  document.querySelectorAll("#editor .f-arc").forEach((el) => el.classList.toggle("hidden", !arc));
  document.querySelectorAll("#editor .f-att").forEach((el) => el.classList.toggle("hidden", !att));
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
    src = src.replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c])).replace(/\b(def|return|for|while|if|else|elif|import|from|in|class|pass|break|True|False|None)\b/g, '<span class="k">$1</span>')
      .replace(/\b(gyroDrive|gyroDriveSlow|gyroArc|doubleTurn|singleTurn|resetGyro|getYaw|attachmentTo|resetAttachment)\b/g, '<span class="f">$1</span>')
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
function invalidateFull() { state.routeGeneration++; fullRequest++; state.fullReady = false; state.fullProgram = ""; updateCopyState(); }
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
  state.trail = []; state.preview = null; $("previewBadge").classList.add("hidden"); renderRoute();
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
    const r = await api("preview", {});
    if (r.status !== "finished") toast(`Preview ${r.status}: ${r.error}`, true);
    startPreview(r);
  } catch (e) { toast(e.message, true); }
  $("btnPreview").disabled = false;
};
let confirmedRunSlot = null;
$("btnRun").onclick = async () => {
  releaseAll("run confirmation"); $("btnRun").disabled = true;
  try {
    const settings = acceptSettings(await api("settings"));
    confirmedRunSlot = settings.hub.run_slot; $("runSlot").textContent = confirmedRunSlot;
    $("runConfirm").checked = false; $("btnRunGo").disabled = true; $("dlgRun").showModal();
  } catch (error) { toast(`Could not load the run destination: ${error.message}`, true); }
  finally { $("btnRun").disabled = false; }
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
    // The server rejects a slot that differs from its current run destination.
    const r = await api("run_on_robot", { confirm: true, slot: confirmedRunSlot });
    $("dlgRun").close(); toast(`Route started from slot ${r.slot}.`);
  }
  catch (e) { toast(e.message, true); }
  finally { $("btnRunGo").disabled = !$("runConfirm").checked; }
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

const SETTINGS_LAYOUT = {
  calibration: ["DEG_PER_CM", "MAX_DRIVE_PCT", "MAX_DEG", "KP_DRIVE", "KI_DRIVE", "KD_DRIVE", "KP_TURN", "KP_SINGLE", "MIN_TURN_DEG", "TURN_TOLERANCE"],
  driving: ["default_speed", "accel", "arc_inner_ratio", "turn_factor", "precision_factor", "ui_watchdog_ms", "link_timeout_ms"],
  attachments: ["att1_name", "att1_port", "att2_name", "att2_port", "speed", "att_max_deg"],
  hub: ["left_port", "right_port", "receiver_slot", "run_slot", "upload_receiver_on_connect", "watchdog_ms", "telemetry_ms"],
  recording: ["heading_snap_deg", "distance_decimals", "min_distance_cm", "min_turn_deg", "merge_repeated", "straight_warn_deg", "wrap_warn_deg"],
  codegen: ["function_name", "reset_gyro_at_start", "inline_comments", "settle_ms"],
  simulator: ["track_cm"],
  field: ["start_x_cm", "start_y_cm"],
};
$("btnSettings").onclick = async () => {
  releaseAll("settings dialog");
  try { await loadSettings(); $("settingsMsg").textContent = ""; $("dlgSettings").showModal(); }
  catch (error) { toast(`Could not load settings: ${error.message}`, true); }
};
async function loadSettings() {
  const s = acceptSettings(await api("settings"));
  $("pidInfo").innerHTML = s._pid_ok ? `PID file: <code>${esc(s._pid_path)}</code>` +
    (Object.keys(s._mismatch).length ? ` · <span style="color:var(--amber)">values differ from your PID file (the export will use the app values and say so)</span>` : " · values match your PID file")
    : `<span style="color:#ff8a8a">PID file problem: ${esc(s._pid_error)}</span>`;
  const form = $("settingsForm"); form.innerHTML = "";
  for (const [sec, keys] of Object.entries(SETTINGS_LAYOUT)) {
    const fs = document.createElement("fieldset"); fs.innerHTML = `<legend>${sec}</legend>`;
    keys.forEach((k) => {
      const v = s[sec][k]; const lab = document.createElement("label");
      const mm = sec === "calibration" && s._mismatch && s._mismatch[k];
      if (mm) lab.className = "mismatch";
      const input = document.createElement("input"); input.dataset.sec = sec; input.dataset.key = k;
      if (typeof v === "boolean") { input.type = "checkbox"; input.checked = v; }
      else { input.type = typeof v === "number" ? "number" : "text"; if (typeof v === "number") input.step = "any"; input.value = v ?? ""; }
      lab.textContent = k; lab.append(input);
      if (mm) { const mismatch = document.createElement("small"); mismatch.textContent = `PID file has ${mm[0]}`; lab.append(mismatch); }
      fs.appendChild(lab);
    });
    form.appendChild(fs);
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
    $("settingsMsg").innerHTML = d.changes.length ? `Saved: ${d.changes.map(esc).join(" · ")}` : "No changes.";
    await loadSettings();
  } catch (e) { $("settingsMsg").innerHTML = `<span style="color:#ff8a8a">${esc(e.message)}</span>`; }
};
$("btnFromPid").onclick = async () => {
  try { const d = await api("settings_from_pid", {}); $("settingsMsg").textContent = d.changes.length ? `Loaded: ${d.changes.join(" · ")}` : "Already the same as your PID file."; await loadSettings(); invalidateFull(); if (state.tab === "full") loadFull(); }
  catch (e) { $("settingsMsg").textContent = e.message; }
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

// ------------------------------------------------------------- field drawing
const FIELD = { w: 236.2, h: 114.3 };
const canvas = $("canvas");
canvas.tabIndex = 0; canvas.setAttribute("aria-label", "Robot field. Click to enable keyboard focus for driving.");
canvas.addEventListener("pointerdown", () => canvas.focus({ preventScroll: true }));
let ctx = canvas.getContext("2d"), canvasError = false, contextLost = false;
canvas.addEventListener("contextlost", (event) => { event.preventDefault(); contextLost = true; });
canvas.addEventListener("contextrestored", () => { ctx = canvas.getContext("2d"); contextLost = false; canvasError = false; });
$("btnClearTrail").onclick = () => { state.trail = []; };
function startPreview(r) {
  const trace = Array.isArray(r.trace) ? r.trace.filter((point) => Array.isArray(point) && point.length >= 4 && point.slice(0, 4).every(Number.isFinite)) : [];
  if (!trace.length) { state.preview = null; $("previewBadge").classList.add("hidden"); toast("Preview returned no valid positions.", true); return; }
  state.preview = { trace, t0: performance.now(), status: r.status };
  $("previewBadge").classList.remove("hidden");
}
function draw() {
  try { drawFrame(); canvasError = false; }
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
  const pad = 14, sc = Math.min((W - 2 * pad) / FIELD.w, (H - 2 * pad) / FIELD.h);
  const ox = (W - FIELD.w * sc) / 2, oy = (H - FIELD.h * sc) / 2;
  const P = (x, y) => [ox + x * sc, oy + (FIELD.h - y) * sc];
  // mat
  ctx.fillStyle = "#121a14"; ctx.fillRect(ox, oy, FIELD.w * sc, FIELD.h * sc);
  ctx.strokeStyle = "#1f2b22"; ctx.lineWidth = 1;
  for (let x = 0; x <= FIELD.w; x += 10) { const [a, b] = P(x, 0), [, d] = P(x, FIELD.h); ctx.beginPath(); ctx.moveTo(a, b); ctx.lineTo(a, d); ctx.stroke(); }
  for (let y = 0; y <= FIELD.h; y += 10) { const [a, b] = P(0, y), [c] = P(FIELD.w, y); ctx.beginPath(); ctx.moveTo(a, b); ctx.lineTo(c, b); ctx.stroke(); }
  ctx.strokeStyle = "#3d5a44"; ctx.lineWidth = 2; ctx.strokeRect(ox, oy, FIELD.w * sc, FIELD.h * sc);
  ctx.fillStyle = "#4c6a55"; ctx.font = "11px Segoe UI, sans-serif";
  ctx.fillText("FLL table 236 × 114 cm · grid 10 cm", ox + 6, oy + FIELD.h * sc - 6);
  // start marker
  const st = state.settings?.field || { start_x_cm: 30, start_y_cm: 25 };
  const [sx, sy] = P(st.start_x_cm, st.start_y_cm);
  ctx.strokeStyle = "#ffcc1a88"; ctx.setLineDash([4, 4]); ctx.strokeRect(sx - 8 * sc, sy - 10 * sc, 16 * sc, 20 * sc); ctx.setLineDash([]);
  ctx.fillStyle = "#ffcc1a88"; ctx.fillText("start", sx - 12, sy + 10 * sc + 13);
  // recorded route
  if ($("showRoute").checked) {
    state.route.movements.forEach((m, i) => {
      if (![m.start_xy, m.end_xy].every((point) => Array.isArray(point) && point.length === 2 && point.every(Number.isFinite))) return;
      if (typeof m.type !== "string" || (m.type.startsWith("arc") && !Number.isFinite(m.start_heading))) return;
      const [x1, y1] = P(...m.start_xy), [x2, y2] = P(...m.end_xy);
      if (m.type === "attachment") {
        ctx.fillStyle = "#35d07f"; ctx.fillRect(x2 - 4, y2 - 4, 8, 8);
        ctx.fillStyle = "#cfd6e2"; ctx.fillText(`${i + 1}`, x2 + 6, y2 + 12); return;
      }
      const col = m.type.startsWith("arc") ? "#ffa62b" : m.type.startsWith("pivot") ? "#b18cff" : "#4cc9f0";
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
      ctx.fillStyle = "#cfd6e2"; ctx.fillText(`${i + 1}`, x2 + 5, y2 - 5);
    });
  }
  // live trail
  if ($("showTrail").checked && state.trail.length > 1) {
    ctx.strokeStyle = "#ffcc1a"; ctx.lineWidth = 1.5; ctx.globalAlpha = .6; ctx.beginPath();
    state.trail.forEach(([x, y], i) => { const [a, b] = P(x, y); i ? ctx.lineTo(a, b) : ctx.moveTo(a, b); });
    ctx.stroke(); ctx.globalAlpha = 1;
  }
  // preview ghost
  if (state.preview) {
    const tr = state.preview.trace, t = (performance.now() - state.preview.t0) / 1000;
    if (!tr.length) { state.preview = null; $("previewBadge").classList.add("hidden"); return; }
    ctx.strokeStyle = "#b18cff"; ctx.lineWidth = 2; ctx.setLineDash([6, 4]); ctx.beginPath();
    let cur = tr[0];
    for (const p of tr) { if (p[0] > t) break; cur = p; const [a, b] = P(p[1], p[2]); p === tr[0] ? ctx.moveTo(a, b) : ctx.lineTo(a, b); }
    ctx.stroke(); ctx.setLineDash([]);
    if (cur) drawRobot(P, cur[1], cur[2], cur[3], sc, "#b18cff", true);
    if (t > tr[tr.length - 1][0] + 2) { state.preview = null; $("previewBadge").classList.add("hidden"); }
  }
  // robot
  if (state.tel) drawRobot(P, state.tel.x, state.tel.y, state.tel.heading, sc, state.status.mode === "sim" ? "#ffa62b" : "#35d07f", false);
}
function drawRobot(P, x, y, heading, sc, color, ghost) {
  if (![x, y, heading, sc].every(Number.isFinite) || sc <= 0) return;
  const [cx, cy] = P(x, y);
  ctx.save();
  try {
    ctx.translate(cx, cy); ctx.rotate(heading * Math.PI / 180);
    const w = 16 * sc, l = 20 * sc;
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
connectWs();
renderControlLabels(); renderRoute(); renderStatus();
api("settings").then(acceptSettings).catch(() => {});
requestAnimationFrame(draw);
