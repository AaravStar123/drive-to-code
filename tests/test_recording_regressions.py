"""Recording boundaries, ordered attachment capture, and atomic route contracts."""
import copy
import json
import math

import pytest

from app.recorder import Odometry, Recorder, Sample
from app.route_model import Movement, Route
from hub.protocol import NO_MOTOR, Telemetry
from tests.virtual_hub import VirtualHub


def sample(t, left=0, right=None, heading=0, att=0, att2=0):
    return Sample(t, left, -left if right is None else right, heading, 0, 0, (att, att2))


def capture(settings):
    route = Route()
    recorder = Recorder(route, settings)
    recorder.start(sample(0))
    return route, recorder


@pytest.mark.parametrize("merge", [False, True])
@pytest.mark.parametrize("signed", [False, True])
def test_attachment_reversal_keeps_both_excursions(settings, merge, signed):
    settings.section("recording")["merge_repeated"] = merge
    route, rec = capture(settings)
    rec.on_attachment(0, True, 40, 0, **({"signed_command": 400} if signed else {}))
    rec.on_sample(sample(.1, att=180))
    rec.on_attachment(0, False, 40, .1)
    # Reverse before the prior movement has settled, including the legacy API.
    rec.on_attachment(0, True, 40, .11, **({"signed_command": -400} if signed else {}))
    rec.on_sample(sample(.2, att=0))
    rec.stop()
    assert [m.position for m in route.movements] == [180, 0]
    assert [m.encoder["att_delta"] for m in route.movements] == [180, -180]


def test_settled_attachment_reverse_and_speed_changes_do_not_merge(settings):
    route, rec = capture(settings)
    rec.on_attachment(0, True, 40, 0, signed_command=400)
    rec.on_sample(sample(.1, att=100))
    rec.on_attachment(0, False, 40, .1)
    rec.on_sample(sample(.15, att=100))
    rec.on_sample(sample(.2, att=100))
    rec.on_attachment(0, True, 40, .3, signed_command=-400)
    rec.on_sample(sample(.4, att=0))
    rec.on_attachment(0, True, 80, .4, signed_command=800)
    rec.on_sample(sample(.5, att=100))
    rec.stop()
    assert [(m.position, m.speed) for m in route.movements] == [(100, 40), (0, 40), (100, 80)]


def test_same_direction_attachment_merge_keeps_start_and_duration(settings):
    route, rec = capture(settings)
    rec.on_attachment(0, True, 40, 0, signed_command=400)
    rec.on_sample(sample(.1, att=100))
    rec.on_attachment(0, False, 40, .1)
    rec.on_sample(sample(.15, att=100))
    rec.on_sample(sample(.2, att=100))
    first = copy.deepcopy(route.movements[0])
    rec.on_attachment(0, True, 40, .3, signed_command=400)
    rec.on_sample(sample(.4, att=200))
    rec.stop()
    assert len(route.movements) == 1
    merged = route.movements[0]
    assert merged.id == first.id
    assert merged.encoder == {"att_start": 0, "att_end": 200, "att_delta": 200}
    assert merged.duration_s == pytest.approx(.4)


def test_sequential_drive_and_attachment_commit_in_command_order(settings):
    route, rec = capture(settings)
    rec.on_command("forward", 25, 0)
    rec.on_sample(sample(.95, left=-80))
    rec.on_command("idle", 0, 1)
    rec.on_sample(sample(1.01, left=-100))
    rec.on_attachment(0, True, 40, 1.011)
    rec.on_sample(sample(1.05, left=-100, att=10))
    rec.on_attachment(0, False, 40, 1.051)
    rec.on_sample(sample(1.10, left=-100, att=10))
    rec.on_sample(sample(1.15, left=-100, att=10))
    assert [m.type for m in route.movements] == ["forward", "attachment"]


def test_tiny_or_missing_motor_segment_does_not_block_later_actions(settings):
    route, rec = capture(settings)
    rec.on_command("forward", 25, 0)
    rec.on_attachment(0, True, 40, .01)
    rec.on_sample(sample(.1, left=-1, att=NO_MOTOR))
    rec.on_attachment(1, True, 40, .1)
    rec.on_sample(sample(.2, left=-1, att=NO_MOTOR, att2=90))
    rec.stop()
    assert [(m.type, m.port) for m in route.movements] == [("attachment", "D")]
    assert not rec._completed


def test_attachment_port_is_captured_at_command_start(settings):
    route, rec = capture(settings)
    rec.on_attachment(0, True, 40, 0)
    settings.section("attachments")["att1_port"] = "B"
    rec.on_sample(sample(.1, att=30))
    rec.stop()
    assert route.movements[0].port == "C"


def test_arc_command_signature_splits_changed_ratio(settings):
    route, rec = capture(settings)
    rec.on_command("arc_fwd_left", 25, 0, signature=(110, 275))
    rec.on_sample(sample(.1, left=-20, right=50, heading=-10))
    rec.on_command("arc_fwd_left", 25, .1, signature=(0, 275))
    rec.on_sample(sample(.2, left=-20, right=100, heading=-25))
    rec.stop()
    assert len(route.movements) == 2
    assert [m.encoder["left_delta"] for m in route.movements] == [-20, 0]
    assert [m.encoder["right_delta"] for m in route.movements] == [50, 50]


def test_measured_boundaries_capture_transition_and_stop_tails(settings):
    route, rec = capture(settings)
    rec.on_command("forward", 25, 0, signature=(275, 275), boundary=sample(0))
    rec.on_sample(sample(.1, left=-10))
    rec.on_command("pivot_right", 15, .2, signature=(165, -165),
                   boundary=sample(.2, left=-60))
    rec.on_sample(sample(.3, left=-100, right=20, heading=60))
    rec.stop(.4, boundary=sample(.4, left=-120, right=0, heading=90))
    assert [m.type for m in route.movements] == ["forward", "pivot_right"]
    assert route.movements[0].encoder["left_delta"] == -60
    assert route.movements[1].target_heading == 90
    assert not any("unsampled" in m.notes for m in route.movements)


def test_missing_boundary_is_reported_not_invented(settings):
    route, rec = capture(settings)
    rec.on_command("forward", 25, .01)
    rec.on_command("pivot_right", 15, .2)
    rec.on_sample(sample(.3, left=-100, right=0, heading=20))
    rec.stop()
    assert [m.type for m in route.movements] == ["pivot_right"]
    assert any("snapshot" in message for message in rec.events)
    assert "unsampled" in route.movements[0].notes


def test_repeated_idle_and_duplicate_samples_do_not_finish_early(settings):
    route, rec = capture(settings)
    rec.on_command("forward", 25, 0)
    rec.on_sample(sample(.1, left=-40))
    rec.on_command("idle", 0, .1)
    rec.on_command("idle", 0, .11)
    assert rec._open is not None and not route.movements
    rec.on_sample(sample(.15, left=-60))
    rec.on_sample(sample(.2, left=-80))
    rec.on_sample(sample(.25, left=-80))
    assert route.movements[0].encoder["left_delta"] == -80

    rec.on_attachment(0, True, 40, .25)
    rec.on_sample(sample(.3, left=-80, att=10))
    rec.on_attachment(0, False, 40, .3)
    rec.on_sample(sample(.35, left=-80, att=10))
    rec.on_sample(sample(.35, left=-80, att=10))
    assert 0 in rec._att
    rec.on_sample(sample(.4, left=-80, att=10))
    assert 0 not in rec._att


def test_boundary_rejects_retroactive_reassignment(settings):
    _, rec = capture(settings)
    rec.on_sample(sample(1, left=-100))
    with pytest.raises(ValueError, match="predates"):
        rec.on_command("forward", 25, 1, boundary=sample(.5, left=-50))


def test_signed_odometry_keeps_reversal_coast_direction():
    odo = Odometry(10, left_sign=-1, right_sign=1)
    odo.direction = 1
    odo.update(Telemetry(0, 0, 0, 0, 0, 1, 100, 100))
    odo.update(Telemetry(1, 100, -100, 100, 0, 1, 100, 100))
    odo.direction = -1
    odo.update(Telemetry(2, 200, -150, 150, 0, 1, -100, -100))
    assert odo.y == 15  # Still physically forward after reverse is requested.
    odo.direction = 0
    odo.update(Telemetry(3, 300, -160, 160, 0, 1, 100, -100))
    assert odo.y == 16  # Residual translation during pivot initiation also counts.
    odo.reset_tracking()
    odo.update(Telemetry(4, 400, 0, 0, 0, 0, 0, 0))
    assert odo.y == 16


def test_learned_odometry_reproduces_virtual_reversal(settings):
    hub = VirtualHub(settings)
    hub.config(.02)
    hub.hold(.5, 1.5, "forward", 275, 275, 25)
    hub.hold(1.5, 2.5, "reverse", -275, -275, 25)
    hub.run(3.3)
    _, odo = hub.record_route()
    assert odo.wheel_signs == [-1, 1]
    assert odo.y == pytest.approx(hub.physics.y, abs=.06)


def test_virtual_attachment_reversal_replays_both_targets(settings):
    from app.code_generator import build_program
    from app.spike_sim_runtime import simulate_program

    hub = VirtualHub(settings)
    hub.config(.02)
    hub.at(.2, "Y 900\n")
    hub.hold(.5, 1.2, "forward", 300, 300, 27)
    hub.hold_attachment(2, 2.6, 0, 400, 40)
    hub.hold_attachment(3.5, 3.8, 0, -400, 40)
    hub.run(5)
    route, _ = hub.record_route(start_after=.3)
    assert [m.type for m in route.movements] == ["forward", "attachment", "attachment"]
    extend, retract = route.movements[1:]
    assert extend.encoder["att_delta"] > 0 > retract.encoder["att_delta"]
    sign = -1 if settings.section("attachments")["att1_inverted"] else 1   # raw motor = logical * sign
    assert retract.position == pytest.approx(hub.physics.raw_position(2) * sign, abs=2)
    program = build_program(route, settings).text
    result = simulate_program(program + "\nprint(motor.relative_position(port.C))\n", settings)
    assert result["status"] == "finished", result["error"]
    assert int(result["console"][-1]) * sign == pytest.approx(retract.position, abs=3)


def route_json(movement=None, **updates):
    payload = {"format": "fll-drive-recorder-route", "version": 1, "name": "Mission",
               "meta": {}, "movements": [movement or {"type": "forward", "distance_cm": 10}]}
    payload.update(updates)
    return json.dumps(payload)


@pytest.mark.parametrize("changes", [
    {"distance_cm": math.nan}, {"speed": math.inf}, {"target_heading": -math.inf},
    {"distance_cm": "NaN"}, {"distance_cm": True}, {"speed": 0}, {"speed": .1},
    {"encoder": None}, {"encoder": []}, {"encoder": {"left_delta": "12"}},
    {"encoder": {"left_delta": math.inf}}, {"encoder": {"anything": 12}},
    {"start_xy": [0]}, {"end_xy": [0, 1, 2]}, {"start_xy": [0, "1"]},
    {"end_xy": [0, math.nan]}, {"duration_s": -1}, {"slow": "false"},
    {"type": "attachment", "port": "AB"}, {"type": "attachment", "port": ""},
    {"type": "attachment", "port": "C)\nraise Exception()#"},
    {"source": "recorded\nraise Exception()"}, {"id": "id\ncode"},
    {"distance_cm": -2}, {"distance_source": "encoder", "encoder": {}},
])
def test_import_rejects_invalid_movement_schema(changes):
    with pytest.raises(ValueError):
        Route.from_json(route_json({"type": "forward", "distance_cm": 10, **changes}))


@pytest.mark.parametrize("updates", [
    {"name": "Mission\nraise Exception()"}, {"name": None}, {"version": True},
    {"version": 1.1}, {"movements": {}}, {"movements": [None]},
    {"meta": []}, {"meta": {"distance": math.inf}}, {"meta": {"nested": [math.nan]}},
    {"meta": {"label": "x\ncode"}},
])
def test_import_rejects_invalid_route_schema(updates):
    with pytest.raises(ValueError):
        Route.from_json(route_json(**updates))


def test_overflowed_json_numbers_and_duplicate_ids_are_rejected():
    with pytest.raises(ValueError):
        Route.from_json(route_json().replace('"distance_cm": 10', '"distance_cm": 1e999'))
    entry = {"type": "forward", "id": "same"}
    with pytest.raises(ValueError, match="unique"):
        Route.from_json(route_json(movements=[entry, entry]))


def test_finite_inputs_cannot_overflow_route_totals_on_import_or_edit():
    entries = [{"type": "forward", "distance_cm": 1e308} for _ in range(2)]
    with pytest.raises(ValueError, match="total distance"):
        Route.from_json(route_json(movements=entries))
    route = Route()
    route.add(Movement(type="forward", distance_cm=1e308))
    route.add(Movement(type="forward", distance_cm=1))
    before = route.to_json(), route.rev
    with pytest.raises(ValueError, match="total distance"):
        route.update(1, {"distance_cm": 1e308})
    assert (route.to_json(), route.rev) == before


@pytest.mark.parametrize("changes", [
    {"distance_cm": "NaN"}, {"target_heading": math.inf}, {"right_cm": -1},
    {"speed": .1}, {"speed": True}, {"port": "AB"}, {"slow": "false"},
    {"type": "attachment", "port": ""}, {"position": math.inf},
])
def test_invalid_edit_is_atomic_including_history(changes):
    route = Route()
    route.add(Movement(type="forward", distance_cm=10))
    route.rename("Before")
    route.undo()
    before = (route.to_json(), route.rev, list(route._undo), list(route._redo))
    with pytest.raises(ValueError):
        route.update(0, changes)
    assert (route.to_json(), route.rev, route._undo, route._redo) == before


def test_invalid_indices_and_duplicate_ids_leave_history_unchanged():
    route = Route()
    movement = Movement(type="forward")
    route.add(movement)
    before = route.to_json(), route.rev, list(route._undo)
    for operation in (lambda: route.insert(.5, Movement(type="forward")),
                      lambda: route.delete(True), lambda: route.move(0, .5),
                      lambda: route.add(movement)):
        with pytest.raises(ValueError):
            operation()
        assert (route.to_json(), route.rev, route._undo) == before


def arc():
    return Movement(type="arc_fwd_right", distance_cm=40, right_cm=20, target_heading=90,
                    start_heading=0, end_heading=90, start_xy=[0, 0], end_xy=[20, 20],
                    encoder={"left_delta": 400, "right_delta": 200})


def test_arc_conversion_uses_planned_geometry_when_measurement_is_invalid():
    # B013: an inserted arc has no measured pose; convert its planned geometry.
    route = Route()
    route.insert(0, Movement(type="arc_fwd_right", distance_cm=10, right_cm=4, target_heading=90))
    assert route.convert_arc(0) == 3
    first, chord, last = route.movements
    assert (first.type, chord.type, last.type) == ("pivot_right", "forward", "pivot_right")
    assert first.target_heading == chord.target_heading == 45
    # Centre path 7 cm sweeping 90 degrees: chord = 7 * sin(45deg) / (pi / 4).
    assert chord.distance_cm == round(7 * math.sin(math.pi / 4) / (math.pi / 4), 1)
    assert last.target_heading == 90 and route.planned_end_heading == 90
    assert not any(m.pose_valid for m in route.movements)
    # An edited recorded arc honours its edited target/distances, not stale telemetry.
    route = Route()
    route.add(arc())
    route.update(0, {"target_heading": 45, "distance_cm": 80})
    assert route.convert_arc(0) == 3
    assert route.movements[-1].target_heading == 45
    assert route.movements[1].distance_cm == round(50 * math.sin(math.pi / 8) / (math.pi / 8), 1)
    assert route.undo() and route.movements[0].distance_cm == 80
    route.undo()
    route.update(0, {"notes": "annotated"})
    assert route.convert_arc(0) == 3
    # Measured geometry is still used while valid: chord of (0,0)->(20,20).
    assert route.movements[1].distance_cm == round(math.hypot(20, 20), 1)


@pytest.mark.parametrize("kind", ["arc_fwd_left", "arc_fwd_right", "arc_rev_left", "arc_rev_right"])
def test_planned_arc_conversion_matches_simulated_arc_end_pose(settings, kind):
    from app.code_generator import build_program
    from app.spike_sim_runtime import simulate_program
    settings.section("startup").update(att1_mode="none", att2_mode="none")
    settings.section("codegen")["settle_ms"] = 400  # K002: let each movement stop before the next
    left, right = (8, 20) if "left" in kind else (20, 8)
    sweep = -60 if "left" in kind else 60
    if kind.startswith("arc_rev"):
        sweep = -sweep
    original = Route()
    original.insert(0, Movement(type=kind, distance_cm=left, right_cm=right, target_heading=sweep, speed=25))
    converted = copy.deepcopy(original)
    converted.convert_arc(0)
    finals = [simulate_program(build_program(r, settings).text, settings)["final"]
              for r in (original, converted)]
    assert all(simulate_program(build_program(r, settings).text, settings)["status"]
               == "finished" for r in (original, converted))
    (x1, y1, h1), (x2, y2, h2) = finals
    assert math.hypot(x1 - x2, y1 - y2) < 2.5
    assert abs(((h1 - h2) + 180) % 360 - 180) < 3


def test_planned_heading_changes_without_overwriting_recorded_telemetry():
    route = Route()
    route.add(Movement(type="pivot_right", target_heading=90, end_heading=89.8))
    route.update(0, {"target_heading": 45})
    route.add(Movement(type="attachment", port="C", end_heading=89.8))
    assert route.movements[0].end_heading == 89.8
    assert route.movements[0].planned_end_heading == 45
    assert route.planned_end_heading == route.summary()["final_heading"] == 45
    assert route.heading_before(0) == 0
    assert route.heading_before(1) == route.heading_before(2) == 45
    assert Route.from_json(route.to_json()).planned_end_heading == 45


def test_rename_is_undoable_clears_redo_and_is_noop_when_unchanged():
    route = Route("A")
    route.add(Movement(type="forward"))
    route.undo()
    route.rename("B")
    assert not route.can_redo
    revision = route.rev
    route.rename("B")
    assert route.rev == revision
    assert route.undo() and route.name == "A"
    assert route.redo() and route.name == "B"


def test_unchanged_editor_form_does_not_change_provenance_or_history():
    route = Route()
    route.add(arc())
    before = route.to_json(), route.rev, list(route._undo)
    route.update(0, {"distance_cm": "40", "right_cm": "20", "target_heading": "90",
                     "speed": "25", "notes": "", "slow": False})
    assert (route.to_json(), route.rev, route._undo) == before


def test_reordering_invalidates_absolute_pose_but_updates_planned_heading():
    route = Route()
    route.add(Movement(type="pivot_right", target_heading=90, end_heading=90))
    route.add(arc())
    route.move(1, 0)
    assert route.planned_end_heading == 90 and route.planned_end_xy is None
    # The moved arc now starts at the planned heading 0, not its recorded start.
    assert route.convert_arc(0) == 3
    assert route.movements[0].start_heading == 0 and route.movements[2].target_heading == 90


def test_calibration_keeps_field_provenance_and_rebases_undo_redo():
    route = Route()
    route.add(Movement(type="forward", distance_cm=10, encoder={"left_delta": 100}))
    route.update(0, {"notes": "notes do not change measured distance"})
    route.add(arc())
    route.update(1, {"distance_cm": 55})  # Only the left side is now manual.
    assert route.recompute_calibration(20, 1) == 2
    assert [(m.distance_cm, m.right_cm) for m in route.movements] == [(5, 0), (55, 10)]
    assert not any(m.pose_valid for m in route.movements)
    route.undo()  # Undo the left-wheel override, not the calibration setting.
    assert [(m.distance_cm, m.right_cm) for m in route.movements] == [(5, 0), (20, 10)]
    assert route.meta["deg_per_cm"] == 20
    route.redo()
    assert [(m.distance_cm, m.right_cm) for m in route.movements] == [(5, 0), (55, 10)]
    restored = Route.from_json(route.to_json())
    restored.recompute_calibration(10, 1)
    assert [(m.distance_cm, m.right_cm) for m in restored.movements] == [(10, 0), (55, 20)]


def test_failed_import_does_not_replace_controller_route(settings):
    from app.controller import Controller

    ctl = Controller(settings)
    ctl.route.add(Movement(type="forward", distance_cm=10))
    old_route, old_recorder = ctl.route, ctl.recorder
    with pytest.raises(ValueError):
        ctl.load_route_json(route_json({"type": "forward", "encoder": None}))
    assert ctl.route is old_route and ctl.recorder is old_recorder
    assert ctl.route.can_undo
