"""Run the existing application core in a browser worker; hardware I/O is bridged to Web Bluetooth."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from js import host_emit, host_request, host_result, host_persist

from app import controller as controller_module
from app import preview_worker
from app.code_generator import build_program
from app.robot_connection import ReceiverClient, HubError, receiver_source
from app.settings import Settings
from app.spike_sim_runtime import RealClock, RobotPhysics, SpikeRuntime

_transport = None
_controller = None
_record_task = None
_route_version = 0
_latest_route = None


async def bridge(name, body=None):
    return json.loads(str(await host_request(name, json.dumps(body or {}))))


class BrowserBleTransport:
    def __init__(self, address):
        global _transport
        self.address = address
        self.name = address
        self.packet_size = self.max_write_size = 20
        self.on_data = lambda _: None
        self.on_disconnect = lambda: None
        _transport = self

    @staticmethod
    async def scan(*args, **kwargs):
        return await bridge("devices")

    async def open(self):
        result = await bridge("ble_open", {"address": self.address})
        self.name = result.get("name", "SPIKE hub")

    async def write(self, data):
        await bridge("ble_write", {"bytes": list(data)})

    async def close(self):
        await bridge("ble_close")


class BrowserSimulator(ReceiverClient):
    """Cooperative browser simulation: no threads and no blocked heartbeat worker."""
    is_simulated = True

    def __init__(self, settings, start=(0, 0, 0)):
        super().__init__()
        self.settings = settings
        self.receiver_active = False
        self.hub_name = "SIMULATOR"
        self.on_disconnect = lambda: None
        self.clock = RealClock()
        sim, hub = settings.section("simulator"), settings.section("hub")
        self.physics = RobotPhysics(deg_per_cm=settings.cal["DEG_PER_CM"], track_cm=sim["track_cm"],
                                    left_sign=sim["left_encoder_sign"], right_sign=sim["right_encoder_sign"],
                                    left_port="ABCDEF".index(hub["left_port"]), right_port="ABCDEF".index(hub["right_port"]),
                                    x=start[0], y=start[1], heading=start[2])
        self.physics.trace_every = float("inf")
        self.runtime = SpikeRuntime(self.physics, self.clock, on_tunnel_send=self.feed)
        self.tasks = []

    async def _pump(self, awaitable):
        iterator = awaitable.__await__()
        try:
            while True:
                try:
                    wait = iterator.send(None)
                except StopIteration:
                    return
                await asyncio.sleep(getattr(wait, "seconds", 0))
                self.physics.sync(self.clock.now())
        finally:
            try:
                iterator.close()
            except BaseException:
                pass

    def _run(self, *awaitables):
        self.tasks.extend(asyncio.create_task(self._pump(a)) for a in awaitables)

    async def connect(self, progress=lambda _: None):
        self.runtime.modules["runloop"].run = self._run
        self.runtime.run_source(receiver_source(self.settings).decode(), "receiver.py")
        await asyncio.wait_for(self.ready.wait(), 5)
        hub = self.settings.section("hub")
        if not await self.configure(self.settings.pct_to_dps(self.settings.cal["MAX_DRIVE_PCT"]), hub["watchdog_ms"], hub["telemetry_ms"]):
            raise HubError("Simulator configuration failed")
        self.connected = self.receiver_active = True
        progress("Browser simulator ready")

    async def _send_text(self, text):
        guard = self._route_guard.get()
        if guard:
            guard()
        self.runtime.tunnel.deliver(text.encode())

    def pose(self):
        return self.physics.x, self.physics.y, self.physics.heading

    def teleport(self, x, y, heading):
        self.physics.x, self.physics.y, self.physics.heading = x, y, heading

    async def close(self):
        if self.connected:
            await self.stop(wait=True)
        self.connected = self.receiver_active = False
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.clock.stopped = True


async def browser_preview(source, settings, start=(0, 0, 0), wall_timeout=10):
    return await bridge("preview", {"source": source, "settings": settings.to_dict(), "start": list(start), "timeout": wall_timeout})


def persist():
    if _controller is not None:
        host_persist(json.dumps({"settings": _controller.settings.to_dict(), "route": _controller.route.to_json()}))


def emit(message):
    global _route_version, _latest_route
    if message.get("type") == "route":
        _route_version += 1
        message = {**message, "route_version": _route_version}
        _latest_route = message
        persist()
    host_emit(json.dumps(message))


async def initialize(saved_json):
    global _controller
    saved = json.loads(saved_json)
    Path("/data/routes").mkdir(parents=True, exist_ok=True)
    if saved.get("settings"):
        Path("/data/config.json").write_text(json.dumps(saved["settings"]))
    if saved.get("route"):
        Path("/data/routes/autosave.route.json").write_text(saved["route"])
    controller_module.BleTransport = BrowserBleTransport
    controller_module.SimulatedRobot = BrowserSimulator
    preview_worker.simulate_program_isolated = browser_preview
    _controller = controller_module.Controller(Settings(Path("/data/config.json")))
    _controller.listeners.append(emit)
    _controller.loop = asyncio.get_running_loop()


async def websocket(message):
    global _record_task
    c, name = _controller, message.get("type")
    if name in ("actions", "keys"):
        (c.set_actions if name == "actions" else c.set_keys)(message.get(name, []))
    elif name == "keepalive":
        c.keepalive()
    elif name == "focus_lost":
        c.focus_lost()
    elif name == "stop":
        c.stop_now()
    elif name == "estop":
        c.emergency_stop()
    elif name == "clear_estop":
        c.clear_estop()
    elif name == "speed":
        c.set_speed(message["value"])
    elif name == "arc_ratio":
        c.set_arc_ratio(message["value"])
    elif name == "att_speed":
        c.set_attachment_speed(message["value"])
    elif name == "route_op":
        c.route_op(message["op"], **{k: v for k, v in message.items() if k not in ("type", "op")})
    elif name == "record":
        if type(message.get("on")) is not bool:
            raise ValueError("record.on must be true or false")
        if _record_task and not _record_task.done():
            if message["on"]:
                return
            _record_task.cancel()
            await asyncio.gather(_record_task, return_exceptions=True)
        async def record():
            try:
                await (c.start_recording() if message["on"] else c.finish_recording())
            except Exception as error:
                emit({"type": "error", "text": str(error)})
        _record_task = asyncio.create_task(record())


async def api(name, body):
    c = _controller
    if name == "health":
        return {"app": "fll-drive-recorder", "status": c.status, "hosted": True}
    if name == "scan":
        return {"hubs": await c.scan()}
    if name == "connect":
        await c.connect(body.get("mode", "sim"), body.get("address", ""))
        return {"ok": c.status == "connected", "status": c.status_dict()}
    if name == "disconnect":
        await c.disconnect()
    elif name == "route_new":
        c.new_route()
        return {"ok": True, "route": _latest_route}
    elif name == "route_open":
        c.load_route_json(body["text"])
        return {"ok": True, "route": _latest_route}
    elif name == "route_download":
        return {"_text": c.route.to_json(), "_type": "application/json"}
    elif name == "full_program":
        result = build_program(c.route, c.settings)
        return {"text": result.text, "report": result.report, "warnings": result.warnings}
    elif name == "export":
        return c.export_program()
    elif name == "preview":
        if "source" in body and not isinstance(body["source"], str):
            raise ValueError("Python source must be text")
        return await c.preview_run(body.get("source"))
    elif name == "run_on_robot":
        if "source" in body and not isinstance(body["source"], str):
            raise ValueError("Python source must be text")
        if body.get("confirm") is not True or body.get("slot", c.settings.section("hub")["run_slot"]) != c.settings.section("hub")["run_slot"]:
            raise ValueError("Review and confirm the run destination")
        return await c.run_on_robot(True, body.get("source"))
    elif name == "restart_receiver":
        await c.restart_receiver()
    elif name == "unified_attachments":
        return await c.set_unified(body["on"])
    elif name == "zero_attachments":
        await c.zero_attachments()
    elif name in ("diagnostics", "refresh_diagnostics", "zero_motor"):
        from app.diagnostics import motor_snapshot, refresh_diagnostics, zero_motor
        if name == "refresh_diagnostics":
            await refresh_diagnostics(c)
        elif name == "zero_motor":
            await zero_motor(c, body.get("index"))
        return motor_snapshot(c)
    elif name == "settings":
        if "values" in body:
            changes = c.save_settings(body["values"])
            return {"changes": changes, "settings": c.settings_view()}
        return c.settings_view()
    elif name in ("start_position", "reset_position"):
        f = c.settings.section("field")
        point = await c.set_start_position(body.get("x", f["start_x_cm"]), body.get("y", f["start_y_cm"]), reset_heading=name == "reset_position")
        return {"position": point, "settings": c.settings_view(), "route": _latest_route}
    elif name == "save_drive_prefs":
        values = {}
        if "arc_ratio" in body:
            values["driving"] = {"arc_inner_ratio": body["arc_ratio"]}
        if "attachment_speed" in body:
            values["attachments"] = {"speed": body["attachment_speed"]}
        c.save_settings(values)
    elif name == "quit":
        await c.shutdown()
    else:
        raise ValueError(f"Unknown browser API: {name}")
    return {"ok": True}


def dispatch(request_id, name, payload):
    async def run():
        try:
            body = json.loads(payload)
            if name == "ws_open":
                emit(_controller.status_dict()); _controller.publish_route()
                result = {"ok": True}
            elif name == "ws":
                await websocket(body); result = {"ok": True}
            elif name == "ble_data":
                if _transport:
                    _transport.on_data(bytes(body["bytes"]))
                result = {}
            elif name == "ble_lost":
                if _transport:
                    _transport.on_disconnect()
                result = {}
            else:
                result = await api(name, body)
                if name in ("settings", "save_drive_prefs", "quit", "start_position", "reset_position"):
                    persist()
            host_result(request_id, json.dumps(result), "")
        except Exception as error:
            host_result(request_id, "null", str(error))
    asyncio.get_event_loop().create_task(run())
