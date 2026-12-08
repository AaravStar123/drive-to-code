"""Route = an ordered list of movements, with editing, undo/redo and JSON storage."""
from __future__ import annotations

import copy
import json
import math
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

ROUTE_FORMAT_VERSION = 1
MAX_ROUTE_BYTES = 5 * 1024 * 1024

STRAIGHT = ("forward", "reverse")
PIVOTS = ("pivot_left", "pivot_right")
ARCS = ("arc_fwd_left", "arc_fwd_right", "arc_rev_left", "arc_rev_right")
ATTACH = ("attachment", "attachment_both")   # attachment_both: unified attachment motor
TYPES = STRAIGHT + PIVOTS + ARCS + ATTACH
SOURCES = {"recorded", "inserted", "converted", "edited"}
ENCODER_KEYS = {f"{side}_{suffix}" for side in ("left", "right", "att")
                for suffix in ("start", "end", "delta")}
TYPE_LABELS = {
    "forward": "Forward", "reverse": "Reverse",
    "pivot_left": "Pivot left", "pivot_right": "Pivot right",
    "arc_fwd_left": "Forward-left arc", "arc_fwd_right": "Forward-right arc",
    "arc_rev_left": "Reverse-left arc", "arc_rev_right": "Reverse-right arc",
    "attachment": "Attachment",
    "attachment_both": "Both attachments",
}


def normalize180(angle: float) -> float:
    """Map any angle to (-180, 180]."""
    a = math.fmod(angle, 360.0)
    if a <= -180:
        a += 360
    elif a > 180:
        a -= 360
    return a


def wrap_delta(new: float, old: float) -> float:
    """Smallest signed difference new - old, in (-180, 180]."""
    return normalize180(new - old)


def is_reverse(kind: str) -> bool:
    return kind in ("reverse", "arc_rev_left", "arc_rev_right")


def _number(value, name: str, *, coerce: bool = False) -> float:
    if isinstance(value, bool) or (not coerce and not isinstance(value, (int, float))):
        raise ValueError(f"{name} must be a finite number")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not math.isfinite(result):
        raise ValueError(f"{name} must be a finite number")
    return result


def _text(value, name: str, *, multiline: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be text")
    if any((ord(c) < 32 and not (multiline and c in "\n\t")) or
           ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF or c in "\u2028\u2029" for c in value):
        raise ValueError(f"{name} contains unsupported control characters")
    return value


def _json_value(value, name="metadata", depth=0):
    """Validate JSON data before it reaches serialization or generated comments."""
    if depth > 30:
        raise ValueError(f"{name} is nested too deeply")
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        _number(value, name)
    elif isinstance(value, str):
        _text(value, name)
    elif isinstance(value, list):
        for item in value:
            _json_value(item, name, depth + 1)
    elif isinstance(value, dict):
        for key, item in value.items():
            _text(key, f"{name} key")
            _json_value(item, name, depth + 1)
    else:
        raise ValueError(f"{name} must contain only JSON values")


def _reject_constant(value):
    raise ValueError(f"nonfinite JSON number: {value}")


def _movement_totals(movements):
    distance = _number(sum(m.distance_cm for m in movements if m.type in STRAIGHT), "route total distance")
    duration = _number(sum(m.duration_s for m in movements), "route total duration")
    return distance, duration


@dataclass
class Movement:
    type: str
    distance_cm: float = 0.0          # positive always (spec: never negative)
    target_heading: float = 0.0       # absolute gyro heading (your getYaw() frame)
    speed: float = 25.0               # magnitude in %, sign comes from type
    start_heading: float = 0.0        # continuous (unwrapped) heading
    end_heading: float = 0.0
    duration_s: float = 0.0
    encoder: dict = field(default_factory=dict)  # raw degrees, see recorder
    notes: str = ""
    slow: bool = False                # use gyroDriveSlow instead of gyroDrive
    start_xy: list = field(default_factory=lambda: [0.0, 0.0])
    end_xy: list = field(default_factory=lambda: [0.0, 0.0])
    source: str = "recorded"          # recorded | inserted | converted | edited
    right_cm: float = 0.0             # arcs: right wheel travel (distance_cm = left wheel, port F)
    port: str = ""                    # attachments: hub port letter (attachment_both: attachment 1's)
    position: int = 0                 # attachments: target degrees from the reset at route start
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    distance_source: str | None = None  # encoder | manual, independent of notes/speed edits
    right_source: str | None = None
    pose_valid: bool | None = None      # measured pose still describes the current command

    def __post_init__(self):
        if not isinstance(self.type, str) or self.type not in TYPES:
            raise ValueError(f"unknown movement type {self.type!r}")
        self.distance_cm = abs(_number(self.distance_cm, "distance_cm"))
        self.right_cm = abs(_number(self.right_cm, "right_cm"))
        self.speed = abs(_number(self.speed, "speed"))
        if not 1 <= self.speed <= 100:
            raise ValueError("speed must be between 1 and 100 percent")
        self.position = int(round(_number(self.position, "position")))
        for name in ("target_heading", "start_heading", "end_heading", "duration_s"):
            setattr(self, name, _number(getattr(self, name), name))
        if self.duration_s < 0:
            raise ValueError("duration_s must not be negative")
        for name in ("start_xy", "end_xy"):
            xy = getattr(self, name)
            if not isinstance(xy, (list, tuple)) or len(xy) != 2:
                raise ValueError(f"{name} must contain exactly two coordinates")
            setattr(self, name, [_number(v, name) for v in xy])
        if not isinstance(self.encoder, dict) or set(self.encoder) - ENCODER_KEYS:
            raise ValueError("encoder must be an object with known encoder fields")
        enc = {}
        for key, value in self.encoder.items():
            number = _number(value, f"encoder.{key}")
            enc[key] = value if type(value) is int else number
        self.encoder = enc
        self.notes = _text(self.notes, "notes", multiline=True)
        self.source = _text(self.source, "source")
        if self.source not in SOURCES:
            raise ValueError("unknown movement source")
        self.id = _text(self.id, "id")
        if not self.id or len(self.id) > 128:
            raise ValueError("movement id must contain 1-128 characters")
        if not isinstance(self.slow, bool):
            raise ValueError("slow must be a boolean")
        self.port = _text(self.port, "port").strip().upper()
        if self.port not in {"", "A", "B", "C", "D", "E", "F"}:
            raise ValueError("port must be a single letter A-F")
        if self.type in ATTACH and not self.port:
            raise ValueError("an attachment movement needs a port")
        for name, key in (("distance_source", "left_delta"), ("right_source", "right_delta")):
            provenance = getattr(self, name)
            if provenance is None:
                provenance = "encoder" if self.source == "recorded" and key in self.encoder else "manual"
            if provenance not in ("encoder", "manual") or (provenance == "encoder" and key not in self.encoder):
                raise ValueError(f"{name} must describe available encoder data or be manual")
            setattr(self, name, provenance)
        if self.pose_valid is None:
            self.pose_valid = self.source in ("recorded", "converted")
        elif not isinstance(self.pose_valid, bool):
            raise ValueError("pose_valid must be a boolean")

    @property
    def label(self) -> str:
        return TYPE_LABELS[self.type]

    @property
    def heading_change(self) -> float:
        return self.end_heading - self.start_heading

    @property
    def signed_speed(self) -> float:
        return -self.speed if is_reverse(self.type) else self.speed

    @property
    def planned_end_heading(self) -> float:
        return self.end_heading if self.type in ATTACH else self.target_heading

    def to_dict(self) -> dict:
        d = asdict(self)
        d["label"] = self.label
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Movement":
        if not isinstance(d, dict):
            raise ValueError("each movement must be an object")
        names = {f.name for f in fields(cls)}
        if "type" not in d or set(d) - names - {"label"}:
            raise ValueError("movement has missing or unknown fields")
        # Constructors retain the historical signed-distance convenience; file data does not.
        for name in ("distance_cm", "right_cm", "speed"):
            if name in d and _number(d[name], name) < 0:
                raise ValueError(f"imported {name} must not be negative")
        return cls(**{k: v for k, v in d.items() if k in names})


EDITABLE = {"type", "distance_cm", "right_cm", "target_heading", "speed", "notes", "slow",
            "port", "position"}


class Route:
    def __init__(self, name: str = "Untitled route"):
        self.name = _text(name, "route name").strip()[:60] or "Untitled route"
        self.movements: list[Movement] = []
        self.meta: dict = {}
        self._undo: list[str] = []
        self._redo: list[str] = []
        self.rev = 0          # increases on every change (used to refresh the UI)
        self._calibration: tuple[float, int] | None = None

    # ---- undo / redo --------------------------------------------------------
    def _snapshot(self) -> str:
        self.validate()
        return json.dumps({"name": self.name, "meta": self.meta,
                           "calibration": self._calibration,
                           "movements": [m.to_dict() for m in self.movements]},
                          allow_nan=False, ensure_ascii=False, separators=(",", ":"))

    def _restore(self, snap: str):
        d = json.loads(snap)
        movements = [Movement.from_dict(m) for m in d["movements"]]
        meta = d.get("meta", {})
        if self._calibration is not None:
            # Rebase older settings, not commands already captured under this basis.
            # Newly recorded commands may use finer precision than earlier recordings.
            if d.get("calibration") != list(self._calibration):
                self._apply_calibration(movements, *self._calibration)
            meta["deg_per_cm"], meta["distance_decimals"] = self._calibration
        self._check_candidate(movements=movements, name=d["name"], meta=meta)
        self.name, self.movements, self.meta = d["name"], movements, meta

    def _push(self):
        snapshot = self._snapshot()
        self.rev += 1
        self._undo.append(snapshot)
        if len(self._undo) > 200:
            self._undo.pop(0)
        self._redo.clear()

    def undo(self) -> bool:
        if not self._undo:
            return False
        current = self._snapshot()
        self._restore(self._undo[-1])
        self._undo.pop()
        self._redo.append(current)
        self.rev += 1
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        current = self._snapshot()
        self._restore(self._redo[-1])
        self._redo.pop()
        self._undo.append(current)
        self.rev += 1
        return True

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    # ---- editing ------------------------------------------------------------
    def _check(self, index: int):
        if type(index) is not int:
            raise ValueError("movement index must be an integer")
        if not 0 <= index < len(self.movements):
            raise IndexError(f"no movement #{index + 1}")

    def add(self, m: Movement):
        m = Movement.from_dict(m.to_dict())
        self._check_new_id(m)
        self._check_candidate(movements=[*self.movements, m])
        self._push()
        self.movements.append(m)

    def replace_last(self, m: Movement):
        """Used when the recorder merges a repeated movement into the previous one."""
        self._check(len(self.movements) - 1)
        m = Movement.from_dict(m.to_dict())
        self._check_new_id(m, len(self.movements) - 1)
        self._check_candidate(movements=[*self.movements[:-1], m])
        self._push()
        self.movements[-1] = m

    def insert(self, index: int, m: Movement):
        if type(index) is not int:
            raise ValueError("movement index must be an integer")
        m = Movement.from_dict(m.to_dict())
        self._check_new_id(m)
        index = max(0, min(index, len(self.movements)))
        m.source = m.source if m.source != "recorded" else "inserted"
        self._check_candidate(movements=[*self.movements[:index], m, *self.movements[index:]],
                              invalidate_from=index)
        self._push()
        self.movements.insert(index, m)
        self._invalidate_geometry(index)

    def delete(self, index: int):
        self._check(index)
        self._check_candidate(movements=[*self.movements[:index], *self.movements[index + 1:]],
                              invalidate_from=index)
        self._push()
        del self.movements[index]
        self._invalidate_geometry(index)

    def move(self, index: int, new_index: int):
        self._check(index)
        if type(new_index) is not int:
            raise ValueError("destination index must be an integer")
        new_index = max(0, min(new_index, len(self.movements) - 1))
        if new_index == index:
            return
        movements = list(self.movements)
        movements.insert(new_index, movements.pop(index))
        self._check_candidate(movements=movements, invalidate_from=min(index, new_index))
        self._push()
        m = self.movements.pop(index)
        self.movements.insert(new_index, m)
        self._invalidate_geometry(min(index, new_index))

    def duplicate(self, index: int):
        self._check(index)
        m = copy.deepcopy(self.movements[index])
        m.id = uuid.uuid4().hex[:8]
        m.source = "inserted"
        self._check_candidate(movements=[*self.movements[:index + 1], m, *self.movements[index + 1:]],
                              invalidate_from=index + 1)
        self._push()
        self.movements.insert(index + 1, m)
        self._invalidate_geometry(index + 1)

    def _invalidate_geometry(self, index: int):
        for movement in self.movements[index:]:
            movement.pose_valid = False

    def _check_new_id(self, movement: Movement, replacing: int | None = None):
        if any(m.id == movement.id for i, m in enumerate(self.movements) if i != replacing):
            raise ValueError("movement ids must be unique")

    def _check_candidate(self, *, movements=None, name=None, meta=None, invalidate_from=None):
        """Check the resulting recovery payload before changing state or history."""
        candidate = Route(self.name if name is None else name)
        candidate.meta = self.meta if meta is None else meta
        candidate.movements = list(self.movements if movements is None else movements)
        if invalidate_from is not None:
            for index in range(invalidate_from, len(candidate.movements)):
                candidate.movements[index] = copy.copy(candidate.movements[index])
                candidate.movements[index].pose_valid = False
        candidate.to_json()

    def rename(self, name: str):
        name = _text(name, "route name").strip()[:60] or "Untitled route"
        if name != self.name:
            self._check_candidate(name=name)
            self._push()
            self.name = name

    def update(self, index: int, changes: dict, max_speed: float = 100.0):
        self._check(index)
        if not isinstance(changes, dict):
            raise ValueError("changes must be an object")
        bad = set(changes) - EDITABLE
        if bad:
            raise ValueError(f"cannot edit {', '.join(sorted(bad))}")
        original = self.movements[index]
        m = copy.deepcopy(original)
        if "type" in changes:
            if changes["type"] not in TYPES:
                raise ValueError(f"unknown type {changes['type']}")
            m.type = changes["type"]
        if "distance_cm" in changes:
            d = _number(changes["distance_cm"], "distance_cm", coerce=True)
            if d < 0:
                raise ValueError("distance must be positive; use a reverse movement to go backwards")
            m.distance_cm = d
            if d != original.distance_cm:
                m.distance_source = "manual"
        if "target_heading" in changes:
            m.target_heading = _number(changes["target_heading"], "target_heading", coerce=True)
        if "speed" in changes:
            s = abs(_number(changes["speed"], "speed", coerce=True))
            m.speed = min(s, _number(max_speed, "max_speed"))
        if "notes" in changes:
            m.notes = _text(changes["notes"], "notes", multiline=True)[:500]
        if "slow" in changes:
            m.slow = changes["slow"]
        if "right_cm" in changes:
            d = _number(changes["right_cm"], "right_cm", coerce=True)
            if d < 0:
                raise ValueError("wheel distance must be positive")
            m.right_cm = d
            if d != original.right_cm:
                m.right_source = "manual"
        if "port" in changes:
            m.port = changes["port"]
        if "position" in changes:
            m.position = int(round(_number(changes["position"], "position", coerce=True)))
        geometry_changed = any(getattr(m, key) != getattr(original, key)
                               for key in ("type", "distance_cm", "right_cm", "target_heading"))
        if m.type != original.type:
            m.distance_source = m.right_source = "manual"
        if m.source == "recorded":
            m.source = "edited"
        m = Movement(**asdict(m))  # Validate the complete candidate before taking a snapshot.
        if all(getattr(m, key) == getattr(original, key) for key in EDITABLE):
            return
        self._check_candidate(movements=[*self.movements[:index], m, *self.movements[index + 1:]],
                              invalidate_from=index if geometry_changed else None)
        self._push()
        self.movements[index] = m
        if geometry_changed:
            self._invalidate_geometry(index)

    @staticmethod
    def _apply_calibration(movements, deg_per_cm, decimals):
        changed = 0
        for m in movements:
            before = (m.distance_cm, m.right_cm)
            if m.type in STRAIGHT + ARCS and m.distance_source == "encoder":
                degrees = (abs(m.encoder["left_delta"]) + abs(m.encoder.get("right_delta", m.encoder["left_delta"]))) / 2 if m.type in STRAIGHT else abs(m.encoder["left_delta"])
                m.distance_cm = round(_number(degrees / deg_per_cm,
                                              "calibrated distance"), decimals)
            if m.type in ARCS and m.right_source == "encoder":
                m.right_cm = round(_number(abs(m.encoder["right_delta"]) / deg_per_cm,
                                           "calibrated right distance"), decimals)
            if before != (m.distance_cm, m.right_cm):
                m.pose_valid = False
                changed += 1
        if changed:
            # Later absolute measured coordinates also use the old distance scale.
            for m in movements:
                m.pose_valid = False
        return changed

    def recompute_calibration(self, deg_per_cm: float, decimals: int = 1) -> int:
        """Rebase encoder-derived distances, including history, on current settings.

        Calibration is a setting, not an undoable movement edit. Undo/redo restores
        command edits and resolves older encoder provenance against this basis.
        Call when either degrees-per-cm or decimal precision changes, even when
        the route is empty or all current distances are explicit manual edits.
        """
        deg_per_cm = _number(deg_per_cm, "deg_per_cm")
        if deg_per_cm <= 0 or isinstance(decimals, bool) or decimals not in (0, 1, 2):
            raise ValueError("calibration must be positive and decimals must be 0, 1, or 2")
        self.validate()
        candidate = copy.deepcopy(self.movements)
        changed = self._apply_calibration(candidate, deg_per_cm, int(decimals))
        meta = {**self.meta, "deg_per_cm": deg_per_cm, "distance_decimals": int(decimals)}
        self._check_candidate(movements=candidate, meta=meta)
        self.movements = candidate
        self._calibration = (deg_per_cm, int(decimals))
        self.meta["deg_per_cm"], self.meta["distance_decimals"] = self._calibration
        self.rev += 1
        return changed

    def clear(self):
        if not self.movements:
            return
        self._push()
        self.movements = []

    def translate(self, dx: float, dy: float):
        """Move the route's coordinate origin, including undo/redo geometry.

        Distances, headings, encoder samples and movement commands are unchanged.
        Like calibration, this is a coordinate-basis change rather than a move edit.
        """
        dx, dy = _number(dx, "x offset"), _number(dy, "y offset")
        if not dx and not dy:
            return

        def shifted(snapshot):
            data = json.loads(snapshot)
            for movement in data["movements"]:
                for key in ("start_xy", "end_xy"):
                    x, y = movement[key]
                    movement[key] = [_number(x + dx, key), _number(y + dy, key)]
            return json.dumps(data, allow_nan=False, ensure_ascii=False, separators=(",", ":"))

        current = shifted(self._snapshot())
        undo = [shifted(snapshot) for snapshot in self._undo]
        redo = [shifted(snapshot) for snapshot in self._redo]
        self._restore(current)
        self._undo, self._redo = undo, redo
        self.rev += 1

    def convert_arc(self, index: int, min_turn_deg: float = 1.0):
        """Replace an arc by turn -> straight drive -> turn (same end pose, straighter path).

        A recorded arc whose measured pose is still valid uses its measured
        start/end position (gyro + encoder odometry). Inserted, edited, moved
        or recalibrated arcs use their planned geometry instead: the start
        heading planned by the preceding movements, the arc's (edited) target
        heading and its wheel distances. The robot reaches the same end
        position and heading but drives the straight chord. Check for obstacles.
        """
        self._check(index)
        min_turn_deg = _number(min_turn_deg, "min_turn_deg")
        if min_turn_deg < 0:
            raise ValueError("min_turn_deg must not be negative")
        arc = self.movements[index]
        if arc.type not in ARCS:
            raise ValueError("only arc movements can be converted")
        reverse = is_reverse(arc.type)
        measured = all(m.pose_valid for m in self.movements[:index + 1])
        if measured:
            start_heading = arc.start_heading
            dx = arc.end_xy[0] - arc.start_xy[0]
            dy = arc.end_xy[1] - arc.start_xy[1]
        else:
            dx, dy, start_heading = self._planned_arc_chord(index)
        start_xy = list(arc.start_xy)
        end_xy = list(arc.end_xy) if measured else [start_xy[0] + dx, start_xy[1] + dy]
        length = math.hypot(dx, dy)
        if length < 0.05:
            raise ValueError("arc has no nonzero chord to convert")
        # heading 0 = robot's +y, clockwise positive (matches getYaw)
        chord = math.degrees(math.atan2(dx, dy))
        face = chord + 180 if reverse else chord
        face_cont = start_heading + wrap_delta(face, start_heading)
        new = []
        tag = f"from arc #{index + 1}"

        def turn(from_h, to_h, note, xy):
            return Movement(type="pivot_right" if to_h > from_h else "pivot_left",
                            target_heading=round(to_h), speed=arc.speed,
                            start_heading=from_h, end_heading=to_h,
                            start_xy=list(xy), end_xy=list(xy),
                            notes=f"{note} ({tag})", source="converted")

        if abs(wrap_delta(face_cont, start_heading)) >= min_turn_deg:
            new.append(turn(start_heading, face_cont, "turn to face chord", start_xy))
        new.append(Movement(type="reverse" if reverse else "forward", distance_cm=round(length, 1),
                            target_heading=round(face_cont), speed=arc.speed,
                            start_heading=face_cont, end_heading=face_cont,
                            start_xy=start_xy, end_xy=end_xy,
                            notes=f"straight chord ({tag})", source="converted"))
        end_heading = face_cont + wrap_delta(arc.planned_end_heading, face_cont)
        if abs(end_heading - face_cont) >= min_turn_deg:
            new.append(turn(face_cont, end_heading, "turn to arc end heading", end_xy))
        if not measured:
            for m in new:
                m.pose_valid = False
        self._check_candidate(movements=[*self.movements[:index], *new, *self.movements[index + 1:]])
        self._push()
        self.movements[index:index + 1] = new
        return len(new)

    def _planned_arc_chord(self, index: int) -> tuple[float, float, float]:
        """Chord (dx, dy) and start heading of an arc as the export would drive it.

        Generated arcs are gyro-steered from the planned start heading to the
        target heading while the wheels cover their distances, so the centre
        path is a circular arc of length (left + right) / 2 sweeping that angle.
        The recorded continuous sweep is kept when it still ends at the target.
        """
        arc = self.movements[index]
        start = self.heading_before(index)
        recorded = arc.end_heading - arc.start_heading
        if arc.end_heading != arc.start_heading and abs(normalize180(start + recorded - arc.target_heading)) < 0.5:
            sweep = recorded
        else:
            sweep = normalize180(arc.target_heading - start)
        path = (arc.distance_cm + arc.right_cm) / 2
        half = math.radians(sweep) / 2
        length = path if abs(half) < 1e-9 else path * math.sin(half) / half
        direction = math.radians(start + sweep / 2 + (180 if is_reverse(arc.type) else 0))
        return length * math.sin(direction), length * math.cos(direction), start

    # ---- summary / storage ----------------------------------------------------
    def validate(self):
        """Validate a candidate before controller replacement or serialization."""
        _text(self.name, "route name")
        if not isinstance(self.meta, dict):
            raise ValueError("metadata must be an object")
        _json_value(self.meta)
        if not isinstance(self.movements, list):
            raise ValueError("movements must be a list")
        ids = set()
        for m in self.movements:
            if not isinstance(m, Movement):
                raise ValueError("route entries must be movements")
            Movement.from_dict(asdict(m))
            if m.id in ids:
                raise ValueError("movement ids must be unique")
            ids.add(m.id)
        _movement_totals(self.movements)

    @property
    def planned_end_heading(self) -> float:
        return self.heading_before(len(self.movements))

    def heading_before(self, index: int) -> float:
        """Planned heading at an insertion boundary; attachments do not turn."""
        if type(index) is not int or not 0 <= index <= len(self.movements):
            raise ValueError("insertion boundary must be within the route")
        return next((m.target_heading for m in reversed(self.movements[:index])
                     if m.type not in ATTACH), 0.0)

    @property
    def planned_end_xy(self) -> list | None:
        if not self.movements or not all(m.pose_valid for m in self.movements):
            return None
        return list(self.movements[-1].end_xy)

    def summary(self) -> dict:
        drive, duration = _movement_totals(self.movements)
        arcs = [i + 1 for i, m in enumerate(self.movements) if m.type in ARCS]
        return {
            "count": len(self.movements),
            "drive_cm": round(drive, 1),
            "turns": sum(1 for m in self.movements if m.type in PIVOTS),
            "arcs": len(arcs),
            "attachments": sum(1 for m in self.movements if m.type in ATTACH),
            "unsupported_arcs": [],
            "final_heading": round(self.planned_end_heading, 1),
            "recorded_time_s": round(duration, 1),
        }

    def to_json(self) -> str:
        self.validate()
        payload = {
            "format": "fll-drive-recorder-route", "version": ROUTE_FORMAT_VERSION,
            "name": self.name, "meta": self.meta,
            "movements": [m.to_dict() for m in self.movements],
        }
        text = json.dumps(payload, indent=2, allow_nan=False, ensure_ascii=False)
        if len(text.encode("utf8")) > MAX_ROUTE_BYTES:
            # Keep large valid routes within the transport/recovery budget, without
            # multiplying non-ASCII metadata into six-byte escape sequences.
            text = json.dumps(payload, separators=(",", ":"), allow_nan=False, ensure_ascii=False)
            if len(text.encode("utf8")) > MAX_ROUTE_BYTES:
                raise ValueError("Serialized route exceeds 5 MiB")
        return text

    @classmethod
    def from_json(cls, text: str) -> "Route":
        if not isinstance(text, str):
            raise ValueError("route JSON must be text")
        if len(text.encode("utf8")) > MAX_ROUTE_BYTES:
            raise ValueError("Route input exceeds 5 MiB")
        d = json.loads(text, parse_constant=_reject_constant)
        if not isinstance(d, dict) or d.get("format") != "fll-drive-recorder-route":
            raise ValueError("not an FLL Drive Recorder route file")
        version = d.get("version")
        if type(version) is not int or version != ROUTE_FORMAT_VERSION:
            raise ValueError("unsupported route format version")
        if set(d) - {"format", "version", "name", "meta", "movements"}:
            raise ValueError("route contains unknown fields")
        if not isinstance(d.get("movements"), list):
            raise ValueError("movements must be a list")
        meta = d.get("meta", {})
        if not isinstance(meta, dict):
            raise ValueError("metadata must be an object")
        _json_value(meta)
        r = cls(d.get("name", "Untitled route"))
        r.meta = copy.deepcopy(meta)
        r.movements = [Movement.from_dict(m) for m in d["movements"]]
        r.to_json()  # Imports must also fit after canonical movement/schema expansion.
        return r

    def save(self, path: Path):
        Path(path).write_text(self.to_json(), encoding="utf8")

    @classmethod
    def load(cls, path: Path) -> "Route":
        return cls.from_json(Path(path).read_text(encoding="utf8"))
