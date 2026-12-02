"""Offline regressions for all-or-nothing paired motor commands."""
import pytest

from app.spike_sim_runtime import RobotPhysics, SpikeRuntime, VirtualClock


PAIRS = [(5, 4), (2, 3), (5, 2)]
INVALID_COMMANDS = [
    {"right": "bad"},
    {"right": float("nan")},
    {"right": float("inf")},
    {"left": float("nan")},
    {"acceleration": "bad"},
    {"acceleration": 0},
    {"acceleration": float("inf")},
    {"deceleration": "bad"},
    {"deceleration": -1},
    {"deceleration": float("nan")},
]


def paired_runtime(ports, moving=False):
    runtime = SpikeRuntime(RobotPhysics(), VirtualClock(limit_s=3))
    runtime.modules["motor_pair"].pair(1, *ports)
    completions = []
    if moving:
        motor = runtime.modules["motor"]
        for port, offset, target in zip(ports, (7, -11), (-90, 90)):
            motor.reset_relative_position(port, offset)
            completions.append(motor.run_to_relative_position(
                port, target, 180, acceleration=600, deceleration=300))
        runtime._sleep(0.01)
    return runtime, completions


def physics_state(runtime):
    return {key: value for key, value in vars(runtime.physics).items() if key != "lock"}


@pytest.mark.parametrize("ports", PAIRS, ids=["drive", "attachment", "mixed"])
@pytest.mark.parametrize("invalid", INVALID_COMMANDS)
def test_rejected_pair_command_preserves_motion_and_awaitables(ports, invalid):
    runtime, completions = paired_runtime(ports, moving=True)
    control, _ = paired_runtime(ports, moving=True)
    command = dict(left=300, right=240, acceleration=800, deceleration=400)
    command.update(invalid)

    # A rejected API call still consumes its normal clock operation. Existing
    # motion must evolve exactly as if that operation carried no new command.
    control._sync()
    with pytest.raises(ValueError):
        runtime.modules["motor_pair"].move_tank(1, **command)
    assert runtime.clock.now() == control.clock.now()
    assert runtime.pairs == control.pairs
    assert physics_state(runtime) == physics_state(control)

    runtime.modules["runloop"].run(*completions)
    assert [runtime.physics.raw_position(port) for port in ports] == [-90, 90]
    assert [runtime.physics.motor_velocity(port) for port in ports] == [0, 0]


@pytest.mark.parametrize("ports", PAIRS, ids=["drive", "attachment", "mixed"])
def test_rejected_pair_command_does_not_start_idle_ports(ports):
    runtime, _ = paired_runtime(ports)
    control, _ = paired_runtime(ports)
    control._sync()
    with pytest.raises(ValueError):
        runtime.modules["motor_pair"].move_tank(1, 300, "bad")
    assert physics_state(runtime) == physics_state(control)
    runtime._sleep(0.1)
    assert runtime.physics.commands == {}
    assert runtime.physics.attach == {}
    assert runtime.physics.travel == [0, 0]
    assert (runtime.physics.x, runtime.physics.y, runtime.physics.heading) == (0, 0, 0)


@pytest.mark.parametrize("invalid", [
    {"right": "bad"}, {"right": float("nan")},
    {"accel": 0}, {"decel": float("inf")},
])
def test_direct_tank_command_rejection_preserves_both_wheels(invalid):
    runtime, _ = paired_runtime((5, 4), moving=True)
    control, _ = paired_runtime((5, 4), moving=True)
    command = dict(left=300, right=240, accel=800, decel=400)
    command.update(invalid)
    with pytest.raises(ValueError):
        runtime.physics.set_tank(**command)
    assert physics_state(runtime) == physics_state(control)
