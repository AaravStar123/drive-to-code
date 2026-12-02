# Python 3.11+; tests/test_release_diagnostics.py; in-memory controller/diagnostics regressions.
import asyncio
import copy

import pytest

from app import controller as controller_module
from app.diagnostics import zero_motor
from app.robot_connection import HubError
from app.settings import DEFAULTS, Settings
from hub.protocol import NO_MOTOR, Telemetry


class DiagnosticsRobot:
    def __init__(self, blocked_phase=None):
        self.connected = True
        self.receiver_active = True
        self.is_simulated = True
        self.battery = 80
        self.telemetry = Telemetry(1, 0, -10, 10, 0, 0, 0, 0, 25, 50)
        self.age = 0.01
        self.commands = []
        self.blocked_phase = blocked_phase
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.reset_index = None
        self.refreshed_reading = 0
        self.refreshed_age = 0.01
        self.stop_confirmed = True
        self.reset_confirmed = True

    def telemetry_age(self):
        return self.age

    async def pause(self, phase):
        if phase == self.blocked_phase:
            self.entered.set()
            await self.release.wait()

    async def connect(self, progress):
        self.connected = True

    async def close(self):
        self.connected = False

    async def stop(self, wait=False):
        self.commands.append(("stop", wait))
        await self.pause("stop")
        return self.stop_confirmed

    async def reset_attachment(self, index):
        self.commands.append(("reset", index))
        self.reset_index = index
        await self.pause("reset")
        return self.reset_confirmed

    async def request_telemetry(self):
        self.commands.append(("telemetry",))
        await self.pause("telemetry")
        if self.reset_index is not None:
            setattr(self.telemetry, f"att{self.reset_index + 1}", self.refreshed_reading)
        self.age = self.refreshed_age
        return self.telemetry

    async def attachment(self, index, speed):
        self.commands.append(("attachment", index, speed))

    async def drive(self, left, right, accel):
        self.commands.append(("drive", left, right))

    async def heartbeat(self):
        self.commands.append(("heartbeat",))


@pytest.fixture
async def controller(monkeypatch):
    settings = object.__new__(Settings)
    settings.data = copy.deepcopy(DEFAULTS)
    settings.section("driving")["link_timeout_ms"] = 500
    monkeypatch.setattr(controller_module.Controller, "_recover_route", lambda self: None)
    result = controller_module.Controller(settings)
    result.autosave_enabled = False
    result.robot = DiagnosticsRobot()
    result.status, result.mode = "connected", "sim"
    result.loop = asyncio.get_running_loop()
    yield result
    if result.robot is not None:
        result.robot.release.set()
    await result.disconnect()


async def wait_for_phase(robot, operation):
    waiter = asyncio.create_task(robot.entered.wait())
    try:
        completed, _ = await asyncio.wait((waiter, operation), timeout=1,
                                          return_when=asyncio.FIRST_COMPLETED)
        if operation in completed:
            await operation
            pytest.fail(f"Zeroing finished before the {robot.blocked_phase} barrier")
        assert waiter in completed, f"Zeroing did not reach the {robot.blocked_phase} barrier"
    finally:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("phase", ["stop", "reset", "telemetry"])
async def test_individual_zero_owns_controls_through_stop_reset_and_refresh(controller, index, phase):
    robot = controller.robot
    robot.blocked_phase = phase
    untouched = robot.telemetry.att2 if index == 0 else robot.telemetry.att1
    task = asyncio.create_task(zero_motor(controller, index))
    try:
        await wait_for_phase(robot, task)
        assert controller.busy and not controller.controls_enabled
        controller.set_keys(["w", "e", "x"])
        await asyncio.sleep(0)
        assert not controller.keys
        assert not any(command[0] in ("drive", "attachment") for command in robot.commands)
        before = list(robot.commands)
        with pytest.raises(ValueError, match="Release controls"):
            await zero_motor(controller, 1 - index)
        assert robot.commands == before

        robot.release.set()
        await asyncio.wait_for(task, 1)
        assert robot.commands == [("stop", True), ("reset", index), ("telemetry",)]
        assert getattr(robot.telemetry, f"att{index + 1}") == 0
        assert getattr(robot.telemetry, f"att{2 - index}") == untouched
        assert not controller.busy and controller.controls_enabled
        assert any(f"Attachment {index + 1}: current encoder position set to zero." in event
                   for event in controller.events)
    finally:
        robot.release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("phase", ["reset", "telemetry"])
async def test_reconnected_zero_keeps_ownership_when_old_zero_finishes(controller, monkeypatch, phase):
    original = controller.robot
    original.blocked_phase = phase
    replacement = DiagnosticsRobot("reset")
    monkeypatch.setattr(controller_module, "SimulatedRobot", lambda settings: replacement)
    old_task = asyncio.create_task(zero_motor(controller, 0))
    new_task = None
    try:
        await wait_for_phase(original, old_task)
        await controller.disconnect()
        await controller.connect("sim")
        assert controller.robot is replacement and controller.status == "connected"
        new_task = asyncio.create_task(zero_motor(controller, 1))
        await wait_for_phase(replacement, new_task)
        owned_busy = controller.busy
        assert owned_busy and not controller.controls_enabled

        original.release.set()
        with pytest.raises(ValueError, match="connection changed") as interrupted:
            await asyncio.wait_for(old_task, 1)
        if phase == "telemetry":
            assert isinstance(interrupted.value.__cause__, HubError)
            assert "receiver epoch change" in str(interrupted.value.__cause__)
        assert controller.robot is replacement and controller.status == "connected"
        assert controller.busy == owned_busy and not controller.controls_enabled
        assert not any("Attachment 1: current encoder position set to zero." in event
                       for event in controller.events)
        if phase == "reset":
            assert ("telemetry",) not in original.commands
        assert [command for command in replacement.commands if command[0] == "reset"] == [("reset", 1)]

        replacement.release.set()
        await asyncio.wait_for(new_task, 1)
        assert replacement.telemetry.att1 == 25 and replacement.telemetry.att2 == 0
        assert not controller.busy and controller.controls_enabled
    finally:
        original.release.set()
        replacement.release.set()
        await asyncio.gather(old_task, *([new_task] if new_task is not None else []), return_exceptions=True)


@pytest.mark.parametrize("reading,age", [(NO_MOTOR, 0.01), (None, 0.01), (25, 1)])
async def test_missing_unknown_or_stale_reading_prevents_canonical_zero(controller, reading, age):
    robot = controller.robot
    robot.telemetry.att1, robot.age = reading, age
    with pytest.raises(ValueError, match="fresh, present motor"):
        await zero_motor(controller, 0)
    assert not robot.commands


@pytest.mark.parametrize("reading,age", [(NO_MOTOR, 0.01), (None, 0.01), (0, 1), (25, 0.01)])
async def test_canonical_zero_still_requires_present_fresh_zero_confirmation(controller, reading, age):
    robot = controller.robot
    robot.refreshed_reading, robot.refreshed_age = reading, age
    with pytest.raises(ValueError):
        await zero_motor(controller, 0)
    assert robot.commands == [("stop", True), ("reset", 0), ("telemetry",)]
    assert not any("current encoder position set to zero" in event for event in controller.events)


@pytest.mark.parametrize("phase", ["stop", "reset"])
async def test_unconfirmed_canonical_actuation_never_reports_diagnostic_success(controller, phase):
    robot = controller.robot
    setattr(robot, f"{phase}_confirmed", False)
    with pytest.raises(ValueError):
        await zero_motor(controller, 0)
    assert ("telemetry",) not in robot.commands
    if phase == "stop":
        assert not any(command[0] == "reset" for command in robot.commands)
    assert not any("current encoder position set to zero" in event for event in controller.events)
