// JavaScript, test_release_setup.cjs, Node test runner: isolated setup DOM/API regressions.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../app/web/setup.js"), "utf8");
const clone = (value) => JSON.parse(JSON.stringify(value));
const settle = async () => { for (let i = 0; i < 10; i++) await Promise.resolve(); };

function harness() {
  const timers = new Map(), queuedClose = [], calls = [], accepted = [];
  let now = 0, timerId = 0;
  class Element {
    constructor(tag) {
      this.tagName = tag;
      this.children = [];
      this.attributes = {};
      this.dataset = {};
      this.style = {};
      this.handlers = {};
      this.className = "";
      this.hidden = this.disabled = this.open = false;
      this.value = "";
      this.classList = {
        toggle: (name, value) => {
          const names = new Set(this.className.split(/\s+/).filter(Boolean));
          const on = value ?? !names.has(name);
          if (on) names.add(name); else names.delete(name);
          this.className = [...names].join(" ");
          return on;
        },
        add: (name) => this.classList.toggle(name, true),
        remove: (name) => this.classList.toggle(name, false),
        contains: (name) => this.className.split(/\s+/).includes(name),
      };
    }
    set textContent(value) { this.replaceChildren(); this.text = String(value); }
    get textContent() { return (this.text || "") + this.children.map((child) => child.textContent).join(""); }
    get firstChild() { return this.children[0]; }
    get lastChild() { return this.children.at(-1); }
    get isConnected() { return this === body || Boolean(this.parent?.isConnected); }
    get valueAsNumber() { return this.value === "" ? NaN : Number(this.value); }
    get validity() {
      const valueMissing = !this.disabled && this.required && this.value === "";
      const invalidNumber = !this.disabled && this.type === "number" && this.value !== "" &&
        (!Number.isFinite(this.valueAsNumber) || (this.min !== undefined && this.valueAsNumber < Number(this.min)) ||
          (this.max !== undefined && this.valueAsNumber > Number(this.max)));
      return { valid: !valueMissing && !invalidNumber, valueMissing: Boolean(valueMissing) };
    }
    get validationMessage() { return this.validity.valid ? "" : "Invalid field value"; }
    append(...children) { for (const child of children) { child.parent = this; this.children.push(child); } }
    replaceChildren(...children) {
      this.children.forEach((child) => { child.parent = null; });
      this.children = [];
      this.text = "";
      this.append(...children);
    }
    setAttribute(name, value) { this.attributes[name] = String(value); }
    removeAttribute(name) { delete this.attributes[name]; }
    addEventListener(name, fn) { (this.handlers[name] ||= []).push(fn); }
    emit(name, event = {}) { return Promise.all((this.handlers[name] || []).map((fn) => fn({ preventDefault() {}, ...event }))); }
    click() { return this.disabled ? Promise.resolve() : this.emit("click"); }
    focus() {}
    descendants() { return this.children.flatMap((child) => [child, ...child.descendants()]); }
    querySelector(selector) {
      let parent = this;
      for (const part of selector.split(" ")) {
        parent = parent?.descendants().find((child) => part.startsWith(".") ? child.classList.contains(part.slice(1)) :
          part.startsWith("#") ? child.id === part.slice(1) : child.tagName === part);
      }
      return parent || null;
    }
    showModal() { this.open = true; }
    close() { this.open = false; queuedClose.push(() => this.emit("close")); }
  }
  const body = new Element("body");
  const document = {
    body, readyState: "complete", createElement: (tag) => new Element(tag),
    getElementById: (id) => body.descendants().find((element) => element.id === id) || null,
  };
  const context = vm.createContext({
    document, window: { matchMedia: () => ({ matches: false, addEventListener() {} }), addEventListener() {} },
    state: { status: { mode: "none", status: "disconnected" } },
    releaseAll() {}, acceptSettings: (settings) => accepted.push(clone(settings)), renderStatus() {}, log() {}, toast() {},
    setTimeout: (fn, delay) => { const id = ++timerId; timers.set(id, { at: now + delay, fn }); return id; },
    clearTimeout: (id) => timers.delete(id),
    api: (name, request) => new Promise((resolve, reject) => calls.push({ name, body: request && clone(request), resolve, reject })),
  });
  // Export closure access in memory; execute all production state transitions and render functions unchanged.
  const access = `globalThis.probe = {openRobotSetup, requestClose, goTo, saveProfile, switchMode, importProfile, validate, profileValues,
    get ui(){return ui}, get dialog(){return dialog},
    snapshot:()=>({draft,advanced,inferred,inferencePending,loaded,busy,epoch,revision,step})};`;
  assert.match(source, /\}\)\(\);\s*$/);
  vm.runInContext(source.replace(/\}\)\(\);\s*$/, `${access}\n})();`), context);
  return {
    probe: context.probe, calls, accepted, document,
    snapshot: () => clone(context.probe.snapshot()),
    writes: () => calls.filter((call) => call.name === "setup" && call.body),
    inferences: () => calls.filter((call) => call.name === "pid_infer"),
    advance(ms) {
      now += ms;
      for (const [id, timer] of [...timers]) if (timer.at <= now) { timers.delete(id); timer.fn(); }
    },
    async flushClose() { for (const callback of queuedClose.splice(0)) await callback(); },
    async edit(id, value, event = "input") {
      const field = document.getElementById(id);
      assert.ok(field, `Missing field ${id}`);
      field.value = String(value);
      await field.emit(event);
    },
  };
}

const settings = {
  pid: {
    source: "# Saved custom PID", name: "Team profile",
    functions: { drive: "customDrive", slow_drive: "", turn: "turn", reset_gyro: "resetGyro", get_yaw: "", attachment: "attachmentTo", reset_attachment: "resetAttachment" },
    arguments: { drive: ["distance", "speed", "heading"], slow_drive: [], turn: ["heading", "direction", "speed"], reset_gyro: [], get_yaw: [], attachment: ["port", "position", "speed"], reset_attachment: ["port"] },
    source_ports: { left: "F", right: "E", attachment_1: "C", attachment_2: "D" },
    constants: { CUSTOM_GAIN: 3 }, startup_calls: [], distance_unit: "cm", speed_unit: "percent", turn_mode: "absolute",
  },
  hub: { left_port: "F", right_port: "E", left_inverted: true, right_inverted: false },
  attachments: { att1_port: "C", att2_port: "D", att1_name: "Fork", att2_name: "Arm", att1_inverted: false, att2_inverted: true, att_max_deg: 600 },
  calibration: { KP_DRIVE: 77 }, simulator: { custom_setting: 19 }, codegen: { reset_gyro_at_start: true },
  startup: { att1_mode: "absolute", att1_position: 42, att2_mode: "none", att2_position: 17, speed: 25, timeout_ms: 5500, skip_missing: false },
};
const analysis = {
  functions: Object.entries(settings.pid.functions).filter(([, name]) => name).map(([role, name]) => ({
    name, parameters: settings.pid.arguments[role].map((name) => ({ name, required: name !== "heading", default: 0 })),
  })),
  constants: { KP_DRIVE: 14, CUSTOM_GAIN: 1 }, ports: ["F", "E", "C", "D"], source_ports: settings.pid.source_ports, startup_calls: ["run5"],
};
analysis.functions[0].parameters.push({ name: "heading_tolerance", required: false, default: 1 });
const load = { settings, analysis, source: settings.pid.source };
function inferredResult(name = "autoDrive", ready = true) {
  const detected = clone(analysis);
  detected.functions[0].name = name;
  return {
    ready, issues: ready ? [] : ["Mapping unresolved"], analysis: detected,
    values: {
      pid: { ...clone(settings.pid), functions: { ...settings.pid.functions, drive: name }, constants: {}, startup_calls: ["run5"], source_ports: { left: "B", right: "A", attachment_1: "C", attachment_2: "D" } },
      calibration: { KP_DRIVE: 14 }, attachments: { att_max_deg: 1000 },
    },
  };
}
async function open(h, fixture = load) {
  const opening = h.probe.openRobotSetup();
  assert.equal(h.calls.at(-1).name, "setup");
  h.calls.at(-1).resolve(clone(fixture));
  await opening;
  await settle();
}
async function completeSave(h, saving) {
  await settle();
  const write = h.writes().at(-1);
  assert.ok(write, "Expected a setup write");
  write.resolve({ settings: clone(write.body.values), changes: [] });
  await saving;
  assert.equal(h.probe.dialog.open, false);
  return write.body;
}
function findButton(parent, label) {
  const found = parent.descendants().find((node) => node.tagName === "button" && node.textContent === label);
  assert.ok(found, `Missing button ${label}`);
  return found;
}

for (const mode of ["Simple", "Advanced"]) {
  test(`motor-only edits preserve explicit PID settings when saving ${mode}`, async () => {
    const h = harness();
    await open(h);
    assert.equal(h.inferences().length, 0);
    assert.deepEqual(Array.from(h.probe.ui.tabs.filter((tab) => !tab.hidden), (tab) => tab.querySelector(".setup-step-copy b").textContent), ["Your PID", "Your motors"]);
    assert.equal(h.probe.ui.importButton.hidden, true);
    assert.equal(h.probe.ui.next.disabled, false);
    await h.edit("setup-port-left", "E", "change");
    h.probe.switchMode(true);
    assert.equal(h.snapshot().draft.calibration.KP_DRIVE, 77);
    h.probe.switchMode(false);
    if (mode === "Advanced") h.probe.switchMode(true);
    h.probe.goTo(mode === "Advanced" ? 5 : 1);
    const body = await completeSave(h, h.probe.saveProfile());
    assert.notEqual(body.automatic, true, "The automatic endpoint would replace explicit PID settings");
    assert.deepEqual(body.values.pid, settings.pid);
    assert.equal(body.values.calibration.KP_DRIVE, 77);
    assert.equal(body.values.attachments.att_max_deg, 600);
    assert.deepEqual(body.values.startup, settings.startup);
    assert.deepEqual(body.values.simulator, settings.simulator);
    assert.equal(body.values.hub.left_port, "E");
    assert.equal(body.values.hub.right_port, "F");
    assert.equal(h.inferences().length, 0);
  });
}

test("unsaved Advanced mappings, tuning, original ports and startup survive Simple save", async () => {
  const h = harness();
  await open(h);
  h.probe.switchMode(true);
  await h.edit("setup-constant-KP_DRIVE", 83);
  await h.edit("setup-constant-CUSTOM_GAIN", 9);
  await h.edit("setup-function-attachment", "", "change");
  await h.edit("setup-original-left", "A", "change");
  await h.edit("setup-startup-1-position-4", 45);
  const manual = h.snapshot().draft;
  h.probe.switchMode(false);
  await h.edit("setup-port-left", "B", "change");
  h.probe.goTo(1);
  const body = await completeSave(h, h.probe.saveProfile());
  assert.notEqual(body.automatic, true);
  assert.deepEqual(body.values.pid, manual.pid);
  assert.equal(body.values.calibration.KP_DRIVE, 83);
  assert.equal(body.values.startup.att1_position, 45);
  assert.equal(body.values.hub.left_port, "B");
  assert.equal(body.values.pid.source_ports.left, "A");
  assert.equal(h.inferences().length, 0);
});

test("dirty import is transactional and imported settings survive mode switches and Simple save", async () => {
  const h = harness();
  await open(h);
  h.probe.switchMode(true);
  await h.edit("setup-port-left", "A", "change");
  const before = h.snapshot().draft;
  const imported = clone(settings);
  imported.pid.source = "# Imported PID";
  imported.pid.name = "Imported team";
  imported.calibration.KP_DRIVE = 99;
  let reads = 0;
  const file = { name: "team.robot.json", size: 100, text: async () => { reads++; return JSON.stringify(imported); } };
  await h.probe.importProfile(file);
  assert.equal(reads, 0);
  await findButton(h.probe.ui.confirmation, "Keep editing").click();
  assert.deepEqual(h.snapshot().draft, before);
  await h.probe.importProfile(file);
  await findButton(h.probe.ui.confirmation, "Replace draft").click();
  await settle();
  assert.equal(h.calls.at(-1).name, "pid_analyze");
  h.calls.at(-1).resolve(clone(analysis));
  await settle();
  const committed = h.snapshot().draft;
  await h.probe.importProfile({ name: "broken.json", size: 1, text: async () => "{" }, true);
  assert.deepEqual(h.snapshot().draft, committed);
  h.probe.switchMode(false);
  await h.edit("setup-auto-source", imported.pid.source);
  h.advance(300);
  await h.edit("setup-port-left", "B", "change");
  h.probe.switchMode(true);
  h.probe.switchMode(false);
  h.probe.goTo(1);
  const body = await completeSave(h, h.probe.saveProfile());
  assert.deepEqual(body.values.pid, imported.pid);
  assert.equal(body.values.calibration.KP_DRIVE, 99);
  assert.notEqual(body.automatic, true);
  assert.equal(h.inferences().length, 0);
});

test("changed code remains automatic: debounce, stale replies, port edits and cached save", async () => {
  const h = harness();
  await open(h);
  await h.edit("setup-auto-source", "A");
  h.advance(299);
  assert.equal(h.inferences().length, 0);
  assert.equal(h.probe.ui.next.disabled, true);
  await h.edit("setup-auto-source", "B");
  h.advance(299);
  assert.equal(h.inferences().length, 0);
  h.advance(1);
  const b = h.inferences().at(-1);
  await h.edit("setup-auto-source", "C");
  b.resolve(inferredResult("staleB"));
  await settle();
  assert.equal(h.snapshot().inferred, null);
  h.advance(300);
  const c = h.inferences().at(-1);
  await h.edit("setup-auto-source", "D");
  h.advance(300);
  const d = h.inferences().at(-1);
  await h.edit("setup-port-left", "E", "change");
  d.resolve(inferredResult("latestD"));
  await settle();
  c.reject(new Error("stale rejection"));
  await settle();
  assert.equal(h.snapshot().draft.pid.functions.drive, "latestD");
  assert.equal(h.snapshot().draft.calibration.KP_DRIVE, 14);
  assert.equal(h.snapshot().draft.pid.constants.CUSTOM_GAIN, undefined);
  assert.equal(h.snapshot().draft.hub.left_port, "E");
  assert.equal(h.snapshot().draft.hub.right_port, "F");
  assert.equal(h.snapshot().draft.pid.source_ports.left, "B");
  assert.deepEqual(h.snapshot().draft.startup, settings.startup);
  assert.equal(h.probe.ui.next.disabled, false);
  h.probe.switchMode(true);
  h.probe.switchMode(false);
  await h.edit("setup-auto-source", "D");
  h.advance(300);
  await h.probe.ui.next.click();
  assert.equal(h.snapshot().step, 1);
  const body = await completeSave(h, h.probe.saveProfile());
  assert.equal(body.automatic, true);
  assert.equal(body.values.pid.source, "D");
  assert.equal(body.values.hub.left_port, "E");
  assert.deepEqual(body.values.startup, settings.startup);
  assert.equal(h.inferences().length, 3, "Mode switches, identical input and save must not rerun preview inference");
});

test("reverting an in-flight source edit restores configured readiness and ignores the old result", async () => {
  const h = harness();
  await open(h);
  await h.edit("setup-auto-source", "# Temporary edit");
  h.advance(300);
  const pending = h.inferences().at(-1);
  await h.edit("setup-auto-source", settings.pid.source);
  h.advance(300);
  pending.resolve(inferredResult("stale"));
  await settle();
  assert.equal(h.inferences().length, 1);
  assert.equal(h.snapshot().draft.pid.functions.drive, "customDrive");
  assert.equal(h.snapshot().draft.calibration.KP_DRIVE, 77);
  assert.equal(h.probe.ui.next.disabled, false);
});

test("Advanced source edits infer only if they have not been manually inspected", async () => {
  const h = harness();
  await open(h);
  h.probe.switchMode(true);
  await h.edit("setup-source", "# Changed in Advanced");
  h.probe.switchMode(false);
  assert.equal(h.inferences().length, 1);
  h.inferences().at(-1).resolve(inferredResult());
  await settle();
  h.probe.switchMode(true);
  await h.edit("setup-source", "# Manually configured new PID");
  const inspecting = findButton(h.probe.ui.panels[0], "Inspect source →").click();
  h.calls.at(-1).resolve(clone(analysis));
  await inspecting;
  await h.edit("setup-constant-KP_DRIVE", 88);
  h.probe.switchMode(false);
  assert.equal(h.inferences().length, 1);
  assert.equal(h.snapshot().draft.calibration.KP_DRIVE, 88);
  assert.equal(h.probe.ui.next.disabled, false);
});

test("restoring configured source after a rejected inference keeps its mappings and gains", async () => {
  const h = harness();
  await open(h);
  await h.edit("setup-auto-source", "# Rejected edit");
  h.advance(300);
  h.inferences().at(-1).reject(new Error("Inspection unavailable"));
  await settle();
  assert.equal(h.probe.ui.next.disabled, true);
  await h.edit("setup-auto-source", settings.pid.source);
  h.advance(300);
  assert.equal(h.inferences().length, 1);
  assert.deepEqual(h.snapshot().draft.pid.functions, settings.pid.functions);
  assert.equal(h.snapshot().draft.calibration.KP_DRIVE, 77);
  assert.equal(h.probe.ui.next.disabled, false);
});

test("failed inference cannot save; setup rejection retains drafts and retry blocks duplicate writes", async () => {
  const h = harness();
  await open(h);
  await h.edit("setup-auto-source", "# Bad PID");
  h.advance(300);
  h.inferences().at(-1).resolve(inferredResult("bad", false));
  await settle();
  h.probe.goTo(1);
  assert.equal(h.probe.ui.save.disabled, true);
  await h.probe.ui.save.click();
  assert.equal(h.writes().length, 0);
  await h.edit("setup-auto-source", "# Valid PID");
  h.advance(300);
  h.inferences().at(-1).resolve(inferredResult());
  await settle();
  const saving = h.probe.saveProfile();
  await h.probe.saveProfile();
  await settle();
  assert.equal(h.writes().length, 1);
  h.writes()[0].reject(new Error("Disconnect before changing motor assignments or PID"));
  await saving;
  assert.equal(h.probe.dialog.open, true);
  assert.equal(h.snapshot().busy, false);
  assert.ok(h.snapshot().revision > 0);
  assert.equal(h.probe.ui.save.disabled, false);
  await completeSave(h, h.probe.saveProfile());
  assert.equal(h.writes().length, 2);
  assert.equal(h.inferences().length, 2);
});

test("load retry and discard/reopen remain isolated from queued close and old inference", async () => {
  const h = harness();
  const opening = h.probe.openRobotSetup();
  h.calls.at(-1).reject(new Error("load failed"));
  await opening;
  await findButton(h.probe.ui.message, "Retry loading").click();
  const retry = h.calls.at(-1);
  await h.flushClose();
  retry.resolve(clone(load));
  await settle();
  await h.edit("setup-auto-source", "# Old draft");
  h.advance(300);
  const old = h.inferences().at(-1);
  h.probe.requestClose();
  await findButton(h.probe.ui.confirmation, "Discard changes").click();
  const reopened = h.probe.openRobotSetup();
  const fresh = h.calls.at(-1);
  await h.flushClose();
  old.resolve(inferredResult("stale"));
  fresh.resolve(clone(load));
  await reopened;
  await settle();
  assert.equal(h.snapshot().loaded, true);
  assert.equal(h.snapshot().busy, false);
  assert.equal(h.snapshot().revision, 0);
  assert.deepEqual(h.snapshot().draft.pid, settings.pid);
  assert.equal(h.probe.ui.next.disabled, false);
});

for (const parameter of ["heading_tolerance", "headingTolerance", "target_heading", "speed_limit"]) {
  test(`optional ${parameter} keeps its default and following defaults instead of duplicating tokens`, async () => {
    const fixture = clone(load);
    fixture.analysis.functions[0].parameters[3].name = parameter;
    fixture.analysis.functions[0].parameters.push({ name: "timeout", required: false, default: 5000 });
    const h = harness();
    await open(h, fixture);
    h.probe.switchMode(true);
    await h.edit("setup-function-drive", "customDrive", "change");
    assert.deepEqual(h.snapshot().draft.pid.arguments.drive, ["distance", "speed", "heading", "", ""]);
    assert.deepEqual(clone(h.probe.validate()), []);
    assert.deepEqual(clone(h.probe.profileValues()).pid.arguments.drive, ["distance", "speed", "heading"]);
  });
}

test("a tolerance is not inferred as heading even when heading is absent; required duplicates stay invalid", async () => {
  const fixture = clone(load);
  fixture.settings.pid.arguments.drive = ["distance", "speed"];
  fixture.analysis.functions[0].parameters.splice(2, 1);
  const h = harness();
  await open(h, fixture);
  h.probe.switchMode(true);
  await h.edit("setup-function-drive", "customDrive", "change");
  assert.deepEqual(h.snapshot().draft.pid.arguments.drive, ["distance", "speed", ""]);
  assert.deepEqual(clone(h.probe.validate()), []);

  const required = clone(load);
  required.analysis.functions[0].parameters[3] = { name: "target_heading", required: true };
  const r = harness();
  await open(r, required);
  r.probe.switchMode(true);
  await r.edit("setup-function-drive", "customDrive", "change");
  assert.ok(r.probe.validate().some((issue) => issue.text.includes("required parameter target_heading")));
});
