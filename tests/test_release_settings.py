# Python 3.11+; tests/test_release_settings.py; temporary files and in-memory controllers.
import asyncio
import copy
import json
import math
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from app.controller import Controller
from app.settings import DEFAULTS, Settings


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
    settings.validated_update({"attachments": {"att1_name": "Existing arm"}})
    references = list(dictionary_references(settings.data))
    before = settings.to_dict()
    values = copy.deepcopy(values)
    values.update({"attachments": {"att1_name": "Replacement arm"},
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
    ("calibration", "MAX_DEG", "2_5"),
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
        if not isinstance(schema, dict):
            continue
        for key, value in schema.items():
            if type(value) in (int, float):
                schema[key] = float(value)
                numeric_fields.append((section, key))
    values["hub"]["watchdog_ms"] = 250.0
    values["calibration"]["MAX_DEG"] = 1000.0
    values["calibration"]["DEG_PER_CM"] = 20
    values["calibration"]["MAX_DRIVE_PCT"] = 35.5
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
    assert stored["calibration"]["MAX_DEG"] == 1000
    assert stored["calibration"]["DEG_PER_CM"] == 20
    assert stored["calibration"]["MAX_DRIVE_PCT"] == 35.5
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
    settings.validated_update({"attachments": {"att1_name": "Old arm"}})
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
                                      "attachments": {"att1_name": "New arm"}})
    assert settings.to_dict() == before
    assert_references_preserved(settings, references)
    assert settings.path.read_bytes() == disk_before
    assert controller.odo.deg_per_cm == old_odometry_calibration
    assert not list(settings.path.parent.glob(".config.json.*"))


@pytest.mark.parametrize("content, problem", [
    ({"driving": None}, "driving must be an object"),           # B026
    ({"hub": []}, "hub must be an object"),
    ({"calibration": {"DEG_PER_CM": "5"}}, "calibration.DEG_PER_CM must be a JSON number"),
    ({"hub": {"run_slot": 19}}, "slots must be different"),     # B021
    ({"recording": {"distance_decimals": 1.5}}, "whole number"),  # B024
    ({"hub": {"receiver_slot": 3.5}}, "whole number"),
    ({"simulator": {"track_cm": 0}}, "simulator.track_cm must be between"),  # B025
    ({"calibration": {"MAX_DRIVE_PCT": 1}}, "Minimum drive speed"),
    ({"unknown_section": {}}, "Unknown settings"),
    ([1, 2], "Settings must be a JSON object"),
    (None, "Settings must be a JSON object"),
])
def test_startup_load_raises_one_typed_error_naming_the_file(tmp_path, content, problem):
    from app.settings import SettingsError

    path = tmp_path / "config.json"
    path.write_text(json.dumps(content), encoding="utf8")
    with pytest.raises(SettingsError) as error:
        Settings(path)
    assert error.value.path == path and problem in error.value.problem
    assert isinstance(error.value, ValueError)


def test_unreadable_or_non_utf8_settings_are_reported_not_crashed(tmp_path):
    from app.settings import SettingsError

    folder = tmp_path / "config.json"
    folder.mkdir()
    with pytest.raises(SettingsError):
        Settings(folder)
    binary = tmp_path / "binary.json"
    binary.write_bytes(b"\xff\xfe{")
    with pytest.raises(SettingsError):
        Settings(binary)


def test_whole_number_fields_canonicalize_to_int_on_load(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"hub": {"run_slot": 7.0}, "recording": {"distance_decimals": 2.0}}), encoding="utf8")
    loaded = Settings(path)
    assert type(loaded.section("hub")["run_slot"]) is int and loaded.section("hub")["run_slot"] == 7
    assert type(loaded.section("recording")["distance_decimals"]) is int


def test_shipped_config_json_is_valid():
    from app.settings import CONFIG_PATH

    if CONFIG_PATH.exists():
        Settings(CONFIG_PATH)  # a fresh clone must start without edits


def test_retired_pid_settings_are_ignored_on_load_and_update(settings, tmp_path):
    # Configs and UI payloads from the removed user-PID workflow still load.
    legacy = {"pid_file": "hub/robot_pid.py", "pid": {"source": "x = 1", "constants": {"KP": 2}},
              "calibration": {"DEG_PER_CM": 21, "KP_DRIVE": 14, "KI_DRIVE": 0, "KD_DRIVE": 1,
                              "KP_TURN": 12, "KP_SINGLE": 10, "MIN_TURN_DEG": 50, "TURN_TOLERANCE": 1}}
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(legacy), encoding="utf8")
    loaded = Settings(path)
    assert "pid" not in loaded.data and "pid_file" not in loaded.data
    assert loaded.cal == {**DEFAULTS["calibration"], "DEG_PER_CM": 21}
    assert settings.validated_update(legacy) == ["calibration.DEG_PER_CM: 18.95 -> 21.0"]
    assert set(settings.cal) == {"DEG_PER_CM", "MAX_DRIVE_PCT", "MAX_DEG"}
