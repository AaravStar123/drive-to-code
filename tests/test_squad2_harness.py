"""Robot Link: honest test doubles (BUG_REPORT B050, B093)."""
import asyncio
import time

import pytest

from app.robot_connection import RealRobot
from hub import protocol as P
from tests.fake_hub import FakeHubTransport
from tests.virtual_hub import VirtualHub


async def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(0.02)
    return False


def test_b050_time_zero_configuration_is_applied_not_dropped(settings):
    hub = VirtualHub(settings)
    hub.config(0.0, max_dps=110)
    hub.at(0.2, P.cmd_drive(99, 400, 400, 800))
    hub.run(0.4)
    assert hub.acked(1, "C")
    assert hub.telemetry()[-1][1].left_dps == 110


def test_b050_unacknowledged_configuration_fails_loudly(settings):
    hub = VirtualHub(settings)
    hub.config(5.0, max_dps=110)   # after the run ends: never applied
    with pytest.raises(AssertionError, match="never acknowledged"):
        hub.run(0.3)


async def test_b093_program_that_returns_ends_and_notifies(settings):
    fake = FakeHubTransport(asyncio.get_running_loop())
    robot = RealRobot(settings, fake)
    events = []
    robot.on_event = events.append
    await robot.connect()
    try:
        await robot.run_program(b"x = 1\n", 18)
        assert await wait_for(lambda: fake.running is None)
        assert await wait_for(lambda: "Hub program stopped" in events)
        # A finished program does not block the next upload.
        await robot.hub.upload(b"y = 2\n", 17)
        assert fake.slots[17] == b"y = 2\n"
    finally:
        await robot.close()
        fake.power_off()


async def test_b093_radio_loss_does_not_kill_the_hub_program(settings):
    fake = FakeHubTransport(asyncio.get_running_loop())
    robot = RealRobot(settings, fake)
    lost = []
    robot.on_disconnect = lambda: lost.append(True)
    await robot.connect()
    try:
        await robot.drive(300, 300, 800)
        fake.drop_radio()
        assert await wait_for(lambda: lost == [True])
        assert not robot.connected
        program = fake.running
        assert program is not None   # the receiver is still running on the hub ...
        # ... and its own watchdog stops the motors without the app.
        assert await wait_for(lambda: any(b"E watchdog" in m for m in program["rt"].tunnel.sent), 3.0)
    finally:
        await robot.close()
        fake.power_off()
