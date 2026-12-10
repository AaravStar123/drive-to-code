"""Measured playback respects pace, physical targets and run-start reference frames."""
import asyncio

import pytest

from app.code_generator import build_program
from app.controller import Controller
from app.replay import signature
from app.robot_connection import ReceiverClient
from app.route_model import Movement, Route
from app.spike_sim_runtime import RobotPhysics, SpikeRuntime, VirtualClock
from hub import protocol as P


def measured_route(points):
    route = Route("Measured fidelity")
    route.add(Movement(type="forward", distance_cm=10, speed=25))
    route.meta["replay"] = {"version": 1, "signature": signature(route), "points": points}
    return route


def playback(settings, points, *, attachment_load=1, heading=0, initial_attachment=0, before_run=None, limit_s=30):
    physics = RobotPhysics(heading=heading)
    physics.attach[2] = {"pos": initial_attachment, "target": None, "vel": 0}
    runtime = SpikeRuntime(physics, VirtualClock(limit_s=limit_s))
    runloop = runtime.modules["runloop"]
    original_loop = runloop.run

    def definitions_only(*coroutines):
        for coroutine in coroutines:
            coroutine.close()

    runloop.run = definitions_only
    namespace = runtime.run_source(build_program(measured_route(points), settings).text)
    runloop.run = original_loop
    wheel_commands, attachment_commands, attachment_positions = [], [], []
    pair = runtime.modules["motor_pair"]
    move = pair.move_tank

    def wheels(pair_id, left, right, **kwargs):
        wheel_commands.append((left, right))
        return move(pair_id, left, right, **kwargs)

    pair.move_tank = wheels
    motor = runtime.modules["motor"]
    run_motor = motor.run

    def attachment(port, velocity, **kwargs):
        result = run_motor(port, velocity * attachment_load, **kwargs)
        attachment_commands.append((port, velocity))
        attachment_positions.append((port, physics.physical_position(port)))
        return result

    motor.run = attachment
    returned = []
    return_attachments = namespace["return_attachments"]

    async def observe_return():
        returned.append((runtime.clock.now(), tuple(physics.travel), physics.heading))
        return await return_attachments()

    namespace["return_attachments"] = observe_return
    if before_run:
        before_run(runtime, namespace)
    original_loop(namespace["main"]())
    return runtime, returned, wheel_commands, attachment_commands, attachment_positions


def test_encoder_slip_does_not_prevent_reaching_recorded_heading(settings):
    points = [[0, 0, 0, 0, 0, 0], [1200, 240, 80, 600, 0, 0], [1500, 240, 80, 600, 0, 0]]
    runtime, returned, wheels, _, _ = playback(settings, points)
    _, travel, heading = returned[0]
    assert sum(travel) / 2 == pytest.approx(160, abs=2)
    assert heading == pytest.approx(60, abs=1.5)
    assert max(abs(v) for command in wheels for v in command) <= 200
    assert runtime.physics.target == [0, 0]


def test_straight_replay_does_not_accelerate_above_recorded_speed(settings):
    points = [[0, 0, 0, 0, 0, 0], [1000, 250, 250, 0, 0, 0], [1200, 250, 250, 0, 0, 0]]
    _, returned, wheels, _, _ = playback(settings, points)
    assert max(abs(v) for command in wheels for v in command) <= 250
    assert returned[0][0] >= 1.2
    assert sum(returned[0][1]) / 2 == pytest.approx(250, abs=2)


def test_loaded_attachment_reaches_recorded_peak_before_reversing_and_returns(settings):
    points = [[0, 0, 0, 0, 0, 0], [500, 0, 0, 0, 200, 0], [1000, 0, 0, 0, 0, 0]]
    runtime, returned, _, commands, positions = playback(settings, points, attachment_load=.35, initial_attachment=720)
    logical = [720 - position for port, position in positions if port == 2]
    assert max(logical) >= 199
    assert max(abs(speed) for port, speed in commands if port == 2) <= 400
    assert returned[0][0] > 2  # Slow motors stretch the timeline instead of truncating travel.
    assert runtime.physics.physical_position(2) == pytest.approx(720, abs=1)
    assert runtime.modules["motor"].relative_position(2) == 0


def test_nonzero_trace_and_sensor_origins_are_normalized(settings):
    settings.section("codegen")["reset_gyro_at_start"] = False
    points = [[500, 1000, -300, 900, 35, 0], [1500, 1250, -50, 900, 35, 0], [1700, 1250, -50, 900, 35, 0]]
    _, returned, _, _, _ = playback(settings, points, heading=123)
    assert returned[0][2] == pytest.approx(123, abs=1.5)
    assert sum(returned[0][1]) / 2 == pytest.approx(250, abs=2)


def test_zero_and_absolute_startup_preserve_multi_turn_physical_return(settings):
    settings.section("startup").update(att1_mode="absolute", att1_position=90)
    points = [[0, 0, 0, 0, 0, 0], [500, 0, 0, 0, 90, 0], [800, 0, 0, 0, 90, 0]]
    runtime, _, _, _, _ = playback(settings, points, initial_attachment=720)
    assert runtime.physics.physical_position(2) == pytest.approx(720, abs=1)
    assert runtime.modules["motor"].relative_position(2) == 0


def test_unconfirmed_gyro_zero_aborts_before_motion(settings):
    points = [[0, 0, 0, 0, 0, 0], [1000, 250, 250, 0, 0, 0]]

    def broken_reset(runtime, namespace):
        runtime.modules["hub"].motion_sensor.reset_yaw = lambda value: None

    with pytest.raises(RuntimeError, match="Gyro zero was not confirmed"):
        playback(settings, points, heading=90, before_run=broken_reset)


def test_confirmed_receiver_reset_keeps_replay_active_and_resets_display_reference(settings):
    controller = Controller(settings)
    controller.mode = "real"
    controller.busy = "replaying recorded route"
    controller.odo.set_heading_reference(270)
    controller.odo.x, controller.odo.y = 100, 200
    robot = ReceiverClient()
    robot.run_id = 42
    robot.on_run_state = controller._on_run_state
    robot.feed(b"RUN 42 reset 2 50\n")
    assert robot.route_active
    assert controller.busy == "preparing recorded route"
    assert controller.odo.heading == 0
    assert controller.odo.x == settings.section("field")["start_x_cm"]
    assert controller.odo.y == settings.section("field")["start_y_cm"]
    assert P.parse_line("RUN 42 reset 2 50").phase == "reset"


def test_stop_aborts_without_returning_or_erasing_attachment_position(settings):
    captured, returned = [], []

    def stop_after_motion(runtime, namespace):
        captured.append(runtime)

        def guard():
            if abs(runtime.physics.physical_position(2) - 720) > 30:
                raise RuntimeError("test STOP")

        async def forbidden_return():
            returned.append(True)

        namespace["motion_guard"] = guard
        namespace["return_attachments"] = forbidden_return

    points = [[0, 0, 0, 0, 0, 0], [1000, 0, 0, 0, 200, 0]]
    with pytest.raises(RuntimeError, match="test STOP"):
        playback(settings, points, initial_attachment=720, before_run=stop_after_motion)
    assert not returned
    assert captured[0].physics.motor_velocity(2) == 0
    assert abs(captured[0].modules["motor"].relative_position(2)) > 20


async def test_two_recorded_runs_reset_and_return_without_restarting_receiver(settings, monkeypatch):
    from app import controller as controller_module
    from tests.fake_hub import FakeHubTransport

    fake = FakeHubTransport(asyncio.get_running_loop())
    monkeypatch.setattr(controller_module, "BleTransport", lambda address: fake)
    controller = Controller(settings)
    done, outcomes = asyncio.Event(), []
    expected_run = 0

    def observe(message):
        run = message.get("run")
        if run and run["id"] == expected_run and run["phase"] in ("finished", "stopped", "error"):
            outcomes.append(run.copy())
            done.set()

    controller.listeners.append(observe)
    await controller.connect("real", "fake")
    receiver = fake.running
    controller.route = measured_route([[0, 0, 0, 0, 0, 0], [500, 60, 60, 0, 80, 0], [800, 60, 60, 0, 80, 0]])
    try:
        for _ in range(2):
            done.clear()
            expected_run = controller.robot.run_id + 1
            await controller.run_on_robot(True)
            await asyncio.wait_for(done.wait(), 8)
            assert outcomes[-1]["phase"] == "finished", outcomes[-1]
            assert fake.connected and fake.running is receiver and fake.radio_drops == 0
            assert controller.robot.receiver_active and not controller.busy
            assert fake.running["rt"].modules["motor"].relative_position(2) == 0
            assert fake.running["rt"].modules["motor"].relative_position(3) == 0
    finally:
        await controller.disconnect()
