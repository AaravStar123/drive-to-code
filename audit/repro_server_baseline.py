# Python 3.11+; audit/repro_server_baseline.py; local aiohttp, inert controller.
"""Reproduce server defects from the audited commit, even after fixes are applied.

Loads only the original ui.py using git show; supplies an in-memory controller
with no motors, PID execution, file writes, Bluetooth, or external requests.
Exit 0 means all six baseline defects were reproduced, not that they are fixed.
"""
import asyncio
from contextlib import asynccontextmanager
import json
import logging
from pathlib import Path
import subprocess
import sys
import types

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from aiohttp.test_utils import TestClient, TestServer

COMMIT = "3212f9679e306aa49c028e47756f2276e54f0122"
source = subprocess.check_output(["git", "show", f"{COMMIT}:app/ui.py"], cwd=ROOT, text=True)
baseline = types.ModuleType("app._audit_baseline_ui")
baseline.__package__ = "app"
baseline.__file__ = str(ROOT / "app/ui.py")
exec(compile(source, f"{COMMIT}:app/ui.py", "exec"), baseline.__dict__)


class MemoryController:
    def __init__(self):
        self.listeners = []
        self.events = []
        self.name = "Original route"
        self.new_count = 0
        self.stop_count = 0
        self.estop = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.estopped = asyncio.Event()

    def status_dict(self):
        return {"type": "status", "estop": self.estop}

    def route_dict(self):
        return {"type": "route", "name": self.name, "movements": []}

    def settings_view(self):
        return {"audit": True}

    def publish_status(self):
        for listener in self.listeners:
            listener(self.status_dict())

    def new_route(self):
        self.new_count += 1

    def stop_now(self, reason):
        self.stop_count += 1

    def emergency_stop(self):
        self.estop = True
        self.estopped.set()

    async def start_recording(self):
        self.entered.set()
        await self.release.wait()

    async def shutdown(self):
        self.release.set()


@asynccontextmanager
async def fixture():
    controller = MemoryController()
    app = baseline.make_app(controller)
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        yield controller, app, client


async def opened(client, **kwargs):
    socket = await client.ws_connect("/ws", **kwargs)
    assert (await socket.receive_json())["type"] == "status"
    assert (await socket.receive_json())["type"] == "route"
    return socket


async def main():
    async with fixture() as (controller, app, client):
        socket = await opened(client, headers={"Origin": "https://foreign.invalid"})
        await socket.send_json({"type": "estop"})
        await asyncio.wait_for(controller.estopped.wait(), 1)
        response = await client.get("/api/settings", headers={"Host": "foreign.invalid"})
        assert response.status == 200
        await socket.close()
        print("S10-01: foreign Origin WebSocket controls accepted; foreign Host HTTP accepted")

    async with fixture() as (controller, app, client):
        for method in ("GET", "HEAD", "OPTIONS", "DELETE"):
            response = await client.request(method, "/api/route_new")
            await response.read()
            assert response.status == 200
        assert controller.new_count == 4
        print("S10-02: GET/HEAD/OPTIONS/DELETE all executed route_new")
        response = await client.post("/api/settings", data="{", headers={"Content-Type": "application/json"})
        assert response.status == 500 and response.content_type == "text/plain"
        print("S10-03: malformed JSON escaped error handling and returned text/plain 500")

    async with fixture() as (controller, app, client):
        socket = await opened(client)
        await socket.send_json({"type": "record", "on": True})
        await asyncio.wait_for(controller.entered.wait(), 1)
        await socket.send_json({"type": "estop"})
        try:
            await asyncio.wait_for(controller.estopped.wait(), .05)
        except asyncio.TimeoutError:
            pass
        else:
            raise AssertionError("Expected the baseline to delay E-stop behind recording")
        controller.release.set()
        await asyncio.wait_for(controller.estopped.wait(), 1)
        await socket.close()
        print("S10-04: E-stop was not dispatched until awaited recording preparation released")

    async with fixture() as (controller, app, client):
        owner = await opened(client)
        observer = await opened(client)
        before = controller.stop_count
        await observer.close()
        async with asyncio.timeout(1):
            while controller.stop_count == before:
                await asyncio.sleep(.005)
        assert not owner.closed
        await owner.close()
        print("S10-05: closing an idle observer issued a global robot stop")

    async with fixture() as (controller, app, client):
        gate = asyncio.Event()
        calls = 0

        class SlowSocket:
            closed = False

            async def send_str(self, payload):
                nonlocal calls
                calls += 1
                await gate.wait()

        slow = SlowSocket()
        app["sockets"].add(slow)
        before = asyncio.all_tasks()
        for index in range(200):
            controller.listeners[0]({"type": "telemetry", "sample": index})
        await asyncio.sleep(0)
        pending = asyncio.all_tasks() - before
        assert calls == 200 and len(pending) == 200
        gate.set()
        await asyncio.wait_for(asyncio.gather(*pending), 1)
        app["sockets"].remove(slow)
        print("S10-06: 200 telemetry broadcasts created 200 simultaneously blocked send tasks")
    print("6/6 baseline server findings reproduced; all local clients/tasks closed.")


if __name__ == "__main__":
    logging.getLogger("aiohttp.server").setLevel(logging.CRITICAL)
    asyncio.run(main())
