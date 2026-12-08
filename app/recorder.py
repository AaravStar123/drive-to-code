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

from .route_model import ARCS, PIVOTS, STRAIGHT, Movement, Route, normalize180, wrap_delta


# HubOS MicroPython ticks wrap at a power-of-two boundary (2**30 ms).
# Sequence numbers identify applied commands, not individual telemetry frames.
HUB_TICKS_PERIOD = 1 << 30
COMMAND_SEQUENCE_PERIOD = 100000


def telemetry_is_newer(current: Telemetry, previous: Telemetry) -> bool:
    """Serial-number ordering within one explicitly established receiver epoch.

    Repeated command sequences with advancing ticks are normal. Same-tick
    snapshots require a newer command sequence. Half-range gaps are ambiguous;
    reconnect/READY must establish a new epoch rather than guessing a restart
    from a backwards clock. Gyro/encoder resets do not reset the hub clock.
    """
    elapsed = (current.hub_ms - previous.hub_ms) % HUB_TICKS_PERIOD
    sequence = (current.seq - previous.seq) % COMMAND_SEQUENCE_PERIOD
    return (elapsed < HUB_TICKS_PERIOD // 2 and
            sequence < COMMAND_SEQUENCE_PERIOD // 2 and
            (elapsed > 0 or sequence > 0))


@dataclass
class Sample:
    t: float               # host time, seconds
    pos_left: int
    pos_right: int
    heading: float         # continuous heading (getYaw frame, unwrapped)
    x: float               # estimated position, cm
    y: float
    att: tuple = (NO_MOTOR, NO_MOTOR)   # attachment encoder degrees
    hub_seq: int | None = None
    hub_ms: int | None = None
    pose_valid: bool = True
    # Wheel speeds the receiver had applied when it took this sample
    # (Telemetry.left_dps/right_dps). None when the source does not report it.
    cmd: tuple | None = None


# How long a drive transition waits for the hub's measured boundary report
# before falling back to the (explicitly uncertain) host-time boundary.
BOUNDARY_WAIT_S = 0.3


class Odometry:
    """Continuous heading + estimated position from telemetry.

    Heading: getYaw() values, unwrapped. Position integrates signed wheel travel.
    Signs map protocol encoder degrees to physical forward wheel travel, after
    receiver inversion normalization. DEG_PER_CM assumes calibrated wheel size,
    negligible slip, and the same scale on both wheels; gyro defines heading.
    Learning requires two measured idle intervals, then one observable command
    transition from rest. It assumes no external push/unreported command during
    calibration. Connecting while moving cannot identify physical mounting:
    defer learning until standstill rather than latching a reversing coast.
    Ports/inversions must be calibrated so logical forward is physically forward;
    encoders alone cannot discover which end of the chassis faces the field.
    Commands identify mounting orientation, never subsequent travel direction.
    Position is used for drawing and for arc conversion; distances written
    into code always come straight from the port F encoder.
    """

    def __init__(self, deg_per_cm: float, x: float = 0.0, y: float = 0.0,
                 *, left_sign: int | None = None, right_sign: int | None = None):
        self.deg_per_cm = deg_per_cm
        self.heading = 0.0
        self.x = x
        self.y = y
        self.distance_cm = 0.0
        self.position_valid = True
        self._last: Telemetry | None = None
        self._last_yaw: float | None = None
        self._last_turns: int | None = None
        self._ref = 0.0
        self.direction = 0  # +1 forward, -1 reverse, 0 pivot/none (from command)
        self.set_wheel_signs(left_sign, right_sign)

    def set_wheel_signs(self, left: int | None, right: int | None):
        if any(s not in (-1, 1, None) or isinstance(s, bool) for s in (left, right)):
            raise ValueError("wheel mounting signs must be -1, +1, or None")
        self.wheel_signs = [left, right]
        self._stationary = [0, 0]

    def reset_tracking(self):
        """Discard encoder/yaw baselines after reconnecting or resetting counters."""
        self._last = None
        self._last_yaw = None
        self._last_turns = None
        self._stationary = [0, 0]

    def reset_position(self, x: float, y: float):
        self.x, self.y = x, y
        self.distance_cm = 0.0
        self.position_valid = True
        self._last = None
        self._stationary = [0, 0]

    def update(self, t: Telemetry) -> None:
        yaw = t.yaw
        previous_heading = self.heading
        turns = getattr(t, "yaw_turns", None)
        if self._last_yaw is None:
            self.heading = self._ref + yaw
        elif turns is not None and self._last_turns is not None:
            # Protocol 3: the hub counted every +/-180 wrap at 10 ms, so the
            # change is exact even for >180 degrees between sparse reports (B080).
            self.heading += (yaw - self._last_yaw) - 360.0 * (turns - self._last_turns)
        else:
            self.heading += wrap_delta(yaw, self._last_yaw)
        self._last_yaw = yaw
        self._last_turns = turns
        if self._last is not None:
            deltas = [t.pos_left - self._last.pos_left, t.pos_right - self._last.pos_right]
            commands = (t.left_dps, t.right_dps)
            previous_commands = (self._last.left_dps, self._last.right_dps)
            sequence = (t.seq - self._last.seq) % COMMAND_SEQUENCE_PERIOD
            for i, delta in enumerate(deltas):
                if self.wheel_signs[i] is None:
                    command, previous = commands[i], previous_commands[i]
                    if not delta and not command and not previous:
                        self._stationary[i] += 1
                    elif self._stationary[i] >= 2 and command and sequence <= 1 and \
                            (not previous or command == previous):
                        # Preserve readiness through sub-degree startup motion.
                        if not delta:
                            continue
                        self.wheel_signs[i] = 1 if delta * command > 0 else -1
                        self._stationary[i] = 0
                    else:
                        self._stationary[i] = 0
            if all(sign is not None for sign in self.wheel_signs):
                ds = sum(delta * sign for delta, sign in zip(deltas, self.wheel_signs)) / 2 / self.deg_per_cm
            else:
                # Unknown physical direction is not measurable from a command.
                # Keep encoder distances, but do not invent drawable geometry.
                ds = 0.0
                if any(deltas):
                    self.position_valid = False
            h = math.radians((previous_heading + self.heading) / 2)
            self.x += ds * math.sin(h)
            self.y += ds * math.cos(h)
            self.distance_cm += abs(ds)
        self._last = t

    def set_heading_reference(self, heading: float):
        """Call right after the gyro was reset to 0: from now on
        route heading = heading + getYaw() (unwrapped)."""
        self._last_yaw = None
        self._last_turns = None
        self._ref = heading
        self.heading = heading


@dataclass
class _Open:
    kind: str
    speed: float
    start: Sample
    samples: list = field(default_factory=list)
    released_at: float | None = None
    order: int = 0
    signature: object = None
    uncertain_boundary: bool = False


@dataclass
class _PendingTransition:
    """A drive change whose exact boundary is the first sample showing the hub
    applied it (protocol 3 sends one immediately when motion changes)."""
    previous: _Open
    kind: str
    speed: float
    signature: object
    order: int
    command_time: float
    legacy: Sample
    base_cmd: tuple
    samples: list = field(default_factory=list)


@dataclass
class _OpenAtt:
    index: int
    speed: float
    start: Sample
    released_at: float | None = None
    last_pos: int | None = None
    still: int = 0
    order: int = 0
    signed_command: float | None = None
    port: str = ""
    uncertain_boundary: bool = False
    unified: bool = False


class Recorder:
    def __init__(self, route: Route, settings):
        self.route = route
        self.settings = settings
        self.active = False
        self._open: _Open | None = None
        self._last_sample: Sample | None = None
        self._att: dict[int, _OpenAtt] = {}
        self.events: list[str] = []
        self._sequence = 0
        self._next_commit = 0
        self._completed: dict[int, Movement | None] = {}
        self._warned_boundary = False
        self._pending: _PendingTransition | None = None
        self._trace = None
        self._trace_base = None
        self._trace_prefix = None

    # ---- control ---------------------------------------------------------
    def start(self, first: Sample):
        if self.active:
            raise ValueError("recording is already active")
        self.active = True
        self._open = None
        self._att.clear()
        self._completed.clear()
        self._sequence = self._next_commit = 0
        self._warned_boundary = False
        self._pending = None
        self._last_sample = first
        from .replay import measured_trace
        previous = measured_trace(self.route) if self.route.movements else None
        self._trace = [list(p) for p in previous] if previous else ([] if not self.route.movements else None)
        self._trace_prefix = self._trace[-1].copy() if self._trace else [0, 0, 0, round(first.heading * 10), 0, 0]
        self._trace_base = first
        self._trace_sample(first)

    def invalidate_trace(self):
        self._trace = None

    def _trace_sample(self, sample):
        if self._trace is None:
            return
        from .replay import MAX_POINTS
        if len(self._trace) >= MAX_POINTS:
            self._trace = None
            self.events.append("Replay sample limit reached; split long recordings into separate runs")
            return
        base, prefix = self._trace_base, self._trace_prefix
        elapsed = ((sample.hub_ms - base.hub_ms) % HUB_TICKS_PERIOD if sample.hub_ms is not None and base.hub_ms is not None
                   else round((sample.t - base.t) * 1000))
        stamp = prefix[0] + elapsed + (10 if prefix[0] else 0)
        if self._trace and stamp <= self._trace[-1][0]:
            return
        attachments = [NO_MOTOR if NO_MOTOR in (sample.att[i], base.att[i]) else prefix[4 + i] + sample.att[i] - base.att[i] for i in (0, 1)]
        self._trace.append([stamp, prefix[1] - (sample.pos_left - base.pos_left), prefix[2] + sample.pos_right - base.pos_right,
                            round(sample.heading * 10), *attachments])

    def stop(self, now: float | None = None, *, boundary: Sample | None = None):
        if not self.active:
            return
        if self._pending is not None:
            if boundary is not None:
                self.on_sample(boundary)   # may itself be the measured boundary
            self._resolve_pending(None)
        uncertain = self._boundary(now, boundary)
        if uncertain:
            if self._open is not None:
                self._open.uncertain_boundary = True
            for cur in self._att.values():
                cur.uncertain_boundary = True
        if self._open is not None:
            self._finish(self._last_sample)
        for i in list(self._att):
            self._finish_att(i, self._last_sample)
        self.active = False
        if self._trace is not None and len(self._trace) >= 2:
            from .replay import signature
            self.route.meta["replay"] = {"version": 1, "signature": signature(self.route), "points": self._trace}
        self._trace = None

    def _new_order(self) -> int:
        order = self._sequence
        self._sequence += 1
        return order

    def _resolve_pending(self, measured: Sample | None):
        """Split a deferred drive transition at the measured boundary sample, or
        (no report arrived) at the host-time boundary, flagged as uncertain."""
        p, self._pending = self._pending, None
        if p is None:
            return
        previous = p.previous
        if measured is not None:
            k = next(i for i, s in enumerate(p.samples) if s is measured)
            previous.samples.extend(p.samples[:k + 1])
            self._open = previous
            self._finish(measured)
            start, rest, uncertain = measured, p.samples[k + 1:], False
        else:
            previous.uncertain_boundary = True
            self._warn_boundary()
            self._open = previous
            self._finish(p.legacy)
            start, rest, uncertain = p.legacy, list(p.samples), True
        self._open = _Open(p.kind, p.speed, start, [start], order=p.order, signature=p.signature,
                           uncertain_boundary=uncertain)
        for s in rest:
            self._open_sample(s)

    def _warn_boundary(self):
        if not self._warned_boundary:
            self.events.append("Command boundary lacks a telemetry snapshot; motion between reports may be misassigned")
            self._warned_boundary = True

    def _boundary(self, command_time: float | None, boundary: Sample | None) -> bool:
        """Accept a measured transition snapshot; never invent encoder motion.

        Legacy callers can use the latest sample, but that remains an explicitly
        uncertain boundary. Accurate capture needs a hub snapshot at application
        of the command (and a final snapshot before stopping recording).
        """
        if boundary is not None:
            if self._last_sample is not None and boundary.t < self._last_sample.t:
                raise ValueError("boundary predates already consumed telemetry")
            self.on_sample(boundary)
            return False
        uncertain = (command_time is not None and self._last_sample is not None and
                     command_time - self._last_sample.t > 0.001)
        if uncertain:
            self._warn_boundary()
        return uncertain

    def _complete(self, order: int, movement: Movement | None):
        self._completed[order] = movement
        while self._next_commit in self._completed:
            m = self._completed.pop(self._next_commit)
            self._next_commit += 1
            if m is None:
                continue
            last = self.route.movements[-1] if self.route.movements else None
            if self.settings.section("recording")["merge_repeated"] and last is not None and _can_merge(last, m):
                self.route.replace_last(_merge(last, m, self.settings))
                self.events.append(f"Merged into movement #{len(self.route.movements)}")
            else:
                self.route.add(m)
                self.events.append(f"Recorded #{len(self.route.movements)} {m.label}")

    # ---- attachments -------------------------------------------------------
    def on_attachment(self, index: int, moving: bool, speed: float, now: float,
                      *, signed_command: float | None = None, boundary: Sample | None = None,
                      unified: bool = False):
        """Called when an attachment key is pressed (moving=True) or released.

        unified=True (unified attachment motor): index 0 is tracked and the
        movement drives both attachments to attachment 1's position."""
        if not self.active or self._last_sample is None:
            return
        if index not in (0, 1):
            raise ValueError("attachment index must be 0 or 1")
        cur = self._att.get(index)
        if (boundary is None and cur is not None and moving and cur.released_at is None and
                signed_command is not None and cur.signed_command == signed_command and cur.speed == speed):
            return
        last = self._last_sample
        if boundary is None and last.cmd is not None and (
                (moving and cur is None) or (not moving and cur is not None and cur.released_at is None)):
            uncertain = False   # same reasoning as drive starts/releases (measured source)
        else:
            uncertain = self._boundary(now, boundary)
        cur = self._att.get(index)
        if cur is not None and uncertain:
            cur.uncertain_boundary = True
        if moving:
            if (cur is not None and cur.released_at is None and signed_command is not None and
                    cur.signed_command == signed_command and cur.speed == speed):
                return
            if cur is not None:
                self._finish_att(index, self._last_sample)
            self._att[index] = _OpenAtt(
                index, speed, self._last_sample, last_pos=self._last_sample.att[index],
                order=self._new_order(), signed_command=signed_command,
                port=self.settings.section("attachments")[f"att{index + 1}_port"],
                uncertain_boundary=uncertain, unified=unified)
        elif cur is not None and cur.released_at is None:
            cur.released_at = now
            cur.still = 0

    def _att_sample(self, s: Sample):
        for i, cur in list(self._att.items()):
            pos = s.att[i]
            cur.still = cur.still + 1 if cur.last_pos is not None and abs(pos - cur.last_pos) <= 1 else 0
            cur.last_pos = pos
            if cur.released_at is not None and (cur.still >= 2 or s.t - cur.released_at > 1.0):
                self._finish_att(i, s)

    def _finish_att(self, index: int, end: Sample | None):
        cur = self._att.pop(index, None)
        if cur is None:
            return
        if end is None:
            self._complete(cur.order, None)
            return
        start_pos, end_pos = cur.start.att[index], end.att[index]
        if NO_MOTOR in (start_pos, end_pos):
            self.events.append(f"Attachment {index + 1}: no motor found, not recorded")
            self._complete(cur.order, None)
            return
        if abs(end_pos - start_pos) < 3:
            self.events.append(f"Ignored a tiny attachment {index + 1} tap")
            self._complete(cur.order, None)
            return
        port = cur.port
        m = Movement(type="attachment_both" if cur.unified else "attachment", port=port,
                     position=end_pos, speed=cur.speed,
                     start_heading=round(cur.start.heading, 2), end_heading=round(end.heading, 2),
                     duration_s=round(end.t - cur.start.t, 2),
                     encoder={"att_start": start_pos, "att_end": end_pos, "att_delta": end_pos - start_pos},
                      start_xy=[round(cur.start.x, 2), round(cur.start.y, 2)],
                      end_xy=[round(end.x, 2), round(end.y, 2)],
                      pose_valid=cur.start.pose_valid and end.pose_valid,
                      notes=BOUNDARY_NOTE if cur.uncertain_boundary else "")
        self._complete(cur.order, m)

    def on_alignment(self, start: Sample, end: Sample, speed: float):
        """Unified attachment motor turned on: attachment 2 was run to attachment 1's
        position. Record it as one movement to that position, so replay lines
        both attachments up at the same point in the route."""
        if not self.active:
            return
        target, before, after = end.att[0], start.att[1], end.att[1]
        if NO_MOTOR in (target, before, after):
            return
        m = Movement(type="attachment_both", port=self.settings.section("attachments")["att1_port"],
                     position=target, speed=speed,
                     start_heading=round(start.heading, 2), end_heading=round(end.heading, 2),
                     duration_s=round(max(0.0, end.t - start.t), 2),
                     encoder={"att_start": before, "att_end": after, "att_delta": after - before},
                     start_xy=[round(start.x, 2), round(start.y, 2)], end_xy=[round(end.x, 2), round(end.y, 2)],
                     pose_valid=start.pose_valid and end.pose_valid, notes=ALIGN_NOTE)
        self._complete(self._new_order(), m)

    # ---- inputs ----------------------------------------------------------
    def on_command(self, kind: str, speed: float, now: float,
                   *, signature=None, boundary: Sample | None = None):
        """kind: 'idle' or a movement type. Called whenever keys or speed change."""
        if not self.active:
            return
        if kind not in STRAIGHT + PIVOTS + ARCS + ("idle",):
            raise ValueError(f"unknown drive command {kind!r}")
        if self._pending is not None:
            p = self._pending
            if boundary is None and kind == p.kind and speed == p.speed and signature == p.signature:
                return
            self._resolve_pending(None)
        cur = self._open
        if (boundary is None and cur is not None and kind != "idle" and self._last_sample is not None and
                self._last_sample.cmd is not None and command_time_is_late(now, self._last_sample) and
                not (cur.released_at is None and kind == cur.kind and speed == cur.speed and
                     signature == cur.signature)):
            # Wait for the hub's measured report of the change instead of
            # cutting at a sample that may be up to one telemetry period old.
            self._open = None
            self._pending = _PendingTransition(cur, kind, speed, signature, self._new_order(), now,
                                               self._last_sample, self._last_sample.cmd)
            return
        if (boundary is None and cur is not None and cur.released_at is None and kind == cur.kind and
                speed == cur.speed and signature == cur.signature):
            return
        last = self._last_sample
        if boundary is None and last is not None and last.cmd is not None and (
                (cur is None and kind != "idle" and not any(last.cmd)) or (cur is not None and kind == "idle")):
            # Measured-source exemptions: starting from a hub-reported standstill
            # cannot misassign motion, and a released segment keeps collecting
            # until the robot has settled.
            uncertain = False
        else:
            uncertain = self._boundary(now, boundary)
        cur = self._open
        if cur is not None and uncertain:
            cur.uncertain_boundary = True
        if (cur is not None and cur.released_at is None and kind == cur.kind and
                speed == cur.speed and signature == cur.signature):
            return
        if cur is not None:
            if kind == "idle":
                if cur.released_at is None:
                    cur.released_at = now        # keep collecting until settled
                return
            self._finish(self._last_sample)
        if kind != "idle" and self._last_sample is not None:
            self._open = _Open(kind, speed, self._last_sample, [self._last_sample],
                               order=self._new_order(), signature=signature,
                               uncertain_boundary=uncertain)

    def on_sample(self, s: Sample):
        if self._last_sample is not None and (s.t < self._last_sample.t or s == self._last_sample):
            return  # Delayed/out-of-order telemetry cannot move a boundary backwards.
        self._last_sample = s
        if self.active:
            self._trace_sample(s)
        if self.active and self._att:
            self._att_sample(s)
        p = self._pending
        if self.active and p is not None:
            p.samples.append(s)
            if _shows_applied(p, s):
                self._resolve_pending(s)
            elif s.t - p.command_time > BOUNDARY_WAIT_S:
                self._resolve_pending(None)
            return
        if self.active:
            self._open_sample(s)

    def _open_sample(self, s: Sample):
        cur = self._open
        if cur is None:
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
        if cur is None:
            return
        if end is None:
            self._complete(cur.order, None)
            return
        m = build_movement(cur.kind, cur.speed, cur.start, end, cur.samples, self.settings)
        if m is None:
            self.events.append(f"Ignored a tiny {cur.kind} tap")
            self._complete(cur.order, None)
            return
        if cur.uncertain_boundary:
            m.notes = "; ".join(n for n in (m.notes, BOUNDARY_NOTE) if n)
        self._complete(cur.order, m)


ALIGN_NOTE = "Unified attachment motor on: attachment 2 lined up with attachment 1"
BOUNDARY_NOTE = "Command boundary used preceding telemetry; unsampled motion may belong to an adjacent movement"


def snap(value: float, step: float) -> float:
    if not step:
        return round(value, 1)
    return round(round(value / step, 10)) * step


def build_movement(kind, speed, start: Sample, end: Sample, samples, settings) -> Movement | None:
    cal = settings.cal
    rec = settings.section("recording")
    dl = end.pos_left - start.pos_left
    dr = end.pos_right - start.pos_right
    distance = ((abs(dl) + abs(dr)) / 2 if kind in STRAIGHT else abs(dl)) / cal["DEG_PER_CM"]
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
        pose_valid=start.pose_valid and end.pose_valid and all(s.pose_valid for s in samples),
        start_xy=[round(start.x, 2), round(start.y, 2)], end_xy=[round(end.x, 2), round(end.y, 2)],
    )


def _can_merge(a: Movement, b: Movement) -> bool:
    if a.type != b.type or a.speed != b.speed or a.source != "recorded" or b.source != "recorded":
        return False
    if a.type in ("attachment", "attachment_both"):
        required = {"att_start", "att_end", "att_delta"}
        return (ALIGN_NOTE not in (a.notes, b.notes) and required <= a.encoder.keys() and required <= b.encoder.keys() and
                a.port == b.port and a.encoder["att_end"] == b.encoder["att_start"] and
                a.encoder["att_delta"] * b.encoder["att_delta"] > 0)
    required = {f"{side}_{suffix}" for side in ("left", "right") for suffix in ("start", "end", "delta")}
    if not (required <= a.encoder.keys() and required <= b.encoder.keys()):
        return False
    if any(a.encoder[f"{side}_end"] != b.encoder[f"{side}_start"] for side in ("left", "right")):
        return False
    if a.type in STRAIGHT:
        return normalize180(a.target_heading - b.target_heading) == 0
    return a.type in PIVOTS


def _merge(a: Movement, b: Movement, settings) -> Movement:
    if a.type in ("attachment", "attachment_both"):
        return Movement(type=a.type, port=a.port, position=b.position, speed=a.speed,
                        start_heading=a.start_heading, end_heading=b.end_heading,
                        duration_s=round(a.duration_s + b.duration_s, 2),
                        encoder={"att_start": a.encoder["att_start"], "att_end": b.encoder["att_end"],
                                 "att_delta": a.encoder["att_delta"] + b.encoder["att_delta"]},
                        notes="; ".join(n for n in (a.notes, b.notes) if n),
                        start_xy=a.start_xy, end_xy=b.end_xy, id=a.id,
                        pose_valid=a.pose_valid and b.pose_valid)
    enc = {"left_start": a.encoder["left_start"], "left_end": b.encoder["left_end"],
           "right_start": a.encoder["right_start"], "right_end": b.encoder["right_end"]}
    enc["left_delta"] = a.encoder["left_delta"] + b.encoder["left_delta"]
    enc["right_delta"] = a.encoder["right_delta"] + b.encoder["right_delta"]
    dec = settings.section("recording")["distance_decimals"]
    dist = (abs(enc["left_delta"]) + abs(enc["right_delta"])) / 2 / settings.cal["DEG_PER_CM"]
    return Movement(
        type=a.type,
        distance_cm=round(dist, dec) if a.type in STRAIGHT else 0.0,
        target_heading=b.target_heading if a.type in PIVOTS else a.target_heading,
        speed=a.speed, start_heading=a.start_heading, end_heading=b.end_heading,
        duration_s=round(a.duration_s + b.duration_s, 2), encoder=enc,
        notes="; ".join(n for n in (a.notes, b.notes, "merged from 2 key presses") if n),
        start_xy=a.start_xy, end_xy=b.end_xy, id=a.id,
        pose_valid=a.pose_valid and b.pose_valid)


def _shows_applied(p: _PendingTransition, s: Sample) -> bool:
    """True for the first report taken after the hub applied the new wheel speeds.
    The signature is the exact (left, right) sent; anything else falls back to
    'speeds changed', and a capped/unchanged command times out to the legacy cut."""
    if s.cmd is None:
        return False
    sig = p.signature
    if isinstance(sig, tuple) and len(sig) == 2:
        return tuple(s.cmd) == tuple(sig)
    return tuple(s.cmd) != tuple(p.base_cmd)


def command_time_is_late(command_time: float | None, last: Sample) -> bool:
    return command_time is not None and command_time - last.t > 0.001


def now() -> float:
    return time.monotonic()
