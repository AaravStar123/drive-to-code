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
import datetime as dt
import logging
import re
import time
from pathlib import Path
from typing import Callable

from .code_generator import build_program, generate_route_code
from .recorder import Odometry, Recorder, Sample
from .robot_connection import BleTransport, HubError, RealRobot, SerialTransport
from .route_model import ARCS, PIVOTS, STRAIGHT, Movement, Route
from .settings import ROOT, Settings, calibration_mismatches, read_pid_constants
from .simulator import SimulatedRobot
from .spike_sim_runtime import simulate_program

log = logging.getLogger("controller")

KIND_DIRECTION = {"forward": 1, "arc_fwd_left": 1, "arc_fwd_right": 1,
                  "reverse": -1, "arc_rev_left": -1, "arc_rev_right": -1,
                  "pivot_left": 0, "pivot_right": 0}


DRIVE_KEYS = set("wasd")
ATT_KEYS = {"q": (0, -1), "e": (0, 1), "z": (1, -1), "x": (1, 1)}
VALID_KEYS = DRIVE_KEYS | set(ATT_KEYS) | {"shift"}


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
    """deg/s for attachment 1 and 2. Q/E = attachment 1, Z/X = attachment 2."""
    att = settings.section("attachments")
    dps = int(att["att_max_deg"] * att["speed"] / 100)
    out = [0, 0]
    for k, (i, d) in ATT_KEYS.items():
        if k in keys:
            out[i] += d * dps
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
        self.busy = ""                     # e.g. "running program on hub"
        self.last_cmd = ("idle", 0, 0, 0.0)
        self.last_att = [0, 0]
        self.last_kind_speed = ("idle", 0.0)
        self._release_until = 0.0
        self._continuity = False           # odometry has tracked this route live
        self._tick_task = None
        self.listeners: list[Callable[[dict], None]] = []
        self.events: list[str] = []
        self.loop = None

    # ------------------------------------------------------------------ utils
    def _new_odometry(self) -> Odometry:
        f = self.settings.section("field")
        return Odometry(self.settings.cal["DEG_PER_CM"], f["start_x_cm"], f["start_y_cm"])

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
        return self.status == "connected" and not self.busy

    # ------------------------------------------------------------- connection
    async def scan(self) -> list[dict]:
        self.event("Scanning for SPIKE hubs (5 s)...")
        hubs = await BleTransport.scan(5.0)
        self.event(f"Found {len(hubs)} hub(s)" if hubs else
                   "No hub found. Turn the hub on and press its Bluetooth button.")
        return hubs

    async def connect(self, mode: str, address: str = ""):
        if self.robot is not None:
            await self.disconnect()
        self.loop = asyncio.get_running_loop()
        self.status = "connecting"
        self.publish_status()
        try:
            if mode == "sim":
                robot = SimulatedRobot(self.settings)
            elif mode == "real":
                if not address:
                    raise HubError("choose a hub first")
                transport = SerialTransport(address) if re.match(r"^(COM\d+|/dev/)", address, re.I) \
                    else BleTransport(address)
                robot = RealRobot(self.settings, transport)
                robot.on_disconnect = self._on_robot_disconnect
            else:
                raise ValueError("mode must be sim or real")
            robot.on_telemetry = self._on_telemetry
            robot.on_event = self.event
            self.robot = robot
            self.mode = mode
            await robot.connect(progress=self.event)
            self.status = "connected"
            self.estop = False
            self.keys.clear()
            self._continuity = False
            if self._tick_task is None or self._tick_task.done():
                self._tick_task = asyncio.create_task(self._tick_loop())
            self.event("SIMULATION MODE: no real robot is connected." if mode == "sim"
                       else "Connected to the real robot. Test with the wheels lifted first!",
                       "warn")
        except Exception as e:
            self.event(f"Connect failed: {e}", "error")
            r, self.robot = self.robot, None
            if r is not None:
                try:
                    await r.close()
                except Exception:
                    pass
            self.status = "disconnected"
            self.mode = "none"
        self.publish_status()

    def _on_robot_disconnect(self):
        self.keys.clear()
        if self.recording:
            self.stop_recording()
        self.status = "disconnected"
        self.event("Robot disconnected. Controls disabled.", "error")
        self.publish_status()

    async def disconnect(self):
        if self.recording:
            self.stop_recording()
        self.keys.clear()
        r, self.robot = self.robot, None
        if r is not None:
            try:
                await r.close()
            except Exception as e:
                self.event(f"Disconnect: {e}", "warn")
        self.status = "disconnected"
        self.mode = "none"
        self.busy = ""
        self.event("Disconnected.")
        self.publish_status()

    async def shutdown(self):
        """App is closing: stop the robot first."""
        if self.robot is not None:
            try:
                await self.robot.stop(wait=True)
            except Exception:
                pass
        await self.disconnect()

    # ---------------------------------------------------------------- driving
    def set_keys(self, keys: list):
        new = {k for k in (str(k).lower() for k in keys) if k in VALID_KEYS}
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

    def keepalive(self):
        self.keys_time = time.monotonic()

    def set_speed(self, value: float):
        self.speed = clamp_speed(value, self.settings)
        self._schedule_drive()
        self.publish_status()

    def emergency_stop(self):
        self.estop = True
        self.keys.clear()
        self.event("EMERGENCY STOP. Click 'Clear E-stop' (or press Enter) to drive again.", "error")
        self._schedule_drive(force_stop=True)
        if self.busy and self.robot is not None and self.mode == "real":
            slot = int(self.settings.section("hub")["run_slot"])
            asyncio.ensure_future(self.robot.stop_program(slot))
        self.publish_status()

    def stop_now(self, reason: str = "Stop"):
        self.keys.clear()
        self._schedule_drive(force_stop=True)
        if reason:
            self.event(reason)

    def clear_estop(self):
        self.estop = False
        self.keys.clear()
        self.event("E-stop cleared.")
        self.publish_status()

    def focus_lost(self):
        if self.keys or self.last_cmd[0] != "idle" or any(self.last_att):
            self.stop_now("Window lost focus: robot stopped.")
        else:
            self.keys.clear()

    def _schedule_drive(self, force_stop: bool = False):
        if self.loop is None:
            return
        asyncio.ensure_future(self._apply_drive(force_stop))

    def current_command(self):
        if not self.controls_enabled or self.estop or time.monotonic() < self._release_until:
            return "idle", 0, 0, 0.0
        return keys_to_command(self.keys, self.speed, self.settings)

    def current_attachments(self) -> list:
        if not self.controls_enabled or self.estop:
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

    async def zero_attachments(self):
        if self.recording:
            raise ValueError("stop recording before zeroing attachments")
        if self.robot is None or not await self.robot.reset_attachments():
            raise ValueError("attachment reset was not confirmed")
        self.event("Attachment positions set to 0 here.")

    async def _apply_drive(self, force_stop: bool = False):
        robot = self.robot
        if robot is None or not robot.connected:
            return
        kind, left, right, pct = ("idle", 0, 0, 0.0) if force_stop else self.current_command()
        att = [0, 0] if force_stop else self.current_attachments()
        now = time.monotonic()
        ks = (kind, pct)
        if ks != self.last_kind_speed:
            self.last_kind_speed = ks
            if kind != "idle":
                self.odo.direction = KIND_DIRECTION[kind]
            self.recorder.on_command(kind, pct, now)
        for i in (0, 1):
            if att[i] != self.last_att[i]:
                self.recorder.on_attachment(i, att[i] != 0, self.settings.section("attachments")["speed"], now)
        try:
            if force_stop:
                await robot.stop()                 # S: drive AND attachments
                self.last_att = [0, 0]
            else:
                for i in (0, 1):
                    if att[i] != self.last_att[i]:
                        await robot.attachment(i, att[i])
                        self.last_att[i] = att[i]
                if kind == "idle":
                    if self.last_cmd[0] != "idle":
                        await robot.drive(0, 0, self.settings.section("driving")["accel"])
                    else:
                        await robot.heartbeat()
                else:
                    await robot.drive(left, right, self.settings.section("driving")["accel"])
            self.last_cmd = (kind, left, right, pct)
        except Exception as e:
            self.event(f"Send failed: {e}", "error")

    async def _tick_loop(self):
        drv = self.settings.section("driving")
        while True:
            await asyncio.sleep(drv["send_interval_ms"] / 1000)
            robot = self.robot
            if robot is None or not robot.connected:
                continue
            age = robot.telemetry_age()
            if self.status == "connected" and age * 1000 > drv["link_timeout_ms"]:
                self.status = "link_lost"
                self.keys.clear()
                self.event(f"No telemetry for {age:.1f} s: robot stopped, controls disabled.", "error")
                try:
                    await robot.stop()
                except Exception:
                    pass
                self.publish_status()
            elif self.status == "link_lost" and age * 1000 < drv["link_timeout_ms"] / 2:
                self.status = "connected"
                self.event("Telemetry is back. Press a key again to drive.")
                self.publish_status()
            if self.keys and (time.monotonic() - self.keys_time) * 1000 > drv["ui_watchdog_ms"]:
                self.keys.clear()
                self.event("Keyboard keep-alive missing: robot stopped.", "warn")
            await self._apply_drive()

    # ------------------------------------------------------------- telemetry
    def _on_telemetry(self, t):
        self.odo.update(t)
        s = Sample(time.monotonic(), t.pos_left, t.pos_right, self.odo.heading, self.odo.x, self.odo.y,
                   (t.att1, t.att2))
        rev = self.route.rev
        if self.recording:
            self.recorder.on_sample(s)
        if self.recorder.events:
            for e in self.recorder.events:
                self.event(e)
            self.recorder.events.clear()
        if self.route.rev != rev:
            self.publish_route()
            self.publish_status()
        self.emit({"type": "telemetry", "x": round(self.odo.x, 2), "y": round(self.odo.y, 2),
                   "heading": round(self.odo.heading, 1), "yaw": round(t.yaw, 1),
                   "left": t.pos_left, "right": t.pos_right, "hub_state": t.state,
                   "distance": round(self.odo.distance_cm, 1),
                   "cmd": self.last_cmd[0], "speed": self.last_cmd[3],
                   "att": [t.att1, t.att2], "att_moving": list(self.last_att),
                   "battery": getattr(self.robot, "battery_level", None) if self.mode == "real" else None})

    # ------------------------------------------------------------- recording
    async def start_recording(self):
        if not self.controls_enabled:
            self.event("Connect first.", "warn")
            return
        if self.recording:
            return
        self.keys.clear()
        await self.robot.stop(wait=True)
        await asyncio.sleep(0.25)
        f = self.settings.section("field")
        if not self.route.movements:
            ok = await self.robot.reset_gyro()
            if not ok:
                self.event("Gyro reset was not confirmed; recording not started.", "error")
                return
            self.odo.set_heading_reference(0.0)
            self.odo.reset_position(f["start_x_cm"], f["start_y_cm"])
            if not await self.robot.reset_attachments():
                self.event("Attachment reset not confirmed; attachment positions may be off.", "warn")
            self.route.meta.update({"recorded": dt.datetime.now().isoformat(timespec="seconds"),
                                    "deg_per_cm": self.settings.cal["DEG_PER_CM"],
                                    "mode": self.mode})
            self.event("Gyro reset to 0. Heading 0 = the direction the robot faces now.")
        elif not self._continuity:
            last = self.route.movements[-1]
            ok = await self.robot.reset_gyro()
            if not ok:
                self.event("Gyro reset was not confirmed; recording not started.", "error")
                return
            self.odo.set_heading_reference(last.end_heading)
            self.odo.reset_position(*last.end_xy)
            self.event(f"Continuing after movement #{len(self.route.movements)}: place the robot "
                       f"where that movement ended, facing heading {last.end_heading:.0f}.", "warn")
        await asyncio.sleep(0.15)
        t = self.robot.telemetry
        first = Sample(time.monotonic(), *(self._latest_positions()), self.odo.heading, self.odo.x, self.odo.y,
                       (t.att1, t.att2) if t else (0, 0))
        self.recorder.start(first)
        self.recording = True
        self._continuity = True
        self.last_kind_speed = ("idle", 0.0)
        self.event("Recording.")
        self.publish_status()

    def _latest_positions(self):
        t = self.robot.telemetry if self.robot else None
        return (t.pos_left, t.pos_right) if t else (0, 0)

    def stop_recording(self):
        if not self.recording:
            return
        self.recorder.stop()
        for e in self.recorder.events:
            self.event(e)
        self.recorder.events.clear()
        self.recording = False
        self.event("Recording stopped.")
        self.publish_status()
        self.publish_route()

    # ------------------------------------------------------------- route edit
    def route_op(self, op: str, **kw):
        r = self.route
        max_spd = self.settings.cal["MAX_DRIVE_PCT"]
        if op == "undo":
            if not r.undo():
                self.event("Nothing to undo.")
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
            h = prev.end_heading if prev else 0.0
            att_cfg = self.settings.section("attachments")
            m = Movement(type=kind, distance_cm=10.0 if kind in STRAIGHT or kind in ARCS else 0.0,
                         right_cm=4.0 if kind in ARCS else 0.0,
                         port=att_cfg["att1_port"] if kind == "attachment" else "",
                         target_heading=round(h + (90 if kind == "pivot_right" else -90 if kind == "pivot_left" else 0)),
                         speed=self.speed, start_heading=h, end_heading=h, source="inserted",
                         notes="inserted by hand",
                         start_xy=list(prev.end_xy) if prev else [0, 0], end_xy=list(prev.end_xy) if prev else [0, 0])
            if kind in PIVOTS:
                m.end_heading = m.target_heading
            r.insert(idx, m)
        elif op == "clear":
            r.clear()
            self._continuity = False
        elif op == "convert_arc":
            n = r.convert_arc(int(kw["index"]))
            self.event(f"Arc converted into {n} movements (turn, straight chord, turn). "
                       "Same end position and heading; the path is straighter, so check for obstacles.")
        elif op == "rename":
            r.name = str(kw.get("name", "")).strip()[:60] or "Untitled route"
        else:
            raise ValueError(f"unknown route op {op}")
        if op in ("undo", "redo", "delete", "move", "insert", "clear") and self.recording:
            self.event("Route changed while recording. The robot did not move back: drive it to "
                       "where the route now ends before recording more.", "warn")
        self.publish_route()

    def load_route_json(self, text: str):
        if self.recording:
            raise ValueError("stop recording before opening a route")
        self.route = Route.from_json(text)
        self.recorder = Recorder(self.route, self.settings)
        self._continuity = False
        self.event(f"Opened route '{self.route.name}' ({len(self.route.movements)} movements).")
        self.publish_route()

    def new_route(self):
        if self.recording:
            raise ValueError("stop recording first")
        self.route = Route()
        self.recorder = Recorder(self.route, self.settings)
        self._continuity = False
        self.publish_route()

    # --------------------------------------------------------------- code
    def pid_source(self) -> str:
        path = self.settings.pid_path
        if not path.exists():
            raise FileNotFoundError(f"PID file not found: {path}")
        return path.read_text(encoding="utf8")

    def generated(self) -> dict:
        gen = generate_route_code(self.route, self.settings)
        return {"code": gen.code, "warnings": gen.warnings, "unsupported": gen.unsupported}

    def export_program(self) -> dict:
        res = build_program(self.pid_source(), self.route, self.settings)
        out_dir = ROOT / "exports"
        out_dir.mkdir(exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9_-]+", "_", self.route.name).strip("_") or "route"
        path = out_dir / f"{safe}_{dt.datetime.now():%Y%m%d_%H%M%S}.py"
        if path.resolve() == self.settings.pid_path.resolve():
            raise ValueError("refusing to overwrite your PID file")
        path.write_text(res.text, encoding="utf8")
        self.event(f"Exported {path.name} (not run). Saved in the exports folder.")
        return {"text": res.text, "path": str(path), "filename": path.name,
                "report": res.report, "warnings": res.warnings}

    async def preview_run(self) -> dict:
        """Run the exported program in the physics simulator (virtual time)."""
        text = build_program(self.pid_source(), self.route, self.settings).text
        f = self.settings.section("field")
        start = (f["start_x_cm"], f["start_y_cm"], 0.0)
        result = await asyncio.get_running_loop().run_in_executor(
            None, lambda: simulate_program(text, self.settings, start))
        tr = result["trace"]
        step = max(1, len(tr) // 1500)
        result["trace"] = tr[::step] + ([tr[-1]] if tr else [])
        self.event(f"Simulated preview: {result['status']} after {result['seconds']} s"
                   + (f" ({result['error']})" if result["error"] else ""))
        return result

    async def run_on_robot(self, confirmed: bool) -> dict:
        if self.mode != "real" or self.robot is None:
            raise ValueError("run on robot needs a real hub connection")
        if not confirmed:
            raise ValueError("not confirmed")
        if self.recording:
            raise ValueError("stop recording first")
        text = build_program(self.pid_source(), self.route, self.settings).text
        slot = int(self.settings.section("hub")["run_slot"])
        self.busy = f"running route from slot {slot}"
        self.keys.clear()
        self.publish_status()
        self.event(f"Uploading route to slot {slot} and starting it. Press STOP or the hub "
                   "center button to stop it.", "warn")
        try:
            await self.robot.run_program(text.encode("utf8"), slot)
        except Exception as e:
            self.busy = ""
            self.publish_status()
            raise e
        return {"slot": slot}

    async def restart_receiver(self):
        if self.mode != "real" or self.robot is None:
            return
        await self.robot.restart_receiver()
        self.busy = ""
        self._continuity = False
        self.event("Receiver restarted. Manual driving enabled.")
        self.publish_status()

    # ------------------------------------------------------------- settings
    def settings_view(self) -> dict:
        d = self.settings.to_dict()
        try:
            src = self.pid_source()
            d["_pid_values"] = {k: v for k, v in read_pid_constants(src).items()}
            d["_mismatch"] = {k: list(v) for k, v in calibration_mismatches(self.settings, src).items()}
            d["_pid_ok"] = True
        except Exception as e:
            d["_pid_ok"] = False
            d["_pid_error"] = str(e)
        d["_pid_path"] = str(self.settings.pid_path)
        return d

    def save_settings(self, values: dict) -> list:
        old_dpc = self.settings.cal["DEG_PER_CM"]
        changes = self.settings.validated_update(values)
        if changes:
            self.settings.save()
            for c in changes:
                self.event(f"Setting changed: {c}")
        new_dpc = self.settings.cal["DEG_PER_CM"]
        if new_dpc != old_dpc:
            self.odo.deg_per_cm = new_dpc
            n = 0
            for m in self.route.movements:
                if m.type in STRAIGHT and m.source == "recorded" and "left_delta" in m.encoder:
                    m.distance_cm = round(abs(m.encoder["left_delta"]) / new_dpc,
                                          self.settings.section("recording")["distance_decimals"])
                    n += 1
            if n:
                self.event(f"Recomputed {n} recorded distance(s) from encoder degrees with "
                           f"DEG_PER_CM = {new_dpc}.", "warn")
        self.speed = clamp_speed(self.speed, self.settings)
        if self.robot is not None and self.status == "connected":
            hub = self.settings.section("hub")
            asyncio.ensure_future(self.robot.configure(
                self.settings.pct_to_dps(self.settings.cal["MAX_DRIVE_PCT"]),
                hub["watchdog_ms"], hub["telemetry_ms"]))
        self.publish_status()
        self.publish_route()
        return changes

    def load_calibration_from_pid(self) -> list:
        vals = read_pid_constants(self.pid_source())
        from .settings import CALIBRATION_KEYS
        return self.save_settings({"calibration": {k: vals[k] for k in CALIBRATION_KEYS if k in vals}})

    # ------------------------------------------------------------- publish
    def status_dict(self) -> dict:
        return {"type": "status", "mode": self.mode, "status": self.status,
                "hub_name": getattr(self.robot, "hub_name", "") if self.robot else "",
                "recording": self.recording, "estop": self.estop, "speed": self.speed,
                "max_speed": self.settings.cal["MAX_DRIVE_PCT"],
                "min_speed": self.settings.section("driving")["min_speed"],
                "busy": self.busy, "controls": self.controls_enabled,
                "arc_ratio": self.settings.section("driving")["arc_inner_ratio"],
                "attachments": {k: self.settings.section("attachments")[k]
                                for k in ("att1_name", "att1_port", "att2_name", "att2_port", "speed")},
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
        self.emit(self.route_dict())
