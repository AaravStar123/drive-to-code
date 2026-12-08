"""Measured replay data and the numeric command plan used by the live receiver."""
from __future__ import annotations

import hashlib
import json
import math

from .route_model import ARCS, ATTACH, PIVOTS, STRAIGHT, normalize180

MAX_POINTS = 12000
MAX_COMMANDS = 4096
NO_MOTOR = -999999


def signature(route):
    fields = ("type", "distance_cm", "right_cm", "target_heading", "speed", "slow", "port",
              "position", "start_heading", "end_heading", "duration_s", "encoder")
    values = [{key: getattr(m, key) for key in fields} for m in route.movements]
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def measured_trace(route):
    saved = route.meta.get("replay")
    if not isinstance(saved, dict) or saved.get("version") != 1 or saved.get("signature") != signature(route):
        return None
    points = saved.get("points")
    if not isinstance(points, list) or not 2 <= len(points) <= MAX_POINTS:
        raise ValueError("Invalid recorded replay samples")
    previous = -1
    for point in points:
        if (not isinstance(point, (list, tuple)) or len(point) != 6 or
                any(type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 10000000 for v in point)):
            raise ValueError("Invalid recorded replay sample")
        if point[0] <= previous:
            raise ValueError("Replay timestamps must increase")
        previous = point[0]
    return points


def simplify_trace(points):
    """Time-aware RDP: bound wheel error to 2°, gyro to .2°, attachments to 1°."""
    if len(points) <= 2:
        return points
    tolerances = (2, 2, 2, 1, 1)
    keep = {0, len(points) - 1}
    pending = [(0, len(points) - 1)]
    while pending:
        first, last = pending.pop()
        a, b = points[first], points[last]
        span = b[0] - a[0]
        worst, split = 1.0, None
        for i in range(first + 1, last):
            f = (points[i][0] - a[0]) / span
            error = max(abs(points[i][k] - (a[k] + (b[k] - a[k]) * f)) / tolerances[k - 1] for k in range(1, 6))
            if error > worst:
                worst, split = error, i
        if split is not None:
            keep.add(split)
            pending.extend(((first, split), (split, last)))
    return [points[i] for i in sorted(keep)]


def legacy_trace(route, settings):
    """Recover measured endpoints in old files; do not substitute average headings."""
    if not route.movements or any(m.source != "recorded" for m in route.movements):
        return None
    att = settings.section("attachments")
    ports = [att["att1_port"], att["att2_port"]]
    current = [0, 0, 0, round(route.movements[0].start_heading * 10), 0, 0]
    points = [current.copy()]
    for m in route.movements:
        if m.type in STRAIGHT + PIVOTS + ARCS:
            if not {"left_delta", "right_delta"} <= m.encoder.keys():
                return None
            current[1] -= m.encoder["left_delta"]
            current[2] += m.encoder["right_delta"]
        elif m.type in ATTACH:
            if m.port not in ports or not {"att_start", "att_end", "att_delta"} <= m.encoder.keys():
                return None
            current[4 + ports.index(m.port)] = m.position
            if m.type == "attachment_both":
                current[4] = current[5] = m.position
        current[0] += max(10, round(m.duration_s * 1000))
        current[3] = round(m.end_heading * 10)
        points.append(current.copy())
    return points


def route_trace(route, settings):
    points = measured_trace(route)
    kind = "measured"
    if points is None:
        points, kind = legacy_trace(route, settings), "legacy"
    return (simplify_trace(points), kind) if points else (None, None)


def command_plan(route, settings):
    """Bounded, data-only receiver instructions. No user code is evaluated on upload."""
    cal, drv, att, startup = settings.cal, settings.section("driving"), settings.section("attachments"), settings.section("startup")
    commands = [(0, cal["DEG_PER_CM"], cal["MAX_DEG"], cal["MAX_DRIVE_PCT"], drv["accel"], att["att_max_deg"])]
    if settings.section("codegen")["reset_gyro_at_start"]:
        commands.append((1,))
    for i in range(2):
        mode = {"none": 0, "zero": 1, "absolute": 2}[startup[f"att{i + 1}_mode"]]
        if mode:
            commands.append((2, i, mode, startup[f"att{i + 1}_position"], max(1, att["att_max_deg"] * startup["speed"] / 100), startup["timeout_ms"], int(startup["skip_missing"])))
    trace, _ = route_trace(route, settings)
    if trace:
        commands.extend((8, *point) for point in trace)
    else:
        heading = 0.0
        for m in route.movements:
            target = normalize180(round(m.target_heading, 1))
            speed = -m.speed if m.type == "reverse" or m.type.startswith("arc_rev") else m.speed
            if m.type in STRAIGHT:
                commands.append((3, m.distance_cm, speed, target, int(m.slow)))
            elif m.type in PIVOTS + ARCS:
                sweep = m.end_heading - m.start_heading if m.pose_valid else normalize180(target - heading)
                commands.append((4, target, sweep, m.speed) if m.type in PIVOTS else (5, m.distance_cm, m.right_cm, speed, target, sweep))
            elif m.type in ATTACH:
                index = 2 if m.type == "attachment_both" else [att["att1_port"], att["att2_port"]].index(m.port)
                commands.append((6, index, m.position, m.speed))
            heading = target
            if settings.section("codegen")["settle_ms"]:
                commands.append((7, settings.section("codegen")["settle_ms"]))
    if len(commands) > MAX_COMMANDS:
        raise ValueError("This recording is too long for the hub's bounded replay buffer; split it into shorter runs")
    return commands
