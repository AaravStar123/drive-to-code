"""The app's brain: keys -> safe drive commands, telemetry -> recording, route editing,
code generation and export. The UI layer (app/ui.py) only forwards events here.

Safety rules implemented here (plus the hub-side watchdog in receiver.py):
  * controls only work after an explicit connect, and only while telemetry is fresh
  * deadman: the robot moves only while a key is held; the UI must keep
    confirming held keys, otherwise the UI watchdog stops the robot
  * Space = latched EMERGENCY STOP (must be cleared), Esc = stop now
  * stop on focus loss, on browser disconnect, on link loss, on app shutdown
"""
from __future__ import annotations

import asyncio
import copy
import datetime as dt
import logging
import math
import re
import time
import uuid
from typing import Callable

from hub.protocol import NO_MOTOR, Telemetry

from .code_generator import build_program, generate_route_code
from .recorder import Odometry, Recorder, Sample, telemetry_is_newer
from .robot_connection import BleTransport, HubError, RealRobot, SerialTransport
from .route_model import ARCS, PIVOTS, STRAIGHT, Movement, Route
from .settings import ROOT, Settings
from .simulator import SimulatedRobot

log = logging.getLogger("controller")

KIND_DIRECTION = {"forward": 1, "arc_fwd_left": 1, "arc_fwd_right": 1,
                  "reverse": -1, "arc_rev_left": -1, "arc_rev_right": -1,
                  "pivot_left": 0, "pivot_right": 0}


DRIVE_KEYS = set("wasd")
ATT_KEYS = {"q": (0, -1), "e": (0, 1), "z": (1, -1), "x": (1, 1)}
VALID_KEYS = DRIVE_KEYS | set(ATT_KEYS) | {"shift"}
ACTION_KEYS = {"drive_forward": "w", "drive_reverse": "s", "turn_left": "a", "turn_right": "d",
               "precision": "shift", "attachment_1_reverse": "q", "attachment_1_forward": "e",
               "attachment_2_reverse": "z", "attachment_2_forward": "x"}


def keys_to_command(keys: set, speed_pct: float, settings: Settings):
    """Returns (kind, left_dps, right_dps, speed_pct_used).

    Conflicting keys cancel out (W+S, A+D). W/S + A/D = arc (inner wheel at
    arc_inner_ratio of the outer one). Pivots use turn_factor of the speed so
    they are easier to control. Shift = precision mode (precision_factor).
    """
    drv = settings.section("driving")
    fwd = ("w" in keys) - ("s" in keys)
    turn = ("d" in keys) - ("a" in keys)
    if fwd == 0 and turn == 0:
        return "idle", 0, 0, 0.0
    pct = float(speed_pct)
    if "shift" in keys:
        pct = max(1.0, round(pct * drv["precision_factor"]))
    if fwd == 0:
        pct = max(1.0, round(pct * drv["turn_factor"]))
        v = settings.pct_to_dps(pct)
        return ("pivot_right" if turn > 0 else "pivot_left"), turn * v, -turn * v, pct
    v = settings.pct_to_dps(pct)
    if turn == 0:
        return ("forward" if fwd > 0 else "reverse"), fwd * v, fwd * v, pct
    inner = int(round(v * drv["arc_inner_ratio"]))
    if fwd > 0:
        return (("arc_fwd_left", inner, v, pct) if turn < 0 else ("arc_fwd_right", v, inner, pct))
    return (("arc_rev_left", -inner, -v, pct) if turn < 0 else ("arc_rev_right", -v, -inner, pct))


def keys_to_attachments(keys: set, settings: Settings) -> list:
    """deg/s for attachment 1 and 2. Q/E = attachment 1, Z/X = attachment 2.

    Unified attachment motor: either pair drives both attachments with the
    same speed and direction (opposite keys cancel)."""
    att = settings.section("attachments")
    dps = int(att["att_max_deg"] * att["speed"] / 100)
    out = [0, 0]
    for k, (i, d) in ATT_KEYS.items():
        if k in keys:
            out[i] += d * dps
    if att.get("unified"):
        total = out[0] + out[1]
        both = dps if total > 0 else -dps if total < 0 else 0
        return [both, both]
    return out


RELEASE_GRACE_S = 0.15


def clamp_speed(value: float, settings: Settings) -> float:
    lo = settings.section("driving")["min_speed"]
    hi = settings.cal["MAX_DRIVE_PCT"]
    return float(max(lo, min(hi, round(float(value)))))


class Controller:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or Settings()
        self.robot = None
        self.mode = "none"                 # none | sim | real
        self.status = "disconnected"       # disconnected | connecting | connected | link_lost
        self.keys: set = set()
        self.keys_time = 0.0
        self.estop = False
        self.speed = clamp_speed(self.settings.section("driving")["default_speed"], self.settings)
        self.route = Route()
        self.recorder = Recorder(self.route, self.settings)
        self.odo = self._new_odometry()
        self.recording = False
        self.recording_started_at = None
        self.busy = ""                     # e.g. "running program on hub"
        self.last_cmd = ("idle", 0, 0, 0.0)
        self.last_att = [0, 0]
        self.aligning = False              # unified attachment motor is lining the attachments up
        self._unified_task = None
        self.last_kind_speed = ("idle", 0.0)
        self._recorded_command = ("idle", 0.0, 0, 0)
        self._last_sample = None
        self._accepted_telemetry = None
        self._telemetry_received_at = 0.0
        self._telemetry_serial = 0
        self._telemetry_epoch = 0
        self._release_until = 0.0
        self._continuity = False           # odometry has tracked this route live
        self._tick_task = None
        self._drive_task = None
        self._drive_lock = asyncio.Lock()
        self._drive_dirty = False
        self._force_stop = False
        self._command_generation = 0
        self._connection_generation = 0
        self._run_generation = 0
        self._configure_task = None
        self._external_restore_task = None
        self.run_state = None
        self._configure_pending = False
        self._control_fault = False
        self.listeners: list[Callable[[dict], None]] = []
        self.events: list[str] = []
        self.loop = None
        self.autosave_enabled = True
        self.route_store = None
        self._route_saved_text = None
        self._route_save_error = ""
        self._recover_route()

    # ------------------------------------------------------------------ utils
    def _recover_route(self):
        if not self.autosave_enabled:
            return
        try:
            from .route_store import RouteStore
            self.route_store = RouteStore(self.settings.path)
            recovered = self.route_store.load()
            if recovered is not None:
                self._validate_route_candidate(recovered)
                self.route = recovered
                self.recorder = Recorder(self.route, self.settings)
                self._route_saved_text = self.route.to_json()
                self.event(f"Recovered route '{self.route.name}' ({len(self.route.movements)} movements).")
        except Exception as error:
            self.event(f"Route recovery failed: {error}", "warn")

    def _autosave_route(self):
        if not self.autosave_enabled or self.route_store is None:
            return
        try:
            serialized = self.route.to_json()
            if serialized == self._route_saved_text:
                return
            self.route_store.save(self.route)
            self._route_saved_text = serialized
            self._route_save_error = ""
        except Exception as error:
            message = str(error)
            if message != self._route_save_error:
                self._route_save_error = message
                self.event(f"Route autosave failed: {error}", "warn")

    def _odometry_signs(self):
        if self.mode != "sim":
            # SPIKE's paired-drive convention is fixed: positive tank commands
            # turn the left shaft negative and the right shaft positive. The
            # receiver has already removed configured motor inversion signs.
            return -1, 1
        sim = self.settings.section("simulator")
        hub = self.settings.section("hub")
        # Physics signs describe raw shafts; protocol encoders already include
        # configured inversion. Undo that normalization before physical travel.
        return tuple(sim[f"{side}_encoder_sign"] * (-1 if hub[f"{side}_inverted"] else 1)
                     for side in ("left", "right"))

    def _new_odometry(self) -> Odometry:
        f = self.settings.section("field")
        left, right = self._odometry_signs()
        return Odometry(self.settings.cal["DEG_PER_CM"], f["start_x_cm"], f["start_y_cm"],
                        left_sign=left, right_sign=right)

    def _reset_odometry_tracking(self):
        self.odo.set_wheel_signs(*self._odometry_signs())
        self.odo.reset_tracking()
        self._last_sample = None
        self._accepted_telemetry = None
        self._telemetry_received_at = 0.0
        self._telemetry_epoch += 1

    def _on_receiver_event(self, text):
        if re.fullmatch(r"Receiver ready \(protocol \d+\)", text):
            # READY, reconnect, and explicit receiver restart establish epochs;
            # a backwards timestamp alone must never admit delayed telemetry.
            if self._accepted_telemetry is not None:
                self._invalidate_motion()
            if self.recording:
                self.stop_recording()
            self._reset_odometry_tracking()
            self._continuity = False
        if text == "Hub program stopped" and self.mode == "real" and not self.busy:
            self.busy = "receiver stopped; restart receiver"
            self.publish_status()
        self.event(text)

    def emit(self, msg: dict):
        for fn in list(self.listeners):
            try:
                fn(msg)
            except Exception:
                log.exception("listener failed")

    def event(self, text: str, level: str = "info"):
        stamp = dt.datetime.now().strftime("%H:%M:%S")
        self.events.append(f"{stamp} {text}")
        self.events = self.events[-200:]
        log.info(text)
        self.emit({"type": "log", "text": text, "level": level, "time": stamp})

    @property
    def controls_enabled(self) -> bool:
        robot = self.robot
        return (self.status == "connected" and robot is not None and robot.connected and
                not self.busy and not self.estop and
                not self._control_fault and getattr(robot, "receiver_active", True) and
                robot.telemetry_age() * 1000 <= self.settings.section("driving")["link_timeout_ms"])

    # ------------------------------------------------------------- connection
    async def scan(self) -> list[dict]:
        self.event("Scanning for SPIKE hubs (5 s)...")
        hubs = await BleTransport.scan(5.0)
        self.event(f"Found {len(hubs)} hub(s)" if hubs else
                   "No hub found. Turn the hub on and press its Bluetooth button.")
        return hubs

    async def connect(self, mode: str, address: str = "", *, expected_hub_name=None):
        self._connection_generation += 1
        generation = self._connection_generation
        old, self.robot = self.robot, None
        self._invalidate_motion(old)
        if self.recording:
            self.stop_recording()
        self.loop = asyncio.get_running_loop()
        self.status = "connecting"
        self.mode = "none"
        self.busy = ""
        self.publish_status()
        robot = None
        try:
            if old is not None:
                await old.close()
            if generation != self._connection_generation:
                return
            if mode == "sim":
                field = self.settings.section("field")
                robot = SimulatedRobot(self.settings)
                if hasattr(robot, "teleport"):
                    robot.teleport(field["start_x_cm"], field["start_y_cm"], 0.0)
            elif mode == "real":
                if not address:
                    raise HubError("choose a hub first")
                transport = SerialTransport(address) if re.match(r"^(COM\d+|/dev/)", address, re.I) \
                    else BleTransport(address)
                robot = RealRobot(self.settings, transport)
                robot.expected_hub_name = expected_hub_name
                robot.on_disconnect = lambda: self._on_robot_disconnect(robot, generation)
            else:
                raise ValueError("mode must be sim or real")
            robot.on_telemetry = lambda sample: self._on_telemetry(sample) if self.robot is robot else None
            robot.on_event = lambda text: self._on_receiver_event(text) if self.robot is robot else None
            robot.on_run_state = lambda event: self._on_run_state(event) if self.robot is robot else None
            self.robot = robot
            self.mode = mode
            self._reset_odometry_tracking()
            await robot.connect(progress=self.event)
            if generation != self._connection_generation or self.robot is not robot:
                await robot.close()
                return
            self.status = "connected"
            self._control_fault = False
            self.keys.clear()
            self.last_cmd = ("idle", 0, 0, 0.0)
            self.last_att = [0, 0]
            self.last_kind_speed = ("idle", 0.0)
            self._recorded_command = ("idle", 0.0, 0, 0)
            self._continuity = False
            if self._tick_task is None or self._tick_task.done():
                self._tick_task = asyncio.create_task(self._tick_loop())
            if self.settings.section("attachments")["unified"]:
                self._unified_task = asyncio.create_task(self._restore_unified())
            self.event("SIMULATION MODE: no real robot is connected." if mode == "sim"
                       else "Connected to the real robot. Test with the wheels lifted first!",
                       "warn")
        except BaseException as e:
            current = generation == self._connection_generation
            if current:
                self.event(f"Connect failed: {e}", "error")
                self.robot = None
                self.status = "disconnected"
                self.mode = "none"
            if robot is not None:
                try:
                    await robot.close()
                except Exception:
                    pass
            if isinstance(e, asyncio.CancelledError):
                raise
            if not current:
                return
        self.publish_status()

    def _on_robot_disconnect(self, robot=None, generation=None):
        if ((robot is not None and self.robot is not robot) or
                (generation is not None and generation != self._connection_generation)):
            return
        self._invalidate_motion()
        if self.recording:
            self.stop_recording()
        self.status = "disconnected"
        self.event("Robot disconnected. Controls disabled.", "error")
        self.publish_status()

    async def disconnect(self):
        self._connection_generation += 1
        generation = self._connection_generation
        r, self.robot = self.robot, None
        self._invalidate_motion(r)
        self.status = "disconnected"
        self.mode = "none"
        self.busy = ""
        if self.recording:
            self.stop_recording()
        tasks = [task for task in (self._tick_task, self._drive_task, self._configure_task, self._external_restore_task)
                 if task is not None and task is not asyncio.current_task()]
        self._tick_task = self._drive_task = self._configure_task = None
        self._external_restore_task = None
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if r is not None:
            try:
                await r.close()
            except Exception as e:
                self.event(f"Disconnect: {e}", "warn")
        if generation != self._connection_generation:
            return
        self.event("Disconnected.")
        self.publish_status()

    async def shutdown(self):
        """App is closing: stop the robot first."""
        await self.disconnect()

    # ---------------------------------------------------------------- driving
    def set_keys(self, keys: list):
        if not isinstance(keys, (list, tuple, set)) or any(not isinstance(k, str) for k in keys):
            raise ValueError("keys must be a list of key names")
        new = {k.lower() for k in keys}
        if not new <= VALID_KEYS:
            raise ValueError("unknown control key")
        if not self.controls_enabled:
            new.clear()
        now = time.monotonic()
        self.keys_time = now
        if new != self.keys:
            # Steering: releasing A while still holding W goes straight back to
            # forward with no pause. Only when W is released first (an arc would
            # become a spin on the spot) do we wait a moment: lifting two keys is
            # never perfectly simultaneous, and this avoids a false pivot.
            old_kind = keys_to_command(self.keys, self.speed, self.settings)[0]
            new_kind = keys_to_command(new, self.speed, self.settings)[0]
            if old_kind.startswith("arc_") and new_kind.startswith("pivot_"):
                self._release_until = now + RELEASE_GRACE_S
                if self.loop is not None:
                    self.loop.call_later(RELEASE_GRACE_S + 0.01, self._schedule_drive)
            self.keys = new
            self._schedule_drive()

    def set_actions(self, actions):
        if not isinstance(actions, list) or any(not isinstance(action, str) for action in actions):
            raise ValueError("actions must be a list of canonical action names")
        if any(action not in ACTION_KEYS for action in actions):
            raise ValueError("unknown control action")
        self.set_keys([ACTION_KEYS[action] for action in actions])

    def keepalive(self):
        self.keys_time = time.monotonic()

    def set_speed(self, value: float):
        self.speed = clamp_speed(value, self.settings)
        self._schedule_drive()
        self.publish_status()

    def emergency_stop(self):
        self.estop = True
        self.event("EMERGENCY STOP. Click 'Clear E-stop' (or press Enter) to drive again.", "error")
        self.stop_now("")
        self.publish_status()

    def stop_now(self, reason: str = "Stop"):
        self._invalidate_motion()
        self._schedule_drive(force_stop=True)
        if reason:
            self.event(reason)

    def clear_estop(self):
        self.estop = False
        self._invalidate_motion()
        self.event("E-stop cleared.")
        self.publish_status()

    def focus_lost(self):
        if self.busy or self.keys or self.last_cmd[0] != "idle" or any(self.last_att):
            self.stop_now("Window lost focus: robot stopped.")
        else:
            self.keys.clear()

    def _schedule_drive(self, force_stop: bool = False):
        self._command_generation += 1
        self._drive_dirty = True
        self._force_stop |= force_stop
        if self.loop is None:
            return
        if self._drive_task is None or self._drive_task.done():
            self._drive_task = asyncio.create_task(self._drive_writer())

    def _invalidate_motion(self, robot=None):
        self.keys.clear()
        self._release_until = 0.0
        self._command_generation += 1
        self._run_generation += 1
        robot = robot if robot is not None else self.robot
        if robot is not None and hasattr(robot, "invalidate_pending_program"):
            robot.invalidate_pending_program()

    async def _drive_writer(self):
        while self._drive_dirty:
            self._drive_dirty = False
            stop, self._force_stop = self._force_stop, False
            await self._apply_drive(stop)

    async def _stop_robot(self, robot):
        if hasattr(robot, "stop_all"):
            ok = await robot.stop_all(wait=True)
        elif self.busy and self.mode == "real":
            ok = await robot.stop_program(int(self.settings.section("hub")["run_slot"]))
        else:
            ok = await robot.stop(wait=True)
        if ok is False:
            raise HubError("STOP was not confirmed")

    def current_command(self):
        if not self.controls_enabled or self.estop or time.monotonic() < self._release_until:
            return "idle", 0, 0, 0.0
        return keys_to_command(self.keys, self.speed, self.settings)

    def current_attachments(self) -> list:
        if not self.controls_enabled or self.estop or self.aligning:
            return [0, 0]
        return keys_to_attachments(self.keys, self.settings)

    def set_arc_ratio(self, value: float):
        """Arc sharpness from the drive panel: inner wheel speed / outer wheel speed."""
        self.settings.section("driving")["arc_inner_ratio"] = round(max(0.0, min(0.9, float(value))), 2)
        self._schedule_drive()
        self.publish_status()

    def set_attachment_speed(self, value: float):
        lo, hi = 5, 100
        self.settings.section("attachments")["speed"] = int(max(lo, min(hi, round(float(value)))))
        self._schedule_drive()
        self.publish_status()

    # ------------------------------------------------- unified attachment motor
    async def set_unified(self, on: bool, *, persist: bool = True):
        """Unified attachment motor: one set of keys drives both attachments.

        Turning it on stops both attachments, runs attachment 2 to attachment 1's
        current (logical) position and only then accepts input again."""
        if type(on) is not bool:
            raise ValueError("unified must be true or false")
        if self.aligning:
            raise ValueError("The attachments are still lining up")
        att = self.settings.section("attachments")
        robot = self.robot
        connected = robot is not None and self.status != "disconnected"
        if not on:
            if connected and att["unified"]:
                # Stop in unified mode first, so a held key ends as one movement.
                self.aligning = True
                try:
                    await self._apply_drive()
                finally:
                    self.aligning = False
            self._store_unified(False, persist)
            self.event("Unified attachment motor off: Q/E and Z/X control the attachments separately.")
            self.publish_status()
            return {"unified": False}
        if not self.controls_enabled:
            raise ValueError("Connect (robot or simulator) and clear any stop before turning on the "
                             "unified attachment motor: it lines both attachments up first.")
        generation = self._run_generation
        self.aligning = True
        self.publish_status()
        try:
            await self._apply_drive()          # stops both attachments (and records the release)
            before = await self._request_snapshot(robot)
            self._check_alignment(robot, generation)
            ports = (att["att1_port"], att["att2_port"])
            missing = [f"attachment {i + 1} (port {ports[i]})" for i in (0, 1) if before.att[i] == NO_MOTOR]
            if missing:
                raise ValueError("Unified attachment motor needs both attachment motors. No motor found on "
                                 + " or ".join(missing) + ". Plug it in, or keep controlling them separately.")
            target = before.att[0]
            after = before
            if abs(before.att[1] - target) > 2:
                dps = max(1, int(att["att_max_deg"] * att["speed"] / 100))
                timeout = abs(before.att[1] - target) * 2 / dps + 3.0
                if not await robot.align_attachment(1, target, dps, timeout):
                    raise HubError("Attachment 2 did not reach attachment 1's position; "
                                   "unified attachment motor stays off.")
                self._check_alignment(robot, generation)
                after = await self._request_snapshot(robot)
                self._check_alignment(robot, generation)
                if after.att[1] == NO_MOTOR or abs(after.att[1] - target) > 3:
                    raise HubError("Attachment 2 did not stay at attachment 1's position; "
                                   "unified attachment motor stays off.")
                if self.recording:
                    self.recorder.on_alignment(before, after, att["speed"])
            if self.recording:
                self.route.meta["unified_attachments"] = True
            self._store_unified(True, persist)
            self.event(f"Unified attachment motor on: both attachments at {target}°. "
                       "Q/E and Z/X now move both together.")
            return {"unified": True, "position": target}
        finally:
            self.aligning = False
            self._publish_recorder_changes(-1)
            self.publish_status()

    def _check_alignment(self, robot, generation):
        if (self.robot is not robot or generation != self._run_generation or self.estop or
                self.status != "connected"):
            raise ValueError("Lining up the attachments was interrupted; unified attachment motor stays off.")

    def _store_unified(self, on: bool, persist: bool):
        att = self.settings.section("attachments")
        if att["unified"] == on:
            return
        att["unified"] = on
        if persist:
            try:
                self.settings.save()
            except OSError as exc:
                self.event(f"Could not save the unified attachment setting: {exc}", "error")

    async def _restore_unified(self):
        """The saved setting is on: line the attachments up again after connecting."""
        try:
            for _ in range(100):             # first telemetry may still be on its way
                if self.controls_enabled:
                    break
                await asyncio.sleep(0.02)
            await self.set_unified(True, persist=False)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.settings.section("attachments")["unified"] = False
            self.event(f"Unified attachment motor is off for this connection: {exc}", "warn")
            self.publish_status()

    async def zero_attachments(self, index: int | None = None):
        if index is not None and (type(index) is not int or index not in (0, 1)):
            raise ValueError("attachment index must be 0 or 1")
        if self.recording:
            raise ValueError("stop recording before zeroing attachments")
        if not self.controls_enabled:
            raise ValueError("connect and stop the running program before zeroing attachments")
        robot = self.robot
        self.stop_now("")
        generation = self._run_generation
        self.busy = "zeroing attachments"
        self.publish_status()
        try:
            await self._await_recording_stop(robot)
            self._check_recording_start(robot, generation)
            confirmed = (await robot.reset_attachments() if index is None else
                         await robot.reset_attachment(index))
            if not confirmed:
                raise ValueError("attachment reset was not confirmed")
            self._check_recording_start(robot, generation)
            snapshot = await self._request_snapshot(robot)
            self._check_recording_start(robot, generation)
            selected = (0, 1) if index is None else (index,)
            for i in selected:
                position = snapshot.att[i]
                # Bulk zero retains support for absent optional attachments.
                if position == NO_MOTOR and index is None:
                    continue
                if position == NO_MOTOR:
                    raise ValueError(f"attachment {i + 1} is not present")
                if position != 0:
                    raise ValueError(f"attachment {i + 1} did not report zero")
            self.event("Attachment positions set to 0 here." if index is None else
                       f"Attachment {index + 1} position set to 0 here.")
        finally:
            if self.robot is robot and self.busy == "zeroing attachments":
                self.busy = ""
                self.publish_status()

    async def _apply_drive(self, force_stop: bool = False):
        async with self._drive_lock:
            await self._write_drive(force_stop)

    async def _write_drive(self, force_stop):
        robot = self.robot
        if robot is None or not robot.connected:
            return
        if self.busy and not force_stop:
            return
        generation = self._command_generation
        def current():
            return self.robot is robot and generation == self._command_generation
        kind, left, right, pct = ("idle", 0, 0, 0.0) if force_stop else self.current_command()
        att = [0, 0] if force_stop else self.current_attachments()
        now = time.monotonic()
        ks = (kind, pct)
        recorded_command = (kind, pct, left, right)
        rev = self.route.rev
        if recorded_command != self._recorded_command:
            self._recorded_command = recorded_command
            self.last_kind_speed = ks
            if kind != "idle":
                self.odo.direction = KIND_DIRECTION[kind]
            self.recorder.on_command(kind, pct, now, signature=(left, right))
        att_speed = self.settings.section("attachments")["speed"]
        if self.settings.section("attachments")["unified"]:
            # One movement drives both attachments; attachment 1 measures it.
            if att[0] != self.last_att[0]:
                self.recorder.on_attachment(0, att[0] != 0, att_speed, now, signed_command=att[0], unified=True)
        else:
            for i in (0, 1):
                if att[i] != self.last_att[i]:
                    self.recorder.on_attachment(i, att[i] != 0, att_speed, now, signed_command=att[i])
        self._publish_recorder_changes(rev)
        try:
            if force_stop:
                await self._stop_robot(robot)
                if self.robot is robot:
                    self.last_att = [0, 0]
                    self.last_cmd = ("idle", 0, 0, 0.0)
                if not current():
                    return
            else:
                for i in (0, 1):
                    if att[i] != self.last_att[i]:
                        await robot.attachment(i, att[i])
                        if self.robot is not robot:
                            return
                        self.last_att[i] = att[i]
                        if not current():
                            return
                if not current():
                    return
                if kind == "idle":
                    if self.last_cmd[0] != "idle":
                        await robot.drive(0, 0, self.settings.section("driving")["accel"])
                    else:
                        await robot.heartbeat()
                else:
                    await robot.drive(left, right, self.settings.section("driving")["accel"])
            if self.robot is robot:
                self.last_cmd = (kind, left, right, pct)
                if not current():
                    self._drive_dirty = True
        except Exception as e:
            if self.robot is not robot:
                return
            self._invalidate_motion()
            self._control_fault = True
            self.status = "link_lost"
            self.event(f"Send failed: {e}", "error")
            self.publish_status()

    async def _tick_loop(self):
        while True:
            drv = self.settings.section("driving")
            await asyncio.sleep(drv["send_interval_ms"] / 1000)
            robot = self.robot
            if robot is None or not robot.connected:
                continue
            if self.busy:
                if getattr(robot, "route_active", False):
                    try:
                        if robot.telemetry_age() * 1000 > drv["link_timeout_ms"]:
                            self.stop_now("Replay telemetry timed out: robot stopped.")
                            self.status = "link_lost"
                            self.publish_status()
                        else:
                            await robot.heartbeat()
                    except Exception as error:
                        self.stop_now(f"Replay link error: {error}")
                        self.status = "link_lost"
                        self.publish_status()
                continue  # autonomous programs intentionally do not emit receiver telemetry
            self._schedule_receiver_configuration()
            age = robot.telemetry_age()
            if self.status == "connected" and age * 1000 > drv["link_timeout_ms"]:
                self.status = "link_lost"
                self.event(f"No telemetry for {age:.1f} s: robot stopped, controls disabled.", "error")
                self.stop_now("")
                self.publish_status()
            elif (self.status == "link_lost" and not self._control_fault and
                  getattr(robot, "receiver_active", True) and age * 1000 < drv["link_timeout_ms"] / 2):
                self.status = "connected"
                self.event("Telemetry is back. Press a key again to drive.")
                self.publish_status()
            if self.keys and (time.monotonic() - self.keys_time) * 1000 > drv["ui_watchdog_ms"]:
                self.stop_now("Keyboard keep-alive missing: robot stopped.")
            # Heartbeats coalesce with input updates rather than queueing writers.
            self._drive_dirty = True
            if self._drive_task is None or self._drive_task.done():
                self._drive_task = asyncio.create_task(self._drive_writer())

    # ------------------------------------------------------------- telemetry
    def _on_telemetry(self, t):
        if self._accepted_telemetry is not None and not telemetry_is_newer(t, self._accepted_telemetry):
            # ReceiverClient invokes observers after updating its cache. Repair
            # it synchronously so stale frames cannot refresh link admission.
            # Snapshot consumers below also validate after its waiter resumes.
            robot = self.robot
            if robot is not None and getattr(robot, "telemetry", None) is t:
                robot.telemetry = self._accepted_telemetry
                robot.last_telemetry = self._telemetry_received_at
            return False
        self._accepted_telemetry = t
        robot = self.robot
        self._telemetry_received_at = (getattr(robot, "last_telemetry", time.monotonic())
                                       if getattr(robot, "telemetry", None) is t else time.monotonic())
        self._telemetry_serial += 1
        self.odo.update(t)
        s = Sample(self._telemetry_received_at, t.pos_left, t.pos_right, self.odo.heading,
                   self.odo.x, self.odo.y, (t.att1, t.att2), t.seq, t.hub_ms, self.odo.position_valid,
                   cmd=(t.left_dps, t.right_dps))
        self._last_sample = s
        rev = self.route.rev
        if self.recording:
            self.recorder.on_sample(s)
        self._publish_recorder_changes(rev)
        self.emit({"type": "telemetry", "x": round(self.odo.x, 2), "y": round(self.odo.y, 2),
                   "heading": round(self.odo.heading, 1), "yaw": round(t.yaw, 1),
                   "left": t.pos_left, "right": t.pos_right, "hub_state": t.state,
                   "distance": round(self.odo.distance_cm, 1),
                    "cmd": "replay" if getattr(self.robot, "route_active", False) else self.last_cmd[0], "speed": self.last_cmd[3],
                   "att": [t.att1, t.att2], "att_moving": list(self.last_att),
                     "battery": getattr(self.robot, "battery_level", None) if self.mode == "real" else None})
        return True

    async def _request_snapshot(self, robot):
        """Require a newly admitted frame, not merely a resolved wire waiter."""
        before = self._telemetry_serial
        epoch = self._telemetry_epoch
        telemetry = await robot.request_telemetry()
        if self.robot is not robot or self._telemetry_epoch != epoch:
            raise HubError("telemetry request interrupted by receiver epoch change")
        # Offline adapters can return a snapshot without invoking the observer.
        if isinstance(telemetry, Telemetry) and telemetry != self._accepted_telemetry:
            self._on_telemetry(telemetry)
        if self._telemetry_serial == before or self._last_sample is None:
            raise HubError("fresh telemetry sample was not received")
        return self._last_sample

    async def _settled_snapshot(self, robot):
        previous = await self._request_snapshot(robot)
        stable_since = None
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            await asyncio.sleep(0.05)
            current = await self._request_snapshot(robot)
            steady = (abs(current.pos_left - previous.pos_left) <= 1 and
                      abs(current.pos_right - previous.pos_right) <= 1 and
                      abs(current.heading - previous.heading) <= 0.2 and
                      all(abs(a - b) <= 1 for a, b in zip(current.att, previous.att)))
            now = time.monotonic()
            if steady:
                stable_since = now if stable_since is None else stable_since
                if now - stable_since >= 0.08:
                    return current
            else:
                stable_since = None
            previous = current
        raise HubError("Motors did not settle; recording stopped with the last measured sample")

    def _publish_recorder_changes(self, previous_rev):
        for text in self.recorder.events:
            self.event(text)
        self.recorder.events.clear()
        if self.route.rev != previous_rev:
            self.publish_route()
            self.publish_status()

    # ------------------------------------------------------------- recording
    async def _await_recording_stop(self, robot):
        task = self._drive_task
        cancelled = None
        while task is not None:
            try:
                # The operation owns its preparation, not the shared STOP writer.
                await asyncio.shield(task)
                break
            except asyncio.CancelledError as error:
                if task.cancelled():
                    if self.robot is robot and robot.connected:
                        self._invalidate_motion()
                        self._control_fault = True
                        self.status = "link_lost"
                        self.event("Preparation STOP was interrupted; reconnect before driving.", "error")
                        self.publish_status()
                    raise
                # Keep busy latched through confirmation, including repeated cancellation.
                cancelled = error
        if cancelled is not None:
            raise cancelled

    async def start_recording(self):
        if not self.controls_enabled:
            self.event("Connect first.", "warn")
            return
        if self.recording:
            return
        robot = self.robot
        self.stop_now("")
        generation = self._run_generation
        self.busy = "preparing recording"
        self.publish_status()
        try:
            await self._await_recording_stop(robot)
            await self._prepare_recording(robot, generation)
        finally:
            if self.robot is robot and self.busy == "preparing recording":
                self.busy = ""
                self.publish_status()

    def _check_recording_start(self, robot, generation):
        if (self.robot is not robot or generation != self._run_generation or self.estop or
                self.status != "connected" or not robot.connected or self._control_fault or
                not getattr(robot, "receiver_active", True)):
            raise ValueError("recording start interrupted; connect and clear E-stop first")

    async def _prepare_recording(self, robot, generation):
        self._check_recording_start(robot, generation)
        end_xy = self.route.planned_end_xy if self.route.movements and not self._continuity else None
        if self.route.movements and not self._continuity and end_xy is None:
            raise ValueError("This edited route has no reliable end position. Start a new route or restore "
                             "valid recorded geometry before continuing recording.")
        end_heading = self.route.planned_end_heading
        await asyncio.sleep(0.25)
        self._check_recording_start(robot, generation)
        f = self.settings.section("field")
        if not self.route.movements:
            ok = await robot.reset_gyro()
            self._check_recording_start(robot, generation)
            if not ok:
                self.event("Gyro reset was not confirmed; recording not started.", "error")
                return
            self.odo.set_heading_reference(0.0)
            self.odo.reset_position(f["start_x_cm"], f["start_y_cm"])
            self.odo.reset_tracking()
            if not await robot.reset_attachments():
                raise HubError("attachment reset not confirmed; recording not started")
            self._check_recording_start(robot, generation)
            self.route.meta.update({"recorded": dt.datetime.now().isoformat(timespec="seconds"),
                                    "deg_per_cm": self.settings.cal["DEG_PER_CM"],
                                    "mode": self.mode})
            if self.settings.section("attachments")["unified"]:
                # Both attachments were just zeroed together, so replay starts them aligned.
                self.route.meta["unified_attachments"] = True
            self.event("Gyro reset to 0. Heading 0 = the direction the robot faces now.")
        elif not self._continuity:
            ok = await robot.reset_gyro()
            self._check_recording_start(robot, generation)
            if not ok:
                self.event("Gyro reset was not confirmed; recording not started.", "error")
                return
            self.odo.set_heading_reference(end_heading)
            self.odo.reset_position(*end_xy)
            self.odo.reset_tracking()
            self.event(f"Continuing after movement #{len(self.route.movements)}: place the robot "
                       f"where that movement ended, facing heading {end_heading:.0f}.", "warn")
        first = await self._request_snapshot(robot)
        self._check_recording_start(robot, generation)
        self.recorder.start(first)
        self.recording = True
        self.recording_started_at = time.time()
        self._continuity = True
        self.last_kind_speed = ("idle", 0.0)
        self._recorded_command = ("idle", 0.0, 0, 0)
        self.event("Recording.")
        self.publish_status()

    def _latest_positions(self):
        t = self._accepted_telemetry
        return (t.pos_left, t.pos_right) if t else (0, 0)

    async def finish_recording(self):
        """UI stop: confirm motion stopped and consume a fresh final encoder sample."""
        if not self.recording:
            return
        if self.busy:
            raise ValueError("finish the current operation before stopping recording")
        robot = self.robot
        if robot is None or not robot.connected:
            self.stop_recording()
            raise ValueError("robot disconnected; recording ended using the last available sample")
        self.stop_now("")
        generation = self._run_generation
        self.busy = "finishing recording"
        self.publish_status()
        try:
            await self._await_recording_stop(robot)
            if (self.robot is not robot or generation != self._run_generation or self._control_fault or
                    self.status != "connected"):
                raise HubError("recording stop was interrupted or unconfirmed")
            boundary = await self._settled_snapshot(robot)
            if self.robot is not robot or generation != self._run_generation:
                raise HubError("recording stop was interrupted")
            self.stop_recording(boundary=boundary)
        except BaseException:
            self.stop_recording()
            raise
        finally:
            if self.robot is robot and self.busy == "finishing recording":
                self.busy = ""
                self.publish_status()

    def stop_recording(self, *, boundary: Sample | None = None):
        if not self.recording:
            return
        self.recorder.stop(time.monotonic(), boundary=boundary)
        for e in self.recorder.events:
            self.event(e)
        self.recorder.events.clear()
        self.recording = False
        self.recording_started_at = None
        self.event("Recording stopped.")
        self.publish_status()
        self.publish_route()

    # ------------------------------------------------------------- route edit
    def route_op(self, op: str, **kw):
        if self.recording:
            self.recorder.invalidate_trace()
        # Undo/redo stacks and calibration travel with the candidate. Validation
        # and generation must finish before any live edit or recovery write.
        r = copy.deepcopy(self.route)
        message = None
        max_spd = self.settings.cal["MAX_DRIVE_PCT"]
        if op == "undo":
            if not r.undo():
                message = "Nothing to undo."
        elif op == "redo":
            r.redo()
        elif op == "delete":
            r.delete(int(kw["index"]))
        elif op == "move":
            r.move(int(kw["index"]), int(kw["to"]))
        elif op == "duplicate":
            r.duplicate(int(kw["index"]))
        elif op == "update":
            r.update(int(kw["index"]), kw["changes"], max_speed=max_spd)
        elif op == "insert":
            idx = int(kw.get("index", len(r.movements)))
            kind = kw.get("kind", "forward")
            prev = r.movements[idx - 1] if 0 < idx <= len(r.movements) else None
            h = r.heading_before(idx)
            att_cfg = self.settings.section("attachments")
            m = Movement(type=kind, distance_cm=10.0 if kind in STRAIGHT or kind in ARCS else 0.0,
                         right_cm=4.0 if kind in ARCS else 0.0,
                         port=att_cfg["att1_port"] if kind in ("attachment", "attachment_both") else "",
                         target_heading=round(h + (90 if kind == "pivot_right" else -90 if kind == "pivot_left" else 0)),
                         speed=self.speed, start_heading=h, end_heading=h, source="inserted",
                         notes="inserted by hand",
                         start_xy=list(prev.end_xy) if prev else [0, 0], end_xy=list(prev.end_xy) if prev else [0, 0])
            if kind in PIVOTS:
                m.end_heading = m.target_heading
            r.insert(idx, m)
        elif op == "clear":
            r.clear()
        elif op == "convert_arc":
            n = r.convert_arc(int(kw["index"]))
            message = (f"Arc converted into {n} movements (turn, straight chord, turn). "
                       "Same end position and heading; the path is straighter, so check for obstacles.")
        elif op == "rename":
            r.rename(kw.get("name", ""))
        else:
            raise ValueError(f"unknown route op {op}")
        self._validate_route_candidate(r)
        self._commit_route_candidate(r)
        if op == "clear":
            self._continuity = False
        if message is not None:
            self.event(message)
        if op in ("undo", "redo", "delete", "move", "insert", "clear") and self.recording:
            self.event("Route changed while recording. The robot did not move back: drive it to "
                       "where the route now ends before recording more.", "warn")
        self.publish_route()

    def load_route_json(self, text: str):
        if self.recording:
            raise ValueError("stop recording before opening a route")
        candidate = Route.from_json(text)
        self._validate_route_candidate(candidate)
        self.route = candidate
        self.recorder = Recorder(self.route, self.settings)
        self._continuity = False
        self.event(f"Opened route '{self.route.name}' ({len(self.route.movements)} movements).")
        self.publish_route()

    def _validate_route_candidate(self, candidate):
        candidate.validate()
        candidate.summary()
        generate_route_code(candidate, self.settings)

    def _commit_route_candidate(self, candidate):
        # The recorder (including an open segment) remains bound to this Route.
        self.route.__dict__.update(candidate.__dict__)

    def new_route(self):
        if self.recording:
            raise ValueError("stop recording first")
        self.route = Route()
        self.recorder = Recorder(self.route, self.settings)
        self._continuity = False
        self.publish_route()

    # --------------------------------------------------------------- code
    def generated(self) -> dict:
        gen = generate_route_code(self.route, self.settings)
        return {"code": gen.code, "warnings": gen.warnings, "unsupported": gen.unsupported}

    def export_program(self) -> dict:
        res = build_program(self.route, self.settings)
        out_dir = ROOT / "exports"
        out_dir.mkdir(exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9_-]+", "_", self.route.name).strip("_") or "route"
        path = out_dir / f"{safe}_{dt.datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:10]}.py"
        with path.open("x", encoding="utf8") as output:
            output.write(res.text)
        self.event(f"Exported {path.name} (not run). Saved in the exports folder.")
        return {"text": res.text, "path": str(path), "filename": path.name,
                "report": res.report, "warnings": res.warnings}

    def program_source(self, source: str | None = None) -> str:
        """Build the recorded route or syntax-check an uploaded SPIKE Python program."""
        if source is None:
            return build_program(self.route, self.settings).text
        from .preview_worker import MAX_SOURCE_BYTES
        if not isinstance(source, str) or not source.strip():
            raise ValueError("Paste Python code or open a .py file first")
        if len(source.encode("utf8")) > MAX_SOURCE_BYTES:
            raise ValueError("Python program exceeds the 1 MiB limit")
        try:
            # Compilation checks syntax; user code only executes in the preview
            # worker or on the hub, never in the desktop server's interpreter.
            compile(source, "spike_program.py", "exec", dont_inherit=True)
        except (SyntaxError, ValueError) as exc:
            line = getattr(exc, "lineno", None)
            detail = getattr(exc, "msg", str(exc))
            raise ValueError(f"Python syntax error{f' on line {line}' if line else ''}: {detail}") from exc
        return source

    async def preview_run(self, source: str | None = None) -> dict:
        """Run recorded or supplied Python in the physics simulator (virtual time)."""
        if self.recording or self.busy:
            raise ValueError("Stop recording and finish the current operation before running Python")
        text = self.program_source(source)
        f = self.settings.section("field")
        start = (f["start_x_cm"], f["start_y_cm"], 0.0)
        from .preview_worker import simulate_program_isolated
        result = await simulate_program_isolated(text, self.settings, start)
        tr = result["trace"]
        step = max(1, len(tr) // 1500)
        result["trace"] = tr[::step] + ([tr[-1]] if tr else [])
        self.event(f"Simulated preview: {result['status']} after {result['seconds']} s"
                   + (f" ({result['error']})" if result["error"] else ""))
        return result

    async def run_on_robot(self, confirmed: bool, source: str | None = None) -> dict:
        if self.mode != "real" or self.robot is None:
            raise ValueError("run on robot needs a real hub connection")
        if confirmed is not True:
            raise ValueError("not confirmed")
        if self.recording:
            raise ValueError("stop recording first")
        if self.estop:
            raise ValueError("clear E-stop before running a program")
        if not self.controls_enabled:
            raise ValueError("connect to a fresh receiver and finish the current operation first")
        text = self.program_source(source)
        robot = self.robot
        self.run_state = None
        self._invalidate_motion()
        generation = self._run_generation
        slot = int(self.settings.section("hub")["run_slot"])
        self.busy = "loading recorded route into receiver" if source is None else f"running program from slot {slot}"
        self.keys.clear()
        self.publish_status()
        if source is None:
            self.event("Loading recorded route into the live receiver. Bluetooth, telemetry and STOP remain active.")
        else:
            self.event(f"Uploading Python to slot {slot} and starting it. Press STOP or the hub "
                       "center button to stop it.", "warn")
        try:
            async with self._drive_lock:
                if generation != self._run_generation or self.robot is not robot or self.estop:
                    raise ValueError("program start cancelled by stop")
                # Finish manual writes before handing the hub to autonomous code.
                if not await robot.stop(wait=True):
                    raise HubError("STOP was not confirmed; program not started")
            if generation != self._run_generation or self.robot is not robot or self.estop:
                raise ValueError("program start cancelled by stop")
            if source is None:
                from .replay import command_plan
                self.busy = "loading recorded route into receiver"
                self.publish_status()
                run_id = await robot.run_route(command_plan(self.route, self.settings))
                return {"slot": int(self.settings.section("hub")["receiver_slot"]), "persistent": True, "run_id": run_id}
            await robot.run_program(text.encode("utf8"), slot)
            if generation != self._run_generation or self.robot is not robot or self.estop:
                await robot.stop_program(slot)
                raise ValueError("program start cancelled by stop")
            self._external_restore_task = asyncio.create_task(self._restore_after_program(robot), name="program-receiver-restore")
        except BaseException:
            if self.robot is robot:
                if source is None and getattr(robot, "receiver_active", False):
                    try:
                        await robot.stop(wait=True)
                    except Exception:
                        pass
                    self.busy = ""
                else:
                    self.busy = "program start interrupted; restart receiver"
                self.publish_status()
            raise
        return {"slot": slot}

    def _on_run_state(self, event):
        self.run_state = {"id": event.run_id, "phase": event.phase, "step": event.step, "total": event.total, "message": event.message}
        if event.phase == "reset":
            self._reset_odometry_tracking()
            self.odo.set_heading_reference(0)
            field = self.settings.section("field")
            self.odo.reset_position(field["start_x_cm"], field["start_y_cm"])
            self.busy = "preparing recorded route"
            self._continuity = False
            self.event("Replay heading reset to 0; position reference reset to START.")
        elif event.phase in ("loading", "running", "returning"):
            self.busy = {"loading": "loading recorded route", "running": "replaying recorded route", "returning": "returning attachments to run-start positions"}[event.phase]
        else:
            self.busy = ""
            self.keys.clear()
            self.last_cmd, self.last_att = ("idle", 0, 0, 0.0), [0, 0]
            self._continuity = False
            self.event(f"Replay {event.phase}" + (f": {event.message}" if event.message else "."), "error" if event.phase == "error" else "info")
        self.publish_status()

    async def _restore_after_program(self, robot):
        try:
            await robot.program_done.wait()
            if self.robot is not robot or not robot.connected or self.estop or not self.busy.startswith("running program"):
                return
            await self.restart_receiver()
            self.event("Python finished. Receiver restored; the hub link stayed open.")
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if self.robot is robot:
                self.busy = "receiver recovery failed; restart receiver"
                self.event(f"Receiver recovery: {error}", "error")
                self.publish_status()

    async def restart_receiver(self):
        if self.mode != "real" or self.robot is None:
            return
        if self.estop:
            raise ValueError("clear E-stop before restarting receiver")
        if self.recording:
            raise ValueError("stop recording first")
        robot = self.robot
        self._invalidate_motion()
        generation = self._run_generation
        self.busy = "restarting receiver"
        self._reset_odometry_tracking()
        self.publish_status()
        try:
            await robot.restart_receiver()
            if self.robot is not robot or generation != self._run_generation or self.estop:
                raise ValueError("receiver restart cancelled by stop")
        except BaseException:
            if self.robot is robot:
                self.busy = "receiver stopped; restart receiver"
                self.publish_status()
            raise
        self.busy = ""
        self.status = "connected"
        self._control_fault = False
        self._continuity = False
        self.event("Receiver restarted. Manual driving enabled.")
        self.publish_status()

    # ------------------------------------------------------------- settings
    async def set_start_position(self, x, y, *, reset_heading=False):
        """Place the launch reference and translate the displayed route to it."""
        field = self.settings.section("field")
        for value, limit, name in ((x, field["width_cm"], "x"), (y, field["height_cm"], "y")):
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= limit:
                raise ValueError(f"Start {name} must be a number between 0 and {limit} cm")
        if self.recording or self.busy or self.aligning:
            raise ValueError("Stop recording and finish the current operation before moving the start")
        if self.status not in ("connected", "disconnected") or self.estop:
            raise ValueError("Reconnect or clear E-stop before moving the start")
        robot = self.robot
        if robot is not None and not self.controls_enabled:
            raise ValueError("Return to manual driving before moving the start")
        x, y = round(float(x), 2), round(float(y), 2)
        self.stop_now("")
        generation = self._run_generation
        self.busy = "setting start position"
        self.publish_status()
        try:
            if robot is not None:
                await self._await_recording_stop(robot)
                self._check_recording_start(robot, generation)
                if reset_heading:
                    if not await robot.reset_gyro():
                        raise HubError("Gyro reset was not confirmed")
                    self._check_recording_start(robot, generation)
            candidate = copy.deepcopy(self.route)
            origin = candidate.movements[0].start_xy if candidate.movements else [field["start_x_cm"], field["start_y_cm"]]
            candidate.translate(x - origin[0], y - origin[1])
            self._validate_route_candidate(candidate)
            previous = self.settings.to_dict()
            try:
                self.settings.validated_update({"field": {"start_x_cm": x, "start_y_cm": y}})
                self.settings.save()
            except Exception:
                self.settings.validated_update(previous)
                raise
            self._commit_route_candidate(candidate)
            self.odo.reset_position(x, y)
            if reset_heading:
                self.odo.set_heading_reference(0)
            self._last_sample = None
            self._continuity = False
            if isinstance(robot, SimulatedRobot):
                robot.teleport(x, y, 0 if reset_heading else robot.pose()[2])
                if reset_heading:
                    robot.physics.reset_yaw(0)
            self.event(f"Start position set to ({x:g}, {y:g}) cm.")
            self.publish_route()
            return {"x": x, "y": y}
        finally:
            if self.busy == "setting start position":
                self.busy = ""
                self.publish_status()

    def settings_view(self) -> dict:
        return self.settings.to_dict()

    def save_settings(self, values: dict) -> list:
        if not isinstance(values, dict):
            raise ValueError("settings must be an object")
        if self.robot is not None or self.recording or self.status != "disconnected":
            protected = {"hub": {"left_port", "right_port", "left_inverted", "right_inverted", "receiver_slot", "run_slot"},
                         "attachments": {"att1_port", "att2_port", "att1_inverted", "att2_inverted"},
                         "simulator": {"left_encoder_sign", "right_encoder_sign"}}
            for section, proposed in values.items():
                current = self.settings.data.get(section)
                if section in protected and isinstance(proposed, dict):
                    if any(key in protected[section] and value != current.get(key)
                           for key, value in proposed.items()):
                        raise ValueError("Disconnect before changing motor assignments")
            proposed = values.get("attachments")
            if (isinstance(proposed, dict) and "unified" in proposed and
                    proposed["unified"] != self.settings.section("attachments")["unified"]):
                raise ValueError("Use the Unified attachment motor switch: it lines the attachments up first")
        previous = self.settings.to_dict()
        changes = self.settings.validated_update(values)
        new_dpc = self.settings.cal["DEG_PER_CM"]
        decimals = self.settings.section("recording")["distance_decimals"]
        basis_changed = (new_dpc != previous["calibration"]["DEG_PER_CM"] or
                         decimals != previous["recording"]["distance_decimals"])
        candidate = None
        try:
            if basis_changed:
                candidate = copy.deepcopy(self.route)
                n = candidate.recompute_calibration(new_dpc, decimals)
                self._validate_route_candidate(candidate)
            if changes:
                self.settings.save()
        except Exception:
            # Restore through the same atomic, reference-preserving commit.
            self.settings.validated_update(previous)
            raise
        if changes:
            for c in changes:
                self.event(f"Setting changed: {c}")
        if candidate is not None:
            self.odo.deg_per_cm = new_dpc
            self._commit_route_candidate(candidate)
            self._continuity = False
            if n:
                self.event(f"Recomputed {n} recorded distance(s) from encoder degrees with "
                           f"DEG_PER_CM = {new_dpc}, precision = {decimals} decimals.", "warn")
        if any(previous["hub"].get(key) != self.settings.section("hub").get(key)
               for key in ("left_port", "right_port", "left_inverted", "right_inverted")) or \
                previous["simulator"] != self.settings.section("simulator"):
            self._reset_odometry_tracking()
            self._continuity = False
        self.speed = clamp_speed(self.speed, self.settings)
        if self.robot is not None and self.status == "connected":
            self._configure_pending = True
            self._schedule_receiver_configuration()
        self._schedule_drive()
        self.publish_status()
        self.publish_route()
        return changes

    def _can_configure_receiver(self, robot):
        return (robot is not None and self.robot is robot and robot.connected and
                self.status == "connected" and not self.busy and
                getattr(robot, "receiver_active", True))

    def _schedule_receiver_configuration(self):
        if self._configure_pending and self._can_configure_receiver(self.robot):
            if self._configure_task is None or self._configure_task.done():
                self._configure_task = asyncio.create_task(self._configure_current_robot(self.robot))

    async def _configure_current_robot(self, robot):
        generation = self._run_generation
        try:
            while self._can_configure_receiver(robot) and generation == self._run_generation:
                hub = self.settings.section("hub")
                requested = (self.settings.pct_to_dps(self.settings.cal["MAX_DRIVE_PCT"]),
                             hub["watchdog_ms"], hub["telemetry_ms"])
                if not await robot.configure(*requested):
                    raise HubError("receiver did not confirm updated safety settings")
                if not self._can_configure_receiver(robot) or generation != self._run_generation:
                    return
                hub = self.settings.section("hub")
                latest = (self.settings.pct_to_dps(self.settings.cal["MAX_DRIVE_PCT"]),
                          hub["watchdog_ms"], hub["telemetry_ms"])
                if requested == latest:
                    self._configure_pending = False
                    return
        except Exception as error:
            if self._can_configure_receiver(robot) and generation == self._run_generation:
                self._configure_pending = False
                self._control_fault = True
                self.status = "link_lost"
                self.stop_now(f"Safety settings update failed: {error}")
                self.publish_status()

    # ------------------------------------------------------------- publish
    def status_dict(self) -> dict:
        return {"type": "status", "mode": self.mode, "status": self.status,
                "hub_name": getattr(self.robot, "hub_name", "") if self.robot else "",
                "recording": self.recording, "estop": self.estop, "speed": self.speed,
                "recording_started_at": self.recording_started_at,
                "start_position": {"x": self.settings.section("field")["start_x_cm"],
                                   "y": self.settings.section("field")["start_y_cm"]},
                "max_speed": self.settings.cal["MAX_DRIVE_PCT"],
                "min_speed": self.settings.section("driving")["min_speed"],
                "busy": self.busy, "controls": self.controls_enabled,
                "run": self.run_state,
                "receiver_active": bool(self.robot and getattr(self.robot, "receiver_active", True)),
                "arc_ratio": self.settings.section("driving")["arc_inner_ratio"],
                "attachments": {k: self.settings.section("attachments")[k]
                                for k in ("att1_name", "att1_port", "att2_name", "att2_port", "speed", "unified")},
                "aligning": self.aligning,
                "can_undo": self.route.can_undo, "can_redo": self.route.can_redo}

    def publish_status(self):
        self.emit(self.status_dict())

    def route_dict(self) -> dict:
        gen = self.generated()
        return {"type": "route", "name": self.route.name,
                "movements": [m.to_dict() for m in self.route.movements],
                "summary": self.route.summary(), "code": gen["code"], "warnings": gen["warnings"],
                "can_undo": self.route.can_undo, "can_redo": self.route.can_redo}

    def publish_route(self):
        self._autosave_route()
        self.emit(self.route_dict())
