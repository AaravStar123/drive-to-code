"""Route editing, undo/redo and JSON storage."""
import math

import pytest

from app.route_model import Movement, Route, normalize180, wrap_delta


def mk(kind="forward", d=10, h=0, **kw):
    return Movement(type=kind, distance_cm=d, target_heading=h, speed=25, **kw)


def test_normalize_and_wrap():
    assert normalize180(190) == -170
    assert normalize180(-180) == 180
    assert normalize180(540) == 180
    assert wrap_delta(-170, 170) == 20


def test_negative_distance_is_stored_positive_and_rejected_on_edit():
    m = Movement(type="reverse", distance_cm=-12.5, speed=-30)
    assert m.distance_cm == 12.5 and m.speed == 30 and m.signed_speed == -30
    r = Route()
    r.add(mk())
    with pytest.raises(ValueError):
        r.update(0, {"distance_cm": -5})


def test_edit_ops_and_undo_redo():
    r = Route()
    for i in range(3):
        r.add(mk(d=10 + i))
    r.update(1, {"distance_cm": 50, "speed": 99, "target_heading": 45}, max_speed=40)
    assert r.movements[1].distance_cm == 50 and r.movements[1].speed == 40   # speed limited
    assert r.movements[1].source == "edited"
    r.move(2, 0)
    assert [m.distance_cm for m in r.movements] == [12, 10, 50]
    r.duplicate(0)
    assert len(r.movements) == 4 and r.movements[1].id != r.movements[0].id
    r.delete(3)
    r.insert(1, mk("pivot_right", 0, 90))
    assert r.movements[1].type == "pivot_right" and r.movements[1].source == "inserted"
    r.update(1, {"type": "pivot_left"})
    assert r.movements[1].type == "pivot_left"
    before = [m.to_dict() for m in r.movements]
    r.clear()
    assert r.movements == []
    assert r.undo()
    assert [m.to_dict() for m in r.movements] == before
    assert r.redo() and r.movements == []
    while r.undo():
        pass
    assert r.movements == []
    with pytest.raises(IndexError):
        r.delete(5)
    with pytest.raises(ValueError):
        r.update(0, {"type": "teleport"}) if r.movements else Movement(type="teleport")


def test_cannot_edit_recorded_measurements():
    r = Route()
    r.add(mk())
    with pytest.raises(ValueError):
        r.update(0, {"encoder": {}})


def test_json_roundtrip(tmp_path):
    r = Route("Mission 3")
    r.add(mk(encoder={"left_delta": -667}, notes="hello"))
    r.add(mk("pivot_right", 0, 90, start_heading=0, end_heading=90.4))
    path = tmp_path / "r.json"
    r.save(path)
    r2 = Route.load(path)
    assert r2.name == "Mission 3"
    assert [m.to_dict() for m in r2.movements] == [m.to_dict() for m in r.movements]
    with pytest.raises(ValueError):
        Route.from_json('{"format": "something else"}')


def test_convert_arc_keeps_end_pose():
    r = Route()
    # quarter circle radius 20 cm, from heading 0 to 90 (forward-right)
    r.add(Movement(type="arc_fwd_right", speed=30, start_heading=0, end_heading=90, target_heading=90,
                   start_xy=[0, 0], end_xy=[20, 20]))
    n = r.convert_arc(0)
    assert n == 3
    t1, drive, t2 = r.movements
    assert t1.type == "pivot_right" and t1.target_heading == 45
    assert drive.type == "forward" and drive.distance_cm == pytest.approx(math.hypot(20, 20), abs=0.05)
    assert drive.target_heading == 45
    assert t2.type == "pivot_right" and t2.target_heading == 90
    assert all(m.source == "converted" for m in r.movements)
    r.undo()
    assert r.movements[0].type == "arc_fwd_right"


def test_convert_reverse_arc_drives_backwards():
    r = Route()
    r.add(Movement(type="arc_rev_left", speed=30, start_heading=0, end_heading=30, target_heading=30,
                   start_xy=[0, 0], end_xy=[-3, -15]))
    r.convert_arc(0)
    drive = [m for m in r.movements if m.type in ("forward", "reverse")][0]
    assert drive.type == "reverse"
    # facing heading: chord points backwards-left, robot faces the opposite way
    assert abs(normalize180(drive.target_heading - 11)) <= 1


def test_summary():
    r = Route()
    r.add(mk(d=10))
    r.add(mk("pivot_left", 0, -90, start_heading=0, end_heading=-90))
    r.add(Movement(type="arc_fwd_left", speed=20))
    s = r.summary()
    assert s["count"] == 3 and s["drive_cm"] == 10 and s["turns"] == 1 and s["arcs"] == 1


def test_settings_validation(settings):
    with pytest.raises(ValueError):
        settings.validated_update({"hub": {"left_port": "Z"}})
    with pytest.raises(ValueError):
        settings.validated_update({"codegen": {"function_name": "my run"}})
    with pytest.raises(ValueError):
        settings.validated_update({"calibration": {"DEG_PER_CM": 0}})
    assert settings.validated_update({"hub": {"left_port": "b"}}) == ["hub.left_port: F -> B"]
    assert settings.validated_update({"hub": {"left_port": "B"}}) == []     # unchanged: nothing reported
