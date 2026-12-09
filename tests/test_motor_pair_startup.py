"""Firmware 1.8.149 rejects pairing an already-assigned port, even to the same pair."""
import pytest

from app.code_generator import build_program
from app.route_model import Movement, Route
from app.spike_sim_runtime import RobotPhysics, SpikeRuntime, VirtualClock
from hub import protocol as P
from tests.virtual_hub import VirtualHub


def test_simulator_rejects_duplicate_pair_without_changing_assignment():
    runtime = SpikeRuntime(RobotPhysics(), VirtualClock())
    pairs = runtime.modules["motor_pair"]
    pairs.pair(pairs.PAIR_1, 5, 4)
    for pair_id in (pairs.PAIR_1, pairs.PAIR_2):
        with pytest.raises(ValueError, match="PORTF is assigned to PAIR_1"):
            pairs.pair(pair_id, 5, 4)
        assert runtime.pairs == {pairs.PAIR_1: (5, 4)}
    pairs.unpair(pairs.PAIR_1)
    pairs.pair(pairs.PAIR_1, 5, 4)
    assert runtime.pairs == {pairs.PAIR_1: (5, 4)}


@pytest.mark.parametrize("previous_pair", [None, 0, 1, 2])
def test_uploaded_receiver_reaches_ready_and_drives_with_strict_pair_ownership(settings, previous_pair):
    hub = VirtualHub(settings, limit_s=2)
    pairs = hub.runtime.modules["motor_pair"]
    if previous_pair is not None:
        pairs.pair(previous_pair, 5, 4)
    assignments = []
    original = pairs.pair

    def pair(pair_id, left, right):
        assignments.append((pair_id, left, right))
        original(pair_id, left, right)

    pairs.pair = pair
    hub.config(0)
    hub.hold(.2, .6, "forward", 200, 200, 20)
    hub.run(.8)
    assert assignments == [(pairs.PAIR_1, 5, 4)]
    assert any(line.startswith(f"READY {P.PROTOCOL_VERSION} ") for _, line in hub.received)
    assert len(hub.telemetry()) >= 8
    assert hub.physics.travel[0] > 0 and hub.physics.travel[1] > 0
    assert hub.physics.target == [0, 0]


def test_export_then_receiver_restart_reclaims_pairs_after_custom_python(settings):
    hub = VirtualHub(settings, limit_s=10)
    route = Route("Pair ownership")
    route.add(Movement(type="forward", distance_cm=5, speed=30))
    program = build_program(route, settings).text
    hub.runtime.run_source(program)
    assert hub.physics.travel[0] > 0
    # A subsequent program may leave wheels assigned to another pair slot.
    pairs = hub.runtime.modules["motor_pair"]
    pairs.unpair(pairs.PAIR_1)
    pairs.pair(pairs.PAIR_3, 5, 4)
    hub.config(hub.clock.now() + .01)
    hub.run(hub.clock.now() + .5)
    assert hub.ready and len(hub.telemetry()) >= 5
    assert hub.runtime.pairs == {pairs.PAIR_1: (5, 4)}


def test_generated_program_can_start_after_another_pair_owner(settings):
    hub = VirtualHub(settings, limit_s=10)
    pairs = hub.runtime.modules["motor_pair"]
    pairs.pair(pairs.PAIR_2, 5, 4)
    route = Route("Autonomous startup")
    route.add(Movement(type="forward", distance_cm=5, speed=30))
    hub.runtime.run_source(build_program(route, settings).text)
    assert hub.physics.travel[0] > 0
    assert hub.runtime.pairs == {pairs.PAIR_1: (5, 4)}
    assert hub.physics.target == [0, 0]
