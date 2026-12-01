"""Application settings (config.json) and reading constants from your PID file."""
from __future__ import annotations

import ast
import copy
import json
import shutil
from pathlib import Path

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
    "hub": {
        "left_port": "F", "right_port": "E",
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
        "speed": 40, "att_max_deg": 1000,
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
}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


class Settings:
    def __init__(self, path: Path = CONFIG_PATH):
        self.path = Path(path)
        self.data = copy.deepcopy(DEFAULTS)
        if self.path.exists():
            self.data = _merge(DEFAULTS, json.loads(self.path.read_text(encoding="utf8")))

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
        backup = copy.deepcopy(self.data)
        try:
            changes = self._apply(new)
            ports = [self.data["hub"]["left_port"], self.data["hub"]["right_port"],
                     self.data["attachments"]["att1_port"], self.data["attachments"]["att2_port"]]
            if len(set(ports)) != 4:
                raise ValueError("drive and attachment ports must all be different")
        except Exception:
            self.data = backup
            raise
        return changes

    def _apply(self, new: dict) -> list[str]:
        changes = []
        for section, values in new.items():
            if section not in self.data or not isinstance(values, dict):
                continue
            for key, value in values.items():
                if key not in self.data[section]:
                    continue
                old = self.data[section][key]
                if isinstance(old, bool):
                    value = bool(value)
                elif isinstance(old, (int, float)) and not isinstance(old, bool):
                    value = float(value)
                    lo, hi = LIMITS.get((section, key), (-1e9, 1e9))
                    if not lo <= value <= hi:
                        raise ValueError(f"{key} must be between {lo} and {hi}")
                    if isinstance(old, int) and value.is_integer():
                        value = int(value)
                elif isinstance(old, str):
                    value = str(value).strip()
                    if key.endswith("_port") and value.upper() not in list("ABCDEF"):
                        raise ValueError(f"{key} must be one of A-F")
                    if key.endswith("_port"):
                        value = value.upper()
                    if key == "function_name" and not value.isidentifier():
                        raise ValueError("function_name must be a valid Python name")
                if value != old:
                    self.data[section][key] = value
                    changes.append(f"{section}.{key}: {old} -> {value}")
        return changes

    def save(self):
        if self.path.exists():
            shutil.copyfile(self.path, self.path.with_suffix(".json.bak"))
        self.path.write_text(json.dumps(self.data, indent=2), encoding="utf8")


def read_pid_constants(source: str) -> dict:
    """Read top-level NAME = number assignments from the PID source (no execution)."""
    values = {}
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                v = ast.literal_eval(node.value)
            except Exception:
                continue
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                values[node.targets[0].id] = v
    return values


def calibration_mismatches(settings: Settings, pid_source: str) -> dict:
    """{name: (pid_file_value, app_value)} for calibration values that differ."""
    pid = read_pid_constants(pid_source)
    out = {}
    for k in CALIBRATION_KEYS:
        if k in pid and float(pid[k]) != float(settings.cal[k]):
            out[k] = (pid[k], settings.cal[k])
    return out
