# Python 3.11+; tests/test_diagnostics_regressions.py; offline Python/Node diagnostic contracts.
import asyncio
import copy
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app import diagnostics
from app.controller import Controller
from app.settings import DEFAULTS, Settings
from hub.protocol import NO_MOTOR, Telemetry


@pytest.fixture
async def controller(monkeypatch):
    monkeypatch.setattr(diagnostics, "time", SimpleNamespace(monotonic=lambda: 100.0))
    monkeypatch.setattr(Controller, "_recover_route", lambda self: None)
    settings = object.__new__(Settings)
    settings.data = copy.deepcopy(DEFAULTS)
    sections = {
        "hub": {"left_port": "F", "right_port": "E"},
        "attachments": {"att1_port": "C", "att1_name": "Lift", "att2_port": "D", "att2_name": "Arm"},
        "driving": {"link_timeout_ms": 500},
    }
    for name, values in sections.items():
        settings.section(name).update(values)
    result = Controller(settings)
    result.autosave_enabled = False
    hub = SimpleNamespace(motors={}, motor_received_at={}, battery_received_at=99.9, device_received_at=100.0)
    robot = SimpleNamespace(
        hub=hub, telemetry=Telemetry(1, 0, -10, 10, 0, 0, 0, 0, 25, 50),
        telemetry_age=lambda: 0.01, battery=80, stop=AsyncMock(return_value=True),
        connected=True, receiver_active=True, on_telemetry=result._on_telemetry,
    )

    async def stop_all(wait=True):
        return await robot.stop(wait=wait)

    async def reset_attachment(index):
        attribute = f"att{index + 1}"
        if getattr(robot.telemetry, attribute) == NO_MOTOR:
            return False
        setattr(robot.telemetry, attribute, 0)
        return True

    async def request_telemetry():
        sample = copy.copy(robot.telemetry)
        sample.seq += 1
        sample.hub_ms += 50
        robot.telemetry = sample
        robot.on_telemetry(sample)
        return sample

    async def close():
        robot.connected = False

    robot.stop_all = stop_all
    robot.reset_attachment = AsyncMock(side_effect=reset_attachment)
    robot.request_telemetry = AsyncMock(side_effect=request_telemetry)
    robot.close = close
    result.robot, result.status, result.mode = robot, "connected", "real"
    result.loop = asyncio.get_running_loop()
    result.event = Mock(wraps=result.event)
    yield result
    await result.disconnect()


def by_port(snapshot):
    return {motor["port"]: motor for motor in snapshot["motors"]}


def test_individual_inventory_and_battery_measurements_expire_independently(controller):
    hub = controller.robot.hub
    hub.motors = {port: {"position": 123, "abs_pos": 45, "speed": 20} for port in "ABC"}
    hub.motor_received_at = {"A": 90, "B": 99, "C": 90}
    hub.battery_received_at = 90
    result = diagnostics.motor_snapshot(controller)
    motors = by_port(result)
    assert motors["A"]["stale"] and motors["A"]["present"] is None
    assert motors["A"]["relative_deg"] == 123 and motors["A"]["age_s"] == 10
    assert not motors["B"]["stale"] and motors["B"]["present"] is True
    assert motors["C"]["relative_deg"] == 25 and not motors["C"]["stale"]
    assert motors["C"]["device_stale"] and motors["C"]["device_age_s"] == 10
    assert result["battery_stale"] and result["battery_age_s"] == 10
    assert result["fresh"] and result["can_zero"]
    assert result["telemetry_timeout_s"] == 0.5 and result["device_timeout_s"] == 5


def test_real_empty_timestamps_do_not_fall_back_to_aggregate_inventory(controller):
    hub = controller.robot.hub
    hub.motors = {"A": {"position": 123}}
    hub.battery_received_at = 0
    result = diagnostics.motor_snapshot(controller)
    assert result["battery_stale"] and result["battery_age_s"] is None
    assert by_port(result)["A"]["stale"] and by_port(result)["A"]["present"] is None
    assert by_port(result)["B"]["present"] is None  # Partial inventory cannot prove absence.


def test_fresh_device_inventory_proves_presence_but_cannot_authorize_zero(controller):
    controller.robot.telemetry.att1 = None
    controller.robot.hub.motors = {"C": {"position": 123, "abs_pos": 45}}
    controller.robot.hub.motor_received_at = {"C": 99.9}
    motor = by_port(diagnostics.motor_snapshot(controller))["C"]
    assert motor["present"] is True and motor["stale"]
    assert motor["relative_deg"] is None and not motor["device_stale"]


def test_legacy_adapters_use_only_explicit_device_timestamp(controller):
    hub = controller.robot.hub
    del hub.motor_received_at, hub.battery_received_at
    hub.motors = {"A": {"position": 123}}
    result = diagnostics.motor_snapshot(controller)
    assert not result["battery_stale"] and by_port(result)["A"]["present"] is True
    del hub.device_received_at
    result = diagnostics.motor_snapshot(controller)
    assert result["battery_stale"] and by_port(result)["A"]["present"] is None


@pytest.mark.parametrize("age", [0.01, 10.0])
def test_explicit_missing_motor_suppresses_contradictory_cached_feedback(controller, age):
    controller.robot.telemetry.att1 = NO_MOTOR
    controller.robot.telemetry_age = lambda: age
    controller.robot.hub.motors = {"C": {"position": 123, "abs_pos": 45, "speed": 20}}
    controller.robot.hub.motor_received_at = {"C": 100.0}
    motor = by_port(diagnostics.motor_snapshot(controller))["C"]
    assert motor["present"] is False and motor["relative_deg"] is None
    assert motor["absolute_deg"] is None and motor["speed_percent"] is None
    assert motor["device_stale"] and motor["stale"] == (age > 0.5)


@pytest.mark.parametrize("age", [0.50001, 10.0, -1, float("nan"), float("inf"), None])
def test_old_or_invalid_receiver_ages_cannot_enable_zero(controller, age):
    controller.robot.telemetry_age = lambda: age
    result = diagnostics.motor_snapshot(controller)
    assert not result["fresh"] and not result["can_zero"]
    assert by_port(result)["C"]["present"] is None and by_port(result)["C"]["stale"]


def test_disconnect_invalidates_all_measurements_and_port_roles_follow_settings(controller):
    controller.robot.hub.motors = {"A": {"position": 123}}
    controller.robot.hub.motor_received_at = {"A": 100}
    controller.status = "disconnected"
    controller.settings.section("hub").update(left_port="B")
    controller.settings.section("attachments").update(att1_port="F")
    result = diagnostics.motor_snapshot(controller)
    motors = by_port(result)
    assert all(m["stale"] and m["device_stale"] for m in result["motors"])
    assert result["battery_stale"] and not result["can_zero"]
    assert motors["A"]["present"] is None
    assert motors["B"]["role"] == "left_drive" and motors["B"]["relative_deg"] == -10
    assert motors["F"]["attachment_index"] == 0 and motors["F"]["name"] == "Lift"
    assert motors["C"]["role"] == "unassigned" and motors["C"]["present"] is None


def test_simulator_battery_uses_receiver_age(controller):
    controller.robot.is_simulated = True
    del controller.robot.hub
    result = diagnostics.motor_snapshot(controller)
    assert result["battery_age_s"] == 0.01 and not result["battery_stale"]


@pytest.mark.parametrize("index", [True, False, -1, 2, "0", None])
async def test_invalid_attachment_index_has_no_robot_side_effects(controller, index):
    with pytest.raises(ValueError, match="Select attachment"):
        await diagnostics.zero_motor(controller, index)
    controller.robot.stop.assert_not_awaited()
    controller.robot.reset_attachment.assert_not_awaited()


@pytest.mark.parametrize("reading,age", [(NO_MOTOR, 0.01), (None, 0.01), (25, 1)])
async def test_missing_unknown_or_stale_attachment_is_rejected_before_stop(controller, reading, age):
    controller.robot.telemetry.att1 = reading
    controller.robot.telemetry_age = lambda: age
    with pytest.raises(ValueError, match="fresh, present motor"):
        await diagnostics.zero_motor(controller, 0)
    controller.robot.stop.assert_not_awaited()
    controller.robot.reset_attachment.assert_not_awaited()
    controller.robot.request_telemetry.assert_not_awaited()
    controller.event.assert_not_called()


@pytest.mark.parametrize("field,value", [("recording", True), ("busy", "running"), ("keys", {"q"})])
async def test_active_controls_are_rejected_before_stop(controller, field, value):
    setattr(controller, field, value)
    with pytest.raises(ValueError, match="Release controls"):
        await diagnostics.zero_motor(controller, 0)
    controller.robot.stop.assert_not_awaited()


async def test_unconfirmed_stop_prevents_reset(controller):
    controller.robot.stop.return_value = False
    with pytest.raises(ValueError, match="interrupted"):
        await diagnostics.zero_motor(controller, 0)
    controller.robot.reset_attachment.assert_not_awaited()
    controller.robot.request_telemetry.assert_not_awaited()
    controller.event.assert_called_once_with("Send failed: STOP was not confirmed", "error")
    assert controller._control_fault and not controller.controls_enabled


async def test_motor_disappearing_during_stop_cannot_report_zero_success(controller):
    async def stop(**kwargs):
        controller.robot.telemetry.att1 = NO_MOTOR
        return True

    controller.robot.stop.side_effect = stop
    with pytest.raises(ValueError, match="reset was not confirmed"):
        await diagnostics.zero_motor(controller, 0)
    controller.robot.reset_attachment.assert_awaited_once_with(0)
    controller.robot.request_telemetry.assert_not_awaited()
    assert controller.robot.telemetry.att1 == NO_MOTOR
    controller.event.assert_not_called()


@pytest.mark.parametrize("reading,age", [(NO_MOTOR, 0.01), (None, 0.01), (0, 1), (25, 0.01)])
async def test_reset_ack_requires_fresh_present_zero_position_before_success(controller, reading, age):
    async def refresh():
        controller.robot.telemetry.att1 = reading
        controller.robot.telemetry_age = lambda: age
        return controller.robot.telemetry

    controller.robot.request_telemetry.side_effect = refresh
    with pytest.raises(ValueError):
        await diagnostics.zero_motor(controller, 0)
    controller.robot.reset_attachment.assert_awaited_once_with(0)
    assert not any("current encoder position set to zero" in str(call)
                   for call in controller.event.call_args_list)


@pytest.mark.parametrize("phase", ["stop", "reset_attachment", "request_telemetry"])
async def test_connection_replacement_during_zero_cannot_report_success(controller, phase):
    original = controller.robot
    replacement = copy.copy(original)

    async def replace(*args, **kwargs):
        controller.robot = replacement
        return True

    getattr(original, phase).side_effect = replace
    with pytest.raises(ValueError, match="connection changed"):
        await diagnostics.zero_motor(controller, 0)
    controller.event.assert_not_called()
    if phase == "stop":
        original.reset_attachment.assert_not_awaited()
    if phase == "reset_attachment":
        original.request_telemetry.assert_not_awaited()


async def test_successful_zero_confirms_requested_attachment_and_keeps_other_readings(controller):
    async def refresh():
        controller.robot.telemetry.att2 = 0
        return controller.robot.telemetry

    controller.robot.request_telemetry.side_effect = refresh
    await diagnostics.zero_motor(controller, 1)
    controller.robot.stop.assert_awaited_once_with(wait=True)
    controller.robot.reset_attachment.assert_awaited_once_with(1)
    controller.robot.request_telemetry.assert_awaited_once_with()
    controller.event.assert_any_call("Attachment 2: current encoder position set to zero.")
    assert sum(call.args == ("Attachment 2: current encoder position set to zero.",)
               for call in controller.event.call_args_list) == 1
    assert controller.robot.telemetry.att1 == 25


NODE_HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs'), vm = require('node:vm');
let now = 10000;
const nodes = new Map(), listeners = new Map(), timers = [], requests = [], toasts = [];
function element() {
  const classes = new Set();
  return {style: {}, children: [], textContent: '', className: '',
    classList: {toggle(name, on) { on ? classes.add(name) : classes.delete(name); }, contains(name) { return classes.has(name); }},
    append(...children) { this.children.push(...children); }};
}
const document = {hidden: false,
  getElementById(id) { if (!nodes.has(id)) nodes.set(id, element()); return nodes.get(id); },
  createElement: element, addEventListener(name, fn) { listeners.set(name, fn); }};
const context = {document, window: {}, performance: {now: () => now},
  setInterval(fn, delay) { timers.push({fn, delay, due: now + delay}); },
  api(name, body) { return new Promise((resolve, reject) => requests.push({name, body, resolve, reject})); },
  toast(message) { toasts.push(message); }, releaseAll() {}};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), context);
const flush = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };
const emit = async (name, detail) => { listeners.get(name)({detail}); await flush(); };
async function advance(ms) {
  const target = now + ms;
  while (true) {
    const timer = timers.filter(t => t.due <= target).sort((a, b) => a.due - b.due)[0];
    if (!timer) break;
    now = timer.due; timer.due += timer.delay; timer.fn(); await flush();
  }
  now = target; await flush();
}
const card = port => nodes.get('motorGrid').children['ABCDEF'.indexOf(port)];
const zero = port => card(port).children[4];
const reading = port => card(port).children[2].textContent;
const extra = port => card(port).children[3].textContent;
const caption = () => nodes.get('batteryCaption').textContent;
async function respond(value, index = 0) {
  requests.splice(index, 1)[0].resolve(JSON.parse(JSON.stringify(value))); await flush();
}
async function reject(index = 0) { requests.splice(index, 1)[0].reject(Error('offline')); await flush(); }
"""


@pytest.mark.parametrize("scenario", [
    r"""
      await emit('robot-status', {status: 'connected'});
      await reject();
      assert(zero('C').disabled); assert(card('C').classList.contains('stale'));
      assert(card('A').classList.contains('stale')); assert.match(caption(), /stale/);
      await emit('robot-telemetry', {left: 99, right: 99, att: [99, 99]});
      assert.equal(reading('C'), '25°'); assert(zero('C').disabled);
      await context.window.robotDiagnostics.zero(0);
      assert.equal(requests.length, 0);
    """,
    r"""
      // A hung HTTP request cannot hold the previous snapshot live.
      await advance(600);
      assert(zero('C').disabled); assert(card('C').classList.contains('stale'));
      assert(!card('A').classList.contains('stale')); assert.doesNotMatch(caption(), /stale/);
      await advance(2000);
      assert(card('A').classList.contains('stale')); assert.match(caption(), /stale/);
      assert.equal(requests.length, 1);
      await emit('robot-telemetry', {att: [99, 99]});
      assert.equal(reading('C'), '25°');
    """,
    r"""
      await advance(1000); // Leave the periodic poll pending across disconnect.
      await emit('robot-status', {status: 'disconnected'});
      assert.equal(reading('C'), '—'); assert.equal(caption(), 'Disconnected');
      assert.equal(nodes.get('batteryPercent').textContent, '—'); assert(zero('C').disabled);
      await respond(initial); // Old connected response must not restore anything.
      assert.equal(reading('C'), '—'); assert.equal(caption(), 'Disconnected');
      await emit('robot-telemetry', {att: [999, 999]});
      assert.equal(reading('C'), '—');
      await advance(1000); await respond(initial); // Even a new poll cannot override disconnected status.
      assert.equal(reading('C'), '—'); assert.equal(caption(), 'Disconnected');
    """,
    r"""
      const value = structuredClone(initial);
      value.battery_age_s = 4.8;
      value.motors.find(m => m.port === 'C').device_age_s = 4.8;
      const refresh = context.window.robotDiagnostics.refresh(); await respond(value); await refresh;
      await advance(300); await emit('robot-telemetry', {left: 1, right: 2, att: [7, 8]});
      assert.equal(reading('C'), '7°'); assert(!card('C').classList.contains('stale'));
      assert.match(extra('C'), /Absolute 45° · stale/); assert.match(caption(), /stale/);
      await emit('robot-telemetry', {att: [-999999, 8]});
      assert.equal(reading('C'), 'No motor'); assert(zero('C').disabled);
      assert.doesNotMatch(extra('C'), /Absolute/);
    """,
    r"""
      await advance(1000); // Poll response precedes a settings change and must be discarded.
      await emit('robot-settings', {});
      await respond(initial);
      assert(zero('C').disabled);
      await advance(1000);
      const remapped = structuredClone(initial), old = remapped.motors.find(m => m.port === 'C');
      const next = remapped.motors.find(m => m.port === 'B');
      Object.assign(next, old, {port: 'B', name: 'Remapped lift'});
      Object.assign(old, {role: 'unassigned', name: 'Unassigned', attachment_index: null, present: null, relative_deg: null, stale: true});
      await respond(remapped);
      assert(zero('C').hidden); assert(!zero('B').hidden); assert(!zero('B').disabled);
      assert.equal(card('B').children[1].textContent, 'Remapped lift');
      await emit('robot-telemetry', {att: [33, 44]});
      assert.equal(reading('B'), '33°'); assert.equal(reading('C'), '—');
    """,
    r"""
      await emit('robot-status', {status: 'connected'}); // Older diagnostics poll.
      const refresh = context.window.robotDiagnostics.refresh();
      await reject(1); await refresh;
      await respond(initial); // Older success must not undo the newer failure.
      assert(zero('C').disabled); assert.match(caption(), /stale/);
      const retry = context.window.robotDiagnostics.refresh(); await respond(initial); await retry;
      assert(!zero('C').disabled); assert.doesNotMatch(caption(), /stale/);
    """,
    r"""
      const job = context.window.robotDiagnostics.zero(0);
      assert(zero('C').disabled); assert(zero('D').disabled);
      await context.window.robotDiagnostics.zero(1); assert.equal(requests.length, 1);
      assert.equal(requests[0].name, 'zero_motor'); assert.equal(requests[0].body.index, 0);
      await reject(); await job;
      assert(zero('C').disabled); assert.match(caption(), /stale/);
    """,
])
def test_frontend_expiry_and_control_contracts_offline(controller, scenario):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required for the in-memory JavaScript contract checks")
    hub = controller.robot.hub
    hub.motors = {port: {"position": 123, "abs_pos": 45, "speed": 20} for port in "AC"}
    hub.motor_received_at = {"A": 99.9, "C": 99.9}
    initial = diagnostics.motor_snapshot(controller)
    source = Path(__file__).resolve().parents[1] / "app" / "web" / "diagnostics.js"
    script = NODE_HARNESS + f"\nconst initial = {json.dumps(initial)};\n" + r"""
    (async () => {
      // Establish status before accepting the initial snapshot, just as app.js does.
      await emit('robot-status', {status: 'connected'});
      await respond(initial); // Initial request predates status and is discarded.
      await advance(1000); await respond(initial);
      assert(!zero('C').disabled);
    """ + scenario + r"""
    })().catch(error => { console.error(error); process.exitCode = 1; });
    """
    result = subprocess.run([node, "-e", script, str(source)], check=False, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
