// JavaScript, test_ui_revamp.cjs — Node test runner; regressions for the redesigned shell (no browser, no robot).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const web = (name) => fs.readFileSync(path.join(__dirname, "../app/web", name), "utf8");
const app = web("app.js"), html = web("index.html");
function functionSource(name) {
  const start = app.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `function ${name} exists`);
  return app.slice(start, app.indexOf("\n}", start) + 2);
}
const run = (code, globals = {}) => { const context = vm.createContext(globals); vm.runInContext(code, context); return context; };

test("every element id the scripts look up exists exactly once in index.html", () => {
  const ids = [...html.matchAll(/\sid="([^"]+)"/g)].map((match) => match[1]);
  const counts = ids.reduce((map, id) => map.set(id, (map.get(id) || 0) + 1), new Map());
  for (const [id, count] of counts) assert.equal(count, 1, `duplicate id ${id}`);
  const dynamic = new Set(["editorDraft", "batteryCaption", "batteryFill", "batteryPercent", "diagnosticsAge", "motorGrid", "refreshDiagnostics"]);
  const used = new Set([...app.matchAll(/\$\("([A-Za-z0-9_]+)"\)/g)].map((match) => match[1]));
  for (const id of [...web("diagnostics.js").matchAll(/getElementById\("([A-Za-z0-9_-]+)"\)/g)].map((m) => m[1])) used.add(id);
  for (const id of used) if (!dynamic.has(id)) assert.ok(counts.has(id), `index.html is missing #${id}`);
  for (const selector of ['class="key', 'class="panel drive"', 'class="help"', 'data-tab="route"', 'data-tab="full"', "data-close", 'id="flowSteps"']) assert.ok(html.includes(selector), selector);
});

test("the app has no PID paste, upload, template or tuning surface", () => {
  for (const name of ["index.html", "app.js", "setup.js"]) {
    const text = web(name);
    assert.doesNotMatch(text, /pid_template|robot_template|pid_infer|pid_analyze|settings_from_pid|btnFromPid|Paste your Python PID|Use built-in PID/, name);
  }
  assert.doesNotMatch(html, /\bPID\b/, "no PID wording in the page");
});

test("settings dialog offers only the PID-free calibration keys and no setup endpoint calls", () => {
  const context = run(app.slice(app.indexOf("const SETTINGS_LAYOUT ="), app.indexOf("const SETTINGS_LABELS =")) + "this.layout = SETTINGS_LAYOUT;");
  assert.deepEqual(JSON.parse(JSON.stringify(context.layout.calibration)), ["DEG_PER_CM", "MAX_DRIVE_PCT", "MAX_DEG"]);
  assert.ok(context.layout.attachments.includes("speed"), "attachment speed stays editable");
  for (const name of ["app.js", "setup.js", "controls.js"]) assert.doesNotMatch(web(name), /api\("setup"|KP_|KI_|KD_|TURN_TOLERANCE|MIN_TURN_DEG/, name);
  assert.doesNotMatch(web("style.css"), /#pidInfo/);
});

test("server-originated releases never send focus_lost, so recording can finish preparing", () => {
  const context = run(app.slice(app.indexOf("const SERVER_STATE_RELEASES"), app.indexOf("function releaseMessages(")) + functionSource("releaseMessages"));
  assert.deepEqual(JSON.parse(JSON.stringify(context.releaseMessages("robot state changed"))), [{ type: "actions", actions: [] }]);
  for (const reason of ["blur", "hidden", "estop", "settings dialog", "page hidden"]) {
    const types = JSON.parse(JSON.stringify(context.releaseMessages(reason).map((message) => message.type)));
    assert.deepEqual(types, ["actions", "focus_lost"], reason);
  }
});

test("page hide stops the robot even when beforeunload is skipped", () => {
  assert.match(app, /addEventListener\("pagehide", \(\) => \{ releaseAll\("page hidden"\); send\(\{ type: "stop" \}\); \}\)/);
});

test("workflow steps follow connection, recording and export state", () => {
  const { flowStates } = run(functionSource("flowStates"));
  const states = (status, moves = 0, ui = {}) => JSON.parse(JSON.stringify(flowStates(status, { movements: Array(moves).fill({}) }, ui).map((step) => step.state)));
  assert.deepEqual(states({ status: "disconnected" }), ["current", "todo", "todo", "todo"]);
  assert.deepEqual(states({ status: "connected", mode: "sim" }), ["done", "current", "todo", "todo"]);
  assert.deepEqual(states({ status: "connected", recording: true }, 2), ["done", "recording", "todo", "todo"]);
  assert.deepEqual(states({ status: "connected" }, 3), ["done", "done", "ready", "current"]);
  assert.deepEqual(states({ status: "connected" }, 3, { exported: true }), ["done", "done", "ready", "done"]);
  assert.deepEqual(states({ status: "disconnected" }, 3), ["current", "done", "ready", "current"], "a saved route can be edited and exported offline");
  const hints = flowStates({ status: "link_lost" }, { movements: [{}] }).map((step) => step.hint);
  assert.equal(hints[0], "Link lost"); assert.equal(hints[1], "1 move recorded");
  assert.equal(flowStates({ status: "connected", mode: "real", hub_name: "AURA" }, null)[0].hint, "AURA", "malformed routes do not throw");
});

test("recorded encoder text names the configured drive ports instead of hard-coded F/E", () => {
  const make = (hub) => run(functionSource("drivePort"), { state: { settings: hub ? { hub } : null } });
  assert.equal(make({ left_port: "A", right_port: "B" }).drivePort("left"), "A");
  assert.equal(make({ left_port: "A", right_port: "B" }).drivePort("right"), "B");
  assert.equal(make(null).drivePort("left"), "F");
  assert.equal(make({ left_port: "<img>", right_port: 7 }).drivePort("right"), "E", "invalid values fall back safely");
  assert.doesNotMatch(app, /`\\nport F \$\{/);
});

test("warning count badge mirrors the warnings list", () => {
  const elements = new Map();
  const $ = (id) => { if (!elements.has(id)) { const classes = new Set(); elements.set(id, { innerHTML: "", textContent: "", classList: { toggle: (name, on) => on ? classes.add(name) : classes.delete(name), contains: (name) => classes.has(name) } }); } return elements.get(id); };
  const context = run(functionSource("esc") + functionSource("renderWarnings"), { $ });
  context.renderWarnings(["a", "b <i>"]);
  assert.equal($("warnCount").textContent, "2"); assert.equal($("warnCount").classList.contains("hidden"), false);
  assert.match($("warnings").innerHTML, /b &lt;i&gt;/);
  context.renderWarnings([]);
  assert.equal($("warnCount").classList.contains("hidden"), true);
});

test("theme choice persists, is applied before first paint, and refreshes the field palette", () => {
  // The CSP forbids inline scripts, so the pre-paint theme script must be a static file loaded before the CSS.
  assert.doesNotMatch(html, /<script>(?!<)/, "no inline scripts");
  assert.ok(html.indexOf('<script src="/static/theme.js"></script>') < html.indexOf('href="/static/style.css"'));
  for (const scheme of [true, false]) {
    const root = { dataset: {} };
    run(web("theme.js"), { document: { documentElement: root }, localStorage: { getItem: () => null }, window: { matchMedia: () => ({ matches: scheme }) } });
    assert.equal(root.dataset.theme, scheme ? "light" : "dark");
  }
  const savedRoot = { dataset: {} };
  run(web("theme.js"), { document: { documentElement: savedRoot }, localStorage: { getItem: () => "light" }, window: { matchMedia: () => ({ matches: false }) } });
  assert.equal(savedRoot.dataset.theme, "light", "a saved choice beats the system setting");
  const stored = new Map(), root = { dataset: {} }, button = {};
  const context = run(`var fieldPalette = {}; const THEME_KEY = "drive-recorder.theme";\n${functionSource("applyTheme")}`, {
    document: { documentElement: root }, localStorage: { setItem: (key, value) => stored.set(key, value) }, $: () => button,
  });
  context.applyTheme("light", true);
  assert.equal(root.dataset.theme, "light"); assert.equal(stored.get("drive-recorder.theme"), "light"); assert.equal(context.fieldPalette, null);
  context.applyTheme("anything-else");
  assert.equal(root.dataset.theme, "dark"); assert.equal(stored.get("drive-recorder.theme"), "light", "non-persisted calls do not overwrite the choice");
  const css = web("style.css");
  for (const token of ["--field-mat", "--code-bg", "--panel"]) {
    assert.match(css, new RegExp(`\\[data-theme="light"\\][^}]*${token}:`), `light theme defines ${token}`);
  }
});

test("preview playback clock pauses, scrubs, changes speed and clamps to the trace", () => {
  const { previewNow } = run(functionSource("previewNow"));
  const trace = [[0, 0, 0, 0], [2, 0, 10, 0], [4, 0, 20, 0]];
  assert.equal(previewNow({ trace, t0: 1000, offset: 0, rate: 1, paused: false }, 2500), 1.5);
  assert.equal(previewNow({ trace, t0: 1000, offset: 0, rate: 2, paused: false }, 2500), 3);
  assert.equal(previewNow({ trace, t0: 1000, offset: 1, rate: 1, paused: true }, 99999), 1, "paused time does not advance");
  assert.equal(previewNow({ trace, t0: 1000, offset: 0, rate: 4, paused: false }, 99999), 4, "clamped at the end");
  assert.equal(previewNow({ trace, t0: 5000, offset: 0, rate: 1, paused: false }, 1000), 0, "never negative");
});

test("preview reports how far the simulated run ends from the recorded end", () => {
  const { previewGap } = run(functionSource("previewGap"));
  const route = { movements: [{ end_xy: [30, 44.6], end_heading: 0 }, { end_xy: [46.49, 60.54], end_heading: 17.9 }, { type: "attachment", end_xy: null }] };
  const gap = previewGap(route, [[0, 30, 25, 0], [6.1, 48.95, 64.73, 18.03]]);
  assert.ok(Math.abs(gap.cm - Math.hypot(2.46, 4.19)) < 1e-9); assert.ok(Math.abs(gap.deg - 0.13) < 1e-9);
  assert.ok(Math.abs(previewGap({ movements: [{ end_xy: [0, 0], end_heading: 179 }] }, [[0, 0, 0, -179]]).deg - 2) < 1e-9, "heading wraps");
  assert.equal(previewGap({ movements: [] }, [[0, 0, 0, 0]]), null);
  assert.equal(previewGap(null, []), null);
});

test("arrow speed steps reach 100 % and respect a lower configured cap", () => {
  const sent = [], slider = { value: "25" }, label = { textContent: "" };
  const context = run(app.slice(app.indexOf("const SPEED_STEP ="), app.indexOf("$(\"speed\").oninput")) +
    "this.stepSpeed = stepSpeed; this.clampSpeed = clampSpeed;",
  { state: { status: { min_speed: 5, max_speed: 100, speed: 25 } }, $: (id) => (id === "speed" ? slider : label), send: (m) => sent.push(m), Math });
  context.stepSpeed(1); assert.equal(+slider.value, 30);
  slider.value = "33"; context.stepSpeed(1); assert.equal(+slider.value, 35);
  slider.value = "33"; context.stepSpeed(-1); assert.equal(+slider.value, 30);
  slider.value = "73"; context.stepSpeed(1); assert.equal(+slider.value, 75);
  context.stepSpeed(1); assert.equal(+slider.value, 80);
  slider.value = "98"; context.stepSpeed(1); assert.equal(+slider.value, 100);
  const before = sent.length; context.stepSpeed(1); assert.equal(+slider.value, 100); assert.equal(sent.length, before, "no message at the cap");
  slider.value = "6"; context.stepSpeed(-1); assert.equal(+slider.value, 5);
  context.stepSpeed(-1); assert.equal(+slider.value, 5);
  assert.equal(context.clampSpeed(90), 90); assert.equal(context.clampSpeed(101), 100); assert.equal(context.clampSpeed(1), 5);
  assert.deepEqual(JSON.parse(JSON.stringify(sent.at(-1))), { type: "speed", value: 5 });
  assert.match(app, /\/\^speed\(25\|40\|60\|75\)\$\//);
  assert.match(html, /id="speed" type="range" min="5" max="100"/);
  context.state.status.max_speed = 40;
  slider.value = "38"; context.stepSpeed(1); assert.equal(+slider.value, 40);
  assert.equal(context.clampSpeed(100), 40);
});

test("unified attachment motor: switch, U action, live hint, both-attachment movements in the editor", () => {
  assert.match(html, /id="attUnified" type="checkbox" role="switch"/);
  assert.match(html, /<option value="attachment_both">Both attachments/);
  assert.match(app, /action === "unified_toggle"\) setUnified\(!state\.status\.attachments\?\.unified\)/);
  assert.match(app, /api\("unified_attachments", \{ on \}\)/);
  const els = {};
  const el = () => ({ checked: false, disabled: false, textContent: "", hidden: false, classList: { on: new Set(), toggle(n, v) { if (v) this.on.add(n); else this.on.delete(n); } } });
  const context = run("var unifiedRequest = null;\n" + functionSource("renderUnified") + "\nthis.renderUnified = renderUnified;", {
    $: (id) => (els[id] ||= el()),
    state: { status: { attachments: { unified: true }, aligning: false } },
    controls: { label: (a) => ({ attachment_1_reverse: "Q", attachment_1_forward: "E", attachment_2_reverse: "Z", attachment_2_forward: "X", unified_toggle: "U" })[a], profile: { bindings: { unified_toggle: [{}] } } },
  });
  context.renderUnified();
  assert.equal(els.attUnified.checked, true);
  assert.ok(els.attachPanel.classList.on.has("unified"));
  assert.match(els.attUnifiedHint.textContent, /^On: Q\/E and Z\/X both move both attachments together/);
  assert.equal(els.attUnifiedKey.textContent, "U");
  context.state.status = { attachments: { unified: false }, aligning: true };
  context.renderUnified();
  assert.equal(els.attUnified.disabled, true); assert.match(els.attUnifiedHint.textContent, /Lining attachment 2 up/);
});
