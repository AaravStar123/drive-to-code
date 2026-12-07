"""Two isolated, offline route-geometry pre-push regressions."""

import pytest

from app.controller import Controller
from app.route_model import ARCS, STRAIGHT, Movement, Route
from app.settings import Settings


def measured_arc(**changes):
    values = dict(type="arc_fwd_right", distance_cm=40, right_cm=20,
                  target_heading=90, start_heading=0, end_heading=89.8,
                  start_xy=[0, 0], end_xy=[20, 20])
    return Movement(**(values | changes))


def snapshot(route):
    return route.to_json(), route.rev, list(route._undo), list(route._redo)


def test_edited_heading_endpoints_and_controller_insertion(tmp_path):
    settings = Settings(tmp_path / "config.json")
    controller = Controller(settings)
    controller.autosave_enabled = False
    route = controller.route
    route.add(Movement(type="pivot_right", target_heading=90, end_heading=89.8,
                       end_xy=[12, 34]))
    route.add(Movement(type="attachment", port="C", end_heading=12, end_xy=[12, 34]))
    assert route.planned_end_xy == [12, 34]
    route.update(0, {"target_heading": 45})
    assert route.movements[0].end_heading == 89.8
    assert route.planned_end_heading == route.summary()["final_heading"] == 45
    assert route.heading_before(0) == 0
    assert route.heading_before(1) == route.heading_before(2) == 45
    assert route.planned_end_xy is None
    assert Route.from_json(route.to_json()).planned_end_heading == 45
    assert route.undo() and route.planned_end_xy == [12, 34]
    assert route.redo() and route.planned_end_xy is None
    for kind in (*STRAIGHT, "pivot_left", "pivot_right", "attachment", *ARCS):
        controller.route_op("insert", index=2, kind=kind)
        inserted = route.movements[2]
        expected = 135 if kind == "pivot_right" else -45 if kind == "pivot_left" else 45
        assert inserted.start_heading == 45 and inserted.target_heading == expected
        assert inserted.source == "inserted" and not inserted.pose_valid
        assert route.planned_end_heading == expected and route.planned_end_xy is None
        assert route.undo()
    assert controller.robot is None


def test_edited_arc_conversion_uses_planned_geometry_and_rejection_is_atomic():
    # B013 (Squad 1): edited/inserted arcs convert from their planned geometry
    # instead of being refused; the converted moves are marked unmeasured and
    # one undo restores the arc exactly.
    for changes in ({"target_heading": 45}, {"distance_cm": 80},
                    {"right_cm": 10}, {"type": "arc_fwd_left"}):
        route = Route()
        route.add(measured_arc())
        route.update(0, changes)
        before = snapshot(route)
        assert route.convert_arc(0) >= 1
        assert not any(m.pose_valid for m in route.movements)
        assert route.undo() and snapshot(route)[0] == before[0]
    for operation in ("insert", "upstream_edit"):
        route = Route()
        route.add(Movement(type="forward", distance_cm=10))
        route.add(measured_arc())
        index = 1
        if operation == "insert":
            route.insert(1, Movement(type="forward", distance_cm=1))
            index = 2
        else:
            route.update(0, {"target_heading": 30})
        before = route.to_json()
        assert route.convert_arc(index) >= 1
        assert route.undo() and route.to_json() == before
    # A measured arc with no chord is still refused without touching history.
    route = Route()
    route.add(Movement(type="forward", distance_cm=10))
    route.add(measured_arc(end_xy=[0, 0]))
    before = snapshot(route)
    with pytest.raises(ValueError, match="chord"):
        route.convert_arc(1)
    assert snapshot(route) == before
    for reverse in (False, True):
        route = Route()
        route.add(measured_arc(type="arc_rev_left" if reverse else "arc_fwd_right",
                               end_xy=[-20, -20] if reverse else [20, 20]))
        route.update(0, {"speed": 35, "notes": "annotated"})
        before = route.to_json()
        assert route.convert_arc(0) == 3
        first, drive, last = route.movements
        assert first.target_heading == drive.target_heading == 45
        assert drive.type == ("reverse" if reverse else "forward")
        assert drive.distance_cm == pytest.approx(28.3)
        assert last.target_heading == route.planned_end_heading == 90
        assert route.planned_end_xy == ([-20, -20] if reverse else [20, 20])
        assert all(m.speed == 35 and m.pose_valid for m in route.movements)
        assert route.undo() and route.to_json() == before
