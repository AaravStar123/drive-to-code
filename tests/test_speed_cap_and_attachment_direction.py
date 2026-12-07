"""75 % drive speed cap and inverted-by-default attachment motors."""
import json
from pathlib import Path

import pytest

from app.code_generator import build_program
from app.robot_connection import receiver_source
from app.route_model import Route
from app.settings import DEFAULTS, LIMITS, SPEED_CAP_PCT, Settings
from hub import protocol as P

ROOT = Path(__file__).resolve().parent.parent


def test_defaults_cap_drive_speed_at_75_and_invert_attachments():
    assert SPEED_CAP_PCT == 75
    assert DEFAULTS["calibration"]["MAX_DRIVE_PCT"] == 75
    for key in (("calibration", "MAX_DRIVE_PCT"), ("driving", "default_speed"), ("driving", "min_speed")):
        assert LIMITS[key][1] == 75, key
    assert DEFAULTS["attachments"]["att1_inverted"] is True
    assert DEFAULTS["attachments"]["att2_inverted"] is True
    assert P.HARD_DRIVE_DPS == 825 == P.HARD_MAX_DPS * 75 // 100


def test_shipped_config_matches_the_new_defaults():
    config = json.loads((ROOT / "config.json").read_text())
    assert config["calibration"]["MAX_DRIVE_PCT"] == 75
    assert config["attachments"]["att1_inverted"] is True and config["attachments"]["att2_inverted"] is True
    loaded = Settings(ROOT / "config.json")
    assert loaded.cal["MAX_DRIVE_PCT"] == 75


def test_older_config_above_the_cap_loads_at_75(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"calibration": {"MAX_DRIVE_PCT": 100},
                                "driving": {"default_speed": 90, "min_speed": 80}}))
    s = Settings(path)
    assert s.cal["MAX_DRIVE_PCT"] == 75
    assert s.section("driving")["default_speed"] == 75 and s.section("driving")["min_speed"] == 75


def test_older_config_keeps_its_own_lower_speed_and_attachment_direction(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"calibration": {"MAX_DRIVE_PCT": 40},
                                "attachments": {"att1_inverted": False, "att2_inverted": False}}))
    s = Settings(path)
    assert s.cal["MAX_DRIVE_PCT"] == 40
    assert s.section("attachments")["att1_inverted"] is False


@pytest.mark.parametrize("update", [{"calibration": {"MAX_DRIVE_PCT": 76}},
                                    {"driving": {"default_speed": 80}},
                                    {"driving": {"min_speed": 100}}])
def test_ui_cannot_save_a_speed_above_the_cap(settings, update):
    with pytest.raises(ValueError, match="between"):
        settings.validated_update(update)


def test_exported_program_flips_attachments_and_caps_wheels(settings):
    text = build_program(Route("Cap"), settings).text
    assert "ATT1_SIGN = -1" in text and "ATT2_SIGN = -1" in text
    assert "MAX_DRIVE_PCT = 75" in text
    assert "cap = MAX_DEG * MAX_DRIVE_PCT / 100" in text
    assert "clamp(abs(speed), 0, MAX_DRIVE_PCT)" in text


def test_receiver_flips_attachments_by_default(settings):
    source = receiver_source(settings).decode()
    assert "ATT_SIGN = [-1, -1]   # @att_signs" in source
    settings.validated_update({"attachments": {"att1_inverted": False}})
    assert "ATT_SIGN = [1, -1]   # @att_signs" in receiver_source(settings).decode()
