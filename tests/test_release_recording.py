# Python 3.11+; tests/test_release_recording.py; offline receiver/recording regressions.
"""Release resolutions: prepush 15/16/25/26 and diagnostic single-motor zero.

Acquisition ordering uses wrapped hub ticks and applied-command sequences;
only an explicit receiver epoch permits backwards counters. Controller-owned
snapshots revalidate wire waiters, and rejected frames restore the client cache.
Physical calibration assumes no wheel slip/external push and correctly mapped
ports. Unknown mounting requires measured rest plus an observable startup;
unmeasured position is flagged invalid rather than inferred from reverse keys.
Simulator shaft signs include receiver inversion before integration. Bulk and
single-attachment zero share the recording STOP cancellation/admission barrier.

Prepush 17/19 integration: controller edits generate against a deep-copied
candidate before commit/autosave, retaining live Route/Recorder bindings.
Changes to either DEG_PER_CM or decimal precision rebase route history; failed
calibration preflight or settings persistence leaves live route state intact.
"""
import asyncio

import pytest

from app.controller import Controller
from app.recorder import HUB_TICKS_PERIOD, Odometry, Sample, build_movement
from app.robot_connection import HubError, ReceiverClient
from app.route_model import Movement
from app.settings import Settings
from hub.protocol import NO_MOTOR, Telemetry
from tests.virtual_hub import VirtualHub


@pytest.fixture
def settings(tmp_path):
    return Settings(tmp_path / "config.json")


def wire(sample):
    return (f"T {sample.seq} {sample.hub_ms} {sample.pos_left} {sample.pos_right} "
            f"{sample.yaw_raw} {sample.state} {sample.left_dps} {sample.right_dps} "
            f"{sample.att1} {sample.att2}\n").encode()


def telemetry(seq, ms, left=0, right=0, commands=(0, 0), att=(0, 0)):
    return Telemetry(seq, ms, left, right, 0, int(any(commands)), *commands, *att)


class OfflineReceiver(ReceiverClient):
    def __init__(self):
        super().__init__()
        self.connected = self.receiver_active = True
        self.calls = []
        self.stop_entered = asyncio.Event()
        self.stop_release = asyncio.Event()
        self.stop_release.set()
        self.stop_confirmed = True
        self.stop_cancelled = False
        self.snapshot_att = (0, 0)
        self.next_frame = None
        self.hub_ms = 100

    async def stop(self, wait=True):
        self._next()
        self.calls.append(("S",))
        self.stop_entered.set()
        try:
            await self.stop_release.wait()
        except asyncio.CancelledError:
            self.stop_cancelled = True
            raise
        return self.stop_confirmed

    async def reset_attachments(self):
        self._next()
        self.calls.append(("Y",))
        return True

    async def reset_attachment(self, index):
        self._next()
        self.calls.append(("Y", index))
        return True

    async def _send_text(self, text):
        command, seq = text.split()
        self.calls.append((command,))
        assert command == "G"
        self.hub_ms += 50
        self.feed(wire(self.next_frame or telemetry(int(seq), self.hub_ms, att=self.snapshot_att)))

    async def close(self):
        self.connected = False


def controller_with_receiver(settings):
    controller = Controller(settings)
    controller.autosave_enabled = False
    robot = OfflineReceiver()
    controller.robot, controller.mode, controller.status = robot, "sim", "connected"
    controller._reset_odometry_tracking()
    robot.on_telemetry = controller._on_telemetry
    robot.on_event = controller._on_receiver_event
    robot.feed(wire(telemetry(0, 100)))
    return controller, robot


def test_wire_stale_and_duplicate_samples_cannot_regress_recording_or_cache(settings):
    controller, robot = controller_with_receiver(settings)
    controller.recorder.start(controller._last_sample)
    controller.recording = True
    controller.recorder.on_command("forward", 25, controller._last_sample.t,
                                   boundary=controller._last_sample)
    robot.feed(wire(telemetry(1, 300, -200, 200, commands=(100, 100))))
    accepted, received = robot.telemetry, robot.last_telemetry
    pose = controller.odo.x, controller.odo.y, controller.odo.distance_cm
    boundary = controller._last_sample
    robot.feed(wire(telemetry(1, 200, -100, 100, commands=(100, 100))))
    robot.feed(wire(accepted))
    assert robot.telemetry is accepted and robot.last_telemetry == received
    assert controller._last_sample is boundary
    assert (controller.odo.x, controller.odo.y, controller.odo.distance_cm) == pose
    controller.stop_recording(boundary=boundary)
    assert controller.route.movements[0].encoder["left_delta"] == -200
    assert (boundary.hub_seq, boundary.hub_ms) == (1, 300)


def test_wire_order_wraps_ticks_and_command_sequences_without_repeating_frames(settings):
    controller, robot = controller_with_receiver(settings)
    controller._reset_odometry_tracking()
    robot.feed(wire(telemetry(99999, HUB_TICKS_PERIOD - 20)))
    robot.feed(wire(telemetry(0, 10, -10, 10)))
    robot.feed(wire(telemetry(0, 20, -20, 20)))  # Same command, later acquisition.
    robot.feed(wire(telemetry(1, 20, -20, 20, att=(90, 0))))  # Same tick, newer command.
    current = controller._last_sample
    for stale in (telemetry(99999, HUB_TICKS_PERIOD - 1), telemetry(0, 10),
                  telemetry(0, 21), telemetry(1, 20, 900, 900)):
        robot.feed(wire(stale))
        assert controller._last_sample is current
    assert current.pos_left == -20 and current.att == (90, 0)


def test_ready_establishes_new_counter_epoch_without_position_jump(settings):
    controller, robot = controller_with_receiver(settings)
    robot.feed(wire(telemetry(40, 900, -100, 100)))
    position = controller.odo.x, controller.odo.y
    robot.feed(wire(telemetry(0, 1)))
    assert controller._last_sample.hub_ms == 900
    robot.feed(b"READY 2 500 440\n")
    robot.feed(wire(telemetry(0, 1)))
    assert controller._last_sample.hub_ms == 1
    assert (controller.odo.x, controller.odo.y) == position
    robot.feed(wire(telemetry(1, 51, -10, 10)))
    assert controller.odo.y > position[1]


async def test_snapshot_rejects_stale_resolved_wire_waiter(settings):
    controller, robot = controller_with_receiver(settings)
    robot.feed(wire(telemetry(3, 300, -200, 200)))
    robot.next_frame = telemetry(2, 200, -100, 100)
    before = controller._last_sample
    with pytest.raises(HubError, match="fresh telemetry"):
        await controller._request_snapshot(robot)
    assert controller._last_sample is before and robot.telemetry.hub_ms == 300
    assert not robot._telemetry_waiters


def test_duplicate_wire_samples_do_not_settle_released_attachment(settings):
    controller, robot = controller_with_receiver(settings)
    rec = controller.recorder
    rec.start(controller._last_sample)
    controller.recording = True
    rec.on_attachment(0, True, 40, controller._last_sample.t, signed_command=400)
    robot.feed(wire(telemetry(1, 150, att=(90, 0))))
    rec.on_attachment(0, False, 40, controller._last_sample.t)
    still = telemetry(2, 200, att=(90, 0))
    robot.feed(wire(still))
    robot.feed(wire(still))
    robot.feed(wire(telemetry(1, 150, att=(90, 0))))
    assert rec._att[0].still == 1 and not controller.route.movements
    robot.feed(wire(telemetry(2, 250, att=(90, 0))))
    assert 0 not in rec._att and controller.route.movements[0].position == 90


@pytest.mark.parametrize("left_inverted,right_inverted", [(False, False), (True, False),
                                                        (False, True), (True, True)])
def test_controller_odometry_matches_inverted_physical_mounts(settings, left_inverted, right_inverted):
    settings.section("field").update(start_x_cm=0, start_y_cm=0)
    settings.section("hub").update(left_inverted=left_inverted, right_inverted=right_inverted)
    settings.section("simulator").update(left_encoder_sign=1 if left_inverted else -1,
                                         right_encoder_sign=-1 if right_inverted else 1)
    controller, _ = controller_with_receiver(settings)
    # Exercise both initialization paths against the real receiver in virtual time.
    for fresh in (True, False):
        controller.odo = controller._new_odometry()
        if not fresh:
            controller._reset_odometry_tracking()
        hub = VirtualHub(settings)
        hub.config(.02)
        hub.hold(.1, .6, "forward", 200, 200, 20)
        hub.run(.9)
        for _, sample in hub.telemetry():
            controller.odo.update(sample)
        assert hub.physics.y > 3
        assert controller.odo.y == pytest.approx(hub.physics.y, abs=.06)
        assert controller.odo.wheel_signs == [-1, 1]


def test_mount_learning_waits_for_measured_rest_after_ambiguous_first_reversal():
    odo = Odometry(10)
    odo.update(telemetry(1, 0, commands=(100, 100)))
    odo.update(telemetry(2, 50, -10, 10, commands=(-100, -100)))
    odo.update(telemetry(2, 100, -20, 20, commands=(-100, -100)))
    assert odo.wheel_signs == [None, None] and not odo.position_valid
    assert odo.y == 0  # Unknown direction is not represented as measured travel.
    for ms in (150, 200, 250):
        odo.update(telemetry(3, ms, -20, 20))
    odo.update(telemetry(4, 300, -30, 30, commands=(100, 100)))
    assert odo.wheel_signs == [-1, 1] and odo.y == 1
    odo.update(telemetry(5, 350, -40, 40, commands=(-100, -100)))
    assert odo.y == 2  # Established mounting follows coast, not reverse command.
    odo.update(telemetry(5, 400, -30, 30, commands=(-100, -100)))
    assert odo.y == 1
    odo.reset_tracking()
    odo.update(telemetry(0, 0))
    assert odo.y == 1 and odo.wheel_signs == [-1, 1]


def test_multiple_unobserved_startup_commands_do_not_calibrate_mounting():
    odo = Odometry(10)
    for ms in (0, 50, 100):
        odo.update(telemetry(0, ms))
    odo.update(telemetry(2, 150, -10, 10, commands=(-100, -100)))
    assert odo.wheel_signs == [None, None] and not odo.position_valid


def test_unknown_mount_geometry_is_not_marked_as_measured_arc(settings):
    start = Sample(0, 0, 0, 0, 0, 0)
    end = Sample(1, -200, 100, 90, 0, 0, pose_valid=False)
    movement = build_movement("arc_fwd_right", 25, start, end, [start, end], settings)
    assert movement.encoder["left_delta"] == -200 and not movement.pose_valid


@pytest.mark.parametrize("index", [None, 0, 1])
@pytest.mark.parametrize("confirmed", [True, False])
async def test_zero_cancellation_preserves_stop_and_admission(settings, index, confirmed):
    controller, robot = controller_with_receiver(settings)
    controller.loop = asyncio.get_running_loop()
    robot.stop_release.clear()
    robot.stop_confirmed = confirmed
    task = asyncio.create_task(controller.zero_attachments(index=index))
    try:
        await asyncio.wait_for(robot.stop_entered.wait(), 1)
        writer = controller._drive_task
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0)
        assert not task.done() and not writer.done() and not robot.stop_cancelled
        assert controller.busy and not controller.controls_enabled
        controller.set_keys(["w", "e"])
        assert not controller.keys
        robot.stop_release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        assert robot.calls == [("S",)]
        assert controller.controls_enabled is confirmed
        assert controller._control_fault is not confirmed
    finally:
        robot.stop_release.set()
        await asyncio.gather(task, return_exceptions=True)
        await controller.disconnect()


async def test_zero_independent_stop_cancellation_latches_control_fault(settings):
    controller, robot = controller_with_receiver(settings)
    controller.loop = asyncio.get_running_loop()
    robot.stop_release.clear()
    task = asyncio.create_task(controller.zero_attachments(index=0))
    try:
        await asyncio.wait_for(robot.stop_entered.wait(), 1)
        controller._drive_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        assert controller._control_fault and controller.status == "link_lost"
        assert not controller.controls_enabled and robot.calls == [("S",)]
    finally:
        robot.stop_release.set()
        await asyncio.gather(task, return_exceptions=True)
        await controller.disconnect()


@pytest.mark.parametrize("index,att,error", [(0, (0, 123), None), (1, (123, 0), None),
                                           (None, (0, 0), None), (None, (NO_MOTOR, 0), None),
                                           (0, (NO_MOTOR, 0), "not present"),
                                           (1, (0, 7), "did not report zero"),
                                           (None, (7, 0), "did not report zero")])
async def test_zero_dispatch_and_measured_selected_position(settings, index, att, error):
    controller, robot = controller_with_receiver(settings)
    controller.loop = asyncio.get_running_loop()
    robot.snapshot_att = att
    try:
        if error:
            with pytest.raises(ValueError, match=error):
                await controller.zero_attachments(index=index)
            assert not any("set to 0 here" in event for event in controller.events)
        else:
            await controller.zero_attachments(index=index)
        assert robot.calls == [("S",), ("Y",) if index is None else ("Y", index), ("G",)]
        assert controller._last_sample.att == att and not controller.busy
    finally:
        await controller.disconnect()


@pytest.mark.parametrize("index", [False, True, -1, 2, 0.0, "0"])
async def test_invalid_attachment_index_has_no_side_effects(settings, index):
    controller, robot = controller_with_receiver(settings)
    before = controller._run_generation, controller._command_generation
    with pytest.raises(ValueError, match="index"):
        await controller.zero_attachments(index=index)
    assert (controller._run_generation, controller._command_generation) == before
    assert not controller.busy and not robot.calls and controller._drive_task is None


async def test_zero_rejects_stale_zero_snapshot(settings):
    controller, robot = controller_with_receiver(settings)
    controller.loop = asyncio.get_running_loop()
    robot.feed(wire(telemetry(0, 200, att=(90, 0))))
    robot.next_frame = telemetry(0, 100, att=(0, 0))
    try:
        with pytest.raises(HubError, match="fresh telemetry"):
            await controller.zero_attachments(index=0)
        assert controller._last_sample.att == (90, 0)
        assert not any("set to 0 here" in event for event in controller.events)
    finally:
        await controller.disconnect()


async def test_zero_rejects_receiver_epoch_change_during_snapshot(settings):
    controller, robot = controller_with_receiver(settings)
    controller.loop = asyncio.get_running_loop()
    original = robot._send_text

    async def changed_epoch(text):
        robot.feed(b"READY 2 500 440\n")
        await original(text)

    robot._send_text = changed_epoch
    try:
        with pytest.raises(HubError, match="epoch change"):
            await controller.zero_attachments(index=0)
        assert not any("set to 0 here" in event for event in controller.events)
    finally:
        await controller.disconnect()


async def test_unconfirmed_stop_cannot_zero_attachment(settings):
    controller, robot = controller_with_receiver(settings)
    controller.loop = asyncio.get_running_loop()
    robot.stop_confirmed = False
    try:
        with pytest.raises(ValueError, match="interrupted"):
            await controller.zero_attachments(index=1)
        assert controller._control_fault and not controller.controls_enabled
        assert robot.calls == [("S",)]
    finally:
        await controller.disconnect()


@pytest.mark.parametrize("phase", ["reset_attachment", "request_telemetry"])
async def test_zero_post_stop_cancellation_releases_gate_only_after_confirmed_stop(settings, phase):
    controller, robot = controller_with_receiver(settings)
    controller.loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), asyncio.Event()
    original = getattr(robot, phase)

    async def blocked(*args):
        entered.set()
        await release.wait()
        return await original(*args)

    setattr(robot, phase, blocked)
    task = asyncio.create_task(controller.zero_attachments(index=0))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert robot.stop_entered.is_set() and not controller.controls_enabled
        controller.set_keys(["e"])
        assert not controller.keys
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        assert not controller.busy and controller.controls_enabled
        assert not any("set to 0 here" in event for event in controller.events)
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await controller.disconnect()


def test_route_preflight_keeps_active_recorder_binding_and_failed_history(settings):
    controller, robot = controller_with_receiver(settings)
    controller.route.add(Movement(type="forward", distance_cm=10))
    controller.recorder.start(controller._last_sample)
    controller.recording = True
    controller.recorder.on_command("forward", 25, controller._last_sample.t)
    route, recorder, opened = controller.route, controller.recorder, controller.recorder._open
    controller.route_op("rename", name="Accepted edit while recording")
    before = route.to_json(), route.rev, list(route._undo), list(route._redo)
    with pytest.raises((ValueError, OverflowError)):
        controller.route_op("update", index=0, changes={"distance_cm": 1e308})
    assert (route.to_json(), route.rev, route._undo, route._redo) == before
    assert controller.route is route and controller.recorder is recorder
    assert recorder.route is route and recorder._open is opened
    robot.feed(wire(telemetry(1, 200, -100, 100, commands=(100, 100))))
    controller.stop_recording(boundary=controller._last_sample)
    assert controller.route.movements[-1].encoder["left_delta"] == -100
