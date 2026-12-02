// JavaScript, test_release_log_ui.cjs; Node test runner, inert DOM and deferred I/O.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../app/web/app.js"), "utf8");
function functionSource(name) {
  const start = source.indexOf(`function ${name}(`);
  assert.ok(start >= 0, name);
  const prefix = source.slice(start - 6, start) === "async " ? start - 6 : start;
  return source.slice(prefix, source.indexOf("\n}", start) + 2);
}
class Element {
  constructor(tag = "div") {
    this.tagName = tag.toUpperCase(); this.nodeType = 1; this.childNodes = [];
    this.attributes = {}; this.listeners = {}; this.style = {}; this.dataset = {};
    this.value = ""; this.type = "text"; this.checked = false; this.hidden = false;
    this.className = ""; this.scrollTop = 0; this.clientHeight = 100; this.text = "";
    const classes = new Set();
    this.classList = { add: (name) => classes.add(name), remove: (name) => classes.delete(name),
      contains: (name) => classes.has(name), toggle: (name, on) => on ? classes.add(name) : classes.delete(name) };
  }
  get children() { return this.childNodes.filter((child) => child.nodeType === 1); }
  get firstChild() { return this.childNodes[0]; }
  get scrollHeight() { return this.children.length * 20; }
  get textContent() { return this.text + this.childNodes.map((child) => child.textContent).join(""); }
  set textContent(value) { this.text = String(value); this.childNodes = []; }
  set innerHTML(value) { assert.equal(value, "", "no HTML injection in this fixture"); this.replaceChildren(); }
  append(...children) { for (const child of children) { child.parentElement = this; this.childNodes.push(child); } }
  appendChild(child) { this.append(child); }
  replaceChildren(...children) { this.text = ""; this.childNodes = []; this.append(...children); }
  remove() { const siblings = this.parentElement.childNodes; siblings.splice(siblings.indexOf(this), 1); }
  cloneNode(deep) {
    const clone = new Element(this.tagName); clone.text = this.text; clone.className = this.className;
    if (deep) clone.append(...this.childNodes.map((child) => child.cloneNode(true)));
    return clone;
  }
  querySelector(selector) {
    if (selector === ":scope > .stop-dock") return this.children.find((child) => child.className === "stop-dock") || null;
    return this;
  }
  querySelectorAll() { return []; }
  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  focus() { this.focused = true; }
  select() { this.selected = true; }
  showModal() { this.open = true; }
  close() { this.open = false; this.listeners.close?.(); }
}
function textNode(text) {
  return { nodeType: 3, textContent: text, cloneNode() { return textNode(this.textContent); } };
}
function rig() {
  const elements = new Map(), requests = [], notices = [], copied = [], commands = [], releases = [];
  const $ = (id) => { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); };
  const context = vm.createContext({
    $, state: { route: { name: "Route", movements: [], code: "route", warnings: [], summary: {} },
      status: {}, selected: -1, selectedId: null, drafts: new Map(), tab: "route", routeGeneration: 0,
      fullReady: false, fullProgram: "", trail: [] },
    document: { createElement: (tag) => new Element(tag), createTextNode: textNode, querySelectorAll: () => [], activeElement: null },
    navigator: { clipboard: { writeText: async (text) => copied.push(text) } },
    releaseAll: (reason) => releases.push(reason), toast: (...args) => notices.push(args),
    send: (command) => { commands.push(command); return true; },
    api: (name, body) => new Promise((resolve, reject) => requests.push({ name, body, resolve, reject })),
    showCode: (text) => { $("code").textContent = text; }, renderWarnings() {},
    emptyRouteHint: () => "empty", emitRobotEvent() {}, renderStatus() {},
  });
  return { context, $, requests, notices, copied, commands, releases, run: (script) => vm.runInContext(script, context) };
}
function installLog(r) {
  r.run(source.slice(source.indexOf("let logDialogSession ="), source.indexOf("let toastTimer;")));
}
function movement(id, overrides = {}) {
  return { id, type: "forward", label: "Forward", source: "inserted", distance_cm: 10, right_cm: 0,
    speed: 25, target_heading: 0, start_heading: 0, end_heading: 0, duration_s: 0, encoder: {},
    notes: "original", port: "C", position: 0, ...overrides };
}
function installEditor(r) {
  r.run(source.slice(source.indexOf("const ICON ="), source.indexOf("function renderRoute()")));
  r.run(source.slice(source.indexOf("const EDITOR_FIELDS ="), source.indexOf('$("edType").onchange')));
  r.$("edSlow").type = "checkbox";
  for (const name of ["renderRoute", "routeOp", "resetRouteSelection", "replaceRoute", "onMessage"]) r.run(functionSource(name));
  r.run(source.slice(source.indexOf('$("edApply").onclick'), source.indexOf('$("edDelete").onclick')));
  r.run(source.slice(source.indexOf("let fullRequest ="), source.indexOf('$("btnExport").onclick')));
  r.context.state.route.movements = [movement("A"), movement("B")];
  r.context.state.selected = 0; r.context.state.selectedId = "A"; r.run("renderRoute()");
}
function snapshot(r, movements, name = "Route") {
  const route = { type: "route", name, movements, code: `code:${name}`, summary: {}, warnings: [] };
  r.context.message = route; r.run("onMessage(message)"); return route;
}
const flush = () => new Promise((resolve) => setImmediate(resolve));

test("Log opens retained history, releases holds, and updates live without HTML interpretation", () => {
  const r = rig(); installLog(r);
  r.run('log("first", "info", "12:00:00"); log("<img src=x onerror=bad()>", "error", "12:00:01");');
  r.$("btnLogs").onclick();
  assert.equal(r.$("dlgLogs").open, true); assert.deepEqual(r.releases, ["log dialog"]);
  assert.equal(r.$("dialogLog").children.length, 2);
  assert.notEqual(r.$("log").firstChild, r.$("dialogLog").firstChild);
  assert.equal(r.$("dialogLog").children[1].children.length, 1, "only timestamp is an element");
  r.run('log("live warning", "warn", "12:00:02")');
  assert.equal(r.$("dialogLog").children.at(-1).className, "warn");
  assert.match(r.$("dialogLog").textContent, /live warning/);
  assert.equal(r.$("log").children.length, 3);
});

test("Log keeps 200 messages, preserves reading position, and rebuilds current history on reopen", () => {
  const r = rig(); installLog(r); r.$("btnLogs").onclick();
  assert.equal(r.$("btnCopyLogs").disabled, true); assert.equal(r.$("logsEmpty").hidden, false);
  r.run('for (let index = 0; index < 205; index++) log(`message ${index}`, "info", "12:00:00")');
  for (const id of ["log", "dialogLog"]) {
    assert.equal(r.$(id).children.length, 200); assert.match(r.$(id).firstChild.textContent, /message 5$/);
  }
  r.$("dialogLog").scrollTop = 120;
  r.run('log("while reading", "info", "12:00:01")');
  assert.equal(r.$("dialogLog").scrollTop, 120);
  r.$("dlgLogs").close(); r.run('log("closed update", "info", "12:00:02")');
  r.$("btnLogs").onclick();
  assert.match(r.$("dialogLog").children.at(-1).textContent, /closed update$/);
  assert.equal(r.$("btnCopyLogs").disabled, false);
});

test("Copy log includes timestamps, levels, latest messages and a selectable clipboard fallback", async () => {
  const r = rig(); installLog(r); r.run('log("old", "info", "12:00:00")'); r.$("btnLogs").onclick();
  r.run('log("latest\\nsecond line", "error", "12:00:01")');
  await r.$("btnCopyLogs").onclick();
  assert.equal(r.copied[0], "12:00:00 [INFO] old\n12:00:01 [ERROR] latest\nsecond line");
  r.context.navigator.clipboard.writeText = async () => { throw new Error("denied"); };
  await r.$("btnCopyLogs").onclick();
  assert.equal(r.$("logsCopyFallback").hidden, false);
  assert.equal(r.$("logsCopyText").value, r.copied[0]); assert.equal(r.$("logsCopyText").selected, true);
});

test("A late clipboard failure cannot change a reopened log dialog or steal focus", async () => {
  const r = rig(); installLog(r); r.run('log("entry")'); r.$("btnLogs").onclick();
  let reject;
  r.context.navigator.clipboard.writeText = () => new Promise((resolve, rejectCopy) => { reject = rejectCopy; });
  const copying = r.$("btnCopyLogs").onclick(); r.$("dlgLogs").close(); r.$("btnLogs").onclick();
  reject(new Error("late failure")); await copying;
  assert.equal(r.$("logsCopyFallback").hidden, true); assert.equal(r.$("logsStatus").textContent, "");
});

test("Persistent STOP occupies one named dock per page/dialog and dispatches emergency stop", () => {
  const r = rig(); let stops = 0; r.context.estop = () => stops++;
  r.run(functionSource("addPersistentStop"));
  for (const tag of ["body", "dialog"]) {
    r.context.parent = new Element(tag); r.run("addPersistentStop(parent); addPersistentStop(parent)");
    const parent = r.context.parent; assert.equal(parent.children.length, 1);
    assert.equal(parent.classList.contains("has-stop-dock"), true);
    const button = parent.firstChild.firstChild;
    assert.equal(button.tagName, "BUTTON"); assert.equal(button.attributes["aria-label"], "Emergency stop");
    button.onclick();
  }
  assert.equal(stops, 2);
});

test("Move then Apply cannot send a stale index; only the matching order unlocks the preserved draft", () => {
  const r = rig(); installEditor(r);
  r.$("edNotes").value = "unsaved A"; r.run("editDraft(); routeOp('move', { index: 0, to: 1 })");
  assert.equal(r.$("edApply").disabled, true); r.$("edApply").onclick();
  assert.equal(r.commands.length, 1);
  snapshot(r, [movement("A"), movement("B")]); r.$("edApply").onclick();
  assert.equal(r.commands.length, 1, "unrelated broadcasts are not move acknowledgments");
  snapshot(r, [movement("B"), movement("A")]);
  assert.equal(r.$("edApply").disabled, false); assert.equal(r.context.state.selected, 1);
  assert.equal(r.$("edNotes").value, "unsaved A"); r.$("edApply").onclick();
  assert.equal(r.commands[1].op, "update"); assert.equal(r.commands[1].index, 1);
  assert.equal(r.commands[1].changes.notes, "unsaved A");
});

test("An unsent move leaves the editor usable and retains its dirty draft", () => {
  const r = rig(); installEditor(r); r.context.send = () => false;
  r.$("edNotes").value = "draft"; r.run("editDraft()");
  assert.equal(r.run("routeOp('move', {index: 0, to: 1})"), false);
  assert.equal(r.context.state.pendingMove, null); assert.equal(r.$("edApply").disabled, false);
  assert.equal(r.context.state.drafts.get("A").values.edNotes, "draft");
});

test("HTTP-first replacement applies its versioned snapshot and older WS messages cannot restore stale code/editor", async () => {
  const r = rig(); installEditor(r);
  r.context.state.acceptedRouteVersion = 1;
  r.context.state.tab = "full"; r.context.state.fullReady = true; r.context.state.fullProgram = "OLD PROGRAM";
  const target = { type: "route", route_version: 2, name: "New", movements: [movement("NEW")], code: "code:New", summary: {}, warnings: [] };
  const replacing = r.run('replaceRoute("route_open", { text: "{}" })');
  assert.equal(r.context.state.fullProgram, ""); assert.equal(r.$("btnCopy").disabled, true);
  assert.equal(r.run("routeLoading"), true); await r.$("btnCopy").onclick(); assert.deepEqual(r.copied, []);
  r.requests[0].resolve({ ok: true, route: target }); await replacing;
  assert.equal(r.run("routeLoading"), false); assert.equal(r.context.state.selected, -1);
  assert.equal(r.$("btnCopy").disabled, true); assert.equal(r.requests[1].name, "full_program");
  r.context.message = { type: "route", route_version: 1, name: "Old", movements: [movement("A"), movement("B")], code: "OLD PROGRAM" };
  r.run("onMessage(message)");
  assert.equal(r.context.state.route.name, "New"); assert.equal(r.context.state.selected, -1);
  r.context.message = target; r.run("onMessage(message)");
  assert.equal(r.requests.length, 2, "duplicate WS acknowledgment cannot invalidate the new full-program build");
  r.requests[1].resolve({ text: "NEW PROGRAM" }); await flush(); await r.$("btnCopy").onclick();
  assert.deepEqual(r.copied, ["NEW PROGRAM"]);
});

test("WS-first and identical-route HTTP snapshots clear selection without discarding fresh route state", async () => {
  for (const identical of [false, true]) {
    const r = rig(); installEditor(r);
    const target = identical ? structuredClone(r.context.state.route) : { name: "New", movements: [movement("NEW")], code: "new" };
    target.type = "route"; target.route_version = 2;
    const replacing = r.run('replaceRoute("route_open", { text: "{}" })');
    if (!identical) {
      r.context.message = target; r.run("onMessage(message)");
      assert.equal(r.run("routeLoading"), true);
    }
    r.requests[0].resolve({ ok: true, route: target });
    await replacing; assert.equal(r.run("routeLoading"), false); assert.equal(r.context.state.selected, -1);
    assert.equal(r.context.state.acceptedRouteVersion, 2);
  }
});

test("An HTTP snapshot older than an already-received route cannot roll back the newest version", async () => {
  const r = rig(); installEditor(r);
  const replacing = r.run('replaceRoute("route_new", {})');
  r.context.message = { type: "route", route_version: 3, name: "Newest", movements: [movement("NEWEST")], code: "latest" };
  r.run("onMessage(message)");
  r.requests[0].resolve({ ok: true, route: { type: "route", route_version: 2, name: "Older", movements: [], code: "older" } });
  await replacing;
  assert.equal(r.context.state.route.name, "Newest"); assert.equal(r.context.state.acceptedRouteVersion, 3);
});

test("Reconnect resets the route-version fence; an obsolete socket cannot reset it", () => {
  const r = rig(); installEditor(r); const sockets = [];
  r.context.WebSocket = class { constructor() { sockets.push(this); } };
  r.context.location = { protocol: "https:", host: "offline.invalid" }; r.context.log = () => {};
  r.run("let ws = null;"); r.run(functionSource("connectWs"));
  r.context.state.acceptedRouteVersion = 99;
  r.run("connectWs()"); sockets[0].onopen(); assert.equal(r.context.state.acceptedRouteVersion, null);
  r.context.message = { type: "route", route_version: 1, name: "Restarted", movements: [], code: "new process" };
  r.run("onMessage(message)"); assert.equal(r.context.state.acceptedRouteVersion, 1);
  r.run("connectWs()"); r.context.state.acceptedRouteVersion = 7;
  sockets[0].onopen(); assert.equal(r.context.state.acceptedRouteVersion, 7);
  sockets[1].onopen(); assert.equal(r.context.state.acceptedRouteVersion, null);
});

test("Failed route replacement restores drafts and selection while stale full-program responses stay invalid", async () => {
  const r = rig(); installEditor(r); r.context.state.tab = "full";
  r.$("edNotes").value = "unsaved notes"; r.run("editDraft()");
  const oldBuild = r.run("loadFull()");
  const replacing = r.run('replaceRoute("route_open", { text: "bad" })');
  r.requests[0].resolve({ text: "STALE" }); await oldBuild;
  assert.equal(r.context.state.fullProgram, ""); assert.equal(r.$("btnCopy").disabled, true);
  r.requests[1].reject(new Error("Invalid route")); await assert.rejects(replacing, /Invalid route/);
  assert.equal(r.run("routeLoading"), false); assert.equal(r.context.state.selectedId, "A");
  assert.equal(r.$("edNotes").value, "unsaved notes");
  r.requests[2].resolve({ text: "CURRENT" }); await flush();
  assert.equal(r.context.state.fullProgram, "CURRENT");
});
