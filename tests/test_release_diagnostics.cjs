// JavaScript; test_release_diagnostics.cjs; Node test runner; offline diagnostic response ordering.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../app/web/diagnostics.js"), "utf8");
const copy = (value) => JSON.parse(JSON.stringify(value));
const idle = {status: "connected", recording: false, busy: "", estop: false, controls: true};

function snapshot() {
  const roles = {C: ["attachment_1", "Lift", 0, 25], D: ["attachment_2", "Arm", 1, 50],
    E: ["right_drive", "Right drive", null, 10], F: ["left_drive", "Left drive", null, -10]};
  return {connected: true, fresh: true, can_zero: true, battery_percent: 80, battery_stale: false,
    battery_age_s: 0.1, telemetry_age_s: 0.01, telemetry_timeout_s: 0.5, device_timeout_s: 5,
    motors: [..."ABCDEF"].map((port) => {
      const [role, name, attachment_index, relative_deg] = roles[port] || ["unassigned", "Unassigned", null, 123];
      return {port, role, name, attachment_index, relative_deg, absolute_deg: 45, speed_percent: 20,
        present: true, stale: false, age_s: 0.01, device_age_s: 0.1, device_stale: false};
    })};
}

function rig() {
  let now = 10000;
  const nodes = new Map(), listeners = new Map(), timers = [], requests = [], releases = [];
  function element() {
    const classes = new Set();
    return {style: {}, children: [], textContent: "", disabled: false, hidden: false,
      classList: {toggle(name, on) { on ? classes.add(name) : classes.delete(name); }, contains: (name) => classes.has(name)},
      append(...children) { this.children.push(...children); }};
  }
  const document = {hidden: false,
    getElementById(id) { if (!nodes.has(id)) nodes.set(id, element()); return nodes.get(id); },
    createElement: element, addEventListener(name, fn) { listeners.set(name, fn); }};
  const context = {document, window: {}, performance: {now: () => now},
    setInterval(fn, delay) { timers.push({fn, delay, due: now + delay}); },
    api(name, body) { return new Promise((resolve, reject) => requests.push({name, body, resolve, reject})); },
    toast() {}, releaseAll(reason) { releases.push(reason); }};
  vm.runInNewContext(source, context, {filename: "diagnostics.js"});
  const flush = async () => { for (let index = 0; index < 8; index++) await Promise.resolve(); };
  const emit = async (name, detail) => { listeners.get(name)({detail}); await flush(); };
  async function advance(ms) {
    const target = now + ms;
    while (true) {
      const timer = timers.filter((item) => item.due <= target).sort((a, b) => a.due - b.due)[0];
      if (!timer) break;
      now = timer.due; timer.due += timer.delay; timer.fn(); await flush();
    }
    now = target; await flush();
  }
  async function respond(request, value = snapshot()) {
    assert(request && requests.includes(request), "expected pending stub request");
    requests.splice(requests.indexOf(request), 1);
    request.resolve(copy(value)); await flush();
  }
  const card = (port) => nodes.get("motorGrid").children["ABCDEF".indexOf(port)];
  const zero = (port) => card(port).children[4];
  const reading = (port) => card(port).children[2].textContent;
  const api = context.window.robotDiagnostics;
  async function ready() {
    await emit("robot-status", idle);
    await respond(requests[0]); // The startup request belongs to the pre-status generation.
    await advance(1000); await respond(requests[0]);
    assert.equal(zero("C").disabled, false);
  }
  async function assertBlocked(index = 0) {
    const count = requests.length, releaseCount = releases.length;
    const attempt = api.zero(index);
    assert.equal(requests.length, count, "blocked zero must not dispatch even a stub API request");
    assert.equal(releases.length, releaseCount, "blocked zero must not release another owner's controls");
    await attempt;
  }
  return {api, nodes, requests, card, zero, reading, emit, advance, respond, ready, assertBlocked};
}

for (const operation of ["poll", "refresh", "zero"]) {
  test(`${operation} response preserves newer encoder/presence without extending its lifetime`, async () => {
    for (const reading of [99, -999999]) {
      const r = rig(); await r.ready();
      let job;
      if (operation === "poll") await r.emit("robot-status", idle);
      else job = operation === "refresh" ? r.api.refresh() : r.api.zero(1);
      const request = r.requests[0], previous = snapshot();
      previous.battery_percent = 35; previous.battery_age_s = 4.8;
      previous.motors.find((motor) => motor.port === "D").relative_deg = 51;
      await r.advance(100);
      await r.emit("robot-telemetry", {att: [reading]});
      await r.advance(50); await r.respond(request, previous); await job;
      assert.equal(r.reading("C"), reading === -999999 ? "No motor" : "99°");
      assert.equal(r.reading("D"), "51°", "untouched stream still accepts HTTP measurements");
      assert.equal(r.nodes.get("batteryPercent").textContent, "35%");
      assert.match(r.nodes.get("diagnosticsAge").textContent, /Live.*50 ms old/);
      if (reading === -999999) {
        assert.doesNotMatch(r.card("C").children[3].textContent, /Absolute/);
        assert.equal(r.zero("C").disabled, true); await r.assertBlocked();
      } else assert.equal(r.zero("C").disabled, false);
      await r.advance(350);
      assert.equal(r.card("C").classList.contains("stale"), false, "keep the websocket sample's own deadline");
      assert.match(r.nodes.get("batteryCaption").textContent, /stale/, "encoder traffic cannot freshen battery");
      await r.advance(100);
      assert.equal(r.card("C").classList.contains("stale"), true);
      assert.equal(r.zero("C").disabled, true); await r.assertBlocked();
    }
  });
}

test("partial telemetry retains independent motor deadlines across a delayed snapshot", async () => {
  const r = rig(); await r.ready(); await r.emit("robot-status", idle);
  const request = r.requests[0];
  await r.advance(100); await r.emit("robot-telemetry", {att: [99]});
  await r.advance(100); await r.emit("robot-telemetry", {att: [null, 88]});
  await r.advance(50); await r.respond(request);
  assert.equal(r.reading("C"), "99°"); assert.equal(r.reading("D"), "88°");
  await r.advance(350);
  assert.equal(r.zero("C").disabled, true); assert.equal(r.zero("D").disabled, false);
  await r.assertBlocked();
  await r.advance(100); assert.equal(r.zero("D").disabled, true);
});

test("response after receipt expiry retains newer last-known readings but cannot revive freshness", async () => {
  const r = rig(); await r.ready(); await r.emit("robot-status", idle);
  const request = r.requests[0];
  await r.advance(100); await r.emit("robot-telemetry", {att: [99]});
  await r.advance(2500); await r.respond(request);
  assert.equal(r.reading("C"), "99°");
  assert.equal(r.card("C").classList.contains("stale"), true);
  assert.match(r.nodes.get("diagnosticsAge").textContent, /Stale.*2500 ms old/);
  assert.equal(r.zero("C").disabled, true); await r.assertBlocked();
});

for (const block of [{recording: true}, {busy: "zeroing attachment"}, {estop: true}, {controls: false}]) {
  test(`latest ${Object.keys(block)[0]} status gates old and newly requested snapshots`, async () => {
    const r = rig(); await r.ready(); await r.emit("robot-status", idle);
    const request = r.requests[0], blocked = {...idle, ...block};
    await r.emit("robot-status", blocked); // Same clock tick: order must use versions, not only timestamps.
    assert.equal(r.zero("C").disabled, true);
    await r.respond(request);
    assert.equal(r.reading("C"), "25°", "status interlocks must not discard measurement updates");
    assert.equal(r.zero("C").disabled, true); await r.assertBlocked();
    const refresh = r.api.refresh(), next = r.requests[0];
    await r.emit("robot-status", blocked);
    await r.emit("robot-telemetry", {att: [99]});
    await r.respond(next); await refresh;
    await r.respond(r.requests[0]); // The repeated status also started a concurrent poll.
    assert.equal(r.reading("C"), "99°");
    assert.equal(r.zero("C").disabled, true); await r.assertBlocked();
    await r.emit("robot-status", idle);
    assert.equal(r.zero("C").disabled, true, "release requires a snapshot from the new ownership epoch");
    await r.respond(r.requests[0]);
    assert.equal(r.zero("C").disabled, false);
  });
}

test("ownership acquire/release cannot authorize an older request even within one clock tick", async () => {
  const r = rig(); await r.ready(); await r.emit("robot-status", idle);
  const request = r.requests[0];
  await r.emit("robot-status", {...idle, busy: "recording preparation", controls: false});
  await r.emit("robot-status", {...idle, busy: "zeroing attachment", controls: false});
  await r.emit("robot-status", idle);
  await r.respond(request);
  assert.equal(r.zero("C").disabled, true); await r.assertBlocked();
  const refresh = r.api.refresh(), current = r.requests[0];
  await r.emit("robot-status", idle); await r.emit("robot-status", idle);
  await r.respond(current); await refresh;
  assert.equal(r.zero("C").disabled, false, "identical status traffic does not invalidate current ownership");
});

test("settings remapping invalidates old requests and per-port telemetry before zero routing", async () => {
  const r = rig(); await r.ready(); await r.emit("robot-status", idle);
  const oldRequest = r.requests[0];
  await r.emit("robot-telemetry", {att: [99]});
  await r.emit("robot-settings", {});
  await r.respond(oldRequest);
  assert.equal(r.zero("C").disabled, true);
  const remapped = snapshot(), old = remapped.motors.find((motor) => motor.port === "C");
  const next = remapped.motors.find((motor) => motor.port === "B"), inventory = {...next};
  Object.assign(next, old, {port: "B", name: "Remapped lift"});
  Object.assign(old, inventory, {port: "C"});
  const refresh = r.api.refresh();
  await r.emit("robot-telemetry", {att: [999]}); // No assignments have been accepted yet.
  await r.respond(r.requests[0], remapped); await refresh;
  assert.equal(r.zero("C").hidden, true); assert.equal(r.zero("B").disabled, false);
  assert.equal(r.reading("C"), "123°"); assert.equal(r.reading("B"), "25°");
  await r.emit("robot-telemetry", {att: [33]});
  assert.equal(r.reading("B"), "33°"); assert.equal(r.reading("C"), "123°");
  const zero = r.zero("B").onclick();
  assert.equal(r.requests[0].name, "zero_motor"); assert.equal(r.requests[0].body.index, 0);
  await r.respond(r.requests[0], remapped); await zero;
});
