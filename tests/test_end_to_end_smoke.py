# Python 3.11+; tests/test_end_to_end_smoke.py; offline HTTP + WebSocket + simulator workflow.
"""The whole first-session workflow through the real server, as the browser drives it.

Connect the simulator, record a drive, a turn and an attachment move with keys
over the WebSocket, save/clear/reopen the route, export a full program and run
it in the isolated preview. (Promoted from audit/smoke_end_to_end.py.)
"""
import ast
import asyncio
import json

from aiohttp.test_utils import TestClient, TestServer

from app.controller import Controller
from app.ui import make_app


async def until(ws, predicate, timeout=15):
    async with asyncio.timeout(timeout):
        while True:
            item = await ws.receive_json()
            assert item.get("type") != "error", item
            if predicate(item):
                return item


async def hold(ws, keys, seconds=0.8):
    await ws.send_json({"type": "keys", "keys": keys})
    for _ in range(round(seconds / 0.1)):
        await asyncio.sleep(0.1)
        await ws.send_json({"type": "keepalive"})
    await ws.send_json({"type": "keys", "keys": []})
    await asyncio.sleep(0.55)  # let the recorder settle the segment


async def test_record_save_reopen_export_and_preview(settings):
    controller = Controller(settings)
    controller.autosave_enabled = False
    async with TestClient(TestServer(make_app(controller))) as client:
        ws = await client.ws_connect("/ws")
        try:
            response = await client.post("/api/connect", json={"mode": "sim"})
            assert (await response.json())["ok"]
            await ws.send_json({"type": "record", "on": True})
            await until(ws, lambda m: m.get("type") == "status" and m.get("recording"))
            for keys in (["w"], ["d"], ["e"]):
                await hold(ws, keys)
            await ws.send_json({"type": "record", "on": False})
            await until(ws, lambda m: m.get("type") == "status" and not m.get("recording"))

            saved = await (await client.get("/api/route_download")).text()
            route = json.loads(saved)
            assert [m["type"] for m in route["movements"]] == ["forward", "pivot_right", "attachment"], route

            assert (await (await client.post("/api/route_new", json={})).json())["ok"]
            assert (await (await client.post("/api/route_open", json={"text": saved})).json())["ok"]
            assert json.loads(await (await client.get("/api/route_download")).text()) == route

            program = await (await client.get("/api/full_program")).json()
            ast.parse(program["text"])
            preview = await (await client.post("/api/preview", json={})).json()
            assert preview["status"] == "finished" and not preview["error"], preview
        finally:
            await ws.close()
            assert (await (await client.post("/api/disconnect", json={})).json())["ok"]
