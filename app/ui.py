"""Local web UI server (aiohttp). Serves app/web/ and bridges the browser to the Controller.

Only listens on 127.0.0.1, so nothing on the network can drive your robot.
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from aiohttp import WSMsgType, web

from .controller import Controller

WEB = Path(__file__).resolve().parent / "web"
log = logging.getLogger("ui")


def make_app(controller: Controller | None = None) -> web.Application:
    ctl = controller or Controller()
    app = web.Application(client_max_size=5 * 1024 * 1024)
    app["ctl"] = ctl
    app["sockets"] = set()
    app["quit_event"] = asyncio.Event()

    def broadcast(msg: dict):
        data = json.dumps(msg)
        for ws in list(app["sockets"]):
            if not ws.closed:
                asyncio.ensure_future(_safe_send(ws, data))

    ctl.listeners.append(broadcast)

    async def index(request):
        return web.FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})

    async def websocket(request):
        ws = web.WebSocketResponse(heartbeat=5.0)
        await ws.prepare(request)
        app["sockets"].add(ws)
        ctl.loop = asyncio.get_running_loop()
        await ws.send_str(json.dumps(ctl.status_dict()))
        await ws.send_str(json.dumps(ctl.route_dict()))
        for line in ctl.events[-30:]:
            await ws.send_str(json.dumps({"type": "log", "text": line[9:], "time": line[:8], "level": "info"}))
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    await handle_ws(json.loads(msg.data))
                except Exception as e:
                    await ws.send_str(json.dumps({"type": "error", "text": str(e)}))
        finally:
            app["sockets"].discard(ws)
            # Browser tab closed or connection broken: stop the robot.
            ctl.stop_now("Browser disconnected: robot stopped.")
        return ws

    async def handle_ws(m: dict):
        t = m.get("type")
        if t == "keys":
            ctl.set_keys(m.get("keys", []))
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
            if m.get("on"):
                await ctl.start_recording()
            else:
                ctl.stop_recording()
        elif t == "route_op":
            args = {k: v for k, v in m.items() if k not in ("type", "op")}
            ctl.route_op(m["op"], **args)
            ctl.publish_status()

    async def api(request):
        name = request.match_info["name"]
        body = {}
        if request.method == "POST" and request.can_read_body:
            raw = await request.text()
            body = json.loads(raw) if raw.strip().startswith("{") else {"text": raw}
        try:
            if name == "scan":
                return web.json_response({"hubs": await ctl.scan()})
            if name == "connect":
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
                return web.json_response({"ok": True})
            if name == "route_new":
                ctl.new_route()
                ctl.publish_status()
                return web.json_response({"ok": True})
            if name == "export":
                return web.json_response(ctl.export_program())
            if name == "full_program":
                from .code_generator import build_program
                res = build_program(ctl.pid_source(), ctl.route, ctl.settings)
                return web.json_response({"text": res.text, "report": res.report, "warnings": res.warnings})
            if name == "preview":
                return web.json_response(await ctl.preview_run())
            if name == "run_on_robot":
                return web.json_response(await ctl.run_on_robot(bool(body.get("confirm"))))
            if name == "zero_attachments":
                await ctl.zero_attachments()
                return web.json_response({"ok": True})
            if name == "save_drive_prefs":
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
            if name == "settings_from_pid":
                return web.json_response({"changes": ctl.load_calibration_from_pid(),
                                          "settings": ctl.settings_view()})
            if name == "quit":
                await ctl.shutdown()
                asyncio.get_running_loop().call_later(0.3, app["quit_event"].set)
                return web.json_response({"ok": True})
        except Exception as e:
            log.exception("api %s", name)
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"error": f"unknown api {name}"}, status=404)

    async def on_shutdown(app):
        await ctl.shutdown()
        for ws in list(app["sockets"]):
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
