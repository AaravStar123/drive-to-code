"""Robot Link: measured movement boundaries from protocol-3 telemetry (B077)."""
import pytest

from app.recorder import BOUNDARY_NOTE, Recorder, Sample
from app.route_model import Route
from tests.virtual_hub import VirtualHub


def forward_then_pivot(settings, tel):
    hub = VirtualHub(settings)
    hub.config(0.0, tel=tel)
    hub.drive_segments([(0.1, 1.13, "forward", 300, 300, 27), (1.13, 2.0, "pivot_right", 300, -300, 27)])
    hub.run(3.5)
    return hub


def test_b077_sparse_telemetry_transition_matches_dense_capture(settings):
    dense, _ = forward_then_pivot(settings, 20).record_route()
    sparse_hub = forward_then_pivot(settings, 500)
    sparse, _ = sparse_hub.record_route()
    legacy, _ = sparse_hub.record_route(measured_boundaries=False)
    assert [m.type for m in sparse.movements] == ["forward", "pivot_right"]
    # Same forward distance at 500 ms reports as at 20 ms reports ...
    assert abs(sparse.movements[0].distance_cm - dense.movements[0].distance_cm) <= 0.2
    # ... where the host-time cut used to lose translation into the pivot.
    assert dense.movements[0].distance_cm - legacy.movements[0].distance_cm > 1.5
    assert abs(sparse.movements[1].target_heading - dense.movements[1].target_heading) <= 1
    assert not any(BOUNDARY_NOTE in m.notes for m in sparse.movements)


def S(t, left, cmd, heading=0.0):
    return Sample(t, left, -left, heading, 0, 0, (0, 0), cmd=cmd)


def recorder(settings):
    route = Route()
    rec = Recorder(route, settings)
    rec.start(S(0, 0, (0, 0)))
    return route, rec


def test_transition_waits_for_report_showing_new_speeds(settings):
    route, rec = recorder(settings)
    rec.on_command("forward", 25, 0.0, signature=(275, 275))
    rec.on_sample(S(0.05, -50, (275, 275)))
    rec.on_sample(S(0.55, -300, (275, 275)))
    rec.on_command("pivot_right", 15, 0.6, signature=(165, -165))
    rec.on_sample(S(0.7, -420, (275, 275)))      # in flight before the pivot applied
    rec.on_sample(S(0.62, -999, (165, -165)))    # out of order: ignored
    rec.on_sample(S(0.71, -425, (165, -165)))    # hub's boundary report
    rec.on_sample(S(1.2, -500, (165, -165), heading=80))
    rec.stop(1.3, boundary=S(1.3, -505, (0, 0), heading=90))
    forward, pivot = route.movements
    assert forward.encoder["left_delta"] == -425
    assert pivot.encoder["left_start"] == -425 and pivot.target_heading == 90
    assert not rec.events or not any("snapshot" in e for e in rec.events)


def test_missing_report_falls_back_to_host_time_cut_and_says_so(settings):
    route, rec = recorder(settings)
    rec.on_command("forward", 25, 0.0, signature=(275, 275))
    rec.on_sample(S(0.05, -50, (275, 275)))
    rec.on_command("pivot_right", 15, 0.1, signature=(165, -165))
    rec.on_sample(S(0.2, -80, (275, 275)))
    rec.on_sample(S(0.5, -90, (275, 275)))       # > BOUNDARY_WAIT_S: give up waiting
    rec.stop(0.6, boundary=S(0.6, -95, (0, 0), heading=90))
    forward = route.movements[0]
    assert forward.encoder["left_delta"] == -50 and BOUNDARY_NOTE in forward.notes
    assert any("snapshot" in e for e in rec.events)


@pytest.mark.parametrize("second", ["stop", "command"])
def test_pending_transition_is_resolved_by_stop_or_next_command(settings, second):
    route, rec = recorder(settings)
    rec.on_command("forward", 25, 0.0, signature=(275, 275))
    rec.on_sample(S(0.05, -50, (275, 275)))
    rec.on_command("pivot_right", 15, 0.1, signature=(165, -165))
    if second == "command":
        rec.on_command("pivot_left", 15, 0.15, signature=(-165, 165))
        rec.on_sample(S(0.16, -60, (-165, 165), heading=-5))
    rec.stop(0.4, boundary=S(0.4, -70, (0, 0), heading=-30))
    kinds = [m.type for m in route.movements]
    assert kinds[0] == "forward" and len(kinds) == len(set(kinds))
    assert all(m.encoder for m in route.movements)
