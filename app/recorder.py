"""Turns live telemetry (encoders + gyro) into route movements.

Rules (from the project brief):
* Distance comes from the ACTUAL encoder on the left port (F), exactly like
  your gyroDrive: distance_cm = abs(motor_degrees) / DEG_PER_CM.
* Headings come from the ACTUAL gyro, in your getYaw() frame
  (clockwise positive), unwrapped so a turn past +/-180 is not lost.
* Key-hold time is never converted to distance.

A movement starts when the drive command changes (keys or speed) and ends
when the next command starts, or when the robot has settled after the keys
are released. Small accidental taps are dropped.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

from hub.protocol import NO_MOTOR, Telemetry
from .route_model import (ARCS, PIVOTS, STRAIGHT, Movement, Route, normalize180, wrap_delta)


@dataclass
class Sample:
    t: float               # host time, seconds
    pos_left: int
    pos_right: int
    heading: float         # continuous heading (getYaw frame, unwrapped)
    x: float               # estimated position, cm
    y: float
    att: tuple = (NO_MOTOR, NO_MOTOR)   # attachment encoder degrees


class Odometry:
    """Continuous heading + estimated position from telemetry.

    Heading: getYaw() values, unwrapped. Position: the robot's forward travel
    is the average absolute wheel travel, signed by the commanded direction
    (pivots add no travel). This avoids guessing how your motors are mounted.
    Position is used for drawing and for arc conversion; distances written
    into code always come straight from the port F encoder.
    """

    def __init__(self, deg_per_cm: float, x: float = 0.0, y: float = 0.0):
        self.deg_per_cm = deg_per_cm
        self.heading = 0.0
        self.x = x
        self.y = y
        self.distance_cm = 0.0
        self._last: Telemetry | None = None
        self._last_yaw: float | None = None
        self._ref = 0.0
        self.direction = 0  # +1 forward, -1 reverse, 0 pivot/none (from command)

    def reset_position(self, x: float, y: float):
        self.x, self.y = x, y
        self.distance_cm = 0.0

    def update(self, t: Telemetry) -> None:
        yaw = t.yaw
        if self._last_yaw is None:
            self.heading = self._ref + yaw
        else:
            self.heading += wrap_delta(yaw, self._last_yaw)
        self._last_yaw = yaw
        if self._last is not None:
            dl = abs(t.pos_left - self._last.pos_left)
            dr = abs(t.pos_right - self._last.pos_right)
            travel = (dl + dr) / 2 / self.deg_per_cm
            if self.direction:
                ds = travel * self.direction
                h = math.radians(self.heading)
                self.x += ds * math.sin(h)
                self.y += ds * math.cos(h)
                self.distance_cm += travel
        self._last = t

    def set_heading_reference(self, heading: float):
        """Call right after the gyro was reset to 0: from now on
        route heading = heading + getYaw() (unwrapped)."""
        self._last_yaw = None
        self._ref = heading
        self.heading = heading


@dataclass
class _Open:
    kind: str
    speed: float
    start: Sample
    samples: list = field(default_factory=list)
    released_at: float | None = None


@dataclass
class _OpenAtt:
    index: int
    speed: float
    start: Sample
    released_at: float | None = None
    last_pos: int | None = None
    still: int = 0


class Recorder:
    def __init__(self, route: Route, settings):
        self.route = route
        self.settings = settings
        self.active = False
        self._open: _Open | None = None
        self._last_sample: Sample | None = None
        self._att: dict[int, _OpenAtt] = {}
        self.events: list[str] = []

    # ---- control ---------------------------------------------------------
    def start(self, first: Sample):
        self.active = True
        self._open = None
        self._last_sample = first

    def stop(self, now: float | None = None):
        if self._open is not None:
            self._finish(self._last_sample)
        for i in list(self._att):
            self._finish_att(i, self._last_sample)
        self.active = False

    # ---- attachments -------------------------------------------------------
    def on_attachment(self, index: int, moving: bool, speed: float, now: float):
        """Called when an attachment key is pressed (moving=True) or released."""
        if not self.active or self._last_sample is None:
            return
        cur = self._att.get(index)
        if moving:
            if cur is None:
                self._att[index] = _OpenAtt(index, speed, self._last_sample)
            else:
                cur.released_at = None      # pressed again before it settled: same move
        elif cur is not None and cur.released_at is None:
            cur.released_at = now

    def _att_sample(self, s: Sample):
        for i, cur in list(self._att.items()):
            pos = s.att[i]
            cur.still = cur.still + 1 if cur.last_pos is not None and abs(pos - cur.last_pos) <= 1 else 0
            cur.last_pos = pos
            if cur.released_at is not None and (cur.still >= 2 or s.t - cur.released_at > 1.0):
                self._finish_att(i, s)

    def _finish_att(self, index: int, end: Sample | None):
        cur = self._att.pop(index, None)
        if cur is None or end is None:
            return
        start_pos, end_pos = cur.start.att[index], end.att[index]
        if NO_MOTOR in (start_pos, end_pos):
            self.events.append(f"Attachment {index + 1}: no motor found, not recorded")
            return
        if abs(end_pos - start_pos) < 3:
            self.events.append(f"Ignored a tiny attachment {index + 1} tap")
            return
        port = self.settings.section("attachments")[f"att{index + 1}_port"]
        m = Movement(type="attachment", port=port, position=end_pos, speed=cur.speed,
                     start_heading=round(end.heading, 2), end_heading=round(end.heading, 2),
                     duration_s=round(end.t - cur.start.t, 2),
                     encoder={"att_start": start_pos, "att_end": end_pos, "att_delta": end_pos - start_pos},
                     start_xy=[round(end.x, 2), round(end.y, 2)], end_xy=[round(end.x, 2), round(end.y, 2)])
        last = self.route.movements[-1] if self.route.movements else None
        if last is not None and last.type == "attachment" and last.port == port and last.source == "recorded" \
                and self.settings.section("recording")["merge_repeated"]:
            m.encoder["att_start"] = last.encoder.get("att_start", start_pos)
            m.encoder["att_delta"] = end_pos - m.encoder["att_start"]
            m.id = last.id
            self.route.replace_last(m)
            self.events.append(f"Merged into attachment move #{len(self.route.movements)}")
        else:
            self.route.add(m)
            self.events.append(f"Recorded #{len(self.route.movements)} attachment {port} to {end_pos} deg")

    # ---- inputs ----------------------------------------------------------
    def on_command(self, kind: str, speed: float, now: float):
        """kind: 'idle' or a movement type. Called whenever keys or speed change."""
        if not self.active:
            return
        cur = self._open
        if cur is not None and cur.released_at is None and kind == cur.kind and speed == cur.speed:
            return
        if cur is not None:
            if kind == "idle" and cur.released_at is None:
                cur.released_at = now        # keep collecting until settled
                return
            self._finish(self._last_sample)
        if kind != "idle" and self._last_sample is not None:
            self._open = _Open(kind, speed, self._last_sample, [self._last_sample])

    def on_sample(self, s: Sample):
        self._last_sample = s
        if self.active and self._att:
            self._att_sample(s)
        cur = self._open
        if not self.active or cur is None:
            return
        cur.samples.append(s)
        if cur.released_at is not None:
            rec = self.settings.section("recording")
            settled = len(cur.samples) >= 3 and \
                abs(cur.samples[-1].pos_left - cur.samples[-2].pos_left) <= 1 and \
                abs(cur.samples[-1].pos_right - cur.samples[-2].pos_right) <= 1 and \
                abs(cur.samples[-1].heading - cur.samples[-2].heading) <= 0.2
            timed_out = (s.t - cur.released_at) * 1000 >= rec["settle_ms"] * 3
            if (settled and (s.t - cur.released_at) * 1000 >= rec["settle_ms"] / 3) or timed_out:
                self._finish(s)

    # ---- segment -> movement ---------------------------------------------
    def _finish(self, end: Sample | None):
        cur, self._open = self._open, None
        if cur is None or end is None:
            return
        m = build_movement(cur.kind, cur.speed, cur.start, end, cur.samples, self.settings)
        if m is None:
            self.events.append(f"Ignored a tiny {cur.kind} tap")
            return
        rec = self.settings.section("recording")
        last = self.route.movements[-1] if self.route.movements else None
        if rec["merge_repeated"] and last is not None and _can_merge(last, m):
            self.route.replace_last(_merge(last, m, self.settings))
            self.events.append(f"Merged into movement #{len(self.route.movements)}")
        else:
            self.route.add(m)
            self.events.append(f"Recorded #{len(self.route.movements)} {m.label}")


def snap(value: float, step: float) -> float:
    if not step:
        return round(value, 1)
    return round(value / step) * step


def build_movement(kind, speed, start: Sample, end: Sample, samples, settings) -> Movement | None:
    cal = settings.cal
    rec = settings.section("recording")
    dl = end.pos_left - start.pos_left
    dr = end.pos_right - start.pos_right
    distance = abs(dl) / cal["DEG_PER_CM"]              # port F, like gyroDrive
    turned = end.heading - start.heading
    if distance < rec["min_distance_cm"] and abs(turned) < rec["min_turn_deg"]:
        return None
    headings = [s.heading for s in samples] or [start.heading, end.heading]
    notes = []
    if kind in STRAIGHT:
        mean_h = sum(headings) / len(headings)
        target = snap(mean_h, rec["heading_snap_deg"])
        if abs(turned) > rec["straight_warn_deg"]:
            notes.append(f"heading changed {turned:+.1f} deg while driving straight "
                         "(wheel slip or a push?); gyroDrive will hold one heading")
        if abs(dr) > 0 and abs(abs(dl) - abs(dr)) / max(abs(dl), abs(dr)) > 0.15:
            notes.append(f"left/right wheels differ: F {abs(dl)} deg, E {abs(dr)} deg")
    elif kind in PIVOTS:
        target = snap(end.heading, rec["heading_snap_deg"])
        if kind == "pivot_right" and turned < 0 or kind == "pivot_left" and turned > 0:
            notes.append("gyro turned the opposite way to the key pressed; check the hub orientation")
        distance = 0.0
    else:  # arcs: both wheel distances are kept, gyroArc replays the same curve
        target = snap(end.heading, rec["heading_snap_deg"])
        if abs(turned) < 1:
            notes.append("arc barely turned; a straight drive may be what you meant")
    dec = rec["distance_decimals"]
    right_cm = abs(dr) / cal["DEG_PER_CM"] if kind in ARCS else 0.0
    return Movement(
        type=kind, distance_cm=round(distance, dec), right_cm=round(right_cm, dec),
        target_heading=target, speed=speed,
        start_heading=round(start.heading, 2), end_heading=round(end.heading, 2),
        duration_s=round(end.t - start.t, 2),
        encoder={"left_start": start.pos_left, "left_end": end.pos_left, "left_delta": dl,
                 "right_start": start.pos_right, "right_end": end.pos_right, "right_delta": dr},
        notes="; ".join(notes),
        start_xy=[round(start.x, 2), round(start.y, 2)], end_xy=[round(end.x, 2), round(end.y, 2)],
    )


def _can_merge(a: Movement, b: Movement) -> bool:
    if a.type != b.type or a.speed != b.speed or a.source != "recorded":
        return False
    if a.type in STRAIGHT:
        return normalize180(a.target_heading - b.target_heading) == 0
    return a.type in PIVOTS


def _merge(a: Movement, b: Movement, settings) -> Movement:
    enc = {"left_start": a.encoder["left_start"], "left_end": b.encoder["left_end"],
           "right_start": a.encoder["right_start"], "right_end": b.encoder["right_end"]}
    enc["left_delta"] = a.encoder["left_delta"] + b.encoder["left_delta"]
    enc["right_delta"] = a.encoder["right_delta"] + b.encoder["right_delta"]
    dec = settings.section("recording")["distance_decimals"]
    dist = abs(enc["left_delta"]) / settings.cal["DEG_PER_CM"]
    return Movement(
        type=a.type,
        distance_cm=round(dist, dec) if a.type in STRAIGHT else 0.0,
        target_heading=b.target_heading if a.type in PIVOTS else a.target_heading,
        speed=a.speed, start_heading=a.start_heading, end_heading=b.end_heading,
        duration_s=round(a.duration_s + b.duration_s, 2), encoder=enc,
        notes="; ".join(n for n in (a.notes, b.notes, "merged from 2 key presses") if n),
        start_xy=a.start_xy, end_xy=b.end_xy, id=a.id)


def now() -> float:
    return time.monotonic()
