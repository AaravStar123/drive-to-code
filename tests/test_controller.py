"""Controller safety logic with the live (real-time) simulator."""
import asyncio
import time

import pytest

from app.controller import Controller, clamp_speed, keys_to_attachments, keys_to_command


def test_key_combinations(settings):
    v = settings.pct_to_dps(25)          # 275 deg/s, same as gyroDrive's MAX_DEG * 25 / 100
    i = int(round(v * 0.4))
    pv = settings.pct_to_dps(15)         # pivots at turn_factor 0.6 -> 15 %
    assert v == 275
    assert keys_to_command(set(), 25, settings)[:3] == ("idle", 0, 0)
    assert keys_to_command({"w"}, 25, settings) == ("forward", v, v, 25)
    assert keys_to_command({"s"}, 25, settings) == ("reverse", -v, -v, 25)
    assert keys_to_command({"a"}, 25, settings) == ("pivot_left", -pv, pv, 15)
    assert keys_to_command({"d"}, 25, settings) == ("pivot_right", pv, -pv, 15)
    assert keys_to_command({"w", "a"}, 25, settings) == ("arc_fwd_left", i, v, 25)
    assert keys_to_command({"w", "d"}, 25, settings) == ("arc_fwd_right", v, i, 25)
    assert keys_to_command({"s", "a"}, 25, settings) == ("arc_rev_left", -i, -v, 25)
    assert keys_to_command({"s", "d"}, 25, settings) == ("arc_rev_right", -v, -i, 25)
    # conflicts cancel out
    assert keys_to_command({"w", "s"}, 25, settings)[0] == "idle"
    assert keys_to_command({"a", "d"}, 25, settings)[0] == "idle"
    assert keys_to_command({"w", "a", "d"}, 25, settings)[0] == "forward"
    # Shift = precision mode
    assert keys_to_command({"w", "shift"}, 25, settings)[3] == 10
    # arc sharpness
    settings.section("driving")["arc_inner_ratio"] = 0.0
    assert keys_to_command({"w", "a"}, 25, settings)[1:3] == (0, v)


def test_attachment_keys(settings):
    dps = int(1000 * 40 / 100)
    assert keys_to_attachments({"q"}, settings) == [-dps, 0]
    assert keys_to_attachments({"e", "x"}, settings) == [dps, dps]
    assert keys_to_attachments({"q", "e", "z"}, settings) == [0, -dps]     # Q+E cancel


def test_speed_limited_to_max_drive_pct(settings):
    assert clamp_speed(100, settings) == 100
    assert clamp_speed(101, settings) == 100
    assert clamp_speed(1, settings) == 5
    settings.cal["MAX_DRIVE_PCT"] = 30
    assert clamp_speed(35, settings) == 30


def test_disconnected_state_blocks_driving(settings):
    c = Controller(settings)
    assert c.status == "disconnected" and not c.controls_enabled
    c.set_keys(["w"])
    assert c.current_command()[:3] == ("idle", 0, 0)


async def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(0.02)
    return False


async def hold(c, keys, secs):
    c.set_keys(keys)
    end = time.monotonic() + secs
    while time.monotonic() < end:
        await asyncio.sleep(0.05)
        c.keepalive()
    c.set_keys([])
    await asyncio.sleep(0.6)


@pytest.fixture
async def sim(settings):
    c = Controller(settings)
    await c.connect("sim")
    assert c.status == "connected" and c.mode == "sim"
    yield c
    await c.disconnect()


async def test_simulator_drives_and_records(sim):
    await sim.start_recording()
    await hold(sim, ["w"], 1.0)
    await hold(sim, ["d"], 0.6)
    sim.stop_recording()
    kinds = [m.type for m in sim.route.movements]
    assert kinds == ["forward", "pivot_right"]
    assert sim.route.movements[0].distance_cm > 5
    assert sim.route.movements[1].target_heading > 20


async def test_estop_latches(sim):
    sim.set_keys(["w"])
    assert await wait_for(lambda: sim.robot.telemetry and sim.robot.telemetry.state == 1)
    sim.emergency_stop()
    assert await wait_for(lambda: sim.robot.telemetry.left_dps == 0)
    sim.set_keys(["w"])                              # keys ignored while latched
    await asyncio.sleep(0.3)
    assert sim.current_command()[:3] == ("idle", 0, 0)
    assert sim.robot.telemetry.left_dps == 0
    sim.clear_estop()
    sim.set_keys(["w"])
    assert await wait_for(lambda: sim.robot.telemetry.left_dps > 0)
    sim.set_keys([])


async def test_ui_watchdog_stops_robot_without_keepalive(sim):
    sim.set_keys(["w"])                               # then the browser goes silent
    assert await wait_for(lambda: sim.robot.telemetry and sim.robot.telemetry.left_dps > 0)
    assert await wait_for(lambda: sim.robot.telemetry.left_dps == 0, timeout=2.0)
    assert not sim.keys


async def test_focus_loss_stops(sim):
    sim.set_keys(["d"])
    assert await wait_for(lambda: sim.robot.telemetry and sim.robot.telemetry.left_dps > 0)
    sim.focus_lost()
    assert await wait_for(lambda: sim.robot.telemetry.left_dps == 0, timeout=1.0)


async def test_link_loss_disables_controls(sim):
    sim.set_keys(["w"])
    assert await wait_for(lambda: sim.robot.telemetry and sim.robot.telemetry.left_dps > 0)
    sim.robot.feed = lambda data: None                # pretend telemetry stops arriving
    assert await wait_for(lambda: sim.status == "link_lost", timeout=2.5)   # link_timeout_ms = 1200
    assert not sim.controls_enabled
    assert sim.current_command()[:3] == ("idle", 0, 0)


async def test_hub_watchdog_stops_if_app_goes_silent(sim):
    """If the laptop stops sending (crash, Bluetooth drop), the hub stops by itself."""
    sim.set_keys(["w"])
    assert await wait_for(lambda: sim.robot.telemetry and sim.robot.telemetry.left_dps > 0)
    sim._tick_task.cancel()                           # laptop side dies
    sim.loop = None
    assert await wait_for(lambda: sim.robot.telemetry.state == 2, timeout=1.5)
    assert sim.robot.telemetry.left_dps == 0


async def test_shutdown_stops_robot(settings):
    c = Controller(settings)
    await c.connect("sim")
    c.set_keys(["w"])
    assert await wait_for(lambda: c.robot.telemetry and c.robot.telemetry.left_dps > 0)
    robot = c.robot
    await c.shutdown()
    assert c.status == "disconnected" and c.robot is None
    assert robot.physics.target == [0.0, 0.0]


async def test_export_does_not_run_code(sim, monkeypatch):
    import app.preview_worker as worker
    called = []
    monkeypatch.setattr(worker, "simulate_program_isolated", lambda *a, **k: called.append(1))
    await sim.start_recording()
    await hold(sim, ["w"], 0.6)
    sim.stop_recording()
    res = sim.export_program()
    assert res["path"].endswith(".py") and "recorded_run()" in res["text"]
    assert called == []
    assert sim.robot.telemetry.state != 1                 # robot not driving
    import os
    os.remove(res["path"])


async def test_settings_change_recomputes_distance(sim):
    await sim.start_recording()
    await hold(sim, ["w"], 0.6)
    sim.stop_recording()
    m = sim.route.movements[0]
    deg = abs(m.encoder["left_delta"])
    changes = sim.save_settings({"calibration": {"DEG_PER_CM": 20}})
    assert changes == ["calibration.DEG_PER_CM: 18.95 -> 20.0"]
    assert sim.route.movements[0].distance_cm == round(deg / 20, 1)
    with pytest.raises(ValueError):
        sim.save_settings({"calibration": {"MAX_DRIVE_PCT": 500}})


async def test_releasing_a_combo_does_not_record_a_false_pivot(sim):
    await sim.start_recording()
    sim.set_keys(["w", "a"])
    end = time.monotonic() + 1.0
    while time.monotonic() < end:
        await asyncio.sleep(0.05)
        sim.keepalive()
    sim.set_keys(["a"])            # W released a few ms before A
    await asyncio.sleep(0.03)
    sim.set_keys([])
    await asyncio.sleep(0.8)
    sim.stop_recording()
    assert [m.type for m in sim.route.movements] == ["arc_fwd_left"]


async def test_combo_release_continues_if_key_still_held(sim):
    # Checked against the controller's own grace window instead of fixed sleeps,
    # so a loaded CI machine cannot oversleep past the brief stop.
    from app.controller import RELEASE_GRACE_S

    sim.set_keys(["w", "d"])
    await asyncio.sleep(0.3)
    assert sim.current_command()[0] == "arc_fwd_right"
    released = time.monotonic()
    sim.set_keys(["d"])
    if time.monotonic() - released < RELEASE_GRACE_S:
        assert sim.current_command()[0] == "idle"      # W lifted first: brief stop
    assert 0 < sim._release_until - released <= RELEASE_GRACE_S + 0.01

    def pivoting():
        sim.keepalive()
        return sim.current_command()[0] == "pivot_right"

    assert await wait_for(pivoting)                    # then the held key acts
    assert time.monotonic() - released >= RELEASE_GRACE_S - 0.01
    sim.set_keys([])


async def test_steering_back_to_straight_has_no_pause(sim):
    """Holding W and tapping A must curve and then go straight again at once."""
    sim.set_keys(["w"])
    await asyncio.sleep(0.3)
    sim.set_keys(["w", "a"])
    assert await wait_for(lambda: sim.robot.telemetry.left_dps < sim.robot.telemetry.right_dps)
    sim.set_keys(["w"])
    assert sim.current_command()[0] == "forward"        # immediately, no stop
    await asyncio.sleep(0.15)
    t = sim.robot.telemetry
    assert t.left_dps == t.right_dps > 0
    sim.set_keys([])


async def test_attachment_driving_and_recording(sim):
    await sim.start_recording()
    sim.set_keys(["e"])
    end = time.monotonic() + 0.5
    while time.monotonic() < end:
        await asyncio.sleep(0.05)
        sim.keepalive()
    sim.set_keys([])
    await asyncio.sleep(0.6)
    sim.stop_recording()
    m = sim.route.movements[-1]
    assert m.type == "attachment" and m.port == "C"
    assert 120 < m.position < 260                    # 400 deg/s for ~0.5 s, from 0
    assert sim.robot.telemetry.att1 == m.position or abs(sim.robot.telemetry.att1 - m.position) <= 2


async def test_estop_stops_attachments(sim):
    sim.set_keys(["x"])
    assert await wait_for(lambda: sim.robot.telemetry and sim.robot.physics.attach.get(3, {}).get("vel"))
    sim.emergency_stop()
    assert await wait_for(lambda: sim.robot.physics.attach[3]["vel"] == 0, timeout=1.0)
