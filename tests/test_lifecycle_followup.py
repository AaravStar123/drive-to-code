# Python 3.11+; tests/test_lifecycle_followup.py; offline controller lifecycle barriers.
import asyncio
from unittest.mock import AsyncMock

import pytest

from app.controller import Controller
from app.recorder import Sample
from app.robot_connection import HubError, RealRobot
from tests.fake_hub import FakeHubTransport


class LifecycleRobot:
    def __init__(self):
        self.connected = True
        self.receiver_active = True
        self.stop_entered = asyncio.Event()
        self.stop_release = asyncio.Event()
        self.stop_confirmed = True
        self.stop_cancelled = False
        self.stop_count = 0
        self.configure = AsyncMock(return_value=True)
        self.heartbeat = AsyncMock()
        self.request_telemetry = AsyncMock()
        self.reset_gyro = AsyncMock(return_value=True)

    def telemetry_age(self):
        return 0.0

    async def stop(self, wait=True):
        self.stop_count += 1
        self.stop_entered.set()
        try:
            await self.stop_release.wait()
        except asyncio.CancelledError:
            self.stop_cancelled = True
            raise
        return self.stop_confirmed

    async def close(self):
        self.connected = False


def lifecycle_controller(settings):
    controller = Controller(settings)
    controller.robot = LifecycleRobot()
    controller.status, controller.mode = "connected", "sim"
    controller.loop = asyncio.get_running_loop()
    return controller


def recording_operation(controller, operation):
    if operation == "finish_recording":
        controller.recorder.start(Sample(0, 0, 0, 0, 0, 0, (0, 0)))
        controller.recording = True
    return asyncio.create_task(getattr(controller, operation)())


@pytest.mark.parametrize("operation", ["start_recording", "finish_recording"])
@pytest.mark.parametrize("confirmed", [True, False])
async def test_recording_cancellation_preserves_stop_and_admission(settings, operation, confirmed):
    controller = lifecycle_controller(settings)
    robot = controller.robot
    robot.stop_confirmed = confirmed
    statuses = []
    controller.listeners.append(lambda message: statuses.append(message) if message["type"] == "status" else None)
    task = recording_operation(controller, operation)
    try:
        await asyncio.wait_for(robot.stop_entered.wait(), 1)
        writer = controller._drive_task
        # Match websocket cancellation plus its coalesced replacement STOP.
        task.cancel()
        controller.stop_now("")
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not writer.done() and not robot.stop_cancelled
        assert not task.done() and controller.busy and not controller.controls_enabled
        assert statuses and not any(status["controls"] for status in statuses)
        controller.set_keys(["w"])
        assert not controller.keys

        robot.stop_release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        assert robot.stop_count == 2 and not robot.stop_cancelled
        assert not writer.cancelled() and not controller.recording and not controller.busy
        assert controller.controls_enabled is confirmed
        assert controller._control_fault is not confirmed
        robot.reset_gyro.assert_not_awaited()
        robot.request_telemetry.assert_not_awaited()
    finally:
        robot.stop_release.set()
        await asyncio.gather(task, return_exceptions=True)
        await controller.disconnect()


@pytest.mark.parametrize("operation", ["start_recording", "finish_recording"])
async def test_independently_cancelled_stop_never_enables_controls(settings, operation):
    controller = lifecycle_controller(settings)
    robot = controller.robot
    task = recording_operation(controller, operation)
    try:
        await asyncio.wait_for(robot.stop_entered.wait(), 1)
        controller._drive_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        assert controller._control_fault and not controller.controls_enabled
        assert controller.status == "link_lost" and not controller.recording
    finally:
        robot.stop_release.set()
        await asyncio.gather(task, return_exceptions=True)
        await controller.disconnect()


@pytest.mark.parametrize("busy,active", [("running route from slot 18", True), ("", False),
                                         ("running route from slot 18", False)])
async def test_saved_configuration_waits_for_receiver_admission(settings, busy, active):
    controller = lifecycle_controller(settings)
    robot = controller.robot
    controller.mode, controller.busy, robot.receiver_active = "real", busy, active
    try:
        controller.save_settings({"hub": {"watchdog_ms": 700}})
        await controller._drive_task
        robot.configure.assert_not_awaited()
        assert controller._configure_task is None and robot.stop_count == 0
        assert controller._configure_pending and settings.section("hub")["watchdog_ms"] == 700

        # Returning receiver ownership resumes deferred configuration on the tick loop.
        controller.busy, robot.receiver_active = "", True
        configured = asyncio.Event()

        async def configure(*args):
            configured.set()
            return True

        robot.configure.side_effect = configure
        controller._tick_task = asyncio.create_task(controller._tick_loop())
        await asyncio.wait_for(configured.wait(), 1)
        await controller._configure_task
        robot.configure.assert_awaited_once_with(settings.pct_to_dps(settings.cal["MAX_DRIVE_PCT"]), 700, 50)
        assert not controller._configure_pending and not controller._control_fault
        assert robot.stop_count == 0
    finally:
        await controller.disconnect()


async def test_queued_configuration_rechecks_receiver_ownership(settings):
    controller = lifecycle_controller(settings)
    try:
        controller.save_settings({})
        controller.busy = "running route from slot 18"
        controller.robot.receiver_active = False
        await controller._configure_task
        await controller._drive_task
        controller.robot.configure.assert_not_awaited()
        assert controller._configure_pending and controller.robot.stop_count == 0
    finally:
        await controller.disconnect()


@pytest.mark.parametrize("error", [False, True])
async def test_old_configuration_failure_cannot_stop_autonomous_program(settings, error):
    controller = lifecycle_controller(settings)
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed_configuration(*args):
        entered.set()
        await release.wait()
        if error:
            raise HubError("receiver no longer running")
        return False

    controller.robot.configure.side_effect = delayed_configuration
    try:
        controller.save_settings({"hub": {"watchdog_ms": 700}})
        await asyncio.wait_for(entered.wait(), 1)
        controller._invalidate_motion()
        controller.busy = "running route from slot 18"
        controller.robot.receiver_active = False
        release.set()
        await controller._configure_task
        await controller._drive_task
        assert controller.status == "connected" and not controller._control_fault
        assert controller.busy == "running route from slot 18" and controller.robot.stop_count == 0
        assert controller._configure_pending
    finally:
        release.set()
        await controller.disconnect()


async def test_deferred_settings_reach_restarted_real_receiver_offline(settings):
    robot = RealRobot(settings, FakeHubTransport(asyncio.get_running_loop()))
    controller = Controller(settings)
    controller.robot, controller.mode, controller.status = robot, "real", "connected"
    controller.loop = asyncio.get_running_loop()
    try:
        await robot.connect()
        await robot.run_program(b"import time\ntime.sleep_ms(5000)\n", 18)
        controller.busy = "running route from slot 18"
        robot.configure = AsyncMock(wraps=robot.configure)
        controller.save_settings({"hub": {"watchdog_ms": 700}})
        await controller._drive_task
        robot.configure.assert_not_awaited()
        assert robot.hub.t.running is not None and not controller._control_fault
        await controller.restart_receiver()
        robot.configure.assert_awaited_once_with(settings.pct_to_dps(settings.cal["MAX_DRIVE_PCT"]), 700, 50)
        assert controller.controls_enabled
    finally:
        await controller.disconnect()


@pytest.mark.parametrize("expected_name", [None, "AURA"])
async def test_connect_passes_expected_name_before_real_robot_connect(settings, monkeypatch, expected_name):
    import app.controller as module

    robot = LifecycleRobot()
    observed = []

    async def connect(progress):
        observed.append(robot.expected_hub_name)

    robot.connect = connect
    monkeypatch.setattr(module, "BleTransport", lambda address: object())
    monkeypatch.setattr(module, "RealRobot", lambda settings, transport: robot)
    controller = Controller(settings)
    try:
        await controller.connect("real", "offline-address", expected_hub_name=expected_name)
        assert observed == [expected_name] and controller.robot is robot
        assert controller.status == "connected"
    finally:
        await controller.disconnect()
