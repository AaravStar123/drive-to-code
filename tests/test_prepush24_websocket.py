# Python 3.11+; tests/test_prepush24_websocket.py; bounded offline WebSocket review.
import asyncio
from unittest.mock import Mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from app.controller import Controller
from app.ui import SERVER_STATE_KEY, make_app


class LauncherTestServer(TestServer):
    async def _make_runner(self, **kwargs):
        # TestServer forces cancellation on disconnect; launcher.AppRunner does not.
        kwargs["handler_cancellation"] = False
        return await super()._make_runner(**kwargs)


async def wait_until(predicate, seconds=1):
    async with asyncio.timeout(seconds):
        while not predicate():
            await asyncio.sleep(0)


async def open_socket(client):
    socket = await client.ws_connect("/ws")
    assert (await socket.receive_json())["type"] == "status"
    assert (await socket.receive_json())["type"] == "route"
    return socket


async def test_prepush24_owner_rejection_observer_close_and_handoff(settings):
    async with asyncio.timeout(8):
        controller = Controller(settings)
        controller.autosave_enabled = False
        for method in ("set_keys", "set_actions", "keepalive", "focus_lost", "stop_now"):
            setattr(controller, method, Mock())
        async with TestClient(LauncherTestServer(make_app(controller))) as client:
            state = client.server.app[SERVER_STATE_KEY]
            owner = await open_socket(client)
            original_driver = state.driver
            observer = await open_socket(client)
            await owner.send_json({"type": "keys", "keys": ["w"]})
            await wait_until(lambda: controller.set_keys.called)
            controller.set_keys.assert_called_once_with(["w"])

            for command in ({"type": "keys", "keys": []},
                            {"type": "actions", "actions": []},
                            {"type": "keepalive"}, {"type": "focus_lost"}):
                await observer.send_json(command)
            for command in ({"type": "keys", "keys": ["s"]},
                            {"type": "actions", "actions": ["drive_reverse"]}):
                await observer.send_json(command)
                error = await observer.receive_json()
                assert error["type"] == "error" and "other control window" in error["text"]
            controller.set_keys.assert_called_once_with(["w"])
            controller.set_actions.assert_not_called()
            controller.keepalive.assert_not_called()
            controller.focus_lost.assert_not_called()

            await observer.close()
            await wait_until(lambda: len(state.outboxes) == 1)
            assert state.driver is original_driver and len(state.sockets) == 1
            controller.stop_now.assert_not_called()
            replacement = await open_socket(client)
            await owner.close()
            await wait_until(lambda: len(state.outboxes) == 1)
            assert state.driver is None
            controller.stop_now.assert_called_once_with("Control window disconnected: robot stopped.")
            await replacement.send_json({"type": "actions", "actions": ["drive_forward"]})
            await wait_until(lambda: controller.set_actions.called)
            controller.set_actions.assert_called_once_with(["drive_forward"])
            assert state.driver is not original_driver and state.driver in state.sockets
            await replacement.close()
            await wait_until(lambda: not state.outboxes)
            assert not state.sockets and state.driver is None and not state.record_tasks


async def test_prepush24_bounded_bursts_and_stalled_observer_cleanup(settings, monkeypatch):
    async with asyncio.timeout(8):
        controller = Controller(settings)
        controller.autosave_enabled = False
        controller.stop_now = Mock()
        async with TestClient(LauncherTestServer(make_app(controller))) as client:
            state = client.server.app[SERVER_STATE_KEY]
            owner = await open_socket(client)
            owner_server = state.driver
            observer = await open_socket(client)
            observer_server = next(socket for socket in state.sockets if socket is not owner_server)
            entered, cancelled = asyncio.Event(), asyncio.Event()
            original_send = web.WebSocketResponse.send_str

            async def blocked_send(socket, payload, *args, **kwargs):
                if socket is observer_server:
                    entered.set()
                    try:
                        await asyncio.Event().wait()
                    finally:
                        cancelled.set()
                return await original_send(socket, payload, *args, **kwargs)

            monkeypatch.setattr(web.WebSocketResponse, "send_str", blocked_send)
            controller.emit({"type": "status", "probe": "start"})
            await entered.wait()
            for index in range(1000):
                controller.emit({"type": "telemetry", "probe": index})
            for index in range(65):
                controller.emit({"type": "status", "probe": index})
            assert all(queue.maxsize == 32 and queue.qsize() == 32 for queue in state.outboxes.values())
            assert not state.slow_sockets
            async with asyncio.timeout(1):
                while (await owner.receive_json()).get("probe") != 64:
                    pass
            await wait_until(lambda: observer_server not in state.outboxes, seconds=4)
            assert cancelled.is_set() and observer_server not in state.sockets
            assert state.driver is owner_server and not owner.closed
            controller.stop_now.assert_not_called()
            await observer.close()
            await owner.close()
            await wait_until(lambda: not state.outboxes)
