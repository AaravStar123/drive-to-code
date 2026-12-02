# Python 3.14; audit/smoke_end_to_end.py; macOS; offline HTTP/WebSocket simulation.
"""Run with .venv/bin/python audit/smoke_end_to_end.py from the repository root."""
import ast
import asyncio
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from aiohttp.test_utils import TestClient, TestServer
from app.controller import Controller
from app.settings import Settings
from app.ui import make_app


async def until(ws, predicate):
    async with asyncio.timeout(10):
        while True:
            item = await ws.receive_json()
            assert item.get("type") != "error", item
            if predicate(item):
                return item


async def main():
    with tempfile.TemporaryDirectory(prefix="drive-audit-") as directory:
        settings = Settings(Path(directory) / "config.json")
        settings.data["pid_file"] = str(ROOT / "hub/robot_pid.py")
        ctl = Controller(settings)
        async with TestClient(TestServer(make_app(ctl))) as client:
            ws = await client.ws_connect("/ws")
            response = await client.post("/api/connect", json={"mode": "sim"})
            assert (await response.json())["ok"]
            await ws.send_json({"type": "record", "on": True})
            await until(ws, lambda m: m.get("type") == "status" and m.get("recording"))
            for keys in (["w"], ["d"], ["e"]):
                await ws.send_json({"type": "keys", "keys": keys})
                for _ in range(8):
                    await asyncio.sleep(0.1)
                    await ws.send_json({"type": "keepalive"})
                await ws.send_json({"type": "keys", "keys": []})
                await asyncio.sleep(0.55)
            await ws.send_json({"type": "record", "on": False})
            await until(ws, lambda m: m.get("type") == "status" and not m.get("recording"))
            response = await client.get("/api/route_download")
            saved = await response.text()
            route = json.loads(saved)
            kinds = [m["type"] for m in route["movements"]]
            assert kinds == ["forward", "pivot_right", "attachment"], route
            print(json.dumps({"check": "record_drive_turn_attachment", "types": kinds}))

            response = await client.post("/api/route_new", json={})
            assert (await response.json())["ok"]
            response = await client.post("/api/route_open", json={"text": saved})
            assert (await response.json())["ok"]
            response = await client.get("/api/route_download")
            assert json.loads(await response.text()) == route
            print(json.dumps({"check": "save_clear_reopen_roundtrip", "equal": True}))

            response = await client.get("/api/full_program")
            ast.parse((await response.json())["text"])
            response = await client.post("/api/preview", json={})
            preview = await response.json()
            print(json.dumps({"check": "preview_recorded_route", "status": preview.get("status"),
                              "error": preview.get("error"), "seconds": preview.get("seconds")}))
            assert preview["status"] == "finished" and not preview["error"], preview
            await ws.close()
            response = await client.post("/api/disconnect", json={})
            assert (await response.json())["ok"]


if __name__ == "__main__":
    asyncio.run(main())
