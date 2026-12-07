import copy
# Python 3.11+; tests/test_release_history.py; pytest; offline route/history regression tests.
"""History preserves commands and rebases only older calibration settings."""
import json

import pytest

from app.controller import Controller
from app.recorder import Sample, build_movement
from app.route_model import ARCS, MAX_ROUTE_BYTES, Movement, Route


def recorded_arc(settings, kind="arc_fwd_right"):
    start = Sample(0, 0, 0, 0, 0, 0)
    end = Sample(1, -201, 103, 30, 2, 8)
    return build_movement(kind, 25, start, end, [start, end], settings)


def wheels(route):
    return [(movement.distance_cm, movement.right_cm) for movement in route.movements]


@pytest.mark.parametrize("operation", ["rename", "notes"])
def test_same_basis_history_preserves_new_recording_exactly(settings, operation):
    route = Route("Original")
    route.recompute_calibration(20, 1)
    # The recorder consumes changed settings before the route is notified.
    settings.validated_update({"calibration": {"DEG_PER_CM": 20},
                               "recording": {"distance_decimals": 2}})
    route.add(recorded_arc(settings))
    before = route.to_json()
    if operation == "rename":
        route.rename("Renamed")
    else:
        route.update(0, {"notes": "Only an annotation"})
    after = route.to_json()
    for _ in range(2):
        assert route.undo() and route.to_json() == before
        assert route.redo() and route.to_json() == after
    assert wheels(route) == [(10.05, 5.15)]
    assert route.movements[0].pose_valid
    assert route.convert_arc(0) == 3


@pytest.mark.parametrize("kind", ARCS)
@pytest.mark.parametrize("manual_field", ["distance_cm", "right_cm"])
def test_precision_rebases_both_histories_without_changing_manual_overrides(settings, kind, manual_field):
    settings.validated_update({"calibration": {"DEG_PER_CM": 20}})
    route = Route("Original")
    route.recompute_calibration(20, 1)
    route.add(recorded_arc(settings, kind))
    route.update(0, {"notes": "Keep encoder provenance"})
    route.update(0, {manual_field: 17.237})
    route.rename("Renamed")
    assert route.undo()  # Leave a rename on the redo stack during recalibration.
    route.recompute_calibration(20, 2)
    expected = (17.237, 5.15) if manual_field == "distance_cm" else (10.05, 17.237)
    rebased = route.to_json()
    assert wheels(route) == [expected]
    assert route.meta["distance_decimals"] == 2
    assert not route.movements[0].pose_valid
    # Recalibrated arcs convert from planned geometry, without touching history.
    converted = copy.deepcopy(route)
    assert converted.convert_arc(0) >= 1
    assert not any(m.pose_valid for m in converted.movements)
    assert route.to_json() == rebased
    assert route.redo() and route.name == "Renamed"
    assert wheels(route) == [expected]
    assert route.undo() and route.to_json() == rebased
    assert route.undo()  # Remove only the explicit distance override.
    assert wheels(route) == [(10.05, 5.15)]
    assert route.movements[0].distance_source == route.movements[0].right_source == "encoder"
    assert route.meta["distance_decimals"] == 2
    assert route.redo() and route.to_json() == rebased

    restored = Route.from_json(route.to_json())
    assert restored.to_json() == rebased
    restored.recompute_calibration(10, 2)
    assert wheels(restored) == ([(17.237, 10.3)] if manual_field == "distance_cm" else [(20.1, 17.237)])


def test_precision_change_with_empty_route_rebases_pending_redo(settings):
    settings.validated_update({"calibration": {"DEG_PER_CM": 20}})
    route = Route()
    route.recompute_calibration(20, 1)
    route.add(recorded_arc(settings))
    assert route.undo() and not route.movements
    assert route.recompute_calibration(20, 2) == 0
    assert route.redo()
    assert wheels(route) == [(10.05, 5.15)]
    assert route.meta["distance_decimals"] == 2
    assert not route.movements[0].pose_valid


def test_same_rounded_distances_keep_arc_geometry_through_precision_history():
    route = Route("Original")
    route.add(Movement(type="arc_fwd_right", distance_cm=10, right_cm=5,
                       target_heading=30, end_heading=30, end_xy=[2, 8],
                       encoder={"left_delta": -200, "right_delta": 100}))
    route.recompute_calibration(20, 1)
    route.rename("Renamed")
    assert route.recompute_calibration(20, 2) == 0
    assert route.undo() and route.name == "Original"
    assert route.movements[0].pose_valid
    assert route.meta["distance_decimals"] == 2
    assert route.redo() and route.name == "Renamed"
    assert route.convert_arc(0) == 3


def test_controller_precision_only_update_rebases_history_and_new_recordings(settings):
    controller = Controller(settings)
    controller.autosave_enabled = False
    controller.save_settings({"calibration": {"DEG_PER_CM": 20}})
    controller.route.add(recorded_arc(settings))
    controller.route_op("rename", name="Before precision change")
    controller.route_op("undo")
    controller.save_settings({"recording": {"distance_decimals": 2}})
    assert wheels(controller.route) == [(10.05, 5.15)]
    controller.route_op("redo")
    assert controller.route.name == "Before precision change"
    assert wheels(controller.route) == [(10.05, 5.15)]
    controller.route.add(recorded_arc(settings))
    before = controller.route.to_json()
    controller.route_op("rename", name="After precision change")
    after = controller.route.to_json()
    controller.route_op("undo")
    assert controller.route.to_json() == before
    controller.route_op("redo")
    assert controller.route.to_json() == after
    assert wheels(controller.route) == [(10.05, 5.15), (10.05, 5.15)]


def state(route):
    return route.to_json(), route.rev, tuple(route._undo), tuple(route._redo), route._calibration


def fill_serialized_budget(route, budget):
    route.meta["blob"] = ""
    compact = json.dumps(json.loads(route.to_json()), separators=(",", ":"), ensure_ascii=False)
    route.meta["blob"] = "x" * (budget - len(compact.encode("utf8")))
    assert len(route.to_json().encode("utf8")) == budget


def test_large_unicode_route_import_autosave_and_recovery(settings):
    source = Route("Unicode mission")
    source.meta = {"blob": "é" * 900000}
    text = source.to_json()
    assert len(text.encode("utf8")) < MAX_ROUTE_BYTES
    controller = Controller(settings)
    controller.load_route_json(text)
    assert controller.route_store.path.stat().st_size < MAX_ROUTE_BYTES
    restored = controller.route_store.load()
    assert restored.to_json() == controller.route.to_json() == text


def test_exact_five_mib_route_roundtrips_and_one_more_byte_is_rejected():
    route = Route("Boundary")
    fill_serialized_budget(route, MAX_ROUTE_BYTES)
    text = route.to_json()
    assert Route.from_json(text).to_json() == text
    with pytest.raises(ValueError, match="input exceeds 5 MiB"):
        Route.from_json(text + " ")
    route.meta["blob"] += "x"
    with pytest.raises(ValueError, match="Serialized route exceeds 5 MiB"):
        route.to_json()


def test_schema_expansion_is_checked_before_controller_route_replacement(settings, monkeypatch):
    monkeypatch.setattr("app.route_model.MAX_ROUTE_BYTES", 4096)
    controller = Controller(settings)
    controller.route.add(Movement(type="forward", distance_cm=10))
    original_route, original_recorder = controller.route, controller.recorder
    before = state(original_route)
    payload = json.loads(Route().to_json())
    payload["movements"] = [{"type": "forward", "id": str(index)} for index in range(12)]
    text = json.dumps(payload)
    assert len(text.encode("utf8")) < 4096
    with pytest.raises(ValueError, match="Serialized route exceeds"):
        controller.load_route_json(text)
    assert controller.route is original_route and controller.recorder is original_recorder
    assert state(controller.route) == before


@pytest.mark.parametrize("operation", ["add", "insert", "duplicate", "update", "rename",
                                      "replace_last", "convert_arc", "calibration"])
def test_oversized_mutation_preserves_route_history_and_calibration(monkeypatch, operation):
    monkeypatch.setattr("app.route_model.MAX_ROUTE_BYTES", 4096)
    route = Route("Original")
    route.add(Movement(type="arc_fwd_right", distance_cm=10, right_cm=5,
                       target_heading=30, end_heading=30, end_xy=[2, 8],
                       encoder={"left_delta": -200, "right_delta": 100}))
    route.rename("Future")
    assert route.undo() and route.can_redo
    fill_serialized_budget(route, 4096)
    before = state(route)
    actions = {
        "add": lambda: route.add(Movement(type="forward")),
        "insert": lambda: route.insert(0, Movement(type="forward")),
        "duplicate": lambda: route.duplicate(0),
        "update": lambda: route.update(0, {"notes": "Additional annotation"}),
        "rename": lambda: route.rename("A much longer route name"),
        "replace_last": lambda: route.replace_last(Movement.from_dict(
            {**route.movements[-1].to_dict(), "notes": "Longer replacement"})),
        "convert_arc": lambda: route.convert_arc(0),
        "calibration": lambda: route.recompute_calibration(20, 2),
    }
    with pytest.raises(ValueError, match="Serialized route exceeds"):
        actions[operation]()
    assert state(route) == before


def test_failed_finite_controller_edit_preserves_history_and_autosave(settings):
    controller = Controller(settings)
    controller.route.add(Movement(type="forward", distance_cm=10))
    controller.route_op("rename", name="Future")
    controller.route_op("undo")
    before = state(controller.route)
    saved = controller.route_store.path.read_bytes()
    with pytest.raises((ValueError, OverflowError)):
        controller.route_op("update", index=0, changes={"distance_cm": 1e308})
    assert state(controller.route) == before
    assert controller.recorder.route is controller.route
    assert controller.route_store.path.read_bytes() == saved


def test_oversized_rebased_history_restore_preserves_current_state(monkeypatch):
    monkeypatch.setattr("app.route_model.MAX_ROUTE_BYTES", 4096)
    route = Route()
    route.add(Movement(type="forward", distance_cm=10, encoder={"left_delta": -200}))
    fill_serialized_budget(route, 4096)
    route.clear()
    route.recompute_calibration(20, 2)
    before = state(route)
    with pytest.raises(ValueError, match="Serialized route exceeds"):
        route.undo()
    assert state(route) == before


def test_json_surrogate_is_rejected_before_serialization():
    payload = json.loads(Route().to_json())
    payload["meta"] = {"invalid": "\ud800"}
    with pytest.raises(ValueError, match="unsupported"):
        Route.from_json(json.dumps(payload))
