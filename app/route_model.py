"""Route = an ordered list of movements, with editing, undo/redo and JSON storage."""
from __future__ import annotations

import copy
import json
import math
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

ROUTE_FORMAT_VERSION = 1

STRAIGHT = ("forward", "reverse")
PIVOTS = ("pivot_left", "pivot_right")
ARCS = ("arc_fwd_left", "arc_fwd_right", "arc_rev_left", "arc_rev_right")
ATTACH = ("attachment",)
TYPES = STRAIGHT + PIVOTS + ARCS + ATTACH
TYPE_LABELS = {
    "forward": "Forward", "reverse": "Reverse",
    "pivot_left": "Pivot left", "pivot_right": "Pivot right",
    "arc_fwd_left": "Forward-left arc", "arc_fwd_right": "Forward-right arc",
    "arc_rev_left": "Reverse-left arc", "arc_rev_right": "Reverse-right arc",
    "attachment": "Attachment",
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
    port: str = ""                    # attachments: hub port letter
    position: int = 0                 # attachments: target degrees from the reset at route start
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])

    def __post_init__(self):
        if self.type not in TYPES:
            raise ValueError(f"unknown movement type {self.type!r}")
        self.distance_cm = abs(float(self.distance_cm))
        self.right_cm = abs(float(self.right_cm))
        self.speed = abs(float(self.speed))
        self.position = int(round(float(self.position)))

    @property
    def label(self) -> str:
        return TYPE_LABELS[self.type]

    @property
    def heading_change(self) -> float:
        return self.end_heading - self.start_heading

    @property
    def signed_speed(self) -> float:
        return -self.speed if is_reverse(self.type) else self.speed

    def to_dict(self) -> dict:
        d = asdict(self)
        d["label"] = self.label
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Movement":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


EDITABLE = {"type", "distance_cm", "right_cm", "target_heading", "speed", "notes", "slow",
            "port", "position"}


class Route:
    def __init__(self, name: str = "Untitled route"):
        self.name = name
        self.movements: list[Movement] = []
        self.meta: dict = {}
        self._undo: list[str] = []
        self._redo: list[str] = []
        self.rev = 0          # increases on every change (used to refresh the UI)

    # ---- undo / redo --------------------------------------------------------
    def _snapshot(self) -> str:
        return json.dumps({"name": self.name, "movements": [m.to_dict() for m in self.movements]})

    def _restore(self, snap: str):
        d = json.loads(snap)
        self.name = d["name"]
        self.movements = [Movement.from_dict(m) for m in d["movements"]]

    def _push(self):
        self.rev += 1
        self._undo.append(self._snapshot())
        if len(self._undo) > 200:
            self._undo.pop(0)
        self._redo.clear()

    def undo(self) -> bool:
        if not self._undo:
            return False
        self._redo.append(self._snapshot())
        self._restore(self._undo.pop())
        self.rev += 1
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        self._undo.append(self._snapshot())
        self._restore(self._redo.pop())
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
        if not 0 <= index < len(self.movements):
            raise IndexError(f"no movement #{index + 1}")

    def add(self, m: Movement):
        self._push()
        self.movements.append(m)

    def replace_last(self, m: Movement):
        """Used when the recorder merges a repeated movement into the previous one."""
        self._push()
        self.movements[-1] = m

    def insert(self, index: int, m: Movement):
        self._push()
        index = max(0, min(index, len(self.movements)))
        m.source = m.source if m.source != "recorded" else "inserted"
        self.movements.insert(index, m)

    def delete(self, index: int):
        self._check(index)
        self._push()
        del self.movements[index]

    def move(self, index: int, new_index: int):
        self._check(index)
        new_index = max(0, min(new_index, len(self.movements) - 1))
        if new_index == index:
            return
        self._push()
        m = self.movements.pop(index)
        self.movements.insert(new_index, m)

    def duplicate(self, index: int):
        self._check(index)
        self._push()
        m = copy.deepcopy(self.movements[index])
        m.id = uuid.uuid4().hex[:8]
        m.source = "inserted"
        self.movements.insert(index + 1, m)

    def update(self, index: int, changes: dict, max_speed: float = 100.0):
        self._check(index)
        bad = set(changes) - EDITABLE
        if bad:
            raise ValueError(f"cannot edit {', '.join(sorted(bad))}")
        m = copy.deepcopy(self.movements[index])
        if "type" in changes:
            if changes["type"] not in TYPES:
                raise ValueError(f"unknown type {changes['type']}")
            m.type = changes["type"]
        if "distance_cm" in changes:
            d = float(changes["distance_cm"])
            if d < 0:
                raise ValueError("distance must be positive; use a reverse movement to go backwards")
            m.distance_cm = d
        if "target_heading" in changes:
            m.target_heading = float(changes["target_heading"])
        if "speed" in changes:
            s = abs(float(changes["speed"]))
            if s == 0:
                raise ValueError("speed must be above 0")
            m.speed = min(s, max_speed)
        if "notes" in changes:
            m.notes = str(changes["notes"])[:500]
        if "slow" in changes:
            m.slow = bool(changes["slow"])
        if "right_cm" in changes:
            d = float(changes["right_cm"])
            if d < 0:
                raise ValueError("wheel distance must be positive")
            m.right_cm = d
        if "port" in changes:
            p = str(changes["port"]).strip().upper()
            if p and p not in "ABCDEF":
                raise ValueError("port must be A-F")
            m.port = p
        if "position" in changes:
            m.position = int(round(float(changes["position"])))
        if m.type == "attachment" and not m.port:
            raise ValueError("an attachment movement needs a port")
        if m.source == "recorded":
            m.source = "edited"
        self._push()
        self.movements[index] = m

    def clear(self):
        if not self.movements:
            return
        self._push()
        self.movements = []

    def convert_arc(self, index: int, min_turn_deg: float = 1.0):
        """Replace an arc by turn -> straight drive -> turn (same end pose, straighter path).

        Uses the recorded start/end position (gyro + encoder odometry). The
        robot reaches the same end position and heading as the arc, but drives
        along the straight chord instead of the curve. Check for obstacles.
        """
        self._check(index)
        arc = self.movements[index]
        if arc.type not in ARCS:
            raise ValueError("only arc movements can be converted")
        dx = arc.end_xy[0] - arc.start_xy[0]
        dy = arc.end_xy[1] - arc.start_xy[1]
        length = math.hypot(dx, dy)
        reverse = is_reverse(arc.type)
        # heading 0 = robot's +y, clockwise positive (matches getYaw)
        chord = math.degrees(math.atan2(dx, dy))
        face = chord + 180 if reverse else chord
        face_cont = arc.start_heading + wrap_delta(face, arc.start_heading)
        new = []
        tag = f"from arc #{index + 1}"

        def turn(from_h, to_h, note):
            return Movement(type="pivot_right" if to_h > from_h else "pivot_left",
                            target_heading=round(to_h), speed=arc.speed,
                            start_heading=from_h, end_heading=to_h,
                            start_xy=list(arc.start_xy), end_xy=list(arc.start_xy),
                            notes=f"{note} ({tag})", source="converted")

        if abs(face_cont - arc.start_heading) >= min_turn_deg:
            new.append(turn(arc.start_heading, face_cont, "turn to face chord"))
        new.append(Movement(type="reverse" if reverse else "forward", distance_cm=round(length, 1),
                            target_heading=round(face_cont), speed=arc.speed,
                            start_heading=face_cont, end_heading=face_cont,
                            start_xy=list(arc.start_xy), end_xy=list(arc.end_xy),
                            notes=f"straight chord ({tag})", source="converted"))
        if abs(arc.end_heading - face_cont) >= min_turn_deg:
            t = turn(face_cont, arc.end_heading, "turn to arc end heading")
            t.start_xy = list(arc.end_xy)
            t.end_xy = list(arc.end_xy)
            new.append(t)
        self._push()
        self.movements[index:index + 1] = new
        return len(new)

    # ---- summary / storage ----------------------------------------------------
    def summary(self) -> dict:
        drive = sum(m.distance_cm for m in self.movements if m.type in STRAIGHT)
        arcs = [i + 1 for i, m in enumerate(self.movements) if m.type in ARCS]
        return {
            "count": len(self.movements),
            "drive_cm": round(drive, 1),
            "turns": sum(1 for m in self.movements if m.type in PIVOTS),
            "arcs": len(arcs),
            "attachments": sum(1 for m in self.movements if m.type in ATTACH),
            "unsupported_arcs": [],
            "final_heading": round(self.movements[-1].end_heading, 1) if self.movements else 0.0,
            "recorded_time_s": round(sum(m.duration_s for m in self.movements), 1),
        }

    def to_json(self) -> str:
        return json.dumps({
            "format": "fll-drive-recorder-route", "version": ROUTE_FORMAT_VERSION,
            "name": self.name, "meta": self.meta,
            "movements": [m.to_dict() for m in self.movements],
        }, indent=2)

    @classmethod
    def from_json(cls, text: str) -> "Route":
        d = json.loads(text)
        if d.get("format") != "fll-drive-recorder-route":
            raise ValueError("not an FLL Drive Recorder route file")
        if int(d.get("version", 0)) > ROUTE_FORMAT_VERSION:
            raise ValueError("route file is from a newer version of the app")
        r = cls(d.get("name", "Untitled route"))
        r.meta = d.get("meta", {})
        r.movements = [Movement.from_dict(m) for m in d.get("movements", [])]
        return r

    def save(self, path: Path):
        Path(path).write_text(self.to_json(), encoding="utf8")

    @classmethod
    def load(cls, path: Path) -> "Route":
        return cls.from_json(Path(path).read_text(encoding="utf8"))
