"""Observe real simulated shaft travel before return-home, independently of targets."""
import ast
from dataclasses import dataclass, field

import pytest

from app.spike_sim_runtime import RobotPhysics, SpikeRuntime, VirtualClock


@dataclass
class ReplaySample:
    seconds: float
    attachments: tuple
    wheels: tuple


@dataclass
class ReplayObservation:
    runtime: SpikeRuntime
    ports: tuple
    origins: dict
    samples: list = field(default_factory=list)
    before_return: dict = field(default_factory=dict)
    returned_at: float | None = None
    final_visible: dict = field(default_factory=dict)

    def logical_positions(self, port, sign):
        index = self.ports.index(port)
        return [(sample.attachments[index] - self.origins[port]) * sign for sample in self.samples]


def observe_replay(source, settings, *, initial_positions=None):
    """Run unchanged generated code; observe reads and the return-home boundary.

    Physical positions deliberately bypass relative encoder resets. Deferring
    only runloop.run lets us wrap the return helper without rewriting its body.
    Exceptions propagate, so an unfinished route cannot produce a passing result.
    """
    sim, hub, att = (settings.section(name) for name in ("simulator", "hub", "attachments"))
    physics = RobotPhysics(
        deg_per_cm=settings.cal["DEG_PER_CM"], track_cm=sim["track_cm"],
        left_sign=sim["left_encoder_sign"], right_sign=sim["right_encoder_sign"],
        left_port="ABCDEF".index(hub["left_port"]), right_port="ABCDEF".index(hub["right_port"]),
    )
    ports = tuple("ABCDEF".index(att[f"att{i}_port"]) for i in (1, 2))
    for port, position in (initial_positions or {}).items():
        assert port in ports
        physics.attach[port] = {"pos": position, "target": None, "vel": 0}
    runtime = SpikeRuntime(physics, VirtualClock(limit_s=sim["max_sim_seconds"],
                                               op_cost_ms=sim["loop_ms"] / 2))
    observed = ReplayObservation(runtime, ports, {p: physics.physical_position(p) for p in ports})
    runloop, motor = runtime.modules["runloop"], runtime.modules["motor"]
    run = runloop.run

    def definitions_only(*coroutines):
        for coroutine in coroutines:
            coroutine.close()

    runloop.run = definitions_only
    try:
        namespace = runtime.run_source(source)
    finally:
        runloop.run = run
    relative_position = motor.relative_position

    def read_position(port):
        result = relative_position(port)
        if observed.returned_at is None:
            observed.samples.append(ReplaySample(runtime.clock.now(),
                                                tuple(physics.physical_position(p) for p in ports),
                                                tuple(physics.travel)))
        return result

    return_home = namespace["return_attachments"]

    async def observe_return():
        assert observed.returned_at is None, "return-home must happen once after the route"
        physics.sync(runtime.clock.now())
        observed.before_return = {p: physics.physical_position(p) for p in ports}
        observed.returned_at = runtime.clock.now()
        return await return_home()

    namespace["return_attachments"] = observe_return
    motor.relative_position = read_position
    try:
        run(namespace["main"]())
    finally:
        motor.relative_position = relative_position
    assert observed.returned_at is not None, "successful playback must return attachments"
    observed.final_visible = {p: relative_position(p) for p in ports}
    return observed


def assert_attachment_path(observed, port, targets, *, sign=-1, tolerance=3):
    """Require ordered excursions, the pre-home endpoint, physical home and zero."""
    positions = observed.logical_positions(port, sign)
    remaining = iter(positions)
    for target in targets:
        assert any(abs(position - target) <= tolerance for position in remaining), (
            "attachment did not visit targets in order before return", targets, target,
        )
    assert max(positions) == pytest.approx(max(0, *targets), abs=tolerance)
    assert min(positions) == pytest.approx(min(0, *targets), abs=tolerance)
    endpoint = (observed.before_return[port] - observed.origins[port]) * sign
    assert endpoint == pytest.approx(targets[-1], abs=tolerance)
    assert observed.runtime.physics.physical_position(port) == pytest.approx(observed.origins[port], abs=1)
    assert observed.final_visible[port] == 0
    assert observed.runtime.physics.motor_velocity(port) == 0


def exported_trace(source):
    """Read the exported data, rather than assuming sequential movement calls."""
    calls = [node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name) and node.func.id == "replay_trace"]
    assert len(calls) == 1
    return ast.literal_eval(calls[0].args[0])
