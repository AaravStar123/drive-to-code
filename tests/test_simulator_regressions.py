"""Offline contracts for bounded previews, SPIKE motor semantics, and lifecycle."""
import asyncio
import math
import random
import sys
import time
from unittest.mock import AsyncMock

import pytest

from app import preview_worker
from app import simulator as simulator_module
from app import spike_sim_runtime as runtime_module
from app.robot_connection import HubError
from app.simulator import SimulatedRobot
from app.spike_sim_runtime import (
    MAX_CONSOLE_CHARS, MAX_CONSOLE_LINES, RobotPhysics, SimTimeout, SpikeRuntime,
    VirtualClock, simulate_program, simulate_program_isolated,
)


def run(source, **physics_kwargs):
    physics = RobotPhysics(**physics_kwargs)
    runtime = SpikeRuntime(physics, VirtualClock())
    runtime.run_source(source)
    return physics, runtime


def test_clock_clamps_sleep_and_never_fires_events_after_deadline():
    clock = VirtualClock(limit_s=0.01)
    fired = []
    clock.schedule(0.02, lambda: fired.append(True))
    with pytest.raises(SimTimeout):
        clock.sleep(1e9)
    assert clock.now() == 0.01
    assert not fired


def test_clock_callbacks_cannot_rewind_time():
    clock = VirtualClock()
    clock.schedule(0.005, lambda: clock.advance(0.005))
    clock.advance(0.007)
    assert clock.now() == 0.01


@pytest.mark.parametrize("seconds", [-1, float("nan"), float("inf")])
def test_invalid_sleep_rejected(seconds):
    with pytest.raises(ValueError):
        VirtualClock().sleep(seconds)


def test_huge_sleep_timeout_has_bounded_physics_and_trace(settings):
    result = simulate_program("import time\ntime.sleep(1e9)", settings, limit_s=0.01)
    assert result["status"] == "timeout"
    assert result["seconds"] == 0.01
    assert result["trace"][-1][0] <= 0.01


def test_simulation_timeout_is_not_swallowed_by_exception_handlers(settings):
    result = simulate_program("""
import time
while True:
    try:
        time.sleep_ms(10)
    except Exception:
        pass
""", settings, limit_s=0.02)
    assert result["status"] == "timeout"
    assert result["seconds"] == 0.02


def test_trace_and_console_stay_bounded(monkeypatch, settings):
    monkeypatch.setattr(runtime_module, "MAX_TRACE_POINTS", 32)
    result = simulate_program("""
import time
for i in range(200):
    print(str(i) + ':' + 'x' * 10000)
    time.sleep_ms(10)
""", settings)
    assert len(result["trace"]) <= 32
    assert result["trace"][0][0] <= 0.01
    assert result["trace"][-1][0] == result["seconds"]
    assert len(result["console"]) == MAX_CONSOLE_LINES
    assert result["console"][-1].startswith("199:")
    assert all(len(line) <= MAX_CONSOLE_CHARS for line in result["console"])


def test_final_settling_stops_power_and_matches_reported_time(settings):
    result = simulate_program("""
import motor_pair, time
from hub import port
motor_pair.pair(0, port.F, port.E)
motor_pair.move_tank(0, 300, 300)
time.sleep(1)
""", settings)
    assert result["status"] == "finished"
    assert 1 < result["seconds"] < 1.1
    assert result["trace"][-1][0] == result["seconds"]
    assert result["final"][1] < 14  # no extra 300 ms of powered motion


def test_standard_modules_and_random_are_per_runtime():
    host_random = random.getstate()
    a = SpikeRuntime(RobotPhysics(), VirtualClock())
    b = SpikeRuntime(RobotPhysics(), VirtualClock())
    a.run_source("import random, math\nrandom.seed(1)\nmath.cos = lambda angle: 0")
    b.run_source("import random\nrandom.seed(2)")
    a.run_source("import random\nprint(random.random())")
    assert float(a.console[-1]) == random.Random(1).random()
    assert random.getstate() == host_random
    assert math.cos(0) == 1
    assert b.modules["math"].cos(0) == 1
    assert a.modules["sys"] is not sys
    assert a.modules["sys"].modules is not sys.modules
    assert "os" not in a.modules["sys"].modules
    assert a.modules["sys"].modules["hub"] is a.modules["hub"]


def test_runloop_tasks_sleep_concurrently():
    _, rt = run("""
import runloop, time
async def task(name):
    print(name, 'start')
    await runloop.sleep_ms(1000)
    print(name, 'end')
runloop.run(task('a'), task('b'))
""")
    assert rt.console == ["a start", "b start", "a end", "b end"]
    assert 1 <= rt.clock.now() < 1.02


def test_until_and_motor_wait_allow_concurrent_stop():
    ph, rt = run("""
from hub import port
import motor, runloop
done = False
async def mover():
    global done
    await motor.run_to_relative_position(port.C, 900, 90)
    done = True
async def stopper():
    await runloop.sleep_ms(100)
    motor.stop(port.C)
    print(await runloop.until(lambda: done, timeout=100))
runloop.run(mover(), stopper())
""")
    assert rt.console == ["True"]
    assert rt.clock.now() < 0.25
    assert 5 < ph.raw_position(2) < 20
    assert ph.motor_velocity(2) == 0


def test_until_has_a_finite_timeout():
    _, rt = run("""
import runloop
async def main():
    print(await runloop.until(lambda: False, timeout=50))
runloop.run(main())
""")
    assert rt.console == ["False"]
    assert 0.05 <= rt.clock.now() < 0.08


def test_ignored_position_completion_starts_immediately_and_polling_works():
    ph, rt = run("""
from hub import port
import motor
motor.run_to_relative_position(port.C, 90, 180)
while motor.relative_position(port.C) < 90:
    pass
# The integer encoder rounds to 90 slightly before the shaft reaches it.
while motor.velocity(port.C):
    pass
print(motor.relative_position(port.C), motor.velocity(port.C))
""")
    assert rt.console == ["90 0"]
    assert ph.physical_position(2) == 90


@pytest.mark.parametrize("direction,expected_relative", [
    ("CLOCKWISE", 340), ("COUNTERCLOCKWISE", -20),
    ("SHORTEST_PATH", -20), ("LONGEST_PATH", 340),
])
def test_absolute_target_ignores_relative_reset_and_respects_direction(direction, expected_relative):
    ph, rt = run(f"""
from hub import port
import motor, runloop
async def main():
    await motor.run_to_relative_position(port.C, 10, 180)
    motor.reset_relative_position(port.C, 0)
    await motor.run_to_absolute_position(port.C, 350, 180, direction=motor.{direction})
    print(motor.relative_position(port.C), motor.absolute_position(port.C), motor.velocity(port.C))
runloop.run(main())
""")
    assert rt.console == [f"{expected_relative} -10 0"]
    assert ph.physical_position(2) % 360 == pytest.approx(350)


@pytest.mark.parametrize("angle", [0, 90, 180, 270, 359])
def test_startup_absolute_angles_can_be_awaited(angle):
    ph, rt = run(f"""
from hub import port
import motor, runloop
async def main():
    await motor.run_to_absolute_position(port.C, {angle}, 360)
    print(motor.absolute_position(port.C) % 360)
runloop.run(main())
""")
    assert rt.console == [str(angle)]
    assert ph.motor_velocity(2) == 0


def test_single_motor_commands_and_pair_commands_share_wheel_state():
    ph, _ = run("""
from hub import port
import motor, motor_pair, time
motor.run(port.F, -360)
motor.run(port.E, 360)
time.sleep(1)
motor_pair.pair(0, port.F, port.E)
motor.stop(port.F)
time.sleep(0.1)
""")
    assert ph.raw_position(5) < -200
    assert ph.v == pytest.approx([0, 360])
    assert 5 not in ph.attach and 4 not in ph.attach
    assert ph.y > 10


def test_wheel_position_command_completes_with_shared_encoder():
    ph, rt = run("""
from hub import port
import motor, runloop
async def main():
    await motor.run_to_relative_position(port.F, -90, 180)
    print(motor.relative_position(port.F), motor.velocity(port.F))
runloop.run(main())
""")
    assert rt.console == ["-90 0"]
    assert ph.travel[0] == pytest.approx(90)
    assert ph.y > 0 and ph.heading > 0


def test_feedback_reports_moving_attachment():
    _, rt = run("""
from hub import port
import motor, time
motor.run(port.C, 180)
time.sleep(0.5)
print(motor.relative_position(port.C), motor.velocity(port.C), motor.absolute_position(port.C))
""")
    assert rt.console == ["90 180 90"]


def test_pair_ids_keep_attachment_and_drive_motion_independent():
    ph, rt = run("""
from hub import port
import motor_pair, time
motor_pair.pair(0, port.F, port.E)
motor_pair.pair(1, port.C, port.D)
motor_pair.move_tank(1, 300, 300)
time.sleep(1)
motor_pair.stop(1)
motor_pair.unpair(1)
""")
    assert (ph.x, ph.y, ph.heading) == (0, 0, 0)
    assert ph.raw_position(2) < -295 and ph.raw_position(3) > 295
    assert rt.pairs == {0: (5, 4)}
    with pytest.raises(ValueError, match="not been paired"):
        rt.run_source("import motor_pair\nmotor_pair.move_tank(1, 100, 100)")


def test_pair_deceleration_is_independent_of_acceleration():
    ph, _ = run("""
from hub import port
import motor_pair, time
motor_pair.pair(0, port.F, port.E)
motor_pair.move_tank(0, 360, 360, acceleration=10000)
time.sleep(0.1)
motor_pair.move_tank(0, 0, 0, acceleration=10000, deceleration=1)
time.sleep(0.1)
""")
    assert ph.v == pytest.approx([359.9, 359.9], abs=0.01)


def test_receiver_style_inverted_inputs_are_not_inverted_twice():
    ph, _ = run("""
from hub import port
import motor_pair
motor_pair.pair(0, port.F, port.E)
motor_pair.move_tank(0, -300, 300)
""")
    assert ph.target == [-300, 300]


def test_preview_uses_configured_physical_drive_ports(settings):
    settings.section("hub").update(left_port="A", right_port="B")
    result = simulate_program("""
from hub import port
import motor_pair, time
motor_pair.pair(0, port.A, port.B)
motor_pair.move_tank(0, 300, 300)
time.sleep(1)
motor_pair.stop(0)
""", settings)
    assert result["status"] == "finished"
    assert result["final"][1] > 10


def test_recorded_attachment_reversals_replay_in_order(settings):
    from app.code_generator import build_program
    from tests.virtual_hub import VirtualHub

    hub = VirtualHub(settings)
    hub.config(0.0)
    hub.at(0.2, "Y 900\n")
    hub.hold(0.5, 1.2, "forward", 300, 300, 27)
    hub.hold_attachment(2.0, 2.6, 0, 400, 40)
    hub.hold_attachment(3.5, 3.8, 0, -400, 40)
    hub.run(5.0)
    route, _ = hub.record_route(start_after=0.3)
    assert [move.type for move in route.movements] == ["forward", "attachment", "attachment"]
    source = build_program(route, settings).text
    result = simulate_program(source + "\nprint(motor.relative_position(port.C))", settings)
    assert result["status"] == "finished", result["error"]
    sign = -1 if settings.section("attachments")["att1_inverted"] else 1   # raw motor = logical * sign
    assert abs(int(result["console"][-1]) * sign - route.movements[-1].position) <= 3


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["while True: pass", "import sys\nwhile True: print('x')"])
async def test_isolated_preview_has_parent_enforced_wall_deadline(settings, source):
    began = time.monotonic()
    result = await simulate_program_isolated(source, settings, wall_timeout=0.3)
    assert result["status"] == "timeout"
    assert "wall-clock" in result["error"]
    assert time.monotonic() - began < 2


@pytest.mark.asyncio
async def test_concurrent_isolated_previews_keep_their_own_modules(settings):
    sources = [f"import random\nrandom.seed({seed})\nprint(random.random())" for seed in (1, 2)]
    results = await asyncio.gather(*(simulate_program_isolated(source, settings) for source in sources))
    assert [result["status"] for result in results] == ["finished", "finished"]
    assert [float(result["console"][0]) for result in results] == [random.Random(seed).random() for seed in (1, 2)]


@pytest.mark.asyncio
async def test_isolated_preview_cancellation_reaps_its_child(settings, monkeypatch):
    original = asyncio.create_subprocess_exec
    spawned = []
    started = asyncio.Event()

    async def track(*args, **kwargs):
        process = await original(*args, **kwargs)
        spawned.append(process)
        started.set()
        return process

    monkeypatch.setattr(preview_worker.asyncio, "create_subprocess_exec", track)
    task = asyncio.create_task(simulate_program_isolated("while True: pass", settings))
    await asyncio.wait_for(started.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert len(spawned) == 1 and spawned[0].returncode is not None


@pytest.mark.asyncio
async def test_oversized_worker_output_is_bounded_and_child_is_reaped(settings, monkeypatch):
    original = asyncio.create_subprocess_exec
    spawned = []

    async def noisy(*args, **kwargs):
        process = await original(sys.executable, "-c", "import os\nwhile True: os.write(1, b'x' * 65536)", **kwargs)
        spawned.append(process)
        return process

    monkeypatch.setattr(preview_worker.asyncio, "create_subprocess_exec", noisy)
    result = await simulate_program_isolated("pass", settings, wall_timeout=3)
    assert result["status"] == "error" and "response exceeds" in result["error"]
    assert spawned[0].returncode is not None


@pytest.mark.asyncio
async def test_worker_sys_exit_is_an_error_result_not_parent_exit(settings):
    result = await simulate_program_isolated("import sys\nsys.exit(12)", settings)
    assert result["status"] == "error" and "SystemExit: 12" in result["error"]


@pytest.mark.asyncio
async def test_oversized_source_is_rejected_before_launch(settings):
    result = await simulate_program_isolated("x" * (preview_worker.MAX_SOURCE_BYTES + 1), settings)
    assert result["status"] == "error" and "source exceeds" in result["error"]


@pytest.mark.parametrize("payload", [b"null", b"[]", b'{"status":"finished"}', b"garbage"])
def test_malformed_worker_results_are_rejected(payload):
    with pytest.raises(ValueError):
        preview_worker._decode_result(payload)


@pytest.mark.asyncio
async def test_simulator_requires_configuration_ack_and_cleans_up(settings, monkeypatch):
    robot = SimulatedRobot(settings)
    monkeypatch.setattr(robot, "configure", AsyncMock(return_value=False))
    with pytest.raises(HubError, match="confirm"):
        await robot.connect()
    assert not robot.connected and not robot.receiver_active
    assert not robot.thread.is_alive()
    assert robot.clock.stopped and not robot.ready.is_set()


@pytest.mark.asyncio
async def test_simulator_connect_is_idempotent_and_reconnect_is_fresh(settings):
    robot = SimulatedRobot(settings)
    try:
        await asyncio.gather(robot.connect(), robot.connect())
        first = robot.thread
        first_runtime = robot.runtime
        await robot.connect()
        assert robot.thread is first and first.is_alive()
        await robot.close()
        assert not first.is_alive()
        await robot.connect()
        assert robot.connected and robot.receiver_active and robot.thread.is_alive()
        assert robot.runtime is not first_runtime and not robot.clock.stopped
        assert await robot.reset_attachments()
    finally:
        await robot.close()


@pytest.mark.asyncio
async def test_simulator_startup_error_does_not_wait_for_ready_timeout(settings, monkeypatch):
    monkeypatch.setattr(simulator_module, "receiver_source", lambda _: b"raise RuntimeError('broken init')")
    robot = SimulatedRobot(settings)
    with pytest.raises(HubError, match="broken init"):
        await asyncio.wait_for(robot.connect(), 1)
    assert not robot.connected and not robot.thread.is_alive()


@pytest.mark.asyncio
async def test_cancelled_simulator_startup_stops_receiver(settings, monkeypatch):
    robot = SimulatedRobot(settings)
    configuring = asyncio.Event()

    async def configure(*args):
        configuring.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(robot, "configure", configure)
    task = asyncio.create_task(robot.connect())
    await asyncio.wait_for(configuring.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 1)
    assert not robot.connected and not robot.thread.is_alive()
