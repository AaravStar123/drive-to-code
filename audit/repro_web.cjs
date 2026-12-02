// JavaScript (CommonJS), audit/repro_web.cjs, Node.js 18+, target: app/web/app.js.
"use strict";

// Preserves the audit's actual node:vm/DOM-stub harness, with assertions added
// to the original manually driven event, timer, and deferred-fetch scenarios.
// PASS means a documented defect was reproduced, not that the app is correct.
// No application callbacks are replaced, no browser is launched, and all I/O
// exposed to app.js is fake. innerHTML is recorded, never parsed or executed.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { createHash } = require("node:crypto");

const root = path.resolve(__dirname, "..");
const source = fs.readFileSync(path.join(root, "app/web/app.js"), "utf8");
const html = fs.readFileSync(path.join(root, "app/web/index.html"), "utf8");
let assertion_count = 0;
const check = new Proxy(assert, {
  get(target, name) {
    const member = Reflect.get(target, name);
    if (typeof member !== "function") return member;
    return (...args) => {
      const result = Reflect.apply(member, target, args);
      assertion_count++;
      return result;
    };
  },
});

function harness(status_overrides = {}) {
  const elements = new Map();
  const doc_events = {}, window_events = {};
  const intervals = [], timeouts = [], sockets = [], requests = [], frames = [];
  const clipboard = [];
  // Canvas calls are no-ops: assertions cover control flow, not raster output.
  const context = new Proxy({}, { get: () => () => {} });

  function element(id = "", tag = "div") {
    let value = "", markup = "", text = "";
    const el = {
      id, tagName: tag.toUpperCase(), type: tag === "input" ? "text" : "",
      checked: false, disabled: false, open: false, className: "",
      dataset: {}, children: [], listeners: {}, captures: new Set(),
      parentElement: { clientWidth: 600, clientHeight: 300 },
      get value() { return value; },
      set value(v) { value = String(v); },
      get innerHTML() { return markup; },
      set innerHTML(v) { markup = String(v); this.children = []; },
      get textContent() { return text; },
      set textContent(v) { text = String(v); },
      get firstChild() { return this.children[0] || null; },
      addEventListener(type, callback) { this.listeners[type] = callback; },
      appendChild(child) { this.children.push(child); child.parentElement = this; },
      setPointerCapture(id) { this.captures.add(id); },
      showModal() { this.open = true; },
      close() { this.open = false; },
      // Generated HTML is not parsed, so this cannot test settings form saving.
      querySelectorAll() { return []; },
      getContext() { return context; },
      click() { return this.onclick?.({ target: this }); },
    };
    const classes = () => new Set(el.className.split(/\s+/).filter(Boolean));
    el.classList = {
      contains(token) { return classes().has(token); },
      toggle(token, force) {
        const names = classes(), add = force === undefined ? !names.has(token) : !!force;
        if (add) names.add(token); else names.delete(token);
        el.className = [...names].join(" ");
        return add;
      },
      add(token) { this.toggle(token, true); },
      remove(token) { this.toggle(token, false); },
    };
    return el;
  }

  // Seed IDs/native-control types from the real HTML, not a copied UI fixture.
  // This is intentionally a narrow tag scan, not an HTML parser/layout engine.
  for (const match of html.matchAll(/<([a-z][\w-]*)\b[^>]*\bid="([^"]+)"[^>]*>/gi)) {
    const el = element(match[2], match[1]);
    const attrs = match[0];
    el.type = attrs.match(/\btype="([^"]+)"/)?.[1] || el.type;
    el.value = attrs.match(/\bvalue="([^"]*)"/)?.[1] || "";
    el.className = attrs.match(/\bclass="([^"]*)"/)?.[1] || "";
    el.checked = /\schecked(?:\s|>)/.test(attrs);
    el.disabled = /\sdisabled(?:\s|>)/.test(attrs);
    el.textContent = html.slice(match.index + attrs.length).match(/^[^<]*/)[0];
    elements.set(el.id, el);
  }
  const pad_keys = [...html.matchAll(/data-keys="([^"]+)"/g)].map(match =>
    Object.assign(element(), { dataset: { keys: match[1] } }));
  const tabs = [...html.matchAll(/data-tab="([^"]+)"/g)].map(match =>
    Object.assign(element("", "button"), { dataset: { tab: match[1] } }));
  const drive = element();
  const document = {
    body: element("", "body"), activeElement: null, hidden: false,
    getElementById: id => elements.get(id) || null,
    createElement: tag => element("", tag),
    addEventListener: (type, callback) => { doc_events[type] = callback; },
    querySelector(selector) {
      if (selector === ".drive") return drive;
      if (selector === "dialog[open]") {
        return [...elements.values()].find(el => el.tagName === "DIALOG" && el.open) || null;
      }
      return null;
    },
    querySelectorAll(selector) {
      if (selector === ".key[data-keys]") return pad_keys;
      if (selector === ".tab") return tabs;
      return []; // Field-group layout and data-close buttons are not simulated.
    },
  };
  const sandbox = {
    document, console, location: { host: "offline.invalid" },
    window: { devicePixelRatio: 1, addEventListener: (type, callback) => {
      window_events[type] = callback;
    } },
    WebSocket: class {
      constructor(url) { this.url = url; this.readyState = 1; this.sent = []; sockets.push(this); }
      send(message) { this.sent.push(JSON.parse(message)); }
      close() { this.readyState = 3; this.onclose?.(); }
    },
    setInterval(callback, ms) { const timer = { callback, ms }; intervals.push(timer); return timer; },
    setTimeout(callback, ms) { const timer = { callback, ms }; timeouts.push(timer); return timer; },
    clearTimeout(timer) { if (timer) timer.cancelled = true; },
    requestAnimationFrame(callback) { frames.push(callback); return frames.length; },
    fetch(url, options) {
      return new Promise((resolve, reject) => {
        requests.push({ url, options, resolve, reject });
      });
    },
    navigator: { clipboard: { async writeText(text) { clipboard.push(text); } } },
    performance: { now: () => 0 }, confirm: () => true,
    URL: { createObjectURL: () => "blob:offline", revokeObjectURL() {} }, Blob,
  };
  vm.createContext(sandbox);
  vm.runInContext(source, sandbox, { filename: "app/web/app.js" });
  const run = code => vm.runInContext(code, sandbox);
  const snapshot = expression => JSON.parse(run(`JSON.stringify(${expression})`));
  const receive = message => sockets.at(-1).onmessage({ data: JSON.stringify(message) });
  const status = {
    type: "status", controls: true, estop: false, recording: false,
    mode: "sim", status: "connected", speed: 25, max_speed: 40,
    can_undo: false, can_redo: false, ...status_overrides,
  };
  receive(status);
  return {
    elements, document, window_events, doc_events, sockets, requests, frames,
    clipboard, run, snapshot, receive, status,
    held: () => snapshot("[...held]"),
    lastSent: () => sockets.at(-1).sent.at(-1),
    key(type, key, target = document.body, repeat = false) {
      const event = { key, target, repeat, defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; } };
      doc_events[type](event);
      return event;
    },
    pointer(type, keys, pointerId) {
      const el = pad_keys.find(el => el.dataset.keys === keys);
      assert.ok(el?.listeners[type], `Missing pad handler: ${keys}/${type}`);
      el.listeners[type]({ pointerId, target: el, preventDefault() {} });
    },
    tab(name) { return tabs.find(tab => tab.dataset.tab === name).onclick(); },
    heartbeat() {
      const timer = intervals.find(timer => timer.ms === 100);
      assert.ok(timer, "Missing 100 ms keepalive timer");
      timer.callback();
    },
    reconnect() {
      const index = timeouts.findIndex(timer => timer.ms === 1000 && !timer.cancelled);
      assert.ok(index >= 0, "Missing reconnect timeout");
      timeouts.splice(index, 1)[0].callback();
    },
    frame() {
      const callback = frames.shift(); // Consume before invoking, as rAF does.
      assert.ok(callback, "No animation frame queued");
      callback(0);
    },
  };
}

// setImmediate drains the real Promise continuations; app timers never run by
// wall clock. Deferred responses below determine each tested ordering exactly.
const flush = () => new Promise(resolve => setImmediate(resolve));
function respond(request, payload) {
  assert.ok(request, "Expected a recorded fetch request");
  request.resolve({ ok: true, json: async () => payload });
}
const calls = (h, name) => h.requests.filter(request => request.url === `/api/${name}`);
function movement(overrides = {}) {
  return { type: "forward", label: "Forward", id: "A", source: "inserted",
    distance_cm: 10, target_heading: 0, speed: 25, right_cm: 0,
    start_heading: 0, end_heading: 0, start_xy: [0, 0], end_xy: [0, 10],
    duration_s: 0, encoder: {}, notes: "original", port: "", position: 0,
    ...overrides };
}
function route(movements = [movement()], overrides = {}) {
  return { type: "route", name: "route", movements, summary: {}, code: "ROUTE",
    warnings: [], ...overrides };
}
function select_first(h, message = route()) {
  h.receive(message);
  h.elements.get("timeline").children[0].onclick();
}
function settings_fixture() {
  return {
    _pid_ok: true, _pid_path: "offline fixture", _mismatch: {},
    calibration: { DEG_PER_CM: 18.95, MAX_DRIVE_PCT: 40, MAX_DEG: 1100,
      KP_DRIVE: 14, KI_DRIVE: 0, KD_DRIVE: 1, KP_TURN: 12, KP_SINGLE: 10,
      MIN_TURN_DEG: 50, TURN_TOLERANCE: 1 },
    driving: { default_speed: 25, accel: 800, arc_inner_ratio: 0.4,
      turn_factor: 0.6, precision_factor: 0.4, ui_watchdog_ms: 400, link_timeout_ms: 1200 },
    attachments: { att1_name: "Attachment 1", att1_port: "C", att2_name: "Attachment 2",
      att2_port: "D", speed: 40, att_max_deg: 1000 },
    hub: { left_port: "F", right_port: "E", receiver_slot: 19, run_slot: 18,
      upload_receiver_on_connect: true, watchdog_ms: 500, telemetry_ms: 50 },
    recording: { heading_snap_deg: 1, distance_decimals: 1, min_distance_cm: 0.5,
      min_turn_deg: 2, merge_repeated: true, straight_warn_deg: 6, wrap_warn_deg: 170 },
    codegen: { function_name: "recorded_run", reset_gyro_at_start: true,
      inline_comments: true, settle_ms: 0 },
    simulator: { track_cm: 11.2 }, field: { start_x_cm: 30, start_y_cm: 25 },
  };
}

const cases = [];
const test = (name, callback) => cases.push({ name, callback });

test("Control: ordinary keyup, blur, and hidden-tab release still work", () => {
  const h = harness();
  h.key("keydown", "w");
  check.deepEqual(h.lastSent(), { type: "keys", keys: ["w"] });
  h.key("keyup", "w");
  check.deepEqual(h.lastSent(), { type: "keys", keys: [] });
  h.key("keydown", "w"); h.window_events.blur();
  check.deepEqual(h.held(), []);
  check.deepEqual(h.lastSent(), { type: "focus_lost", reason: "blur" });
  h.key("keydown", "w"); h.document.hidden = true; h.doc_events.visibilitychange();
  check.deepEqual(h.held(), []);
  check.deepEqual(h.lastSent(), { type: "focus_lost", reason: "hidden" });
});

test("WEB-01: releasing straight touch changes a still-held arc into a pivot", () => {
  const h = harness();
  h.pointer("pointerdown", "w", 1); h.pointer("pointerdown", "w a", 2);
  check.deepEqual(h.held(), ["w", "a"]);
  h.pointer("pointerup", "w", 1);
  check.deepEqual(h.held(), ["a"]);
  check.deepEqual(h.lastSent(), { type: "keys", keys: ["a"] });
});

test("WEB-01: releasing an alias erases W and repeats cannot restore it", () => {
  const h = harness();
  h.key("keydown", "w"); h.key("keydown", "ArrowUp"); h.key("keyup", "ArrowUp");
  check.deepEqual(h.held(), []);
  h.key("keydown", "w", h.document.body, true);
  check.deepEqual(h.held(), []);
  check.deepEqual(h.lastSent(), { type: "keys", keys: [] });
});

test("WEB-01: pointer release also deletes a keyboard-owned forward key", () => {
  const h = harness();
  h.key("keydown", "w"); h.pointer("pointerdown", "w a", 2);
  h.pointer("pointerup", "w a", 2);
  check.deepEqual(h.held(), []);
  check.deepEqual(h.lastSent(), { type: "keys", keys: [] });
});

test("WEB-02: reconnect resends old W without a new physical event", () => {
  const h = harness();
  h.key("keydown", "w"); h.sockets[0].close();
  check.deepEqual(h.held(), ["w"]);
  check.equal(h.run("state.status.controls"), true);
  const sent_before = h.sockets[0].sent.length;
  h.heartbeat();
  check.equal(h.sockets[0].sent.length, sent_before, "Closed socket drops sends");
  h.reconnect(); h.receive(h.status); h.heartbeat();
  check.equal(h.sockets.length, 2);
  check.deepEqual(h.lastSent(), { type: "keys", keys: ["w"] });
});

test("WEB-03: received E-stop/clear retain and replay held W", () => {
  const h = harness();
  h.key("keydown", "w"); h.receive({ ...h.status, estop: true }); h.heartbeat();
  check.deepEqual(h.held(), ["w"]);
  check.deepEqual(h.lastSent(), { type: "keys", keys: ["w"] });
  h.receive(h.status); h.heartbeat();
  check.deepEqual(h.lastSent(), { type: "keys", keys: ["w"] });
  h.receive({ ...h.status, controls: false });
  check.deepEqual(h.held(), [], "Control: disabled status DOES clear input");
});

test("WEB-03: W accepted before local E-stop acknowledgment survives its latch", () => {
  const h = harness();
  h.key("keydown", "w"); h.elements.get("btnEstop").onclick();
  check.deepEqual(h.held(), []);
  check.deepEqual(h.lastSent(), { type: "estop" });
  h.key("keyup", "w"); // A genuine fresh press, still before the server reply.
  h.key("keydown", "w"); h.receive({ ...h.status, estop: true });
  check.deepEqual(h.held(), ["w"]);
  h.receive(h.status); h.heartbeat();
  check.deepEqual(h.lastSent(), { type: "keys", keys: ["w"] });
});

test("WEB-04: awaited Settings opener leaves W alive and suppresses Space", async () => {
  const h = harness();
  h.key("keydown", "w");
  const opening = h.elements.get("btnSettings").onclick();
  respond(calls(h, "settings").at(-1), settings_fixture());
  await opening;
  check.equal(h.elements.get("dlgSettings").open, true);
  h.key("keydown", " ", h.elements.get("btnSaveSettings")); h.heartbeat();
  check.deepEqual(h.sockets[0].sent, [
    { type: "keys", keys: ["w"] }, { type: "keys", keys: ["w"] },
  ]);
  h.key("keydown", "Escape", h.elements.get("btnSaveSettings"));
  check.deepEqual(h.lastSent(), { type: "stop" });
  check.deepEqual(h.held(), [], "Control: Escape remains handled in a dialog");
});

test("WEB-04: Run dialog opener also leaves W alive", () => {
  const h = harness({ mode: "real" }); // A status fixture, never a hub connection.
  h.key("keydown", "w"); h.elements.get("btnRun").onclick();
  check.equal(h.elements.get("dlgRun").open, true);
  h.key("keydown", " ", h.elements.get("runConfirm")); h.heartbeat();
  check.deepEqual(h.sockets[0].sent, [
    { type: "keys", keys: ["w"] }, { type: "keys", keys: ["w"] },
  ]);
});

for (const id of ["speed", "arcRatio", "attSpeed"]) {
  test(`WEB-05: all four native arrows drive instead of adjusting ${id}`, () => {
    for (const [key, mapped] of Object.entries({ ArrowUp: "w", ArrowDown: "s", ArrowLeft: "a", ArrowRight: "d" })) {
      const h = harness(), el = h.elements.get(id);
      h.document.activeElement = el;
      check.equal(el.type, "range");
      const event = h.key("keydown", key, el);
      check.equal(event.defaultPrevented, true);
      check.deepEqual(h.lastSent(), { type: "keys", keys: [mapped] });
    }
  });
}

test("WEB-05: Enter on Settings is cancelled and sends clear_estop", () => {
  const h = harness(), el = h.elements.get("btnSettings");
  h.document.activeElement = el;
  const event = h.key("keydown", "Enter", el);
  check.equal(event.defaultPrevented, true);
  check.deepEqual(h.lastSent(), { type: "clear_estop" });
  check.equal(h.elements.get("dlgSettings").open, false);
  // This proves cancellation, not a browser's synthesized-click implementation.
});

test("WEB-06: raw encoder and port markup reaches the real HTML sinks", () => {
  const h = harness();
  const marker = '<img src=x onerror="document.body.dataset.audit=1">';
  select_first(h, route([movement({ notes: marker, encoder: {
    left_start: marker, left_end: 10, left_delta: 10, right_delta: 10,
  } })]));
  check.ok(h.elements.get("edRecorded").innerHTML.includes(`port F ${marker}`));
  check.ok(h.elements.get("edRecorded").innerHTML.includes('&lt;img'), "Control: notes ARE escaped");
  h.receive(route([movement({ type: "attachment", label: "Attachment", port: marker,
    encoder: { att_start: marker, att_end: 0 } })]));
  check.ok(h.elements.get("timeline").children[0].innerHTML.includes(`port ${marker}`));
  check.ok(h.elements.get("edRecorded").innerHTML.includes(`recorded: ${marker}`));
});

test("WEB-07: Settings HTML preserves unescaped double quotes in value", async () => {
  const h = harness(), fixture = settings_fixture();
  fixture.attachments.att1_name = 'My "claw"';
  const opening = h.elements.get("btnSettings").onclick();
  respond(calls(h, "settings").at(-1), fixture); await opening;
  const label = h.elements.get("settingsForm").children.flatMap(fs => fs.children)
    .find(el => el.innerHTML.includes('data-key="att1_name"'));
  check.ok(label);
  check.ok(label.innerHTML.includes('value="My "claw""'));
  check.equal(h.run(`esc(${JSON.stringify(fixture.attachments.att1_name)})`), 'My "claw"');
  // No claim of HTML parsing or onfocus execution: the stub only records text.
});

test("WEB-08: an old full-program response overwrites the newer generation", async () => {
  const h = harness();
  h.receive(route()); h.tab("full");
  h.receive(route([movement({ distance_cm: 20 })], { code: "NEW route" }));
  const pending = calls(h, "full_program");
  check.equal(pending.length, 2);
  respond(pending[1], { text: "NEW program" }); await flush();
  check.equal(h.run("state.fullProgram"), "NEW program");
  respond(pending[0], { text: "OLD program" }); await flush();
  check.equal(h.run("state.fullProgram"), "OLD program");
  check.equal(h.elements.get("code").innerHTML, "OLD program");
});

test("WEB-08: late full-program failure overwrites the Route function tab", async () => {
  const h = harness();
  h.receive(route()); h.tab("full"); h.tab("route");
  check.equal(h.elements.get("code").innerHTML, "ROUTE");
  calls(h, "full_program")[0].reject(new Error("offline")); await flush();
  check.equal(h.run("state.tab"), "route");
  check.match(h.elements.get("code").innerHTML, /Could not build the full program/);
  check.match(h.elements.get("code").innerHTML, /offline/);
});

test("WEB-08: Copy reports success with empty or stale pending full code", async () => {
  const h = harness();
  h.receive(route()); h.tab("full");
  await h.elements.get("btnCopy").onclick();
  check.deepEqual(h.clipboard, [""]);
  check.equal(h.elements.get("toast").textContent, "Code copied to clipboard.");
  respond(calls(h, "full_program")[0], { text: "OLD program" }); await flush();
  h.receive(route([movement({ distance_cm: 20 })], { code: "NEW route" }));
  check.equal(calls(h, "full_program").length, 2);
  await h.elements.get("btnCopy").onclick();
  check.deepEqual(h.clipboard, ["", "OLD program"]);
});

test("WEB-09: unrelated route broadcast erases a focused editor draft", () => {
  const h = harness(); select_first(h);
  h.elements.get("edDist").value = "123";
  h.elements.get("edNotes").value = "draft";
  h.document.activeElement = h.elements.get("edNotes");
  h.receive(route([movement()], { name: "renamed" }));
  check.equal(h.elements.get("edDist").value, "10");
  check.equal(h.elements.get("edNotes").value, "original");
  check.equal(h.document.activeElement, h.elements.get("edNotes"));
});

test("WEB-10: malformed coordinates terminate rAF and valid data does not restart it", () => {
  const h = harness();
  check.equal(h.elements.get("showRoute").checked, true);
  h.receive(route()); h.frame();
  check.equal(h.frames.length, 1, "Control: healthy draw schedules another frame");
  h.receive(route([movement({ start_xy: null })]));
  check.throws(() => h.frame(), /not iterable/);
  check.equal(h.frames.length, 0);
  h.receive(route());
  check.equal(h.frames.length, 0);
  check.equal(h.elements.get("timeline").children.length, 1, "DOM updates still work");
});

test("WEB-11: route broadcast before HTTP completion leaves an invalid visible editor", async () => {
  const h = harness(); select_first(h);
  const imported = route([movement({ id: "B", distance_cm: 20 })], { name: "opened" });
  const event = { target: { value: "file", files: [{ name: "new.route.json",
    text: async () => JSON.stringify({ format: "fll-drive-recorder-route", version: 1,
      name: imported.name, movements: imported.movements }) }] } };
  const opening = h.elements.get("fileOpen").onchange(event); await flush();
  h.receive(imported);
  check.equal(h.elements.get("edDist").value, "20");
  respond(calls(h, "route_open")[0], { ok: true }); await opening;
  check.equal(h.run("state.selected"), -1);
  check.equal(h.elements.get("editor").classList.contains("hidden"), false);
  check.equal(h.elements.get("edNum").textContent, "#1");
  h.elements.get("edApply").onclick();
  check.equal(h.lastSent().op, "update");
  check.equal(h.lastSent().index, -1);
  check.equal(h.lastSent().changes.distance_cm, 20);
});

test("WEB-12: loaded slot 17 does not update the literal run-slot confirmation", async () => {
  const h = harness({ mode: "real" }), fixture = settings_fixture();
  fixture.hub.run_slot = 17;
  const loading = h.run("loadSettings()");
  respond(calls(h, "settings").at(-1), fixture); await loading;
  h.elements.get("btnRun").onclick();
  check.equal(h.run("state.settings.hub.run_slot"), 17);
  check.equal(h.elements.get("runSlot").textContent, "18");
  check.equal(calls(h, "run_on_robot").length, 0, "No upload/run request issued");
});

test("WEB-13: preference save is sent without values or a WS acknowledgment", async () => {
  const h = harness(), slider = h.elements.get("arcRatio");
  slider.value = "0.7";
  slider.oninput({ target: slider });
  const saving = slider.onchange();
  check.deepEqual(h.lastSent(), { type: "arc_ratio", value: 0.7 });
  check.equal(calls(h, "save_drive_prefs").length, 1);
  check.deepEqual(JSON.parse(calls(h, "save_drive_prefs")[0].options.body), {});
  // No WS reply has been delivered. Resolve HTTP first, then deliver its later
  // status; this checks client ordering only, not Python's disk persistence.
  respond(calls(h, "save_drive_prefs")[0], { ok: true }); await saving;
  h.receive({ ...h.status, arc_ratio: 0.7 });
  check.equal(calls(h, "save_drive_prefs").length, 1);
});

(async () => {
  console.log(`Offline web audit repro — ${process.version}`);
  console.log(`app.js SHA-256: ${createHash("sha256").update(source).digest("hex")}`);
  console.log("PASS reproduces audited behavior; this is not browser/hardware validation.");
  let passed = 0;
  for (const { name, callback } of cases) {
    const before = assertion_count;
    try {
      await callback();
      passed++;
      console.log(`PASS ${name} (${assertion_count - before} assertions)`);
    } catch (error) {
      console.error(`FAIL ${name}\n${error.stack}`);
    }
  }
  console.log(`${passed}/${cases.length} cases passed; ${assertion_count} assertions passed.`);
  console.log("Limits: stub DOM/canvas/capture, injected events/timers, mocked HTTP/WS/clipboard;");
  console.log("no HTML execution, native layout/default-action test, Python server, or robot.");
  if (passed !== cases.length) process.exitCode = 1;
})().catch(error => { console.error(error.stack); process.exitCode = 1; });
