# Python 3.11+; tests/test_release_settings.py; temporary files and in-memory controllers.
import asyncio
import copy
import json
import math
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from app.controller import Controller
from app.settings import DEFAULTS, Settings, calibration_mismatches, read_pid_constants


def dictionary_references(mapping):
    yield mapping
    for value in mapping.values():
        if isinstance(value, dict):
            yield from dictionary_references(value)


def assert_references_preserved(settings, references):
    assert all(current is original for current, original in
               zip(dictionary_references(settings.data), references, strict=True))


@pytest.mark.parametrize("values, error", [
    ({"hub": {"watchdog_ms": 150}, "driving": {"send_interval_ms": 250}}, "hub.watchdog_ms"),
    ({"hub": {"watchdog_ms": 150}, "driving": {"send_interval_ms": 150}}, "hub.watchdog_ms"),
    ({"hub": {"watchdog_ms": 150}, "driving": {"send_interval_ms": 140}}, "hub.watchdog_ms"),
    ({"hub": {"telemetry_ms": 500}, "driving": {"link_timeout_ms": 300}}, "driving.link_timeout_ms"),
    ({"hub": {"telemetry_ms": 500}, "driving": {"link_timeout_ms": 1000}}, "driving.link_timeout_ms"),
    ({"hub": {"telemetry_ms": 500}, "driving": {"link_timeout_ms": 1020}}, "driving.link_timeout_ms"),
])
def test_timer_conflicts_reject_load_and_update_atomically(settings, tmp_path, values, error):
    settings.validated_update({"pid": {"constants": {"EXISTING_GAIN": 7}}})
    references = list(dictionary_references(settings.data))
    before = settings.to_dict()
    values = copy.deepcopy(values)
    values.update({"pid": {"constants": {"REPLACEMENT_GAIN": 9}},
                   "calibration": {"DEG_PER_CM": 22}})
    with pytest.raises(ValueError, match=error):
        settings.validated_update(values)
    assert settings.to_dict() == before
    assert_references_preserved(settings, references)

    invalid_path = tmp_path / "invalid.json"
    invalid_path.write_text(json.dumps(values), encoding="utf8")
    with pytest.raises(ValueError, match=error):
        Settings(invalid_path)


@pytest.mark.parametrize("values", [
    {},
    {"hub": {"watchdog_ms": 150, "telemetry_ms": 139},
     "driving": {"send_interval_ms": 139, "link_timeout_ms": 300}},
    {"hub": {"watchdog_ms": 261, "telemetry_ms": 500},
     "driving": {"send_interval_ms": 250, "link_timeout_ms": 1021}},
])
def test_defaults_and_coherent_timer_boundaries_roundtrip(tmp_path, values):
    settings = Settings(tmp_path / "config.json")
    references = list(dictionary_references(settings.data))
    settings.validated_update(values)
    if not values:
        assert settings.to_dict() == DEFAULTS
    assert_references_preserved(settings, references)
    settings.save()
    assert Settings(settings.path).to_dict() == settings.to_dict()


@pytest.mark.parametrize("status", ["connected", "link_lost"])
async def test_coherent_timers_keep_or_restore_link_between_telemetry_samples(settings, status):
    settings.validated_update({"hub": {"telemetry_ms": 500},
                               "driving": {"link_timeout_ms": 1021}})
    # The next 500 ms sample can wait one nominal 10 ms receiver poll. Execute
    # the real controller tick at that phase, without a real clock or transport.
    controller = SimpleNamespace(
        settings=settings, status=status, busy="", keys=set(), _control_fault=False,
        robot=SimpleNamespace(connected=True, receiver_active=True, telemetry_age=lambda: 0.510),
        _schedule_receiver_configuration=Mock(), event=Mock(), stop_now=Mock(),
        publish_status=Mock(), _drive_task=SimpleNamespace(done=lambda: False),
    )
    with patch("app.controller.asyncio.sleep", new=AsyncMock(side_effect=[None, asyncio.CancelledError()])):
        with pytest.raises(asyncio.CancelledError):
            await Controller._tick_loop(controller)
    assert controller.status == "connected"
    controller.stop_now.assert_not_called()


@pytest.mark.parametrize("section, key, value", [
    (section, key, str(value))
    for section, schema in DEFAULTS.items() if isinstance(schema, dict)
    for key, value in schema.items() if type(value) in (int, float)
] + [
    ("calibration", "KP_DRIVE", "2_5"),
    ("calibration", "DEG_PER_CM", "20.5"),
    ("hub", "watchdog_ms", "150.0"),
    ("hub", "watchdog_ms", "1.5e2"),
    ("hub", "watchdog_ms", " 250 "),
    ("hub", "watchdog_ms", True),
    ("hub", "watchdog_ms", False),
    ("hub", "watchdog_ms", None),
    ("hub", "watchdog_ms", []),
    ("hub", "watchdog_ms", {}),
])
def test_non_numeric_json_types_reject_load_and_update(settings, tmp_path, section, key, value):
    references = list(dictionary_references(settings.data))
    before = settings.to_dict()
    values = {section: {key: value}}
    message = f"{section}.{key} must be a JSON number (int or float), not {type(value).__name__}"
    with pytest.raises(ValueError) as update_error:
        settings.validated_update(values)
    assert str(update_error.value) == message
    assert settings.to_dict() == before
    assert_references_preserved(settings, references)

    invalid_path = tmp_path / "invalid-type.json"
    invalid_path.write_text(json.dumps(values), encoding="utf8")
    with pytest.raises(ValueError) as load_error:
        Settings(invalid_path)
    assert str(load_error.value) == f"Invalid settings in {invalid_path}: {message}"


def test_numeric_values_canonicalize_and_persist_as_finite_numbers(settings, tmp_path):
    values = copy.deepcopy(DEFAULTS)
    numeric_fields = []
    for section, schema in values.items():
        if not isinstance(schema, dict) or section == "pid":
            continue
        for key, value in schema.items():
            if type(value) in (int, float):
                schema[key] = float(value)
                numeric_fields.append((section, key))
    values["hub"]["watchdog_ms"] = 250.0
    values["calibration"]["KP_DRIVE"] = 25.0
    values["calibration"]["DEG_PER_CM"] = 20
    values["calibration"]["KD_DRIVE"] = 0.5
    values["recording"]["distance_decimals"] = 2.0
    references = list(dictionary_references(settings.data))
    settings.validated_update(values)
    assert_references_preserved(settings, references)
    numeric_path = tmp_path / "numeric-values.json"
    numeric_path.write_text(json.dumps(values), encoding="utf8")
    assert Settings(numeric_path).to_dict() == settings.to_dict()
    settings.save()
    stored = json.loads(settings.path.read_text(encoding="utf8"))
    for section, key in numeric_fields:
        value = stored[section][key]
        assert type(value) in (int, float) and math.isfinite(value)
    assert stored["hub"]["watchdog_ms"] == 250
    assert stored["calibration"]["KP_DRIVE"] == 25
    assert stored["calibration"]["DEG_PER_CM"] == 20
    assert stored["calibration"]["KD_DRIVE"] == 0.5
    assert type(stored["hub"]["watchdog_ms"]) is int
    assert type(stored["recording"]["distance_decimals"]) is int


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf"), 10 ** 400, 150.5, 0])
def test_numeric_values_still_reject_invalid_domains(settings, value):
    references = list(dictionary_references(settings.data))
    before = settings.to_dict()
    with pytest.raises(ValueError, match="hub.watchdog_ms"):
        settings.validated_update({"hub": {"watchdog_ms": value}})
    assert settings.to_dict() == before
    assert_references_preserved(settings, references)


def test_save_failure_restores_timers_constants_and_live_references(settings, monkeypatch):
    settings.validated_update({"pid": {"constants": {"OLD_GAIN": 7}}})
    settings.save()
    before = settings.to_dict()
    disk_before = settings.path.read_bytes()
    references = list(dictionary_references(settings.data))
    monkeypatch.setattr(Controller, "_recover_route", lambda self: None)
    controller = Controller(settings)
    old_odometry_calibration = controller.odo.deg_per_cm
    with patch("app.settings.os.replace", side_effect=OSError("injected disk failure")):
        with pytest.raises(OSError, match="injected disk failure"):
            controller.save_settings({"hub": {"watchdog_ms": 700, "telemetry_ms": 500},
                                      "driving": {"send_interval_ms": 200, "link_timeout_ms": 1500},
                                      "calibration": {"DEG_PER_CM": 25},
                                      "pid": {"constants": {"NEW_GAIN": 9}}})
    assert settings.to_dict() == before
    assert_references_preserved(settings, references)
    assert settings.path.read_bytes() == disk_before
    assert controller.odo.deg_per_cm == old_odometry_calibration
    assert not list(settings.path.parent.glob(".config.json.*"))


@pytest.mark.parametrize("sign", ["", "-"])
def test_legacy_constants_skip_huge_integers_without_execution_or_losing_other_values(settings, sign):
    source = ("raise AssertionError('source must never execute')\n"
              f"KP_DRIVE = {sign}{'9' * 400}\n"
              "DEG_PER_CM = 20\nKD_DRIVE = -0.5\n"
              "BOOL = True\nINFINITE = 1e309\nCALL = float('inf')\n")
    assert read_pid_constants(source) == {"DEG_PER_CM": 20, "KD_DRIVE": -0.5}
    assert calibration_mismatches(settings, source) == {
        "DEG_PER_CM": (20, settings.cal["DEG_PER_CM"]),
        "KD_DRIVE": (-0.5, settings.cal["KD_DRIVE"]),
    }
