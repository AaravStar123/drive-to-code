"""Application settings (config.json) and reading constants from your PID file."""
from __future__ import annotations

import ast
import copy
import json
import keyword
import math
import os
import shutil
import tempfile
from pathlib import Path

from .pid_profile import DEFAULT_PID, validate_profile

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"

CALIBRATION_KEYS = [
    "DEG_PER_CM", "MAX_DRIVE_PCT", "MAX_DEG", "KP_DRIVE", "KI_DRIVE", "KD_DRIVE",
    "KP_TURN", "KP_SINGLE", "MIN_TURN_DEG", "TURN_TOLERANCE",
]

DEFAULTS: dict = {
    "calibration": {
        "DEG_PER_CM": 18.95, "MAX_DRIVE_PCT": 40, "MAX_DEG": 1100,
        "KP_DRIVE": 14, "KI_DRIVE": 0, "KD_DRIVE": 1,
        "KP_TURN": 12, "KP_SINGLE": 10, "MIN_TURN_DEG": 50, "TURN_TOLERANCE": 1,
    },
    "pid_file": "hub/robot_pid.py",
    "pid": copy.deepcopy(DEFAULT_PID),
    "hub": {
        "left_port": "F", "right_port": "E",
        "left_inverted": False, "right_inverted": False,
        "receiver_slot": 19, "run_slot": 18,
        "upload_receiver_on_connect": True,
        "watchdog_ms": 500, "telemetry_ms": 50,
        "battery_interval_ms": 2000,
    },
    "driving": {
        "default_speed": 25, "min_speed": 5,
        "accel": 800,
        "arc_inner_ratio": 0.4,
        "turn_factor": 0.6,
        "precision_factor": 0.4,
        "send_interval_ms": 100,
        "ui_watchdog_ms": 400,
        "link_timeout_ms": 1200,
    },
    "recording": {
        "min_distance_cm": 0.5, "min_turn_deg": 2.0,
        "settle_ms": 350,
        "heading_snap_deg": 1,
        "distance_decimals": 1,
        "merge_repeated": True,
        "straight_warn_deg": 6.0,
        "wrap_warn_deg": 170.0,
    },
    "attachments": {
        "att1_name": "Attachment 1", "att1_port": "C",
        "att2_name": "Attachment 2", "att2_port": "D",
        "att1_inverted": False, "att2_inverted": False,
        "speed": 40, "att_max_deg": 1000,
    },
    "startup": {
        "att1_mode": "zero", "att1_position": 0,
        "att2_mode": "zero", "att2_position": 0,
        "speed": 20, "timeout_ms": 5000, "skip_missing": True,
    },
    "simulator": {
        "track_cm": 11.2, "loop_ms": 1.0,
        "left_encoder_sign": -1, "right_encoder_sign": 1,
        "max_sim_seconds": 180,
    },
    "field": {"width_cm": 236.2, "height_cm": 114.3,
              "start_x_cm": 30.0, "start_y_cm": 25.0, "start_screen_angle": 0.0},
    "codegen": {"function_name": "recorded_run", "reset_gyro_at_start": True,
                "inline_comments": True, "settle_ms": 0},
}

# Value limits used when saving settings from the UI.
LIMITS = {
    ("calibration", "DEG_PER_CM"): (1.0, 200.0),
    ("calibration", "MAX_DRIVE_PCT"): (1, 100),
    ("calibration", "MAX_DEG"): (100, 1100),
    ("calibration", "KP_DRIVE"): (0, 200), ("calibration", "KI_DRIVE"): (0, 200),
    ("calibration", "KD_DRIVE"): (0, 200), ("calibration", "KP_TURN"): (0, 200),
    ("calibration", "KP_SINGLE"): (0, 200), ("calibration", "MIN_TURN_DEG"): (0, 1100),
    ("calibration", "TURN_TOLERANCE"): (0.1, 20),
    ("hub", "receiver_slot"): (0, 19), ("hub", "run_slot"): (0, 19),
    ("hub", "watchdog_ms"): (150, 2000), ("hub", "telemetry_ms"): (20, 500),
    ("driving", "default_speed"): (1, 100), ("driving", "accel"): (100, 10000),
    ("driving", "arc_inner_ratio"): (0.0, 0.9),
    ("driving", "turn_factor"): (0.2, 1.0), ("driving", "precision_factor"): (0.1, 1.0),
    ("attachments", "speed"): (5, 100), ("attachments", "att_max_deg"): (100, 1100),
    ("driving", "ui_watchdog_ms"): (150, 2000), ("driving", "link_timeout_ms"): (300, 5000),
    ("codegen", "settle_ms"): (0, 2000),
    ("recording", "heading_snap_deg"): (0, 90), ("recording", "distance_decimals"): (0, 2),
    ("driving", "min_speed"): (1, 100), ("driving", "send_interval_ms"): (20, 250),
    ("hub", "battery_interval_ms"): (100, 60000),
    ("recording", "min_distance_cm"): (0, 100), ("recording", "min_turn_deg"): (0, 180),
    ("recording", "settle_ms"): (0, 5000), ("recording", "straight_warn_deg"): (0, 180),
    ("recording", "wrap_warn_deg"): (0, 180),
    ("simulator", "track_cm"): (0.1, 200), ("simulator", "loop_ms"): (0.1, 100),
    ("simulator", "max_sim_seconds"): (1, 3600),
    ("field", "width_cm"): (1, 10000), ("field", "height_cm"): (1, 10000),
    ("startup", "att1_position"): (0, 359), ("startup", "att2_position"): (0, 359),
    ("startup", "speed"): (1, 100), ("startup", "timeout_ms"): (250, 60000),
}

INTEGER_FIELDS = {
    ("hub", "receiver_slot"), ("hub", "run_slot"), ("hub", "watchdog_ms"),
    ("hub", "telemetry_ms"), ("hub", "battery_interval_ms"),
    ("driving", "send_interval_ms"), ("driving", "ui_watchdog_ms"),
    ("driving", "link_timeout_ms"), ("recording", "distance_decimals"),
    ("recording", "settle_ms"), ("codegen", "settle_ms"), ("startup", "timeout_ms"),
    ("simulator", "left_encoder_sign"), ("simulator", "right_encoder_sign"),
}

# hub.receiver.main checks the watchdog and processes queued commands/telemetry
# before yielding for 10 ms. Reserve one nominal receiver poll in timer budgets.
RECEIVER_POLL_MS = 10


def _merge(base: dict, override: dict) -> dict:
    if not isinstance(override, dict):
        raise ValueError("Settings must be a JSON object")
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _commit(target: dict, candidate: dict):
    """Keep references held by live controller loops valid after an atomic check."""
    for key in list(target):
        if key not in candidate:
            del target[key]
    for key, value in candidate.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _commit(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


def _changes(old: dict, new: dict, prefix: str = "") -> list[str]:
    changes = []
    for key in old.keys() - new.keys():
        changes.append(f"{prefix}.{key}: removed" if prefix else f"{key}: removed")
    for key, value in new.items():
        path = f"{prefix}.{key}" if prefix else key
        before = old.get(key)
        if isinstance(value, dict) and isinstance(before, dict):
            changes.extend(_changes(before, value, path))
        elif value != before:
            if path == "pid.source":
                changes.append(f"pid.source: updated ({len(value)} characters)")
            else:
                changes.append(f"{path}: {before} -> {value}")
    return changes


def _validate(candidate: dict) -> dict:
    """Require JSON numeric types, then canonicalize and check finite domains."""
    unknown = set(candidate) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"Unknown settings: {', '.join(sorted(unknown))}")
    result = copy.deepcopy(candidate)
    path = result["pid_file"]
    if not isinstance(path, str) or not path.strip() or "\x00" in path or len(path) > 4096:
        raise ValueError("pid_file must be a valid file path")
    result["pid_file"] = path.strip()
    result["pid"] = validate_profile(result["pid"])
    # Recognized calibration names have one effective value for manual driving,
    # recording, simulation, and export, even when imported as custom overrides.
    for name in list(result["pid"]["constants"]):
        if name in CALIBRATION_KEYS:
            if not isinstance(result.get("calibration"), dict):
                raise ValueError("calibration must be an object")
            result["calibration"][name] = result["pid"]["constants"].pop(name)
        elif name == "ATT_MAX_DEG":
            if not isinstance(result.get("attachments"), dict):
                raise ValueError("attachments must be an object")
            result["attachments"]["att_max_deg"] = result["pid"]["constants"].pop(name)
    for section, schema in DEFAULTS.items():
        if section in ("pid_file", "pid"):
            continue
        values = result[section]
        if not isinstance(values, dict):
            raise ValueError(f"{section} must be an object")
        unknown = set(values) - set(schema)
        if unknown:
            raise ValueError(f"Unknown {section} settings: {', '.join(sorted(unknown))}")
        for key, default in schema.items():
            value = values[key]
            label = f"{section}.{key}"
            if isinstance(default, bool):
                if not isinstance(value, bool):
                    raise ValueError(f"{label} must be true or false")
            elif isinstance(default, (int, float)):
                if type(value) not in (int, float):
                    raise ValueError(f"{label} must be a JSON number (int or float), "
                                     f"not {type(value).__name__}")
                try:
                    value = float(value)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ValueError(f"{label} must be a finite number") from exc
                lo, hi = LIMITS.get((section, key), (-1e9, 1e9))
                if not math.isfinite(value) or not lo <= value <= hi:
                    raise ValueError(f"{label} must be between {lo} and {hi}")
                if (section, key) in INTEGER_FIELDS:
                    if not value.is_integer():
                        raise ValueError(f"{label} must be a whole number")
                    value = int(value)
                elif isinstance(default, int) and value.is_integer():
                    value = int(value)
                if key.endswith("encoder_sign") and value not in (-1, 1):
                    raise ValueError(f"{label} must be -1 or 1")
            elif isinstance(default, str):
                if not isinstance(value, str):
                    raise ValueError(f"{label} must be text")
                value = value.strip()
                if key.endswith("_port"):
                    value = value.upper()
                    if value not in tuple("ABCDEF"):
                        raise ValueError(f"{label} must be one of A-F")
                if key.endswith("_name") and (not value or len(value) > 80 or any(ord(c) < 32 for c in value)):
                    raise ValueError(f"{label} must contain 1–80 printable characters")
                if key == "function_name" and (not value.isidentifier() or keyword.iskeyword(value)):
                    raise ValueError("function_name must be a valid non-keyword Python name")
                if section == "startup" and key.endswith("_mode") and value not in ("none", "zero", "absolute"):
                    raise ValueError(f"{label} must be none, zero, or absolute")
            values[key] = value
    hub, att = result["hub"], result["attachments"]
    ports = [hub["left_port"], hub["right_port"], att["att1_port"], att["att2_port"]]
    if len(set(ports)) != len(ports):
        raise ValueError("drive and attachment ports must all be different")
    if hub["receiver_slot"] == hub["run_slot"]:
        raise ValueError("Receiver and autonomous run slots must be different")
    driving = result["driving"]
    if driving["min_speed"] > result["calibration"]["MAX_DRIVE_PCT"]:
        raise ValueError("Minimum drive speed cannot exceed MAX_DRIVE_PCT")
    # Controller._tick_loop schedules refreshes once per send interval; the
    # receiver checks expiry before consuming its next queued command.
    if hub["watchdog_ms"] <= driving["send_interval_ms"] + RECEIVER_POLL_MS:
        raise ValueError("hub.watchdog_ms must exceed driving.send_interval_ms "
                         f"by more than {RECEIVER_POLL_MS} ms")
    # Link recovery requires age < link_timeout_ms / 2, not merely age below
    # the loss threshold. Fit a full telemetry period plus a receiver poll in
    # that strict recovery window, regardless of the controller tick's phase.
    if driving["link_timeout_ms"] <= 2 * (hub["telemetry_ms"] + RECEIVER_POLL_MS):
        raise ValueError("driving.link_timeout_ms must exceed twice "
                         f"(hub.telemetry_ms + {RECEIVER_POLL_MS} ms) for link recovery")
    return result


class Settings:
    def __init__(self, path: Path = CONFIG_PATH):
        self.path = Path(path)
        self.data = copy.deepcopy(DEFAULTS)
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf8"))
                self.data = _validate(_merge(DEFAULTS, raw))
            except (ValueError, TypeError, KeyError) as exc:
                raise ValueError(f"Invalid settings in {self.path}: {exc}") from exc

    # convenience accessors
    @property
    def cal(self) -> dict:
        return self.data["calibration"]

    def section(self, name: str) -> dict:
        return self.data[name]

    @property
    def pid_path(self) -> Path:
        p = Path(self.data["pid_file"])
        return p if p.is_absolute() else ROOT / p

    def max_speed_pct(self) -> float:
        return float(self.cal["MAX_DRIVE_PCT"])

    def pct_to_dps(self, pct: float) -> int:
        """Same conversion as your gyroDrive: MAX_DEG * speed / 100."""
        return int(self.cal["MAX_DEG"] * pct / 100)

    def to_dict(self) -> dict:
        return copy.deepcopy(self.data)

    def validated_update(self, new: dict) -> list[str]:
        """Apply values from the UI. Returns a list of human-readable changes.

        Nothing is changed silently: every change is reported back.
        """
        candidate = _merge(self.data, new)
        if isinstance(new.get("pid"), dict) and "constants" in new["pid"]:
            # Constants are the complete override map, not a merge patch. An
            # empty map must really clear tuning from the preceding PID source.
            candidate["pid"]["constants"] = copy.deepcopy(new["pid"]["constants"])
        candidate = _validate(candidate)
        changes = _changes(self.data, candidate)
        _commit(self.data, candidate)
        return changes

    def save(self):
        payload = json.dumps(self.data, indent=2, allow_nan=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            shutil.copyfile(self.path, self.path.with_suffix(".json.bak"))
        fd, temporary = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)


def read_pid_constants(source: str) -> dict:
    """Read finite top-level NAME = number assignments without executing source."""
    values = {}
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                v = ast.literal_eval(node.value)
                # isfinite converts integers to float and can overflow even
                # when literal_eval successfully reads a valid Python integer.
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                    values[node.targets[0].id] = v
            except Exception:
                continue
    return values


def calibration_mismatches(settings: Settings, pid_source: str) -> dict:
    """{name: (pid_file_value, app_value)} for calibration values that differ."""
    pid = read_pid_constants(pid_source)
    out = {}
    for k in CALIBRATION_KEYS:
        if k in pid and float(pid[k]) != float(settings.cal[k]):
            out[k] = (pid[k], settings.cal[k])
    if "ATT_MAX_DEG" in pid and pid["ATT_MAX_DEG"] != settings.section("attachments")["att_max_deg"]:
        out["ATT_MAX_DEG"] = (pid["ATT_MAX_DEG"], settings.section("attachments")["att_max_deg"])
    return out
