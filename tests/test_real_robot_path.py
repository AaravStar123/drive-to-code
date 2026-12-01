"""The REAL-robot code path (RealRobot + HubConnection) against a protocol-level fake hub.

This covers framing, packet splitting, upload with CRC, start, tunnel and the
receiver. It does NOT cover the Bluetooth radio or the real LEGO firmware.
"""
import asyncio
import time

from app.controller import Controller
from app.robot_connection import RealRobot, receiver_source
from tests.fake_hub import FakeHubTransport


async def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(0.02)
    return False


async def test_connect_uploads_and_starts_receiver(settings):
    loop = asyncio.get_running_loop()
    fake = FakeHubTransport(loop)
    robot = RealRobot(settings, fake)
    events = []
    robot.on_event = events.append
    await robot.connect(progress=events.append)
    try:
        assert robot.hub_name == "Test Hub"
        assert fake.slots[19] == receiver_source(settings)        # uploaded intact (CRC checked)
        assert fake.running is not None
        assert all(len(p) <= 20 for p in fake.raw_writes)          # honoured max packet size
        assert await wait_for(lambda: robot.telemetry is not None)
        await robot.drive(300, 300, 800)
        assert await wait_for(lambda: robot.telemetry.left_dps == 300)
        await robot.stop(wait=True)
        assert await wait_for(lambda: robot.telemetry.left_dps == 0)
        assert any("Receiver running" in e for e in events)
    finally:
        await robot.close()


async def test_controller_with_fake_real_hub(settings, monkeypatch):
    import app.controller as ctl_mod
    loop = asyncio.get_running_loop()
    fake = FakeHubTransport(loop)
    monkeypatch.setattr(ctl_mod, "BleTransport", lambda address: fake)
    c = Controller(settings)
    await c.connect("real", "AA:BB:CC:DD:EE:FF")
    try:
        assert c.status == "connected" and c.mode == "real"
        await c.start_recording()
        c.set_keys(["w"])
        end = time.monotonic() + 0.8
        while time.monotonic() < end:
            await asyncio.sleep(0.05)
            c.keepalive()
        c.set_keys([])
        await asyncio.sleep(0.7)
        c.stop_recording()
        assert [m.type for m in c.route.movements] == ["forward"]
        assert c.route.movements[0].distance_cm > 3
    finally:
        await c.disconnect()
    assert fake.running is None or fake.running["physics"].target == [0.0, 0.0]


async def test_bluetooth_drop_stops_robot_via_hub_watchdog(settings):
    loop = asyncio.get_running_loop()
    fake = FakeHubTransport(loop)
    robot = RealRobot(settings, fake)
    await robot.connect()
    await robot.drive(300, 300, 800)
    assert await wait_for(lambda: robot.telemetry and robot.telemetry.left_dps == 300)
    ph = fake.running["physics"]
    # the radio link dies: nothing more reaches the hub
    fake.write = lambda data: asyncio.sleep(0)
    await asyncio.sleep(0.9)
    assert ph.target == [0.0, 0.0]                               # hub stopped by itself
    fake.write = FakeHubTransport.write.__get__(fake)
    await robot.close()


async def test_run_on_robot_uploads_to_run_slot(settings):
    loop = asyncio.get_running_loop()
    fake = FakeHubTransport(loop)
    robot = RealRobot(settings, fake)
    await robot.connect()
    program = b"import time\ntime.sleep_ms(100)\n"
    await robot.run_program(program, 18)
    assert fake.slots[18] == program
    assert fake.slots[19] == receiver_source(settings)            # receiver slot kept
    await robot.close()
