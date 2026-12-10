"""Offline safety regressions: deterministic await barriers and the protocol fake."""
import asyncio
import struct
import time

import pytest

from app import lego_protocol as L
from app.controller import ACTION_KEYS, Controller
from app.robot_connection import HubConnection, HubError, RealRobot, ReceiverClient
from app.route_model import Movement, Route
from app.route_store import RouteStore
from hub import protocol as P
from tests.fake_hub import FakeHubTransport


class MemoryRobot:
    def __init__(self):
        self.connected = True
        self.commands = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.closed = False

    def telemetry_age(self):
        return 0.0

    async def attachment(self, index, speed):
        self.entered.set()
        await self.release.wait()
        self.commands.append(("M", index, speed))

    async def drive(self, left, right, accel):
        self.commands.append(("D", left, right))

    async def heartbeat(self):
        self.commands.append(("H",))

    async def stop(self, wait=False):
        self.commands.append(("S",))
        return True

    async def close(self):
        await self.stop()
        self.closed = True
        self.connected = False


def memory_controller(settings):
    c = Controller(settings)
    c.robot = MemoryRobot()
    c.status, c.mode, c.loop = "connected", "sim", asyncio.get_running_loop()
    return c


async def test_canonical_actions_and_strict_validation(settings):
    c = memory_controller(settings)
    try:
        c.set_actions(list(ACTION_KEYS))
        assert c.keys == set(ACTION_KEYS.values())
        for bad in ("drive_forward", None, [3], ["forward"], {"drive_forward": True}):
            with pytest.raises(ValueError):
                c.set_actions(bad)
        c.estop = True
        c.set_actions(["drive_forward"])
        assert not c.keys and not c.controls_enabled
    finally:
        await c.disconnect()


@pytest.mark.parametrize("stop", ["emergency_stop", "focus_lost", "stop_now"])
async def test_stop_supersedes_inflight_attachment_and_coalesces(settings, stop):
    c = memory_controller(settings)
    robot = c.robot
    robot.release.clear()
    c.set_keys(["w", "e"])
    await asyncio.wait_for(robot.entered.wait(), 1)
    for i in range(100):
        c.set_keys(["w", "e"] if i % 2 else ["s", "e"])
    getattr(c, stop)()
    robot.release.set()
    await asyncio.wait_for(c._drive_task, 1)
    assert robot.commands == [("M", 0, 400), ("S",)]
    assert c.last_cmd[0] == "idle" and c.last_att == [0, 0]
    await c.disconnect()


async def test_releasing_keys_during_inflight_drive_sends_zero(settings):
    c = memory_controller(settings)
    robot = c.robot
    gate = asyncio.Event()
    entered = asyncio.Event()
    original = robot.drive

    async def delayed(left, right, accel):
        entered.set()
        await gate.wait()
        await original(left, right, accel)

    robot.drive = delayed
    c.set_keys(["w"])
    await asyncio.wait_for(entered.wait(), 1)
    c.set_keys([])
    gate.set()
    await asyncio.wait_for(c._drive_task, 1)
    assert robot.commands == [("D", 275, 275), ("D", 0, 0)]
    await c.disconnect()


async def test_estop_rejects_autonomous_admission(settings):
    c = memory_controller(settings)
    c.mode, c.estop = "real", True
    with pytest.raises(ValueError, match="E-stop"):
        await c.run_on_robot(True)
    assert not c.robot.commands
    await c.disconnect()


async def test_stop_during_upload_prevents_start(settings):
    fake = FakeHubTransport(asyncio.get_running_loop())
    robot = RealRobot(settings, fake)
    await robot.connect()
    entered, release = asyncio.Event(), asyncio.Event()
    original = robot.hub.upload
    starts = []
    original_start = robot.hub.start_program

    async def upload(source, slot):
        entered.set()
        await release.wait()
        await original(source, slot)

    async def start(slot):
        starts.append(slot)
        await original_start(slot)

    robot.hub.upload, robot.hub.start_program = upload, start
    running = asyncio.create_task(robot.run_program(b"import time\ntime.sleep_ms(5000)\n", 18))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert await robot.stop_program(18)
        release.set()
        with pytest.raises(HubError, match="cancelled"):
            await asyncio.wait_for(running, 2)
        assert starts == [] and fake.running is None
    finally:
        release.set()
        await asyncio.gather(running, return_exceptions=True)
        await robot.close()


@pytest.mark.parametrize("operation", ["stop_now", "focus_lost", "emergency_stop", "shutdown"])
async def test_all_controller_stops_reach_autonomous_program(settings, operation):
    fake = FakeHubTransport(asyncio.get_running_loop())
    robot = RealRobot(settings, fake)
    await robot.connect()
    c = Controller(settings)
    c.robot, c.mode, c.status, c.loop = robot, "real", "connected", asyncio.get_running_loop()
    try:
        await robot.run_program(b"import time\ntime.sleep_ms(5000)\n", 18)
        c.busy = "running route"
        if operation == "shutdown":
            await c.shutdown()
        else:
            getattr(c, operation)()
            await asyncio.wait_for(c._drive_task, 2)
        assert fake.running is None
    finally:
        await c.disconnect()


@pytest.mark.parametrize("fail", [False, True])
async def test_stale_connect_never_changes_replacement(settings, monkeypatch, fail):
    import app.controller as module
    entered, release = asyncio.Event(), asyncio.Event()
    old, replacement = MemoryRobot(), MemoryRobot()

    async def delayed(progress):
        entered.set()
        await release.wait()
        old.connected = True
        if fail:
            raise HubError("old connection failed")

    async def immediate(progress):
        replacement.connected = True

    old.connect, replacement.connect = delayed, immediate
    choices = iter([old, replacement])
    monkeypatch.setattr(module, "SimulatedRobot", lambda settings: next(choices))
    c = Controller(settings)
    connecting = asyncio.create_task(c.connect("sim"))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        await c.connect("sim")
        release.set()
        await asyncio.wait_for(connecting, 1)
        assert c.robot is replacement and c.status == "connected"
        assert replacement.connected and not replacement.closed and old.closed
    finally:
        release.set()
        await asyncio.gather(connecting, return_exceptions=True)
        await c.disconnect()


async def test_topology_settings_rejected_before_mutation(settings):
    c = memory_controller(settings)
    original = settings.to_dict()
    for update in ({"hub": {"left_inverted": True}}, {"attachments": {"att1_port": "A"}},
                   {"hub": {"run_slot": 17}}, {"simulator": {"left_encoder_sign": 1}}):
        with pytest.raises(ValueError, match="Disconnect before changing motor assignments"):
            c.save_settings(update)
        assert settings.to_dict() == original
    await c.disconnect()


async def test_failed_safety_configuration_stays_disabled_with_fresh_telemetry(settings):
    c = memory_controller(settings)

    async def failed(*args):
        return False

    c.robot.configure = failed
    await c._configure_current_robot(c.robot)
    c._tick_task = asyncio.create_task(c._tick_loop())
    try:
        await asyncio.sleep(.15)
        assert c.status == "link_lost" and not c.controls_enabled
        assert c.robot.commands[0] == ("S",)
    finally:
        await c.disconnect()


async def test_zero_attachments_blocks_input_until_fresh_sample(settings):
    c = memory_controller(settings)
    robot = c.robot
    entered, release = asyncio.Event(), asyncio.Event()

    async def reset():
        robot.commands.append(("Y",))
        return True

    async def telemetry():
        entered.set()
        await release.wait()
        return P.Telemetry(1, 2, 0, 0, 0, 0, 0, 0)

    robot.reset_attachments, robot.request_telemetry = reset, telemetry
    zeroing = asyncio.create_task(c.zero_attachments())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        c.set_actions(["attachment_1_forward"])
        assert not c.keys and not c.controls_enabled
        release.set()
        await asyncio.wait_for(zeroing, 1)
        assert robot.commands == [("S",), ("Y",)] and c.controls_enabled
    finally:
        release.set()
        await asyncio.gather(zeroing, return_exceptions=True)
        await c.disconnect()


class MemoryReceiver(ReceiverClient):
    def __init__(self):
        super().__init__()
        self.sent = asyncio.Event()
        self.error = None

    async def _send_text(self, text):
        self.sent.set()
        if self.error:
            raise self.error


async def test_only_valid_telemetry_restores_freshness_and_completes_request():
    robot = MemoryReceiver()
    robot.feed(b"T 1 2 3 4 5 0 0 0\n")
    robot.last_telemetry = time.monotonic() - 100
    original = robot.telemetry
    request = asyncio.create_task(robot.request_telemetry())
    await robot.sent.wait()
    robot.feed(b"garbage\nA 2 S\nREADY 1 500 440\nE watchdog\nT 2 3 4 5 6 99 0 0\n")
    assert robot.telemetry_age() >= 99 and robot.telemetry is original and not request.done()
    robot.feed(b"T 3 4 5 6 7 0 0 0\n")
    assert (await request).seq == 3 and robot.telemetry_age() < 1


async def test_receiver_waiters_removed_on_send_failure_cancel_timeout_and_close():
    robot = MemoryReceiver()
    robot.error = HubError("write failed")
    with pytest.raises(HubError):
        await robot.configure(440, 500, 50)
    assert robot._acks == {}
    robot.error = None
    robot.sent.clear()
    pending = asyncio.create_task(robot.configure(440, 500, 50))
    await robot.sent.wait()
    pending.cancel()
    await asyncio.gather(pending, return_exceptions=True)
    assert robot._acks == {}
    assert not await robot._send_wait("S 7\n", 7, "S", .01)
    assert robot._acks == {}
    pending = asyncio.create_task(robot.request_telemetry())
    await asyncio.sleep(0)
    robot._reset_receiver_state()
    with pytest.raises(HubError, match="receiver stopped"):
        await pending
    assert not robot._telemetry_waiters and not robot.ready.is_set()


class SilentTransport:
    packet_size = 20

    def __init__(self):
        self.sent = asyncio.Event()
        self.block = None

    async def write(self, data):
        self.sent.set()
        if self.block:
            await self.block.wait()

    async def close(self):
        pass


@pytest.mark.parametrize("blocked", [False, True])
async def test_request_deadline_includes_write_and_cleans_waiters(blocked):
    transport = SilentTransport()
    if blocked:
        transport.block = asyncio.Event()
    hub = HubConnection(transport)
    started = time.monotonic()
    with pytest.raises(HubError, match="did not answer"):
        await hub.request(L.info_request(), L.INFO_RESPONSE, timeout=.02)
    assert time.monotonic() - started < .5 and not hub._waiters
    with pytest.raises(HubError, match="reconnect"):
        await hub.request(L.info_request(), L.INFO_RESPONSE, timeout=.02)


async def test_disconnect_fails_waiters_and_clears_buffers_immediately():
    transport = SilentTransport()
    hub = HubConnection(transport)
    hub.loop = asyncio.get_running_loop()
    pending = asyncio.create_task(hub.request(L.info_request(), L.INFO_RESPONSE, timeout=10))
    await transport.sent.wait()
    hub.assembler.low.extend(b"partial")
    hub._disconnected()
    with pytest.raises(HubError, match="disconnected"):
        await asyncio.wait_for(pending, .5)
    assert not hub._waiters and not hub.assembler.low


async def test_bad_notification_does_not_discard_following_response():
    hub = HubConnection(SilentTransport())
    response = asyncio.get_running_loop().create_future()
    hub._waiters[L.PROGRAM_FLOW_RESPONSE] = [response]
    hub._handle(L.pack(bytes([L.TUNNEL_MESSAGE])) + L.pack(bytes([L.PROGRAM_FLOW_RESPONSE, 0])))
    assert response.result() == bytes([L.PROGRAM_FLOW_RESPONSE, 0])


async def test_concurrent_uploads_are_complete_transactions(settings):
    fake = FakeHubTransport(asyncio.get_running_loop())
    hub = HubConnection(fake)
    await hub.connect()
    try:
        first, second = b"A" * 128, b"B" * 128
        await asyncio.gather(hub.upload(first, 1), hub.upload(second, 2))
        assert fake.slots[1] == first and fake.slots[2] == second
    finally:
        await hub.close()


async def test_rejected_stop_is_an_error(settings):
    fake = FakeHubTransport(asyncio.get_running_loop())
    hub = HubConnection(fake)
    await hub.connect()
    original = fake._handle

    def reject(message):
        if message[0] == L.PROGRAM_FLOW_REQUEST:
            fake._reply(bytes([L.PROGRAM_FLOW_RESPONSE, 1]))
        else:
            original(message)

    fake._handle = reject
    try:
        with pytest.raises(HubError, match="rejected program STOP"):
            await hub.stop_program(19)
    finally:
        await hub.close()


async def test_restart_requires_safety_configuration_ack(settings):
    fake = FakeHubTransport(asyncio.get_running_loop())
    robot = RealRobot(settings, fake)
    await robot.connect()

    async def unconfirmed(*args):
        return False

    robot.configure = unconfirmed
    try:
        with pytest.raises(HubError, match="safety settings"):
            await robot.restart_receiver()
        assert not robot.receiver_active and not robot.ready.is_set() and fake.running is None
    finally:
        await robot.close()


def test_device_motor_inventory_has_a_freshness_timestamp():
    hub = HubConnection(SilentTransport())
    body = struct.pack("<BB", 0, 83) + struct.pack("<BBBhhbi", 0x0A, 2, 48, 92, 25, -30, 1234)
    notification = bytes([L.DEVICE_NOTIFICATION]) + struct.pack("<H", len(body)) + body
    hub._handle(L.pack(notification))
    assert hub.battery == 83 and hub.device_received_at > 0
    assert hub.motors["C"] == {"type": 48, "abs_pos": 92, "power": 25, "speed": -30, "position": 1234}
    stamp = hub.device_received_at
    hub._handle(L.pack(bytes([L.DEVICE_NOTIFICATION, 8, 0, 0])))
    assert hub.device_received_at == stamp


def test_controller_recovers_valid_autosave_and_rebinds_recorder(settings):
    route = Route("Recovered test")
    route.add(Movement(type="forward", distance_cm=12, speed=25))
    RouteStore(settings.path).save(route)
    c = Controller(settings)
    assert c.route.to_json() == route.to_json()
    assert c.recorder.route is c.route
    assert any("Recovered route" in event for event in c.events)
    assert not c.recording and not c._continuity and not c.controls_enabled


@pytest.mark.parametrize("operation", ["new", "clear"])
def test_empty_route_is_saved_and_old_route_does_not_return(settings, operation):
    c = Controller(settings)
    c.route.add(Movement(type="forward", distance_cm=12, speed=25))
    c.publish_route()
    assert RouteStore(settings.path).load().movements
    if operation == "new":
        c.new_route()
    else:
        c.route_op("clear")
    recovered = Controller(settings)
    assert recovered.route.movements == []


def test_autosave_deduplicates_and_recovers_after_disk_failure(settings, monkeypatch):
    c = Controller(settings)
    original = c.route_store.save
    calls = []

    def save(route):
        calls.append(route.to_json())
        original(route)

    monkeypatch.setattr(c.route_store, "save", save)
    c.publish_route()
    c.publish_route()
    assert len(calls) == 1
    c.route.name = "Changed"

    def fail(route):
        raise OSError("disk full")

    monkeypatch.setattr(c.route_store, "save", fail)
    c.publish_route()
    c.publish_route()
    assert sum("Route autosave failed: disk full" in event for event in c.events) == 1
    monkeypatch.setattr(c.route_store, "save", save)
    c.publish_route()
    assert len(calls) == 2 and RouteStore(settings.path).load().name == "Changed"


def test_invalid_recovery_is_reported_without_breaking_controller(settings):
    path = RouteStore(settings.path).path
    path.parent.mkdir(parents=True)
    path.write_text('{"broken": true}', encoding="utf8")
    c = Controller(settings)
    assert c.route.movements == [] and c.recorder.route is c.route
    assert any("Route recovery failed" in event for event in c.events)


def test_settings_save_failure_restores_live_references_before_side_effects(settings, monkeypatch):
    c = Controller(settings)
    previous = settings.to_dict()
    live_calibration = settings.cal
    old_speed, old_dpc = c.speed, c.odo.deg_per_cm

    def fail():
        raise OSError("disk full")

    monkeypatch.setattr(settings, "save", fail)
    with pytest.raises(OSError, match="disk full"):
        c.save_settings({"calibration": {"DEG_PER_CM": 30}, "driving": {"default_speed": 30}})
    assert settings.to_dict() == previous and settings.cal is live_calibration
    assert c.speed == old_speed and c.odo.deg_per_cm == old_dpc
    assert c._configure_task is None
    assert not any("Setting changed" in event for event in c.events)


def begin_memory_recording(c):
    c._on_telemetry(P.Telemetry(0, 0, 0, 0, 0, 0, 0, 0, 0, 0))
    c.recorder.start(c._last_sample)
    c.recording = True


async def test_arc_ratio_transition_records_and_publishes_without_waiting_for_next_sample(settings):
    c = memory_controller(settings)
    begin_memory_recording(c)
    published = []
    c.listeners.append(published.append)
    try:
        c.set_keys(["w", "a"])
        await c._drive_task
        c._on_telemetry(P.Telemetry(1, 100, -100, 250, 100, 1, 110, 275, 0, 0))
        rev = c.route.rev
        published.clear()
        c.set_arc_ratio(.7)
        await c._drive_task
        assert c.route.rev > rev
        assert c.route.movements[0].type == "arc_fwd_left"
        assert c.recorder._open.signature == (192, 275)
        assert any(message["type"] == "route" for message in published)
        assert any(message["type"] == "status" for message in published)
    finally:
        await c.disconnect()


async def test_attachment_reversal_reaches_recorder_as_two_signed_movements(settings):
    c = memory_controller(settings)
    begin_memory_recording(c)
    try:
        c.set_keys(["e"])
        await c._drive_task
        c._on_telemetry(P.Telemetry(1, 100, 0, 0, 0, 0, 0, 0, 50, 0))
        c.set_keys(["q"])
        await c._drive_task
        assert c.recorder._att[0].signed_command == -400
        assert c.route.movements[0].encoder["att_delta"] == 50
        c._on_telemetry(P.Telemetry(2, 200, 0, 0, 0, 0, 0, 0, 10, 0))
        c.stop_recording()
        assert [m.encoder["att_delta"] for m in c.route.movements] == [50, -40]
    finally:
        await c.disconnect()


def test_insert_and_rename_follow_planned_route_history(settings):
    c = Controller(settings)
    c.route.add(Movement(type="pivot_right", target_heading=90, end_heading=35, speed=25))
    c.route.add(Movement(type="attachment", port="C", position=100, end_heading=12, speed=40))
    c.route_op("insert", index=2, kind="forward")
    assert c.route.movements[-1].start_heading == c.route.movements[-1].target_heading == 90
    original_name = c.route.name
    c.route_op("rename", name="Renamed route")
    c.route_op("undo")
    assert c.route.name == original_name


def test_calibration_rebases_route_history_through_controller(settings):
    c = Controller(settings)
    c.route.add(Movement(type="forward", distance_cm=10, speed=25,
                         encoder={"left_delta": -189.5, "right_delta": 189.5}))
    c.route_op("duplicate", index=0)
    c.save_settings({"calibration": {"DEG_PER_CM": 20}})
    assert [m.distance_cm for m in c.route.movements] == [9.5, 9.5]
    c.route_op("undo")
    assert len(c.route.movements) == 1 and c.route.movements[0].distance_cm == 9.5
    assert not c._continuity and c.route.planned_end_xy is None


def test_route_import_generation_failure_leaves_existing_route_and_recorder(settings, monkeypatch):
    import app.controller as module
    c = Controller(settings)
    original_route, original_recorder = c.route, c.recorder
    c._continuity = True
    candidate = Route("Rejected candidate")
    candidate.add(Movement(type="forward", distance_cm=10, speed=25))
    generate = module.generate_route_code

    def reject(route, config):
        if route.name == candidate.name:
            raise ValueError("candidate cannot be generated")
        return generate(route, config)

    monkeypatch.setattr(module, "generate_route_code", reject)
    with pytest.raises(ValueError, match="cannot be generated"):
        c.load_route_json(candidate.to_json())
    assert c.route is original_route and c.recorder is original_recorder and c._continuity


async def test_continuation_uses_planned_heading_and_reliable_endpoint(settings):
    c = memory_controller(settings)
    c.route.add(Movement(type="pivot_right", target_heading=90, end_heading=35, speed=25,
                         start_xy=[12, 34], end_xy=[12, 34]))
    c.route.add(Movement(type="attachment", port="C", position=100, end_heading=12, speed=40,
                         start_xy=[12, 34], end_xy=[12, 34]))

    async def reset():
        return True

    async def telemetry():
        sample = P.Telemetry(1, 100, 0, 0, 0, 0, 0, 0, 100, 0)
        c.robot.telemetry = sample
        c._on_telemetry(sample)
        return sample

    c.robot.reset_gyro, c.robot.request_telemetry = reset, telemetry
    try:
        await c.start_recording()
        assert c.recording and c.odo.heading == 90 and [c.odo.x, c.odo.y] == [12, 34]
    finally:
        await c.disconnect()


async def test_continuation_rejects_unreliable_edited_geometry(settings):
    c = memory_controller(settings)
    c.route.add(Movement(type="forward", distance_cm=10, speed=25, pose_valid=False))
    try:
        with pytest.raises(ValueError, match="no reliable end position"):
            await c.start_recording()
        assert not c.recording and c.busy == ""
        assert c.robot.commands == [("S",)]
    finally:
        await c.disconnect()


async def test_finish_recording_uses_fresh_final_sample_after_confirmed_stop(settings):
    c = memory_controller(settings)
    begin_memory_recording(c)
    robot = c.robot
    sequence = 1

    async def telemetry():
        nonlocal sequence
        sequence += 1
        assert robot.commands[-1] == ("S",)
        sample = P.Telemetry(sequence, sequence * 100, -150, 150, 0, 0, 0, 0, 0, 0)
        c._on_telemetry(sample)
        return sample

    robot.request_telemetry = telemetry
    try:
        c.set_keys(["w"])
        await c._drive_task
        c._on_telemetry(P.Telemetry(1, 100, -100, 100, 0, 1, 275, 275, 0, 0))
        await c.finish_recording()
        assert not c.recording and not c.keys and c.busy == ""
        assert len(c.route.movements) == 1
        assert c.route.movements[0].encoder["left_delta"] == -150
        assert c.route.movements[0].distance_cm == round(150 / settings.cal["DEG_PER_CM"], 1)
    finally:
        await c.disconnect()


async def test_receiver_restart_discards_old_encoder_baseline(settings):
    c = memory_controller(settings)
    c.mode = "real"
    c._on_telemetry(P.Telemetry(1, 100, -900, 900, 0, 1, 275, 275, 0, 0))
    c._on_telemetry(P.Telemetry(2, 200, -1000, 1000, 0, 1, 275, 275, 0, 0))
    position = (c.odo.x, c.odo.y)

    async def restarted():
        c._on_telemetry(P.Telemetry(0, 0, 0, 0, 0, 0, 0, 0, 0, 0))

    c.robot.restart_receiver = restarted
    try:
        await c.restart_receiver()
        assert (c.odo.x, c.odo.y) == position and c.odo.wheel_signs == [-1, 1]
        assert c.odo._last.pos_left == 0 and not c._continuity
    finally:
        await c.disconnect()
