"use strict";
// FLL Drive Recorder UI. All robot logic lives in Python; this file only
// shows state and sends key/button events. Safety: held keys are re-sent
// every 100 ms; if that stops (tab hidden, crash) the server stops the robot.

const $ = (id) => document.getElementById(id);
const state = {
  status: { mode: "none", status: "disconnected", controls: false, estop: false, recording: false, speed: 25, max_speed: 40 },
  route: { movements: [], summary: {}, code: "", warnings: [] },
  tel: null, trail: [], selected: -1, tab: "route", fullProgram: "",
  preview: null, settings: null,
};
const held = new Set();
let ws = null;

// ------------------------------------------------------------- websocket
function connectWs() {
  ws = new WebSocket(`ws://${location.host}/ws`);
  ws.onopen = () => log("UI connected to app.");
  ws.onmessage = (ev) => onMessage(JSON.parse(ev.data));
  ws.onclose = () => {
    setBanner("err", "Lost connection to the app (is launcher still running?). Reconnecting…");
    setTimeout(connectWs, 1000);
  };
}
function send(msg) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(msg)); }

function onMessage(m) {
  if (m.type === "status") { state.status = m; renderStatus(); }
  else if (m.type === "route") { state.route = m; renderRoute(); if (state.tab === "full") loadFull(); }
  else if (m.type === "telemetry") { onTelemetry(m); }
  else if (m.type === "log") { log(m.text, m.level, m.time); }
  else if (m.type === "error") { toast(m.text, true); }
}

// ------------------------------------------------------------- keyboard
const KEYMAP = { arrowup: "w", arrowdown: "s", arrowleft: "a", arrowright: "d" };
const HOLD_KEYS = new Set(["w", "a", "s", "d", "q", "e", "z", "x", "shift"]);
const PRESETS = { "1": 10, "2": 20, "3": 30, "4": 40 };
function keyName(e) { const k = e.key.toLowerCase(); return KEYMAP[k] || k; }
function isTyping(e) {
  const t = e.target;
  return t && (t.tagName === "INPUT" && t.type !== "checkbox" && t.type !== "range" || t.tagName === "TEXTAREA" || t.tagName === "SELECT");
}
document.addEventListener("keydown", (e) => {
  const k = keyName(e);
  if (k === "escape") { held.clear(); send({ type: "stop" }); renderPad(); return; }
  if (isTyping(e) || document.querySelector("dialog[open]")) return;
  if (k === " ") { e.preventDefault(); estop(); return; }
  if (k === "enter") { e.preventDefault(); send({ type: "clear_estop" }); return; }
  if (HOLD_KEYS.has(k)) {
    e.preventDefault();
    if (e.repeat || held.has(k)) return;
    if (!state.status.controls || state.status.estop) return;
    held.add(k); sendKeys(); renderPad(); return;
  }
  if (e.repeat) return;
  if (k in PRESETS) { setSpeed(Math.min(PRESETS[k], state.status.max_speed)); }
  else if (k === "r") { toggleRecord(); }
  else if (k === "backspace") { e.preventDefault(); routeOp("undo"); }
});
document.addEventListener("keyup", (e) => {
  const k = keyName(e);
  if (held.delete(k)) { sendKeys(); renderPad(); }
  if (e.key === "Shift" && held.delete("shift")) { sendKeys(); renderPad(); }
});
function releaseAll(reason) {
  if (held.size) { held.clear(); renderPad(); }
  send({ type: "focus_lost", reason });
}
window.addEventListener("blur", () => releaseAll("blur"));
document.addEventListener("visibilitychange", () => { if (document.hidden) releaseAll("hidden"); });
window.addEventListener("beforeunload", () => send({ type: "stop" }));
function sendKeys() { send({ type: "keys", keys: [...held] }); }
setInterval(() => { if (held.size) sendKeys(); }, 100);   // deadman keep-alive

// on-screen pad (mouse / touch): hold a button to drive; corner buttons = arcs
document.querySelectorAll(".key[data-keys]").forEach((el) => {
  const keys = el.dataset.keys.split(" ");
  const down = (e) => {
    e.preventDefault();
    if (!state.status.controls || state.status.estop) return;
    keys.forEach((k) => held.add(k)); sendKeys(); renderPad(); el.setPointerCapture?.(e.pointerId);
  };
  const up = () => { let changed = false; keys.forEach((k) => { changed = held.delete(k) || changed; }); if (changed) { sendKeys(); renderPad(); } };
  el.addEventListener("pointerdown", down);
  el.addEventListener("pointerup", up);
  el.addEventListener("pointercancel", up);
  el.addEventListener("lostpointercapture", up);
});
$("padStop").onclick = () => { held.clear(); renderPad(); send({ type: "stop" }); };
function renderPad() {
  document.querySelectorAll(".key[data-keys]").forEach((el) => {
    el.classList.toggle("active", el.dataset.keys.split(" ").every((k) => held.has(k)));
  });
  $("precisionTag").classList.toggle("hidden", !held.has("shift"));
}
function estop() { held.clear(); renderPad(); send({ type: "estop" }); }
$("btnEstop").onclick = estop;
$("btnClearEstop").onclick = () => send({ type: "clear_estop" });
function setSpeed(v) { $("speed").value = v; $("speedVal").textContent = v; send({ type: "speed", value: +v }); }
$("speed").oninput = (e) => setSpeed(e.target.value);
const arcLabel = (r) => r < 0.15 ? "tight" : r < 0.45 ? "medium" : "wide";
$("arcRatio").oninput = (e) => { $("arcVal").textContent = arcLabel(+e.target.value); send({ type: "arc_ratio", value: +e.target.value }); };
$("arcRatio").onchange = () => api("save_drive_prefs", {}).catch(() => {});
$("attSpeed").oninput = (e) => { $("attSpeedVal").textContent = e.target.value; send({ type: "att_speed", value: +e.target.value }); };
$("attSpeed").onchange = () => api("save_drive_prefs", {}).catch(() => {});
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
  if (!s.controls && held.size) { held.clear(); renderPad(); }
  if (s.estop) setBanner("err", "EMERGENCY STOP is latched. Robot stopped. Press Enter or click 'Clear E-stop' to drive again.");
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
  if (document.activeElement !== $("routeName")) $("routeName").value = r.name;
  const s = r.summary || {};
  $("summary").innerHTML = `
    <div>movements<b>${s.count ?? 0}</b></div>
    <div>straight drive<b>${fmt(s.drive_cm ?? 0)} cm</b></div>
    <div>end heading<b>${fmt(norm(s.final_heading ?? 0))}°</b></div>
    <div>turns<b>${s.turns ?? 0}</b></div>
    <div>recorded time<b>${fmt(s.recorded_time_s ?? 0)} s</b></div>
    <div>arcs · attachments<b>${s.arcs ?? 0} · ${s.attachments ?? 0}</b></div>`;
  const ol = $("timeline");
  ol.innerHTML = "";
  if (!r.movements.length) {
    ol.innerHTML = `<li class="empty">No movements yet. Connect, press <kbd>R</kbd>, then drive with <kbd>W A S D</kbd>.</li>`;
  }
  r.movements.forEach((m, i) => {
    const [ico, cls] = ICON[m.type];
    const li = document.createElement("li");
    li.className = i === state.selected ? "sel" : "";
    let detail;
    if (cls === "straight") detail = `${fmt(m.distance_cm)} cm @ ${fmt(norm(m.target_heading), 0)}°${m.slow ? " · slow" : ""}`;
    else if (cls === "pivot") detail = `to ${fmt(norm(m.target_heading), 0)}° (${m.end_heading - m.start_heading >= 0 ? "+" : ""}${fmt(m.end_heading - m.start_heading, 0)}°)`;
    else if (cls === "arc") detail = `L ${fmt(m.distance_cm)} / R ${fmt(m.right_cm)} cm → ${fmt(norm(m.target_heading), 0)}°`;
    else detail = `port ${m.port} → ${m.position}°`;
    li.innerHTML = `<span class="num">#${i + 1}</span><span class="ico ${cls}">${ico}</span>
      <span class="main">${m.label}<small>${detail}</small></span><span class="spd">${fmt(m.speed, 0)}%</span>`;
    li.onclick = () => { state.selected = i; renderRoute(); };
    ol.appendChild(li);
  });
  if (state.selected >= r.movements.length) state.selected = r.movements.length - 1;
  renderEditor();
  renderWarnings(r.warnings || []);
  if (state.tab === "route") showCode(r.code);
}

function renderWarnings(list) {
  $("warnings").innerHTML = list.map((w) => `<div class="${/NOT in the code|spin|will turn/.test(w) ? "bad" : ""}">⚠ ${esc(w)}</div>`).join("");
}

function renderEditor() {
  const i = state.selected, m = state.route.movements[i];
  $("editor").classList.toggle("hidden", !m);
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
  $("edRecorded").innerHTML = (m.type === "attachment"
      ? `recorded: ${e.att_start ?? "?"}° → ${e.att_end ?? "?"}°, ${fmt(m.duration_s, 2)} s`
      : `recorded: heading ${fmt(m.start_heading)}° → ${fmt(m.end_heading)}°, ${fmt(m.duration_s, 2)} s` +
        (e.left_delta != null ? `<br>port F ${e.left_start} → ${e.left_end} (Δ ${e.left_delta}) · port E Δ ${e.right_delta}` : "")) +
    (m.notes ? `<br><span class="note">${esc(m.notes)}</span>` : "");
  $("edConvert").classList.toggle("hidden", !m.type.startsWith("arc"));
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
  const changes = { type, speed: +$("edSpeed").value, notes: $("edNotes").value };
  if (type === "attachment") Object.assign(changes, { port: $("edPort").value, position: +$("edPos").value });
  else {
    changes.target_heading = +$("edHeading").value;
    if (type === "forward" || type === "reverse") Object.assign(changes, { distance_cm: +$("edDist").value, slow: $("edSlow").checked });
    if (type.startsWith("arc")) Object.assign(changes, { distance_cm: +$("edDist").value, right_cm: +$("edRight").value });
  }
  routeOp("update", { index: i, changes });
};
$("edDelete").onclick = () => { routeOp("delete", { index: state.selected }); };
$("edDup").onclick = () => { routeOp("duplicate", { index: state.selected }); state.selected++; };
$("edUp").onclick = () => { if (state.selected > 0) { routeOp("move", { index: state.selected, to: state.selected - 1 }); state.selected--; } };
$("edDown").onclick = () => { if (state.selected < state.route.movements.length - 1) { routeOp("move", { index: state.selected, to: state.selected + 1 }); state.selected++; } };
$("edConvert").onclick = () => routeOp("convert_arc", { index: state.selected });
$("btnInsert").onclick = () => {
  const idx = state.selected >= 0 ? state.selected + 1 : state.route.movements.length;
  routeOp("insert", { index: idx, kind: $("insertKind").value }); state.selected = idx;
};
$("btnClearRoute").onclick = () => { if (confirm("Clear all movements? (Undo can bring them back)")) routeOp("clear"); };
$("routeName").onchange = (e) => routeOp("rename", { name: e.target.value });
function routeOp(op, args = {}) { send({ type: "route_op", op, ...args }); }

// ------------------------------------------------------------- code panel
function esc(s) { return String(s).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c])); }
function highlight(code) {
  return code.split("\n").map((line) => {
    const h = line.indexOf("#");
    let src = h >= 0 ? line.slice(0, h) : line, com = h >= 0 ? line.slice(h) : "";
    src = esc(src).replace(/\b(def|return|for|while|if|else|elif|import|from|in|class|pass|break|True|False|None)\b/g, '<span class="k">$1</span>')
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
  if (state.tab === "full") loadFull(); else showCode(state.route.code);
});
async function api(name, body) {
  const res = await fetch(`/api/${name}`, body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.error) throw new Error(data.error || res.statusText);
  return data;
}
async function loadFull() {
  try { const d = await api("full_program", {}); state.fullProgram = d.text; if (state.tab === "full") showCode(d.text); }
  catch (e) { showCode(`# Could not build the full program:\n# ${e.message}`); }
}
$("btnCopy").onclick = async () => {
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
  const res = await fetch("/api/route_download"); const text = await res.text();
  const name = (state.route.name || "route").replace(/[^\w-]+/g, "_");
  download(`${name}.route.json`, text, "application/json");
};
$("btnOpen").onclick = () => $("fileOpen").click();
$("fileOpen").onchange = async (e) => {
  const f = e.target.files[0]; if (!f) return;
  try { await api("route_open", { text: await f.text() }); state.selected = -1; state.trail = []; toast(`Opened ${f.name}`); }
  catch (err) { toast(err.message, true); }
  e.target.value = "";
};
$("btnNew").onclick = async () => {
  if (state.route.movements.length && !confirm("Start a new empty route? Save first if you want to keep this one.")) return;
  try { await api("route_new", {}); state.selected = -1; state.trail = []; } catch (e) { toast(e.message, true); }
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
$("btnRun").onclick = () => { $("runConfirm").checked = false; $("btnRunGo").disabled = true; $("dlgRun").showModal(); };
$("runConfirm").onchange = (e) => $("btnRunGo").disabled = !e.target.checked;
$("btnRunGo").onclick = async () => {
  $("dlgRun").close();
  try { const r = await api("run_on_robot", { confirm: true }); toast(`Route started from slot ${r.slot}.`); }
  catch (e) { toast(e.message, true); }
};
$("btnRestart").onclick = async () => { try { await api("restart_receiver", {}); } catch (e) { toast(e.message, true); } };

// ------------------------------------------------------------- connect / settings / quit
document.querySelectorAll("[data-close]").forEach((b) => b.onclick = () => b.closest("dialog").close());
$("btnConnect").onclick = () => { $("hubList").innerHTML = ""; $("scanState").textContent = ""; $("dlgConnect").showModal(); };
$("btnDisconnect").onclick = () => api("disconnect", {}).catch((e) => toast(e.message, true));
$("connSim").onclick = () => doConnect("sim", "");
$("btnUsb").onclick = () => doConnect("real", $("usbPort").value.trim());
$("btnScan").onclick = async () => {
  $("scanState").textContent = "scanning 5 s…"; $("btnScan").disabled = true;
  try {
    const d = await api("scan", {});
    $("hubList").innerHTML = d.hubs.length ? "" : `<li class="muted small">No hubs found. Press the hub's Bluetooth button and scan again.</li>`;
    d.hubs.forEach((h) => {
      const li = document.createElement("li");
      li.innerHTML = `<button class="btn"><b>${esc(h.name)}</b><span class="muted small">${esc(h.address)} · ${h.rssi ?? "?"} dBm</span></button>`;
      li.firstChild.onclick = () => doConnect("real", h.address);
      $("hubList").appendChild(li);
    });
    $("scanState").textContent = "";
  } catch (e) { $("scanState").textContent = e.message; }
  $("btnScan").disabled = false;
};
async function doConnect(mode, address) {
  $("dlgConnect").close();
  try { const d = await api("connect", { mode, address }); if (!d.ok) toast("Connection failed. See the log.", true); }
  catch (e) { toast(e.message, true); }
}
$("btnQuit").onclick = async () => {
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
$("btnSettings").onclick = async () => { await loadSettings(); $("settingsMsg").textContent = ""; $("dlgSettings").showModal(); };
async function loadSettings() {
  const s = await api("settings"); state.settings = s;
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
      const input = typeof v === "boolean" ? `<input type="checkbox" data-sec="${sec}" data-key="${k}" ${v ? "checked" : ""}>`
        : `<input data-sec="${sec}" data-key="${k}" value="${esc(v)}" ${typeof v === "number" ? 'type="number" step="any"' : ""}>`;
      lab.innerHTML = `${k}${input}${mm ? `<small>PID file has ${mm[0]}</small>` : ""}`;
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
    $("settingsMsg").innerHTML = d.changes.length ? `Saved: ${d.changes.map(esc).join(" · ")}` : "No changes.";
    await loadSettings();
  } catch (e) { $("settingsMsg").innerHTML = `<span style="color:#ff8a8a">${esc(e.message)}</span>`; }
};
$("btnFromPid").onclick = async () => {
  try { const d = await api("settings_from_pid", {}); $("settingsMsg").textContent = d.changes.length ? `Loaded: ${d.changes.join(" · ")}` : "Already the same as your PID file."; await loadSettings(); }
  catch (e) { $("settingsMsg").textContent = e.message; }
};

// ------------------------------------------------------------- log / toast
function log(text, level = "info", time) {
  const el = $("log"); const d = document.createElement("div");
  d.className = level; d.innerHTML = `<time>${time || new Date().toLocaleTimeString()}</time>${esc(text)}`;
  el.appendChild(d); while (el.children.length > 200) el.firstChild.remove();
  el.scrollTop = el.scrollHeight;
}
let toastTimer;
function toast(text, bad = false) {
  const t = $("toast"); t.textContent = text; t.className = "toast" + (bad ? " err" : "");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.add("hidden"), 4500);
}

// ------------------------------------------------------------- field drawing
const FIELD = { w: 236.2, h: 114.3 };
const canvas = $("canvas"), ctx = canvas.getContext("2d");
$("btnClearTrail").onclick = () => { state.trail = []; };
function startPreview(r) {
  state.preview = { trace: r.trace, t0: performance.now(), status: r.status };
  $("previewBadge").classList.remove("hidden");
}
function draw() {
  const wrap = canvas.parentElement, dpr = window.devicePixelRatio || 1;
  const W = wrap.clientWidth, H = wrap.clientHeight;
  if (canvas.width !== W * dpr || canvas.height !== H * dpr) { canvas.width = W * dpr; canvas.height = H * dpr; }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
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
    ctx.strokeStyle = "#b18cff"; ctx.lineWidth = 2; ctx.setLineDash([6, 4]); ctx.beginPath();
    let cur = tr[0];
    for (const p of tr) { if (p[0] > t) break; cur = p; const [a, b] = P(p[1], p[2]); p === tr[0] ? ctx.moveTo(a, b) : ctx.lineTo(a, b); }
    ctx.stroke(); ctx.setLineDash([]);
    if (cur) drawRobot(P, cur[1], cur[2], cur[3], sc, "#b18cff", true);
    if (t > tr[tr.length - 1][0] + 2) { state.preview = null; $("previewBadge").classList.add("hidden"); }
  }
  // robot
  if (state.tel) drawRobot(P, state.tel.x, state.tel.y, state.tel.heading, sc, state.status.mode === "sim" ? "#ffa62b" : "#35d07f", false);
  requestAnimationFrame(draw);
}
function drawRobot(P, x, y, heading, sc, color, ghost) {
  const [cx, cy] = P(x, y);
  ctx.save(); ctx.translate(cx, cy); ctx.rotate(heading * Math.PI / 180);
  const w = 16 * sc, l = 20 * sc;
  ctx.fillStyle = ghost ? "transparent" : color + "33"; ctx.strokeStyle = color; ctx.lineWidth = 2;
  if (ghost) ctx.setLineDash([4, 3]);
  ctx.beginPath(); ctx.roundRect(-w / 2, -l / 2, w, l, 3 * sc); ctx.fill(); ctx.stroke(); ctx.setLineDash([]);
  ctx.fillStyle = color; ctx.fillRect(-w / 2 - 2 * sc, -3 * sc, 2 * sc, 6 * sc); ctx.fillRect(w / 2, -3 * sc, 2 * sc, 6 * sc);
  ctx.beginPath(); ctx.moveTo(0, -l / 2 - 5 * sc); ctx.lineTo(-4 * sc, -l / 2 + 1 * sc); ctx.lineTo(4 * sc, -l / 2 + 1 * sc); ctx.closePath(); ctx.fill();
  ctx.restore();
}

// ------------------------------------------------------------- start
connectWs();
api("settings").then((s) => state.settings = s).catch(() => {});
requestAnimationFrame(draw);
