"""Local web UI server (aiohttp). Serves app/web/ and bridges the browser to the Controller.

Only listens on 127.0.0.1, so nothing on the network can drive your robot.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import WSMsgType, web

from .controller import Controller

WEB = Path(__file__).resolve().parent / "web"
log = logging.getLogger("ui")
CONTROLLER_KEY = web.AppKey("controller", Controller)
QUIT_EVENT_KEY = web.AppKey("quit_event", asyncio.Event)


@dataclass
class ServerState:
    sockets: set = field(default_factory=set)
    driver: web.WebSocketResponse | None = None
    record_tasks: dict = field(default_factory=dict)
    outboxes: dict = field(default_factory=dict)
    slow_sockets: set = field(default_factory=set)
    route_version: int = 0
    latest_route: dict | None = None


SERVER_STATE_KEY = web.AppKey("server_state", ServerState)


LOCAL_HOSTNAMES = ("127.0.0.1", "localhost", "::1")
# Fetch Metadata values a browser sends when another site initiates a request.
FOREIGN_FETCH_SITES = ("cross-site", "same-site")
APP_ID = "fll-drive-recorder"


def _control_path(path: str) -> bool:
    return path.startswith("/api/") or path == "/ws"


def check_local_request(request) -> None:
    """Reject anything a foreign web page could aim at this localhost server.

    * Host must be a loopback name. A DNS-rebinding page (evil.example
      resolving to 127.0.0.1) still sends its own Host and is refused.
    * Origin, when sent, must be exactly this server's origin. Browsers always
      send it on WebSocket handshakes and cross-origin POSTs ("null" included).
    * Fetch Metadata: browsers mark requests started by another site even when
      Origin is absent; control endpoints refuse them.
    * POST bodies must be JSON. HTML forms cannot send application/json, and a
      cross-origin fetch() that tries needs a CORS preflight this server never grants.
    """
    try:
        authority = urlsplit("//" + request.host)
        host = authority.hostname
        _ = authority.port  # Validate the optional numeric port and bracket syntax.
        if authority.username is not None or authority.password is not None or any(
                (authority.path, authority.query, authority.fragment)):
            raise ValueError("Host contains non-authority components")
    except ValueError:
        raise web.HTTPBadRequest(text="Invalid Host header") from None
    if host not in LOCAL_HOSTNAMES:
        raise web.HTTPForbidden(text="Use the localhost address printed by the launcher")
    origin = request.headers.get("Origin")
    if origin is not None and origin != f"{request.scheme}://{request.host}":
        raise web.HTTPForbidden(text="Cross-origin robot control is not allowed")
    if _control_path(request.path):
        if request.headers.get("Sec-Fetch-Site", "").lower() in FOREIGN_FETCH_SITES:
            raise web.HTTPForbidden(text="Cross-site robot control is not allowed")
        if request.method == "POST" and request.can_read_body and request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType(text="Send API requests as application/json")


@web.middleware
async def local_browser_boundary(request, handler):
    """Keep the desktop control surface confined to its own local origin."""
    try:
        check_local_request(request)
        response = await handler(request)
    except web.HTTPException as exc:
        headers = {name: value for name, value in exc.headers.items()
                   if name.lower() not in ("content-type", "content-length")}
        if request.path.startswith("/api/"):
            response = web.json_response({"error": exc.text or exc.reason}, status=exc.status, headers=headers)
        else:
            # Returning the exception object itself is deprecated in aiohttp.
            response = web.Response(status=exc.status, text=exc.text or exc.reason, headers=headers)
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    # Other origins may not embed or read these responses, even in no-cors mode.
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self' blob:; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; connect-src 'self' blob:; object-src 'none'; "
        "base-uri 'none'; frame-ancestors 'none'"
    )
    return response


def make_app(controller: Controller | None = None) -> web.Application:
    ctl = controller or Controller()
    app = web.Application(client_max_size=5 * 1024 * 1024, middlewares=[local_browser_boundary])
    app[CONTROLLER_KEY] = ctl
    app[QUIT_EVENT_KEY] = asyncio.Event()
    server = ServerState()
    app[SERVER_STATE_KEY] = server

    def broadcast(msg: dict):
        if msg.get("type") == "route":
            server.route_version += 1
            msg = {**msg, "route_version": server.route_version}
            server.latest_route = msg
        data = json.dumps(msg, allow_nan=False)
        for ws in list(server.sockets):
            queue = server.outboxes.get(ws)
            if not ws.closed and queue is not None and ws not in server.slow_sockets:
                try:
                    queue.put_nowait(data)
                except asyncio.QueueFull:
                    # A synchronous setup save can emit dozens of updates before
                    # a healthy sender gets a turn. Keep the newest state bounded;
                    # the sender's actual write deadline detects slow transports.
                    if msg.get("type") == "telemetry":
                        continue
                    queue.get_nowait()
                    queue.put_nowait(data)

    ctl.listeners.append(broadcast)

    def route_snapshot():
        if server.latest_route is None:
            server.latest_route = {**ctl.route_dict(), "route_version": server.route_version}
        return server.latest_route

    async def index(request):
        return web.FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})

    async def websocket(request):
        ws = web.WebSocketResponse(heartbeat=5.0)
        await ws.prepare(request)
        server.sockets.add(ws)
        if server.driver is None:
            server.driver = ws
        ctl.loop = asyncio.get_running_loop()
        queue = asyncio.Queue(maxsize=32)
        server.outboxes[ws] = queue

        async def send_updates():
            try:
                while not ws.closed and ws not in server.slow_sockets:
                    data = await queue.get()
                    await asyncio.wait_for(ws.send_str(data), 2.0)
            except (ConnectionError, RuntimeError, asyncio.TimeoutError):
                pass
            if not ws.closed:
                try:
                    await asyncio.wait_for(ws.close(code=1013, message=b"Reconnect for fresh state"), 2.0)
                except (ConnectionError, RuntimeError, asyncio.TimeoutError):
                    pass

        sender = None
        try:
            await ws.send_str(json.dumps(ctl.status_dict()))
            await ws.send_str(json.dumps(route_snapshot()))
            for line in ctl.events[-30:]:
                await ws.send_str(json.dumps({"type": "log", "text": line[9:], "time": line[:8], "level": "info"}))
            sender = asyncio.create_task(send_updates())
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    command = json.loads(msg.data)
                    if not isinstance(command, dict):
                        raise ValueError("Commands must be JSON objects")
                    await handle_ws(command, ws)
                except Exception as e:
                    await ws.send_str(json.dumps({"type": "error", "text": str(e)}))
        finally:
            server.sockets.discard(ws)
            if server.driver is ws:
                server.driver = None
                ctl.stop_now("Control window disconnected: robot stopped.")
            if sender is not None:
                sender.cancel()
                await asyncio.gather(sender, return_exceptions=True)
            server.outboxes.pop(ws, None)
            server.slow_sockets.discard(ws)
            task = server.record_tasks.pop(ws, None)
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        return ws

    async def handle_ws(m: dict, ws):
        t = m.get("type")
        if t in ("keys", "actions", "keepalive", "focus_lost"):
            if server.driver is None and t in ("keys", "actions"):
                server.driver = ws
            if server.driver is not ws:
                if t in ("keys", "actions") and m.get(t):
                    raise ValueError("Close the other control window before driving here")
                return
        if t == "keys":
            ctl.set_keys(m.get("keys", []))
        elif t == "actions":
            ctl.set_actions(m.get("actions", []))
        elif t == "keepalive":
            ctl.keepalive()
        elif t == "estop":
            ctl.emergency_stop()
        elif t == "stop":
            ctl.stop_now("Stop (Esc).")
        elif t == "clear_estop":
            ctl.clear_estop()
        elif t == "focus_lost":
            ctl.focus_lost()
        elif t == "speed":
            ctl.set_speed(m.get("value", 25))
        elif t == "arc_ratio":
            ctl.set_arc_ratio(m.get("value", 0.4))
        elif t == "att_speed":
            ctl.set_attachment_speed(m.get("value", 40))
        elif t == "record":
            if type(m.get("on")) is not bool:
                raise ValueError("record.on must be true or false")
            if m.get("on"):
                if server.driver is None:
                    server.driver = ws
                if server.driver is not ws:
                    raise ValueError("Start recording from the active control window")
                existing = server.record_tasks.get(ws)
                if existing is None or existing.done():
                    async def prepare_recording():
                        try:
                            await ctl.start_recording()
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            await _safe_send(ws, json.dumps({"type": "error", "text": str(exc)}))
                    # A gyro reset must never block reading a following E-stop.
                    server.record_tasks[ws] = asyncio.create_task(prepare_recording(), name="record-start")
            else:
                cancelled = False
                for pending in list(server.record_tasks.values()):
                    if pending.done():
                        continue
                    if pending.get_name() == "record-stop":
                        return
                    pending.cancel()
                    cancelled = True
                if cancelled:
                    ctl.stop_now("")
                if ctl.recording:
                    async def finish_recording():
                        try:
                            await ctl.finish_recording()
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            await _safe_send(ws, json.dumps({"type": "error", "text": str(exc)}))
                    server.record_tasks[ws] = asyncio.create_task(finish_recording(), name="record-stop")
                else:
                    ctl.stop_recording()
        elif t == "route_op":
            args = {k: v for k, v in m.items() if k not in ("type", "op")}
            ctl.route_op(m["op"], **args)
            ctl.publish_status()

    async def api(request):
        name = request.match_info["name"]
        try:
            reads = {"route_download", "full_program", "settings", "diagnostics", "health"}
            if request.method not in ("GET", "POST") or (request.method == "GET" and name not in reads):
                raise web.HTTPMethodNotAllowed(request.method, ["GET", "POST"] if name in reads else ["POST"])
            body = {}
            if request.method == "POST" and request.can_read_body:
                raw = await request.text()
                if raw.strip():
                    body = json.loads(raw)
                    if not isinstance(body, dict):
                        raise ValueError("Request body must be a JSON object")
            if name == "health":
                # Lets the launcher recognize an already-running copy instead of
                # starting a second app that would fight over the same hub.
                return web.json_response({"app": APP_ID, "pid": os.getpid(), "status": ctl.status})
            if name in ("diagnostics", "refresh_diagnostics", "zero_motor"):
                from .diagnostics import motor_snapshot, refresh_diagnostics, zero_motor
                if name == "refresh_diagnostics":
                    await refresh_diagnostics(ctl)
                elif name == "zero_motor":
                    await zero_motor(ctl, body.get("index"))
                return web.json_response(motor_snapshot(ctl))
            if name == "scan":
                return web.json_response({"hubs": await ctl.scan()})
            if name == "connect":
                expected = body.get("expected_hub_name")
                if expected is not None:
                    if not isinstance(expected, str) or not expected.strip() or len(expected) > 80:
                        raise ValueError("Expected hub name must be nonempty text")
                    await ctl.connect(body.get("mode", "sim"), body.get("address", ""), expected_hub_name=expected)
                else:
                    await ctl.connect(body.get("mode", "sim"), body.get("address", ""))
                return web.json_response({"ok": ctl.status == "connected", "status": ctl.status_dict()})
            if name == "disconnect":
                await ctl.disconnect()
                return web.json_response({"ok": True})
            if name == "route_download":
                return web.Response(text=ctl.route.to_json(), content_type="application/json")
            if name == "route_open":
                ctl.load_route_json(body.get("text", ""))
                ctl.publish_status()
                return web.json_response({"ok": True, "route": route_snapshot()})
            if name == "route_new":
                ctl.new_route()
                ctl.publish_status()
                return web.json_response({"ok": True, "route": route_snapshot()})
            if name == "export":
                return web.json_response(ctl.export_program())
            if name == "full_program":
                from .code_generator import build_program
                res = build_program(ctl.route, ctl.settings)
                return web.json_response({"text": res.text, "report": res.report, "warnings": res.warnings})
            if name == "preview":
                if "source" in body and not isinstance(body["source"], str):
                    raise ValueError("Python source must be text")
                return web.json_response(await ctl.preview_run(body.get("source")))
            if name == "run_on_robot":
                if body.get("confirm") is not True:
                    raise ValueError("Confirm the run before starting it")
                if "slot" in body and body["slot"] != ctl.settings.section("hub")["run_slot"]:
                    raise ValueError("The run slot changed; review the destination again")
                if "source" in body and not isinstance(body["source"], str):
                    raise ValueError("Python source must be text")
                return web.json_response(await ctl.run_on_robot(True, body.get("source")))
            if name == "unified_attachments":
                if type(body.get("on")) is not bool:
                    raise ValueError("on must be true or false")
                return web.json_response(await ctl.set_unified(body["on"]))
            if name == "zero_attachments":
                await ctl.zero_attachments()
                return web.json_response({"ok": True})
            if name == "save_drive_prefs":
                values = {}
                if "arc_ratio" in body:
                    values["driving"] = {"arc_inner_ratio": body["arc_ratio"]}
                if "attachment_speed" in body:
                    values["attachments"] = {"speed": body["attachment_speed"]}
                if values:
                    ctl.save_settings(values)
                else:
                    ctl.settings.save()
                return web.json_response({"ok": True})
            if name == "restart_receiver":
                await ctl.restart_receiver()
                return web.json_response({"ok": True})
            if name == "settings":
                if request.method == "POST":
                    changes = ctl.save_settings(body.get("values", {}))
                    return web.json_response({"changes": changes, "settings": ctl.settings_view()})
                return web.json_response(ctl.settings_view())
            if name == "start_position":
                position = await ctl.set_start_position(body.get("x"), body.get("y"))
                return web.json_response({"position": position, "settings": ctl.settings_view(), "route": route_snapshot()})
            if name == "reset_position":
                field = ctl.settings.section("field")
                position = await ctl.set_start_position(field["start_x_cm"], field["start_y_cm"], reset_heading=True)
                return web.json_response({"position": position, "settings": ctl.settings_view(), "route": route_snapshot()})
            if name == "quit":
                await ctl.shutdown()
                asyncio.get_running_loop().call_later(0.3, app[QUIT_EVENT_KEY].set)
                return web.json_response({"ok": True})
        except web.HTTPException:
            raise
        except Exception as e:
            log.exception("api %s", name)
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"error": f"unknown api {name}"}, status=404)

    async def on_shutdown(app):
        tasks = list(server.record_tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await ctl.shutdown()
        for ws in list(server.sockets):
            await ws.close()

    app.router.add_get("/", index)
    app.router.add_get("/ws", websocket)
    app.router.add_route("*", "/api/{name}", api)
    app.router.add_static("/static", WEB)
    app.on_shutdown.append(on_shutdown)
    return app


async def _safe_send(ws, data):
    try:
        await ws.send_str(data)
    except Exception:
        pass
