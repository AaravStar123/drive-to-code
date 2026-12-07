// JavaScript, test_release_setup.cjs, Node test runner: Robot setup (motor ports only) DOM/API regressions.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../app/web/setup.js"), "utf8");
const clone = (value) => JSON.parse(JSON.stringify(value));
const settle = async () => { for (let i = 0; i < 10; i++) await Promise.resolve(); };

class Element {
  constructor(tag) {
    this.tagName = tag; this.children = []; this.attributes = {}; this.dataset = {}; this.handlers = {};
    this.className = ""; this.hidden = false; this.disabled = false; this.open = false; this.value = ""; this.checked = false; this.text = "";
    this.classList = {
      toggle: (name, on) => { const names = new Set(this.className.split(/\s+/).filter(Boolean)); const value = on ?? !names.has(name); if (value) names.add(name); else names.delete(name); this.className = [...names].join(" "); return value; },
      add: (name) => this.classList.toggle(name, true), remove: (name) => this.classList.toggle(name, false),
      contains: (name) => this.className.split(/\s+/).includes(name),
    };
  }
  set textContent(value) { this.children = []; this.text = String(value); }
  get textContent() { return this.text + this.children.map((child) => child.textContent).join(""); }
  append(...children) { for (const child of children) { child.parent = this; this.children.push(child); } }
  replaceChildren(...children) { this.children = []; this.text = ""; this.append(...children); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  addEventListener(name, fn) { (this.handlers[name] ||= []).push(fn); }
  emit(name, event = {}) { return Promise.all((this.handlers[name] || []).map((fn) => fn({ preventDefault() {}, ...event }))); }
  click() { return this.disabled ? Promise.resolve() : this.emit("click"); }
  descendants() { return this.children.flatMap((child) => child.descendants ? [child, ...child.descendants()] : [child]); }
  querySelector(selector) {
    const [id, tag] = selector.split(" ");
    const scope = id.startsWith("#") ? this.descendants().find((node) => node.id === id.slice(1)) : this;
    return tag ? scope?.descendants().find((node) => node.tagName === tag) || null : scope || null;
  }
  showModal() { this.open = true; }
  close() { this.open = false; }
}

function harness({ status = "disconnected", confirmResult = true } = {}) {
  const calls = [], accepted = [], toasts = [], releases = [], confirms = [];
  const body = new Element("body");
  const document = { body, createElement: (tag) => new Element(tag), createTextNode: (text) => ({ textContent: text }) };
  const context = vm.createContext({
    document, window: { addEventListener() {} }, Promise,
    state: { status: { status } },
    releaseAll: (reason) => releases.push(reason), acceptSettings: (value) => accepted.push(clone(value)),
    renderStatus() {}, log() {}, toast: (text) => toasts.push(text), confirm: (text) => { confirms.push(text); return confirmResult; },
    api: (name, request) => new Promise((resolve, reject) => calls.push({ name, body: request && clone(request), resolve, reject })),
  });
  context.window.openRobotSetup = null;
  vm.runInContext(source, context);
  const find = (id) => body.descendants().find((node) => node.id === id);
  return {
    context, calls, accepted, toasts, releases, confirms, find,
    dialog: () => body.children.find((child) => child.id === "dlgRobotSetup"),
    open: async (settings) => {
      const opening = context.window.openRobotSetup();
      assert.equal(calls.at(-1).name, "settings"); assert.equal(calls.at(-1).body, undefined, "setup reads settings with GET");
      calls.at(-1).resolve(clone(settings)); await opening; await settle();
    },
    async change(id, value) { const field = find(id); assert.ok(field, id); field.value = value; await field.emit("change"); },
    async input(id, value) { const field = find(id); assert.ok(field, id); field.value = value; await field.emit("input"); },
  };
}
const settings = {
  hub: { left_port: "F", right_port: "E", left_inverted: false, right_inverted: true, receiver_slot: 19 },
  attachments: { att1_port: "C", att2_port: "D", att1_name: "Claw", att2_name: "Arm", att1_inverted: false, att2_inverted: false, speed: 40 },
  calibration: { DEG_PER_CM: 18.95 },
};

test("setup asks only for motor ports: no PID source, upload, inference, or template calls", async () => {
  assert.doesNotMatch(source, /pid_infer|pid_analyze|pid_template|robot_template|api\("setup"/, "setup must not call PID endpoints");
  assert.doesNotMatch(source, /textarea|\.py\b/, "no PID paste or upload");
  const h = harness();
  await h.open(settings);
  assert.equal(h.dialog().open, true);
  for (const id of ["setup-port-left", "setup-port-right", "setup-port-att1", "setup-port-att2", "setup-invert-left", "setup-name-att1"]) assert.ok(h.find(id), id);
  assert.equal(h.find("setup-port-left").value, "F"); assert.equal(h.find("setup-invert-right").checked, true);
  assert.equal(h.find("setup-name-att1").value, "Claw");
  assert.deepEqual(h.calls.map((call) => call.name), ["settings"]);
});

test("missing or invalid ports fall back to the default wiring and save immediately with no other step", async () => {
  const h = harness();
  await h.open({ hub: { left_port: "Z" }, attachments: {} });
  assert.equal(h.find("setup-port-left").value, "F"); assert.equal(h.find("setup-port-att2").value, "D");
  assert.equal(h.find("setup-save").disabled, false, "defaults are valid; nothing blocks saving");
  const saving = h.find("setup-save").click(); await settle();
  const write = h.calls.at(-1);
  assert.equal(write.name, "settings");
  assert.deepEqual(write.body.values, {
    hub: { left_port: "F", left_inverted: false, right_port: "E", right_inverted: false },
    attachments: { att1_port: "C", att1_inverted: false, att1_name: "Attachment 1", att2_port: "D", att2_inverted: false, att2_name: "Attachment 2" },
  });
  write.resolve({ settings: {}, changes: [] }); await saving; await settle();
  assert.equal(h.dialog().open, false);
});

test("choosing an occupied port swaps the two motors so wiring stays valid", async () => {
  const h = harness();
  await h.open(settings);
  await h.change("setup-port-left", "C");
  assert.equal(h.find("setup-port-left").value, "C"); assert.equal(h.find("setup-port-att1").value, "F");
  await h.find("setup-hubport-A").click();
  assert.equal(h.find("setup-port-left").value, "A", "hub port click assigns the active motor");
  await h.input("setup-name-att2", "  Lift  ");
  await h.find("setup-invert-left").emit("change");
  h.find("setup-invert-left").checked = true; await h.find("setup-invert-left").emit("change");
  const saving = h.find("setup-save").click(); await settle();
  const values = h.calls.at(-1).body.values;
  assert.equal(values.hub.left_port, "A"); assert.equal(values.hub.left_inverted, true);
  assert.equal(values.attachments.att1_port, "F"); assert.equal(values.attachments.att2_name, "Lift");
  h.calls.at(-1).resolve({ settings: { hub: values.hub }, changes: ["hub.left_port: F -> A"] }); await saving; await settle();
  assert.match(h.toasts.at(-1), /wheels A\/E/);
});

test("ports cannot be saved while connected, and a blank attachment name blocks saving", async () => {
  const connected = harness({ status: "connected" });
  await connected.open(settings);
  await connected.find("setup-save").click(); await settle();
  assert.equal(connected.calls.length, 1, "no write while connected");
  const h = harness();
  await h.open(settings);
  await h.input("setup-name-att1", "   ");
  await h.change("setup-port-right", "E");
  assert.equal(h.find("setup-save").disabled, true);
  await h.find("setup-save").click(); await settle();
  assert.equal(h.calls.length, 1);
});

test("a failed save keeps the dialog and draft; a stale load after reopen is ignored", async () => {
  const h = harness();
  await h.open(settings);
  await h.change("setup-port-right", "B");
  const saving = h.find("setup-save").click(); await settle();
  h.calls.at(-1).reject(new Error("Disconnect before changing ports")); await saving; await settle();
  assert.equal(h.dialog().open, true); assert.equal(h.find("setup-port-right").value, "B");
  // Discard and reopen: an old in-flight load must not overwrite the new session.
  h.dialog().handlers.cancel[0]({ preventDefault() {} });
  assert.equal(h.confirms.length, 1, "unsaved port changes ask before closing");
  const first = h.context.window.openRobotSetup(); const old = h.calls.at(-1);
  h.dialog().close();
  const second = h.context.window.openRobotSetup(); const fresh = h.calls.at(-1);
  fresh.resolve(clone(settings)); await second; await settle();
  old.resolve({ hub: { left_port: "A", right_port: "B" }, attachments: {} }); await first; await settle();
  assert.equal(h.find("setup-port-left").value, "F");
});
