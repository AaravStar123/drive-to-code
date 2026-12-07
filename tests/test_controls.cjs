// JavaScript, test_controls.cjs — Node's test runner; no DOM, browser, or robot required.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const {
  ACTIONS, HOLD_ACTIONS, DEFAULT_PROFILE, STORAGE_KEY, binding, validateProfile,
  normalizeBinding, conflicts, formatBinding, fromEvent, InputEngine, ProfileStore, migrateProfile,
} = require("../app/web/controls.js");

const copy = (value) => JSON.parse(JSON.stringify(value));
const event = (code, options = {}) => ({ code, key: "wrong-layout-character", repeat: false, ctrlKey: false, altKey: false, shiftKey: false, metaKey: false, ...options });
function rig(profile = DEFAULT_PROFILE, enabled = true) {
  const holds = [], presses = [];
  const engine = new InputEngine({ profile, enabled, onHolds: (value) => holds.push(value), onAction: (value) => presses.push(value) });
  return { engine, holds, presses, down: (code, mods, context) => engine.keyDown(event(code, mods), context), up: (code, mods, context) => engine.keyUp(event(code, mods), context), active: () => [...engine.active].sort() };
}
function memoryStore(initial) {
  const values = new Map(initial ? [[STORAGE_KEY, initial]] : []);
  return { values, getItem: (key) => values.get(key) || null, setItem: (key, value) => values.set(key, value) };
}

test("action catalog covers canonical server holds, discrete controls, and optional diagnostics", () => {
  assert.deepEqual([...HOLD_ACTIONS], ["drive_forward", "drive_reverse", "turn_left", "turn_right", "precision", "attachment_1_reverse", "attachment_1_forward", "attachment_2_reverse", "attachment_2_forward"]);
  for (const id of ["speed_up", "speed_down", "speed25", "speed40", "speed60", "speed75", "record_toggle", "stop", "estop", "clear_estop", "undo", "redo", "connect", "disconnect", "settings", "setup", "export", "copy", "preview", "run", "save_route", "open_route", "new_route", "zero_attachments", "insert", "delete", "duplicate", "move_up", "move_down", "convert", "clear_route", "clear_trail", "refresh_diagnostics", "zero_attachment_1", "zero_attachment_2"]) assert.ok(ACTIONS.some((action) => action.id === id), id);
  assert.equal(ACTIONS.find((action) => action.id === "logs").label, "Show log");
  assert.deepEqual(DEFAULT_PROFILE.bindings.logs, []);
});

test("physical key codes work independently of keyboard layout and aliases release independently", () => {
  const profile = copy(DEFAULT_PROFILE); profile.bindings.drive_forward.push(binding("Numpad8"));
  const r = rig(profile);
  r.down("KeyW"); r.down("Numpad8"); assert.deepEqual(r.active(), ["drive_forward"]);
  r.up("KeyW"); assert.deepEqual(r.active(), ["drive_forward"]);
  r.up("Numpad8"); assert.deepEqual(r.active(), []);
  assert.deepEqual(r.holds, [["drive_forward"], []], "no redundant wire transitions for shared aliases");
});

test("both Shift aliases preserve W and combine as precision", () => {
  const r = rig();
  r.down("KeyW"); r.down("ShiftLeft", { shiftKey: true });
  assert.deepEqual(r.active(), ["drive_forward", "precision"]);
  r.down("ShiftRight", { shiftKey: true }); r.up("ShiftLeft", { shiftKey: true });
  assert.deepEqual(r.active(), ["drive_forward", "precision"]);
  r.up("ShiftRight"); assert.deepEqual(r.active(), ["drive_forward"]);
  r.up("KeyW"); assert.deepEqual(r.active(), []);
});

test("precision pressed before the drive key also composes", () => {
  const r = rig(); r.down("ShiftLeft", { shiftKey: true }); r.down("KeyW", { shiftKey: true });
  assert.deepEqual(r.active(), ["drive_forward", "precision"]);
});

test("an explicit Shift+W chord wins over plain W without losing precision", () => {
  const profile = copy(DEFAULT_PROFILE);
  profile.bindings.drive_reverse.push(binding("KeyW", { shift: true }));
  const r = rig(profile); r.down("KeyW");
  r.down("ShiftLeft", { shiftKey: true }); assert.deepEqual(r.active(), ["drive_reverse", "precision"]);
  r.up("ShiftLeft"); assert.deepEqual(r.active(), ["drive_forward"]);
});

test("modifier chords reevaluate on modifier press and release", () => {
  const profile = copy(DEFAULT_PROFILE);
  profile.bindings.drive_forward = [binding("KeyI", { ctrl: true, alt: true })];
  const r = rig(profile); r.down("KeyI"); assert.deepEqual(r.active(), []);
  r.down("ControlLeft", { ctrlKey: true }); assert.deepEqual(r.active(), []);
  r.down("AltRight", { ctrlKey: true, altKey: true }); assert.deepEqual(r.active(), ["drive_forward"]);
  r.up("ControlLeft", { altKey: true }); assert.deepEqual(r.active(), []);
  r.down("ControlRight", { ctrlKey: true, altKey: true }); assert.deepEqual(r.active(), ["drive_forward"]);
  r.up("KeyI", { ctrlKey: true, altKey: true }); assert.deepEqual(r.active(), []);
});

test("extra modifiers do not accidentally trigger plain discrete actions", () => {
  const r = rig(); r.down("ControlLeft", { ctrlKey: true }); r.down("KeyR", { ctrlKey: true });
  assert.deepEqual(r.presses, []);
  r.up("KeyR", { ctrlKey: true }); r.up("ControlLeft"); r.down("KeyR");
  assert.deepEqual(r.presses, ["record_toggle"]);
});

for (const [mod, code] of [["meta", "MetaLeft"], ["ctrl", "ControlLeft"], ["alt", "AltRight"]]) {
  test(`unmatched ${mod} shortcuts stay quarantined after modifier-first release or a missing keyup`, () => {
    for (const [key, action, hold] of [["KeyW", "drive_forward", true], ["KeyZ", "attachment_2_reverse", true], ["KeyR", "record_toggle", false], ["Digit1", "speed25", false], ["ArrowUp", "speed_up", false]]) {
      const r = rig(), mods = { [`${mod}Key`]: true };
      r.down(code, mods);
      assert.equal(r.down(key, mods), false, "unconfigured shortcuts retain their native default");
      r.up(code);
      assert.deepEqual(r.active(), [], `${key}: modifier release cannot start motion`);
      assert.deepEqual(r.presses, [], `${key}: modifier release cannot fire a discrete action`);
      // No letter keyup arrives. Repeats and unrelated recomputations must not revive it.
      r.down(key, { repeat: true }); r.down(key);
      r.down("ShiftLeft", { shiftKey: true }); r.up("ShiftLeft");
      r.engine.pointerDown(91, ["turn_right"]); r.engine.pointerUp(91);
      assert.deepEqual(r.active(), []); assert.deepEqual(r.presses, []);
      assert.equal(r.holds.some((actions) => actions.includes(action)), false, "no transient motor pulse");
      r.up(key); r.down(key);
      assert.deepEqual(r.active(), hold ? [action] : []);
      assert.deepEqual(r.presses, hold ? [] : [action]);
    }
  });

  test(`configured ${mod} chords still transition between modified and plain bindings`, () => {
    const profile = copy(DEFAULT_PROFILE), mods = { [`${mod}Key`]: true };
    profile.bindings.drive_reverse.push(binding("KeyW", { [mod]: true }));
    profile.bindings.redo.push(binding("KeyR", { [mod]: true }));
    const r = rig(profile);
    r.down(code, mods); r.down("KeyW", mods); r.down("KeyR", mods);
    assert.deepEqual(r.active(), ["drive_reverse"]); assert.deepEqual(r.presses, ["redo"]);
    r.up(code);
    if (mod === "meta") {
      // macOS drops keyups released under Command, so Command release forgets letters (fail-safe stop).
      assert.deepEqual(r.active(), []); assert.deepEqual(r.presses, ["redo"]);
      r.down("KeyW"); r.down("KeyR");
      assert.deepEqual(r.active(), ["drive_forward"]); assert.deepEqual(r.presses, ["redo", "record_toggle"]);
    } else { assert.deepEqual(r.active(), ["drive_forward"]); assert.deepEqual(r.presses, ["redo", "record_toggle"]); }
    r.down(code, mods);
    assert.deepEqual(r.active(), ["drive_reverse"]); assert.deepEqual(r.presses, ["redo", "record_toggle", "redo"]);
  });
}

test("partial configured chords can be assembled with the letter between modifiers", () => {
  const profile = copy(DEFAULT_PROFILE);
  profile.bindings.drive_forward = [binding("KeyI", { ctrl: true, alt: true })];
  const r = rig(profile);
  r.down("ControlLeft", { ctrlKey: true }); r.down("KeyI", { ctrlKey: true });
  assert.deepEqual(r.active(), []);
  r.down("AltRight", { ctrlKey: true, altKey: true }); assert.deepEqual(r.active(), ["drive_forward"]);
  r.up("ControlLeft", { altKey: true }); assert.deepEqual(r.active(), []);
  r.down("ControlRight", { ctrlKey: true, altKey: true }); assert.deepEqual(r.active(), ["drive_forward"]);
});

test("a partial chord can complete explicitly but cannot fall through to its plain alias", () => {
  const profile = copy(DEFAULT_PROFILE);
  profile.bindings.drive_reverse.push(binding("KeyW", { ctrl: true, alt: true }));
  const r = rig(profile);
  r.down("ControlLeft", { ctrlKey: true }); r.down("KeyW", { ctrlKey: true }); r.up("ControlLeft");
  assert.deepEqual(r.active(), []); assert.deepEqual(r.holds, []);
  r.down("ControlRight", { ctrlKey: true }); r.down("AltRight", { ctrlKey: true, altKey: true });
  assert.deepEqual(r.active(), ["drive_reverse"]);
  r.up("AltRight", { ctrlKey: true }); r.up("ControlRight"); assert.deepEqual(r.active(), []);
  r.up("KeyW"); r.down("KeyW"); assert.deepEqual(r.active(), ["drive_forward"]);
});

test("a chord on a different modifier does not authorize an unmatched shortcut", () => {
  const profile = copy(DEFAULT_PROFILE);
  profile.bindings.drive_reverse.push(binding("KeyW", { ctrl: true }));
  const r = rig(profile);
  r.down("MetaLeft", { metaKey: true }); r.down("KeyW", { metaKey: true }); r.up("MetaLeft");
  r.down("ControlLeft", { ctrlKey: true });
  assert.deepEqual(r.active(), []); assert.deepEqual(r.holds, []);
  r.up("KeyW", { ctrlKey: true }); r.down("KeyW", { ctrlKey: true });
  assert.deepEqual(r.active(), ["drive_reverse"]);
});

test("discrete chords fire once per matching edge and ignore repeats", () => {
  const profile = copy(DEFAULT_PROFILE); profile.bindings.redo = [binding("KeyY", { ctrl: true })];
  const r = rig(profile); r.down("KeyY"); r.down("ControlLeft", { ctrlKey: true });
  r.down("KeyY", { ctrlKey: true, repeat: true }); r.down("ControlLeft", { ctrlKey: true, repeat: true });
  assert.deepEqual(r.presses, ["redo"]);
  r.up("ControlLeft"); r.down("ControlRight", { ctrlKey: true }); assert.deepEqual(r.presses, ["redo", "redo"]);
});

test("keyboard, a straight pointer, and an arc pointer own independent contributions", () => {
  const r = rig(); r.down("KeyW");
  r.engine.pointerDown(11, ["drive_forward"]); r.engine.pointerDown(12, ["drive_forward", "turn_left"]);
  r.up("KeyW"); assert.deepEqual(r.active(), ["drive_forward", "turn_left"]);
  r.engine.pointerUp(12); assert.deepEqual(r.active(), ["drive_forward"]);
  r.engine.pointerUp(11); assert.deepEqual(r.active(), []);
  r.down("KeyW"); r.engine.pointerDown(21, ["drive_forward"]); r.engine.pointerUp(21);
  assert.deepEqual(r.active(), ["drive_forward"]);
});

test("cancelled or unrelated pointer IDs cannot clear another touch", () => {
  const r = rig(); r.engine.pointerDown(1, ["attachment_1_forward"]); r.engine.pointerDown(2, ["attachment_1_forward"]);
  r.engine.pointerUp(42); r.engine.pointerUp(1); assert.deepEqual(r.active(), ["attachment_1_forward"]);
  r.engine.pointerUp(2); assert.deepEqual(r.active(), []);
  assert.equal(r.engine.pointerDown(3, ["estop", "not_a_hold"]), false);
});

for (const reason of ["blur", "hidden", "modal open", "estop", "stop", "profile switch", "websocket loss", "rearm"]) {
  test(`${reason}: held input is cleared and cannot resume without a physical release`, () => {
    const r = rig(); r.down("KeyW"); r.down("ShiftLeft", { shiftKey: true }); r.engine.pointerDown(8, ["turn_left"]);
    r.engine.clear(); assert.deepEqual(r.active(), []);
    r.down("KeyW", { repeat: true, shiftKey: true }); r.down("KeyW", { shiftKey: true });
    r.down("ShiftLeft", { repeat: true, shiftKey: true }); assert.equal(r.engine.pointerDown(8, ["turn_left"]), false);
    assert.deepEqual(r.active(), []);
    r.up("KeyW", { shiftKey: true }); r.up("ShiftLeft"); r.engine.pointerUp(8);
    r.down("KeyW"); assert.deepEqual(r.active(), ["drive_forward"]);
    r.engine.pointerDown(8, ["turn_left"]); assert.deepEqual(r.active(), ["drive_forward", "turn_left"]);
  });
}

test("loss and reconnect suppress keys pressed while disconnected", () => {
  const r = rig(); r.down("KeyW"); r.engine.setEnabled(false); r.down("KeyA");
  r.engine.setEnabled(true); r.down("KeyA", { repeat: true }); r.up("KeyW");
  assert.deepEqual(r.active(), []); r.up("KeyA"); r.down("KeyA"); assert.deepEqual(r.active(), ["turn_left"]);
});

test("repeated keydown first seen after focus returns cannot begin a hold", () => {
  const r = rig(); r.down("KeyW", { repeat: true });
  r.down("ShiftLeft", { shiftKey: true }); assert.deepEqual(r.active(), ["precision"]);
  r.up("KeyW", { shiftKey: true }); r.down("KeyW", { shiftKey: true }); assert.deepEqual(r.active(), ["drive_forward", "precision"]);
});

test("already-held modifiers cannot arm a newly pressed chord after a lifecycle reset", () => {
  const profile = copy(DEFAULT_PROFILE); profile.bindings.drive_forward = [binding("KeyI", { ctrl: true })];
  const r = rig(profile); r.down("ControlLeft", { ctrlKey: true }); r.engine.clear();
  r.down("KeyI", { ctrlKey: true }); assert.deepEqual(r.active(), []);
  r.up("ControlLeft"); r.down("ControlLeft", { ctrlKey: true }); assert.deepEqual(r.active(), ["drive_forward"]);
});

test("blocked inputs permit only explicit stop and estop and never later revive a hold", () => {
  const r = rig();
  for (const code of ["KeyW", "KeyQ", "KeyR", "Enter", "Digit1", "Backspace"]) r.down(code, {}, { blocked: true });
  assert.deepEqual(r.active(), []); assert.deepEqual(r.presses, []);
  r.down("Escape", {}, { blocked: true }); r.down("Space", {}, { blocked: true });
  assert.deepEqual(r.presses, ["stop", "estop"]);
  r.down("KeyD"); assert.deepEqual(r.active(), ["turn_right"]);
  r.up("KeyD"); r.up("KeyW"); r.down("KeyW"); assert.deepEqual(r.active(), ["drive_forward"]);
});

test("capture consumes safety keys, clears active driving, and suppresses captured keys", () => {
  const r = rig(); r.down("KeyW");
  assert.equal(r.down("Space", {}, { capture: true }), true);
  assert.deepEqual(r.active(), []); assert.deepEqual(r.presses, []);
  r.up("Space", {}, { capture: true }); r.down("KeyW", { repeat: true }); assert.deepEqual(r.active(), []);
  r.up("KeyW"); r.down("KeyW"); assert.deepEqual(r.active(), ["drive_forward"]);
});

test("non-driving app actions remain usable when the robot is disconnected", () => {
  const profile = copy(DEFAULT_PROFILE); profile.bindings.connect = [binding("KeyC")];
  const r = rig(profile, false); r.down("KeyC"); r.down("Escape");
  assert.deepEqual(r.presses, ["connect", "stop"]); assert.deepEqual(r.active(), []);
});

test("profile change is transactional and held old bindings cannot turn into new actions", () => {
  const r = rig(); r.down("KeyW"); const profile = copy(DEFAULT_PROFILE);
  profile.bindings.drive_forward = [binding("KeyI")]; profile.bindings.turn_right.push(binding("KeyW"));
  r.engine.setProfile(profile); r.down("ShiftLeft", { shiftKey: true });
  assert.deepEqual(r.active(), ["precision"]);
  r.up("KeyW", { shiftKey: true }); r.down("KeyW", { shiftKey: true }); assert.deepEqual(r.active(), ["precision", "turn_right"]);
  const invalid = copy(profile); invalid.bindings.drive_reverse.push(binding("KeyI"));
  assert.throws(() => r.engine.setProfile(invalid), /already bound/);
  assert.deepEqual(r.active(), ["precision", "turn_right"], "invalid profiles never disturb the current map");
});

test("a clear inside a discrete callback prevents later actions from that input batch", () => {
  const profile = copy(DEFAULT_PROFILE);
  profile.bindings.connect = [binding("KeyC", { ctrl: true })]; profile.bindings.settings = [binding("KeyO", { ctrl: true })];
  const pressed = []; let engine;
  engine = new InputEngine({ profile, enabled: true, onAction: (id) => { pressed.push(id); engine.clear(); } });
  engine.keyDown(event("KeyC")); engine.keyDown(event("KeyO")); engine.keyDown(event("ControlLeft", { ctrlKey: true }));
  assert.deepEqual(pressed, ["connect"]);
});

test("duplicate aliases and cross-action conflicts are rejected with actionable messages", () => {
  const profile = copy(DEFAULT_PROFILE); profile.bindings.drive_forward.push(binding("KeyW"));
  assert.equal(conflicts(profile.bindings)[0].other, "drive_forward");
  assert.throws(() => validateProfile(profile), /duplicate/);
  profile.bindings.drive_forward.pop(); profile.bindings.turn_left.push(binding("KeyW"));
  assert.throws(() => validateProfile(profile), /Drive forward.*Turn left/);
});

test("physical modifier bindings normalize their own implicit flag", () => {
  const value = { code: "ShiftRight", ctrl: false, alt: false, shift: true, meta: false };
  assert.deepEqual(normalizeBinding(value), binding("ShiftRight"));
  assert.deepEqual(fromEvent(event("ShiftLeft", { ctrlKey: true, shiftKey: true })), binding("ShiftLeft", { ctrl: true }));
  assert.equal(formatBinding(binding("KeyK", { ctrl: true, alt: true, meta: true })), "Ctrl+Alt+Meta+K");
});

test("modifier-only chords detect conflicts regardless of which modifier was pressed last", () => {
  const profile = copy(DEFAULT_PROFILE);
  profile.bindings.connect = [binding("ShiftLeft", { ctrl: true })];
  profile.bindings.settings = [binding("ControlLeft", { shift: true })];
  assert.throws(() => validateProfile(profile), /Connect.*Settings/);
});

test("malformed imports cannot smuggle unknown actions, invalid keys, or coercible modifiers", () => {
  for (const value of [null, [], { name: "", bindings: {} }, { name: "x", bindings: [] }, { name: "x", bindings: { constructor: [] } }, { name: "x", bindings: { drive_forward: [{ code: "KeyW", ctrl: "false", alt: false, shift: false, meta: false }] } }, { name: "x", bindings: { drive_forward: [binding("not-a-code")] } }, { name: "x", bindings: { drive_forward: Array.from({ length: 13 }, () => binding("KeyW")) } }]) assert.throws(() => validateProfile(value));
  const profile = validateProfile({ name: "  Empty map  ", bindings: {} });
  assert.equal(profile.name, "Empty map"); assert.equal(profile.bindings.estop.length, 0, "click STOP is independent of keyboard bindings");
});

test("physical key validation rejects nonprimitive codes without coercing them", () => {
  let coerced = false;
  const coercible = { [Symbol.toPrimitive]() { coerced = true; return "KeyI"; } };
  const callable = () => "KeyI"; callable.toString = () => { coerced = true; return "KeyI"; };
  for (const code of [undefined, null, true, false, 0, 42, NaN, 1n, Symbol("KeyI"), [], ["KeyI"], [["KeyI"]], {}, new String("KeyI"), coercible, callable]) {
    const value = { ...binding("KeyI"), code };
    assert.throws(() => normalizeBinding(value), /supported physical keyboard key/);
    assert.throws(() => validateProfile({ name: "Invalid", bindings: { drive_forward: [value] } }), /supported physical keyboard key/);
  }
  assert.equal(coerced, false, "validation must precede regex and modifier-table coercion");
});

test("malformed nested stored bindings fall back atomically without rewriting storage", () => {
  for (const aliases of [null, false, 42, "KeyI", {}, [null], [[]], [{ ...binding("KeyI"), code: ["KeyI"] }], [{ ...binding("KeyI"), code: { code: "KeyI" } }]]) {
    const valid = copy(DEFAULT_PROFILE); valid.name = "Valid";
    const invalid = { name: "Invalid", bindings: { drive_forward: aliases } };
    for (const active of [valid.name, invalid.name]) {
      const text = JSON.stringify({ version: 1, active, profiles: [valid, invalid] });
      const storage = memoryStore(text), store = new ProfileStore(storage);
      assert.match(store.error, /could not be loaded/);
      assert.equal(store.active, "Default"); assert.deepEqual(store.profiles, [DEFAULT_PROFILE]);
      assert.equal(storage.getItem(STORAGE_KEY), text);
    }
  }
});

test("profile persistence supports named copies, selection, JSON export/import, and deletion", () => {
  const storage = memoryStore(), store = new ProfileStore(storage);
  const custom = store.current(); custom.name = "Pilot 2"; custom.bindings.drive_forward = [binding("KeyI")];
  store.save(custom, { replace: false });
  const restored = new ProfileStore(storage); assert.equal(restored.active, "Pilot 2"); assert.deepEqual(restored.current(), custom);
  const exportText = JSON.stringify(restored.current()); assert.deepEqual(validateProfile(JSON.parse(exportText)), custom);
  restored.select("Default"); assert.equal(restored.current().bindings.drive_forward[0].code, "KeyW");
  assert.throws(() => restored.save(custom, { replace: false }), /already exists/);
  restored.remove(); assert.equal(restored.active, "Pilot 2"); assert.throws(() => restored.remove(), /at least one/);
});

test("corrupt storage reports fallback; write failures preserve the active profile", () => {
  const corrupt = new ProfileStore(memoryStore("{broken")); assert.equal(corrupt.current().name, "Default"); assert.match(corrupt.error, /could not be loaded/);
  const storage = memoryStore(), store = new ProfileStore(storage), custom = store.current(); custom.name = "New map";
  storage.setItem = () => { throw new Error("quota full"); };
  assert.throws(() => store.save(custom), /quota full/); assert.equal(store.active, "Default"); assert.equal(store.profiles.length, 1);
  assert.throws(() => new ProfileStore(null).save(custom), /storage is unavailable/);
});

test("duplicate stored names and invalid active names do not silently load", () => {
  for (const saved of [{ version: 1, profiles: [DEFAULT_PROFILE, DEFAULT_PROFILE], active: "Default" }, { version: 1, profiles: [DEFAULT_PROFILE], active: "Missing" }]) {
    const store = new ProfileStore(memoryStore(JSON.stringify(saved)));
    assert.match(store.error, /Invalid stored profile names/); assert.equal(store.current().name, "Default");
  }
});

// Focused VM regressions run the actual app functions with inert DOM/I/O stubs.
// They exercise response ordering and unsafe HTML sinks without launching a browser.
const fs = require("node:fs"), vm = require("node:vm"), path = require("node:path");
const appSource = fs.readFileSync(path.join(__dirname, "../app/web/app.js"), "utf8");
function functionSource(name) {
  const start = appSource.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `Function ${name} exists`);
  const prefix = appSource.slice(start - 6, start) === "async " ? start - 6 : start;
  return appSource.slice(prefix, appSource.indexOf("\n}", start) + 2);
}
function inertElement(tag = "div") {
  const classes = new Set();
  return {
    tagName: tag.toUpperCase(), type: "text", value: "", checked: false, disabled: false,
    textContent: "", innerHTML: "", dataset: {}, style: {}, children: [], listeners: {},
    classList: { toggle(name, on) { if (on) classes.add(name); else classes.delete(name); }, add(name) { classes.add(name); }, remove(name) { classes.delete(name); }, contains: (name) => classes.has(name) },
    append(...children) { this.children.push(...children); }, appendChild(child) { this.children.push(child); }, replaceChildren(...children) { this.children = children; },
    querySelector() { return this; }, querySelectorAll() { return []; },
    addEventListener(name, callback) { this.listeners[name] = callback; }, setAttribute() {}, focus() {},
    close() { this.open = false; }, showModal() { this.open = true; },
  };
}

// Small selector/event stubs exercise createBrowser's actual registered listeners.
function controlTarget(tag = "div", attrs = {}, parent = null) {
  const target = inertElement(tag);
  target.parentElement = parent;
  target.matches = (selector) => selector.split(",").some((part) => {
    const excluded = [...part.matchAll(/:not\(([^)]+)\)/g)];
    if (excluded.some((match) => target.matches(match[1]))) return false;
    const simple = part.replace(/:not\([^)]+\)/g, "").trim(), name = simple.match(/^[a-z]+/i)?.[0];
    if (name && name.toUpperCase() !== target.tagName) return false;
    return [...simple.matchAll(/\[([^=\]]+)(?:=([^\]]+))?\]/g)].every(([, key, value]) =>
      Object.hasOwn(attrs, key) && (value === undefined || attrs[key] === value));
  });
  target.closest = (selector) => target.matches(selector) ? target : parent?.closest(selector) || null;
  return target;
}
function browserControlsRig(storage = memoryStore()) {
  const listeners = new Map(), windowListeners = new Map(), holds = [], presses = [], releases = [], field = controlTarget();
  const document = {
    body: field, activeElement: field, hidden: false, querySelector: () => null,
    addEventListener(name, callback) { const callbacks = listeners.get(name) || []; callbacks.push(callback); listeners.set(name, callbacks); },
  };
  const window = { addEventListener(name, callback) { const callbacks = windowListeners.get(name) || []; callbacks.push(callback); windowListeners.set(name, callbacks); } };
  const context = vm.createContext({ document, window, MutationObserver: class { observe() {} } });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../app/web/controls.js"), "utf8"), context);
  const controls = context.Controls.createBrowser({
    storage, onHolds: (actions) => holds.push([...actions]), onAction: (action) => presses.push(action), onRelease: (reason) => releases.push(reason),
  });
  controls.setEnabled(true);
  function dispatch(name, target = document.activeElement, options = {}) {
    const input = event(options.code, {
      target, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; },
      stopImmediatePropagation() { this.stopped = true; }, ...options,
    });
    if (name === "focusin") document.activeElement = target;
    for (const callback of listeners.get(name) || []) { callback(input); if (input.stopped) break; }
    if (!input.stopped) target.listeners[name]?.(input);
    return input;
  }
  return {
    controls, holds, presses, releases, field, dispatch, active: () => [...controls.active].sort(),
    dispatchWindow(name, options) { for (const callback of windowListeners.get(name) || []) callback(options); },
    down: (code, options) => dispatch("keydown", document.activeElement, { code, ...options }),
    up: (code, options) => dispatch("keyup", document.activeElement, { code, ...options }),
  };
}

test("invalid profile imports and saves preserve storage, labels, and active input ownership", () => {
  const storage = memoryStore(), r = browserControlsRig(storage);
  const custom = copy(DEFAULT_PROFILE); custom.name = "Pilot";
  r.controls.saveProfile(custom); r.down("KeyW"); r.controls.engine.pointerDown(8, ["turn_left"]);
  const persisted = storage.getItem(STORAGE_KEY), exported = r.controls.exportProfile();
  const releases = r.releases.length, holds = r.holds.length;
  const invalidAliases = [null, false, 42, "KeyI", {}, [null], [[]]];
  for (const code of [undefined, null, true, false, 0, 42, [], ["KeyI"], [["KeyI"]], {}, { code: "KeyI" }]) invalidAliases.push([{ ...binding("KeyI"), code }]);
  for (const aliases of invalidAliases) {
    const profile = { name: "Invalid", bindings: { drive_forward: aliases } };
    assert.throws(() => r.controls.importProfile(JSON.stringify(profile)));
    assert.throws(() => r.controls.saveProfile(profile));
    profile.name = "Pilot"; assert.throws(() => r.controls.saveProfile(profile), undefined, "invalid replacement must preserve the existing profile");
    assert.equal(storage.getItem(STORAGE_KEY), persisted); assert.equal(r.controls.exportProfile(), exported);
    assert.equal(r.controls.store.active, "Pilot"); assert.equal(r.controls.label("drive_forward"), "W");
    assert.deepEqual(r.active(), ["drive_forward", "turn_left"]);
    assert.equal(r.releases.length, releases); assert.equal(r.holds.length, holds);
  }
});

test("valid physical key aliases and modifier chords survive export, import, reload, and reset", () => {
  const original = browserControlsRig(), custom = copy(DEFAULT_PROFILE); custom.name = "Round trip";
  custom.bindings.drive_forward = [binding("KeyI", { ctrl: true }), binding("Numpad8")];
  custom.bindings.precision = [binding("ShiftRight")]; custom.bindings.redo = [binding("F24", { alt: true, meta: true })]; custom.bindings.logs = [binding("KeyL")];
  original.controls.saveProfile(custom);
  const storage = memoryStore(), restored = browserControlsRig(storage);
  restored.controls.importProfile(original.controls.exportProfile());
  assert.equal(restored.controls.exportProfile(), original.controls.exportProfile());
  assert.deepEqual(new ProfileStore(storage).current(), custom);
  const reloaded = browserControlsRig(storage);
  assert.equal(reloaded.controls.label("drive_forward"), "Ctrl+I / Num 8");
  assert.equal(reloaded.controls.label("precision"), "R Shift"); assert.equal(reloaded.controls.label("redo"), "Alt+Meta+F24");
  reloaded.down("KeyL"); reloaded.up("KeyL"); assert.deepEqual(reloaded.presses, ["logs"]);
  reloaded.down("ControlLeft", { ctrlKey: true }); reloaded.down("KeyI", { ctrlKey: true });
  assert.deepEqual(reloaded.active(), ["drive_forward"]);
  reloaded.controls.resetAction("drive_forward"); assert.deepEqual(reloaded.active(), []);
  reloaded.controls.resetAll();
  assert.equal(reloaded.controls.profile.name, "Round trip");
  assert.deepEqual(copy(reloaded.controls.profile.bindings), DEFAULT_PROFILE.bindings);
});

test("chorded mouse primary release stops only that owner and cannot rearm until full release", () => {
  const r = browserControlsRig(), pad = controlTarget("button", { "data-actions": "drive_forward" });
  pad.dataset.actions = "drive_forward"; r.controls.bindPad([pad]);
  r.down("KeyA"); r.controls.engine.pointerDown(9, ["attachment_1_forward"]);
  const mouse = { pointerId: 4, button: 0, pointerType: "mouse", buttons: 1 };
  r.dispatch("pointerdown", pad, mouse);
  r.dispatchWindow("pointermove", { ...mouse, buttons: 3 });
  assert.deepEqual(r.active(), ["attachment_1_forward", "drive_forward", "turn_left"]);
  r.dispatchWindow("pointermove", { ...mouse, button: 0, buttons: 2 });
  assert.deepEqual(r.active(), ["attachment_1_forward", "turn_left"]);
  assert.equal(r.controls.engine.pointerSuppressed.has(4), true);
  r.dispatchWindow("pointermove", { ...mouse, buttons: 3 });
  r.dispatch("pointerdown", pad, mouse);
  assert.deepEqual(r.active(), ["attachment_1_forward", "turn_left"], "held mouse gesture stays suppressed");
  r.dispatchWindow("pointermove", { pointerId: 9, pointerType: "touch", buttons: 0 });
  assert.deepEqual(r.active(), ["attachment_1_forward", "turn_left"], "mouse mask cannot cancel touch ownership");
  r.dispatchWindow("pointerup", { ...mouse, button: 2, buttons: 0 }); r.dispatch("pointerdown", pad, mouse);
  assert.deepEqual(r.active(), ["attachment_1_forward", "drive_forward", "turn_left"]);
  r.down("KeyW"); r.controls.engine.pointerDown(10, ["drive_forward"]);
  r.dispatchWindow("pointermove", { ...mouse, buttons: 0 });
  assert.equal(r.controls.engine.pointers.has(4), false, "release outside pad also stops the mouse owner");
  assert.deepEqual(r.active(), ["attachment_1_forward", "drive_forward", "turn_left"], "same-action keyboard and touch owners survive");
  r.up("KeyW"); assert.deepEqual(r.active(), ["attachment_1_forward", "drive_forward", "turn_left"]);
  r.controls.engine.pointerUp(10); assert.deepEqual(r.active(), ["attachment_1_forward", "turn_left"]);
});

for (const name of ["focusin", "pointerdown"]) {
  test(`${name} on editable and native controls immediately releases keyboard and pointer holds`, () => {
    for (const [tag, attrs] of [["input", {}], ["textarea", {}], ["select", {}], ["div", { contenteditable: "true" }], ["div", { role: "slider" }], ["div", { role: "textbox" }], ["button", {}], ["a", {}], ["summary", {}], ["div", { role: "button" }]]) {
      const r = browserControlsRig(), target = controlTarget(tag, attrs);
      r.down("KeyW"); r.controls.engine.pointerDown(7, ["attachment_1_forward"]);
      assert.deepEqual(r.active(), ["attachment_1_forward", "drive_forward"]);
      r.dispatch(name, controlTarget("span", {}, target));
      assert.deepEqual(r.active(), [], `${tag} ${JSON.stringify(attrs)}`);
      assert.deepEqual(r.holds.at(-1), []); assert.equal(r.releases.length, 1);
      r.dispatch("focusin", r.field);
      r.down("KeyW", { repeat: true }); r.down("KeyW");
      assert.equal(r.controls.engine.pointerDown(7, ["attachment_1_forward"]), false);
      assert.deepEqual(r.active(), []);
      r.up("KeyW"); r.controls.engine.pointerUp(7);
      r.down("KeyW"); r.controls.engine.pointerDown(7, ["attachment_1_forward"]);
      assert.deepEqual(r.active(), ["attachment_1_forward", "drive_forward"]);
    }
  });
}

test("a focused Record button allows fresh letter driving and preserves native Enter/Arrow navigation", () => {
  const r = browserControlsRig(), record = controlTarget("button", { id: "btnRecord" });
  r.down("KeyW"); r.dispatch("focusin", record); assert.deepEqual(r.active(), []);
  r.up("KeyW"); assert.equal(r.down("KeyW").defaultPrevented, true);
  assert.deepEqual(r.active(), ["drive_forward"]); r.up("KeyW");
  for (const code of ["Enter", "NumpadEnter", "Tab", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End"]) {
    assert.equal(r.down(code).defaultPrevented, false, `${code} must reach the native control`);
    assert.deepEqual(r.active(), []); assert.deepEqual(r.presses, []); r.up(code);
  }
  r.down("KeyR"); assert.deepEqual(r.presses, ["record_toggle"]);
});

test("editable focus blocks fresh letters while drive-pad interaction preserves independent holds", () => {
  const r = browserControlsRig(), input = controlTarget("input");
  r.dispatch("focusin", input); r.down("KeyW"); r.down("KeyR");
  assert.deepEqual(r.active(), []); assert.deepEqual(r.presses, []);
  r.up("KeyW"); r.up("KeyR"); r.dispatch("focusin", r.field); r.down("KeyW");
  const pad = controlTarget("button", { role: "button", "data-actions": "turn_left" });
  pad.dataset.actions = "turn_left"; r.controls.bindPad([pad]);
  r.dispatch("pointerdown", pad, { pointerId: 4, button: 0, pointerType: "mouse" });
  r.dispatch("focusin", pad);
  assert.deepEqual(r.active(), ["drive_forward", "turn_left"]);
  r.dispatch("pointerup", pad, { pointerId: 4 }); assert.deepEqual(r.active(), ["drive_forward"]);
});

function appRig(extra = {}) {
  const elements = new Map(), requests = [], notices = [], frames = [], copied = [];
  const $ = (id) => { if (!elements.has(id)) elements.set(id, inertElement()); return elements.get(id); };
  const context = {
    $, console, state: { route: { movements: [], name: "Route", summary: {}, warnings: [], code: "route" }, status: {}, selected: -1, selectedId: null, drafts: new Map(), fullProgram: "", fullReady: false, routeGeneration: 0, tab: "full", trail: [], preview: null, settings: null },
    document: { activeElement: null, createElement: inertElement, querySelectorAll: () => [], getElementById: $ },
    api: (name, body) => new Promise((resolve, reject) => requests.push({ name, body, resolve, reject })),
    toast: (...args) => notices.push(args), log: (...args) => notices.push(args),
    navigator: { clipboard: { writeText: async (text) => copied.push(text) } },
    showCode(text) { $("code").textContent = text; },
    requestAnimationFrame: (callback) => frames.push(callback), performance: { now: () => 0 },
    window: { devicePixelRatio: 1 }, ...extra,
  };
  vm.createContext(context);
  return { context, $, elements, requests, notices, frames, copied, run: (source) => vm.runInContext(source, context) };
}
const flush = () => new Promise((resolve) => setImmediate(resolve));
function sampleMovement(overrides = {}) {
  return { id: "A", type: "forward", label: "Forward", source: "inserted", distance_cm: 10, right_cm: 0, speed: 25, target_heading: 0, start_heading: 0, end_heading: 0, duration_s: 0, encoder: {}, notes: "original", port: "C", position: 0, start_xy: [0, 0], end_xy: [0, 10], ...overrides };
}
function installEditor(rig) {
  rig.run(appSource.slice(appSource.indexOf("const ICON ="), appSource.indexOf("function renderRoute()")));
  rig.run(appSource.slice(appSource.indexOf("const EDITOR_FIELDS ="), appSource.indexOf('$("edType").onchange')));
  rig.$("edSlow").type = "checkbox";
}

test("WEB-08: stale full-program responses and late errors cannot replace current code", async () => {
  const r = appRig();
  r.run(appSource.slice(appSource.indexOf("let fullRequest ="), appSource.indexOf('$("btnExport").onclick')));
  const first = r.run("loadFull()");
  assert.equal(r.$("btnCopy").disabled, true);
  await r.$("btnCopy").onclick(); assert.deepEqual(r.copied, []);
  r.run("invalidateFull()"); const second = r.run("loadFull()");
  r.requests[1].resolve({ text: "new program" }); await second;
  r.requests[0].resolve({ text: "old program" }); await first;
  assert.equal(r.context.state.fullProgram, "new program"); assert.equal(r.$("code").textContent, "new program");
  assert.equal(r.$("btnCopy").disabled, false); await r.$("btnCopy").onclick(); assert.deepEqual(r.copied, ["new program"]);
  const late = r.run("loadFull()"); r.context.state.tab = "route"; r.$("code").textContent = "route code";
  r.requests[2].reject(new Error("late failure")); await late;
  assert.equal(r.$("code").textContent, "route code");
});

test("WEB-09: unapplied drafts survive route broadcasts and reordering by movement identity", () => {
  const r = appRig({ renderStatus() {}, emitRobotEvent() {}, controls: { label: () => "W" }, renderWarnings() {}, emptyRouteHint: () => "empty" });
  installEditor(r); r.run(functionSource("renderRoute")); r.context.invalidateFull = () => {}; r.context.loadFull = () => {};
  r.run(functionSource("onMessage"));
  r.context.state.route.movements = [sampleMovement(), sampleMovement({ id: "B" })];
  r.context.state.selected = 0; r.context.state.selectedId = "A"; r.run("renderRoute()");
  r.$("edDist").value = "123.5"; r.$("edNotes").value = "my unsaved notes"; r.run("editDraft()");
  r.context.message = { type: "route", movements: [sampleMovement({ id: "B" }), sampleMovement()], summary: {}, warnings: [], code: "route" };
  r.run("onMessage(message)");
  assert.equal(r.context.state.selected, 1); assert.equal(r.$("edDist").value, "123.5"); assert.equal(r.$("edNotes").value, "my unsaved notes");
  r.context.state.selected = 0; r.run("renderEditor()"); r.context.state.selected = 1; r.run("renderEditor()");
  assert.equal(r.$("edNotes").value, "my unsaved notes");
});

test("WEB-06: imported ports, labels, encoder strings, and notes stay in text nodes", () => {
  const payload = '<img src=x onerror="bad()">';
  const r = appRig({ renderWarnings() {}, emptyRouteHint: () => "empty" }); installEditor(r); r.run(functionSource("renderRoute"));
  r.context.state.selected = 0;
  r.context.state.route.movements = [sampleMovement({ type: "attachment", label: payload, port: payload, encoder: { att_start: payload, att_end: payload }, notes: payload })];
  r.run("renderRoute()");
  const row = r.$("timeline").children[0], main = row.children[2];
  assert.equal(main.textContent, payload); assert.match(main.children[0].textContent, /<img/);
  assert.equal(row.innerHTML, ""); assert.equal(main.innerHTML, "");
  assert.match(r.$("edRecorded").textContent, /<img/); assert.equal(r.$("edRecorded").innerHTML, "");
  assert.equal(r.$("edRecorded").children[0].textContent, `\n${payload}`);
});

test("WEB-07: quoted settings use DOM values, labels are text, and no PID information is shown", async () => {
  const r = appRig({ acceptSettings: (value) => value });
  r.run(appSource.slice(appSource.indexOf("const SETTINGS_LAYOUT ="), appSource.indexOf('$("btnSettings").onclick')));
  r.run(functionSource("esc")); r.run(functionSource("loadSettings"));
  const settings = { _pid_ok: true, _pid_path: "hub/robot_pid.py", _mismatch: { DEG_PER_CM: ['<img src=x onerror="bad()">'] },
    calibration: { DEG_PER_CM: 18.95, KP_DRIVE: 14 }, codegen: { function_name: 'My "claw" <tool>' } };
  const loading = r.run("loadSettings()"); r.requests[0].resolve(settings); await loading;
  const form = r.$("settingsForm");
  assert.equal(form.children.length, 2, "sections missing from the server are skipped instead of crashing");
  const [wheels, codegen] = form.children;
  assert.equal(wheels.children[0].textContent, "Wheels");
  assert.equal(wheels.children.length, 2, "PID gains such as KP_DRIVE are not offered");
  const label = codegen.children[1], input = label.children[1];
  assert.equal(input.value, 'My "claw" <tool>'); assert.equal(input.innerHTML, ""); assert.equal(label.innerHTML, "");
  assert.doesNotMatch(appSource, /settings_from_pid|pidInfo|_pid_path|_mismatch/);
});

test("WEB-10: malformed coordinates and a throwing canvas frame cannot kill animation", () => {
  const context = new Proxy({}, { get(target, key) { return target[key] || (() => {}); } });
  const r = appRig(); const canvas = r.$("canvas"); canvas.getContext = () => context; canvas.parentElement = { clientWidth: 600, clientHeight: 300 };
  r.$("showRoute").checked = true; r.$("showTrail").checked = true;
  r.run(appSource.slice(appSource.indexOf("const FIELD ="), appSource.indexOf("// ------------------------------------------------------------- start")));
  r.context.state.route.movements = [sampleMovement({ start_xy: null })]; r.run("draw()"); assert.equal(r.frames.length, 1);
  context.setTransform = () => { throw new Error("context failure"); }; r.frames.shift()(); assert.equal(r.frames.length, 1);
  delete context.setTransform; r.context.state.route.movements = [sampleMovement()]; r.frames.shift()(); assert.equal(r.frames.length, 1);
  assert.equal(r.run("canvasError"), false);
  r.run('startPreview({ trace: [], status: "finished" })'); assert.equal(r.context.state.preview, null);
});

test("WEB-11: broadcast-before-HTTP route open clears selection, hides editor, and rejects Apply", async () => {
  let fullRefreshes = 0;
  const r = appRig({ releaseAll() {}, send() {}, renderWarnings() {}, loadFull() { fullRefreshes++; }, emptyRouteHint: () => "empty" }); installEditor(r);
  r.run(functionSource("renderRoute")); r.run(functionSource("resetRouteSelection")); r.run(functionSource("replaceRoute"));
  r.run(appSource.slice(appSource.indexOf('$("edApply").onclick'), appSource.indexOf('$("edDelete").onclick')));
  r.context.state.route.movements = [sampleMovement()]; r.context.state.selected = 0; r.context.state.selectedId = "A"; r.run("renderRoute()");
  const opening = r.run('replaceRoute("route_open", {text: "{}"})');
  r.context.state.route.movements = [sampleMovement({ id: "NEW" })]; r.run("renderRoute()");
  r.requests[0].resolve({ ok: true }); await opening;
  assert.equal(r.context.state.selected, -1); assert.equal(r.$("editor").classList.contains("hidden"), true); assert.equal(r.$("edApply").disabled, true);
  assert.equal(fullRefreshes, 1, "the selected full-program tab requests the replacement generation");
  r.$("edApply").onclick(); assert.match(r.notices.at(-1)[0], /Select a movement/);
});

test("WEB-12: run confirmation uses fresh settings and binds the checked destination", async () => {
  const r = appRig({ releaseAll() {}, acceptSettings: (value) => value });
  r.run(appSource.slice(appSource.indexOf("let confirmedRunSlot ="), appSource.indexOf('$("btnRestart").onclick')));
  const opening = r.$("btnRun").onclick(); r.requests[0].resolve({ hub: { run_slot: 17 } }); await opening;
  assert.equal(r.$("runSlot").textContent, 17); assert.equal(r.$("runConfirm").checked, false);
  r.$("runConfirm").checked = true; const changed = r.$("btnRunGo").onclick();
  r.requests[1].resolve({ hub: { run_slot: 16 } }); await changed;
  assert.equal(r.$("runSlot").textContent, 16); assert.equal(r.$("runConfirm").checked, false);
  assert.equal(r.requests.filter((request) => request.name === "run_on_robot").length, 0);
  r.$("runConfirm").checked = true; const running = r.$("btnRunGo").onclick();
  r.requests[2].resolve({ hub: { run_slot: 16 } }); await flush();
  const request = r.requests[3]; assert.equal(request.name, "run_on_robot"); assert.equal(request.body.slot, 16);
  request.resolve({ slot: 16 }); await running; assert.equal(r.$("dlgRun").open, false);
});

test("WEB-13: preference requests carry captured values and serialize writes", async () => {
  const r = appRig(); r.run("let prefsSave = Promise.resolve();"); r.run(functionSource("saveDrivePrefs"));
  r.$("arcRatio").value = "0.65"; r.$("attSpeed").value = "55"; const first = r.run("saveDrivePrefs()");
  r.$("arcRatio").value = "0.3"; r.$("attSpeed").value = "25"; const second = r.run("saveDrivePrefs()");
  await flush(); assert.equal(r.requests.length, 1); assert.equal(r.requests[0].body.arc_ratio, 0.65); assert.equal(r.requests[0].body.attachment_speed, 55);
  r.requests[0].resolve({ ok: true }); await first; await flush();
  assert.equal(r.requests[1].body.arc_ratio, 0.3); assert.equal(r.requests[1].body.attachment_speed, 25);
  r.requests[1].reject(new Error("disk full")); await second; assert.match(r.notices.at(-1)[0], /Could not save drive preferences.*disk full/);
});

test("macOS Command swallowing W's keyup cannot resume driving when Command is released", () => {
  const r = rig();
  r.down("KeyW"); assert.deepEqual(r.active(), ["drive_forward"]);
  r.down("MetaLeft", { metaKey: true }); assert.deepEqual(r.active(), [], "Command pauses the plain drive binding");
  // The browser never delivers keyup for W while Command is held.
  r.up("MetaLeft"); assert.deepEqual(r.active(), [], "a missing keyup must not leave the robot driving");
  r.down("KeyW", { repeat: true }); assert.deepEqual(r.active(), [], "auto-repeat is not a fresh press");
  r.up("KeyW"); r.down("KeyW"); assert.deepEqual(r.active(), ["drive_forward"], "a fresh press drives again");
  r.up("KeyW"); assert.deepEqual(r.active(), []);
});

test("arrow up/down step the drive speed and never drive; left/right are unbound", () => {
  for (const id of ["drive_forward", "drive_reverse", "turn_left", "turn_right"]) {
    assert.equal(DEFAULT_PROFILE.bindings[id].some((b) => b.code.startsWith("Arrow")), false, id);
  }
  assert.deepEqual(DEFAULT_PROFILE.bindings.speed_up, [binding("ArrowUp")]);
  assert.deepEqual(DEFAULT_PROFILE.bindings.speed_down, [binding("ArrowDown")]);
  assert.equal(HOLD_ACTIONS.has("speed_up"), false); assert.equal(HOLD_ACTIONS.has("speed_down"), false);
  assert.deepEqual(["Digit1", "Digit2", "Digit3", "Digit4"].map((code) => Object.keys(DEFAULT_PROFILE.bindings).find((id) => DEFAULT_PROFILE.bindings[id].some((b) => b.code === code))),
    ["speed25", "speed40", "speed60", "speed75"]);
  const r = rig();
  r.down("ArrowUp"); r.up("ArrowUp"); r.down("ArrowDown"); r.up("ArrowDown"); r.down("ArrowLeft"); r.down("ArrowRight");
  assert.deepEqual(r.active(), []); assert.deepEqual(r.presses, ["speed_up", "speed_down"]);
  const idle = rig(DEFAULT_PROFILE, false);
  idle.down("ArrowUp"); assert.deepEqual(idle.presses, ["speed_up"], "speed keys work while disconnected, like the presets");
});

function legacyProfile(name = "Old") {
  // Shape of a profile saved by the previous version: arrows drive, presets 10-40 %.
  const bindings = copy(DEFAULT_PROFILE.bindings);
  delete bindings.speed_up; delete bindings.speed_down;
  delete bindings.speed25; delete bindings.speed60; delete bindings.speed75;
  bindings.drive_forward = [binding("KeyW"), binding("ArrowUp")]; bindings.drive_reverse = [binding("KeyS"), binding("ArrowDown")];
  bindings.turn_left = [binding("KeyA"), binding("ArrowLeft")]; bindings.turn_right = [binding("KeyD"), binding("ArrowRight")];
  bindings.speed10 = [binding("Digit1")]; bindings.speed20 = [binding("Digit2")]; bindings.speed30 = [binding("Digit3")]; bindings.speed40 = [binding("Digit4")];
  return { name, bindings };
}

test("profiles saved by older versions migrate: arrows stop driving and become speed keys", () => {
  assert.throws(() => validateProfile(legacyProfile()), /Unknown action/);
  const migrated = validateProfile(migrateProfile(legacyProfile()));
  assert.deepEqual(migrated.bindings, DEFAULT_PROFILE.bindings);
  const storage = memoryStore(JSON.stringify({ version: 1, active: "Old", profiles: [legacyProfile()] }));
  const store = new ProfileStore(storage);
  assert.equal(store.error, ""); assert.equal(store.active, "Old");
  assert.deepEqual(store.current().bindings, DEFAULT_PROFILE.bindings);
  const r = rig(store.current()); r.down("ArrowUp"); r.down("Digit4");
  assert.deepEqual(r.active(), []); assert.deepEqual(r.presses, ["speed_up", "speed75"]);
  // Migration is idempotent and leaves current profiles alone.
  assert.deepEqual(validateProfile(migrateProfile(migrated)), migrated);
});

test("older profiles that used an arrow for something else keep it and leave that speed key unbound", () => {
  const old = legacyProfile("Custom");
  old.bindings.drive_forward = [binding("KeyW")]; old.bindings.undo = [binding("ArrowUp")];
  old.bindings.turn_left = [binding("KeyA"), binding("ArrowLeft", { shift: true })];
  const migrated = validateProfile(migrateProfile(old));
  assert.deepEqual(migrated.bindings.undo, [binding("ArrowUp")]);
  assert.deepEqual(migrated.bindings.speed_up, []);
  assert.deepEqual(migrated.bindings.speed_down, [binding("ArrowDown")]);
  assert.deepEqual(migrated.bindings.turn_left, [binding("KeyA"), binding("ArrowLeft", { shift: true })], "modified arrow chords are kept");
  assert.deepEqual(migrated.bindings.drive_reverse, [binding("KeyS")]);
});

test("U toggles the unified attachment motor; older profiles get U when it is free", () => {
  assert.deepEqual(DEFAULT_PROFILE.bindings.unified_toggle, [binding("KeyU")]);
  assert.equal(HOLD_ACTIONS.has("unified_toggle"), false);
  const r = rig(); r.down("KeyU"); r.up("KeyU");
  assert.deepEqual(r.presses, ["unified_toggle"]); assert.deepEqual(r.active(), []);
  const idle = rig(DEFAULT_PROFILE, false); idle.down("KeyU");
  assert.deepEqual(idle.presses, ["unified_toggle"], "the server decides whether it can line the motors up");
  const old = copy(DEFAULT_PROFILE); delete old.bindings.unified_toggle;
  assert.deepEqual(validateProfile(migrateProfile(old)).bindings.unified_toggle, [binding("KeyU")]);
  const taken = copy(DEFAULT_PROFILE); delete taken.bindings.unified_toggle; taken.bindings.logs = [binding("KeyU")];
  const migrated = validateProfile(migrateProfile(taken));
  assert.deepEqual(migrated.bindings.unified_toggle, []); assert.deepEqual(migrated.bindings.logs, [binding("KeyU")]);
  const legacy = legacyProfile(); delete legacy.bindings.unified_toggle;
  assert.deepEqual(validateProfile(migrateProfile(legacy)).bindings, DEFAULT_PROFILE.bindings);
  const storage = memoryStore(JSON.stringify({ version: 1, active: "Default", profiles: [old] }));
  assert.deepEqual(new ProfileStore(storage).current().bindings.unified_toggle, [binding("KeyU")]);
});
