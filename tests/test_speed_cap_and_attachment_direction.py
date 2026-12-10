"""100 % drive speed support and inverted-by-default attachment motors."""
import ast
import json
from pathlib import Path

import pytest

from app.code_generator import build_program
from app.controller import Controller, keys_to_command
from app.robot_connection import receiver_source
from app.route_model import Route
from app.settings import DEFAULTS, LIMITS, SPEED_CAP_PCT, Settings
from hub import protocol as P
from tests.virtual_hub import VirtualHub

ROOT = Path(__file__).resolve().parent.parent


def test_defaults_cap_drive_speed_at_100_and_invert_attachments():
    assert SPEED_CAP_PCT == 100
    assert DEFAULTS["calibration"]["MAX_DRIVE_PCT"] == 100
    for key in (("calibration", "MAX_DRIVE_PCT"), ("driving", "default_speed"), ("driving", "min_speed")):
        assert LIMITS[key][1] == 100, key
    assert DEFAULTS["attachments"]["att1_inverted"] is True
    assert DEFAULTS["attachments"]["att2_inverted"] is True
    assert P.HARD_DRIVE_DPS == 1100 == P.HARD_MAX_DPS


def test_local_config_preserves_saved_speed_and_attachment_directions():
    config = json.loads((ROOT / "config.json").read_text())
    loaded = Settings(ROOT / "config.json")
    assert loaded.cal["MAX_DRIVE_PCT"] == config["calibration"]["MAX_DRIVE_PCT"]
    for key in ("att1_inverted", "att2_inverted"):
        assert loaded.section("attachments")[key] == config["attachments"][key]


def test_older_config_above_the_cap_loads_at_100(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"calibration": {"MAX_DRIVE_PCT": 150},
                                "driving": {"default_speed": 120, "min_speed": 110}}))
    s = Settings(path)
    assert s.cal["MAX_DRIVE_PCT"] == 100
    assert s.section("driving")["default_speed"] == 100 and s.section("driving")["min_speed"] == 100


def test_older_config_keeps_its_own_lower_speed_and_attachment_direction(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"calibration": {"MAX_DRIVE_PCT": 40},
                                "attachments": {"att1_inverted": False, "att2_inverted": False}}))
    s = Settings(path)
    assert s.cal["MAX_DRIVE_PCT"] == 40
    assert s.section("attachments")["att1_inverted"] is False


@pytest.mark.parametrize("update", [{"calibration": {"MAX_DRIVE_PCT": 101}},
                                    {"driving": {"default_speed": 101}},
                                    {"driving": {"min_speed": 101}}])
def test_ui_cannot_save_a_speed_above_the_cap(settings, update):
    with pytest.raises(ValueError, match="between"):
        settings.validated_update(update)


def test_exported_program_flips_attachments_and_caps_wheels(settings):
    text = build_program(Route("Cap"), settings).text
    assert "ATT1_SIGN = -1" in text and "ATT2_SIGN = -1" in text
    assert "MAX_DRIVE_PCT = 100" in text
    assert "cap = MAX_DEG * MAX_DRIVE_PCT / 100" in text
    assert "clamp(abs(speed), 0, MAX_DRIVE_PCT)" in text


@pytest.mark.parametrize("cap", [40, 100])
@pytest.mark.parametrize("key, sign", [("w", 1), ("s", -1)])
def test_controller_and_receiver_apply_the_configured_full_speed(settings, cap, key, sign):
    settings.validated_update({"calibration": {"MAX_DRIVE_PCT": cap}})
    controller = Controller(settings)
    assert controller.status_dict()["max_speed"] == cap
    controller.set_speed(100)
    _, left, right, speed = keys_to_command({key}, controller.speed, settings)
    assert speed == cap
    assert (left, right) == (sign * 1100 * cap // 100,) * 2
    hub = VirtualHub(settings)
    hub.config(0.0, max_dps=settings.pct_to_dps(cap))
    hub.at(0.1, P.cmd_drive(1, left, right, 800))
    hub.run(0.3)
    sample = hub.telemetry()[-1][1]
    assert (sample.left_dps, sample.right_dps) == (left, right)


def test_receiver_flips_attachments_by_default(settings):
    source = ast.unparse(ast.parse(receiver_source(settings).decode()))
    assert "ATT_SIGN = [-1, -1]" in source
    settings.validated_update({"attachments": {"att1_inverted": False}})
    assert "ATT_SIGN = [1, -1]" in ast.unparse(ast.parse(receiver_source(settings).decode()))
