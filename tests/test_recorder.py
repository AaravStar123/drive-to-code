"""Recording from encoders + gyro (never from key-hold time)."""
import pytest

from app.recorder import Odometry, Recorder, Sample, build_movement
from app.route_model import Route
from hub.protocol import Telemetry
from tests.virtual_hub import VirtualHub


def S(t, l, r, h, x=0.0, y=0.0):
    return Sample(t, l, r, h, x, y)


def test_distance_conversion_uses_both_drive_encoders(settings):
    m = build_movement("forward", 30, S(0, 0, 0, 0), S(2, -667, 650, 0.4), [S(0, 0, 0, 0)], settings)
    assert m.distance_cm == pytest.approx((667 + 650) / 2 / 18.95, abs=0.05)
    assert m.distance_cm == 34.7
    assert m.encoder["left_delta"] == -667


def test_distance_follows_calibration(settings):
    settings.cal["DEG_PER_CM"] = 20.0
    m = build_movement("forward", 30, S(0, 0, 0, 0), S(1, 400, 400, 0), [], settings)
    assert m.distance_cm == 20.0


def test_reverse_is_positive_distance(settings):
    m = build_movement("reverse", 25, S(0, 1000, -1000, 90), S(1, 1379, -1379, 90), [S(0, 0, 0, 90)], settings)
    assert m.distance_cm == 20.0
    assert m.speed == 25 and m.signed_speed == -25


def test_pivot_records_absolute_end_heading(settings):
    m = build_movement("pivot_right", 30, S(0, 0, 0, 10.2), S(1, 100, 100, 89.6), [], settings)
    assert m.target_heading == 90          # snapped to 1 degree, absolute
    assert m.distance_cm == 0.0
    assert m.start_heading == pytest.approx(10.2)


def test_straight_target_is_mean_heading(settings):
    samples = [S(i * .1, i * 10, i * 10, h) for i, h in enumerate([44.6, 45.2, 45.1, 44.9])]
    m = build_movement("forward", 30, samples[0], samples[-1], samples, settings)
    assert m.target_heading == 45


def test_tiny_tap_is_ignored(settings):
    assert build_movement("forward", 30, S(0, 0, 0, 0), S(.1, 5, 5, 0.1), [], settings) is None


def test_odometry_unwraps_heading_across_180():
    odo = Odometry(18.95)
    for yaw_cw in [170, 178, -178, -170]:            # clockwise through +-180
        odo.update(Telemetry(0, 0, 0, 0, int(round(-yaw_cw * 10)), 0, 0, 0))
    assert odo.heading == pytest.approx(190)


def test_odometry_heading_matches_getyaw_sign():
    odo = Odometry(18.95)
    odo.update(Telemetry(0, 0, 0, 0, -900, 0, 0, 0))   # tilt -90.0 = getYaw +90 (clockwise)
    assert odo.heading == pytest.approx(90)


def test_recorder_segments_and_merges(settings):
    route = Route()
    rec = Recorder(route, settings)
    rec.start(S(0, 0, 0, 0))
    rec.on_command("forward", 30, 0.0)
    for i in range(1, 11):
        rec.on_sample(S(i * .1, i * 40, i * 40, 0))
    rec.on_command("idle", 0, 1.0)
    for i in range(11, 20):                               # settles
        rec.on_sample(S(i * .1, 400, 400, 0))
    assert len(route.movements) == 1
    rec.on_command("forward", 30, 2.0)                    # same key again -> merge
    for i in range(1, 6):
        rec.on_sample(S(2 + i * .1, 400 + i * 40, 400 + i * 40, 0))
    rec.on_command("idle", 0, 2.5)
    for i in range(6, 15):
        rec.on_sample(S(2 + i * .1, 600, 600, 0))
    assert len(route.movements) == 1
    assert route.movements[0].distance_cm == pytest.approx(600 / 18.95, abs=0.05)
    rec.on_command("pivot_right", 30, 4.0)
    for i in range(1, 6):
        rec.on_sample(S(4 + i * .1, 600 + i * 20, 600 - i * 20, i * 18))
    rec.stop()
    assert [m.type for m in route.movements] == ["forward", "pivot_right"]
    assert route.movements[1].target_heading == 90


def test_recording_with_real_receiver_in_virtual_time(settings):
    """End-to-end: receiver.py + physics + recorder. Distances come from encoders."""
    hub = VirtualHub(settings)
    v = settings.pct_to_dps(30)
    hub.config(0.0)
    hub.hold(0.5, 2.5, "forward", v, v, 30)
    hub.hold(3.5, 4.3, "pivot_right", v, -v, 30)
    hub.hold(5.5, 6.5, "reverse", -v, -v, 30)
    hub.run(8.0)
    route, odo = hub.record_route()
    kinds = [m.type for m in route.movements]
    assert kinds == ["forward", "pivot_right", "reverse"]
    fwd, turn, rev = route.movements
    # ground truth from physics: total forward wheel travel / DEG_PER_CM
    assert fwd.distance_cm == pytest.approx(abs(fwd.encoder["left_delta"]) / 18.95, abs=0.06)
    assert fwd.distance_cm > 25                    # 330 deg/s for 2 s with ramp
    assert turn.target_heading == round(turn.end_heading)
    assert rev.target_heading == turn.target_heading or abs(rev.target_heading - turn.target_heading) <= 1
    assert abs(odo.heading - hub.physics.heading) < 0.2   # odometry follows the gyro
