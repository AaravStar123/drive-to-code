# Python 3.11+; app/diagnostics.py; desktop host; read-only live motor diagnostics.
"""Battery and motor snapshots shared by the desktop status panel and API."""
from __future__ import annotations

import asyncio
import math
import time

from hub.protocol import NO_MOTOR

from .robot_connection import HubError

DEVICE_TIMEOUT_S = 5.0


def _age(value):
    return value if isinstance(value, (int, float)) and math.isfinite(value) and value >= 0 else None


def _received_age(received_at, now):
    return _age(now - received_at) if isinstance(received_at, (int, float)) and received_at > 0 else None


def _fresh(age, limit, connected):
    return connected and age is not None and age <= limit


def motor_snapshot(controller) -> dict:
    settings = controller.settings
    hub_cfg, attachments = settings.section("hub"), settings.section("attachments")
    robot = controller.robot
    sample = getattr(robot, "telemetry", None)
    age = _age(robot.telemetry_age()) if robot is not None else None
    limit = settings.section("driving")["link_timeout_ms"] / 1000
    connected = controller.status == "connected"
    fresh = sample is not None and _fresh(age, limit, connected)
    link = getattr(robot, "hub", None)
    now = time.monotonic()
    # Only legacy adapters without the new fields use the aggregate timestamp.
    # An empty per-port map or a zero battery timestamp means no measurement.
    device_at = getattr(link, "device_received_at", 0)
    legacy_inventory = not hasattr(link, "motor_received_at")
    motor_received_at = getattr(link, "motor_received_at", {}) or {}
    inventory = getattr(link, "motors", {}) or {}
    battery = getattr(robot, "battery_level", getattr(robot, "battery", None))
    if callable(battery):
        battery = battery()
    battery = int(battery) if isinstance(battery, (int, float)) and math.isfinite(battery) and 0 <= battery <= 100 else None
    simulated = bool(getattr(robot, "is_simulated", False))
    mappings = {
        hub_cfg["left_port"]: ("left_drive", "Left drive", getattr(sample, "pos_left", None), None),
        hub_cfg["right_port"]: ("right_drive", "Right drive", getattr(sample, "pos_right", None), None),
        attachments["att1_port"]: ("attachment_1", attachments["att1_name"], getattr(sample, "att1", None), 0),
        attachments["att2_port"]: ("attachment_2", attachments["att2_name"], getattr(sample, "att2", None), 1),
    }
    motors = []
    for port in "ABCDEF":
        role, label, relative, index = mappings.get(port, ("unassigned", "Unassigned", None, None))
        raw = inventory.get(port, {})
        received_at = device_at if legacy_inventory else motor_received_at.get(port, 0)
        device_age = _received_age(received_at, now)
        device_fresh = bool(raw) and _fresh(device_age, DEVICE_TIMEOUT_S, connected)
        missing = relative == NO_MOTOR
        if missing:
            relative = None
        # The receiver gives the selected motors' normalized recording frame.
        # Other ports use official device-notification feedback when available.
        if role == "unassigned":
            relative = raw.get("position")
            motor_age, motor_fresh = device_age, device_fresh
            present = True if device_fresh else None
        else:
            motor_age = age
            motor_fresh = fresh and (missing or relative is not None)
            present = False if missing else True if motor_fresh or device_fresh else None
        # A missing inventory entry is not proof of removal: notifications may
        # be partial. Only the receiver's explicit NO_MOTOR confirms absence.
        motors.append({"port": port, "role": role, "name": label, "attachment_index": index,
                       "relative_deg": relative, "absolute_deg": None if missing else raw.get("abs_pos"),
                       "speed_percent": None if missing else raw.get("speed"), "present": present,
                       "age_s": motor_age, "stale": not motor_fresh,
                       "device_age_s": device_age, "device_stale": missing or not device_fresh})
    battery_age = age if simulated else _received_age(getattr(link, "battery_received_at", device_at), now)
    return {"connected": connected, "mode": controller.mode,
            "simulated": simulated, "battery_percent": battery,
            "battery_age_s": battery_age,
            "battery_stale": battery is None or not _fresh(battery_age, DEVICE_TIMEOUT_S, connected),
            "telemetry_timeout_s": limit, "device_timeout_s": DEVICE_TIMEOUT_S,
            "telemetry_age_s": age, "fresh": fresh, "motors": motors,
            "can_zero": fresh and not controller.recording and not controller.busy and not controller.keys
            and any(m["attachment_index"] is not None and m["present"] is True and not m["stale"] for m in motors)}


async def refresh_diagnostics(controller):
    robot = controller.robot
    if robot is None or controller.status != "connected":
        raise ValueError("Connect to the simulator or robot first")
    if controller.busy:
        raise ValueError("Restart the receiver to refresh manual motor telemetry")
    await asyncio.wait_for(robot.request_telemetry(), 2.0)


async def zero_motor(controller, index):
    if type(index) is not int or index not in (0, 1):
        raise ValueError("Select attachment 1 or 2")
    robot = controller.robot

    def checked_attachment():
        if controller.robot is not robot:
            raise ValueError("The robot connection changed while zeroing the attachment")
        snapshot = motor_snapshot(controller)
        motor = next((m for m in snapshot["motors"] if m["attachment_index"] == index), None)
        if motor is None or motor["present"] is not True or motor["stale"] or motor["relative_deg"] is None:
            raise ValueError(f"Attachment {index + 1} needs a fresh, present motor before zeroing")
        if not snapshot["can_zero"]:
            raise ValueError("Release controls and stop recording before zeroing an attachment")
        return motor

    checked_attachment()
    # The controller owns STOP/reset/refresh admission and connection generations.
    try:
        await controller.zero_attachments(index=index)
    except (ValueError, HubError) as error:
        if controller.robot is not robot:
            raise ValueError("The robot connection changed while zeroing the attachment") from error
        raise
    if checked_attachment()["relative_deg"] != 0:
        raise ValueError("The attachment did not confirm a zero encoder reading")
    controller.event(f"Attachment {index + 1}: current encoder position set to zero.")
