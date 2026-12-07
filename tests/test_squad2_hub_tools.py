"""Robot Link: hub_tools CLI cleanup (BUG_REPORT B028)."""
import asyncio

import pytest

from app import hub_tools
from app.robot_connection import HubError, ProgramStopRejected


class FakeHub:
    instances = []

    def __init__(self, transport, *, fail_connect=False, stop_nack=False):
        self.closed = False
        self.uploaded = None
        self.fail_connect = fail_connect
        self.stop_nack = stop_nack
        FakeHub.instances.append(self)

    async def connect(self, battery_interval_ms=0):
        if self.fail_connect:
            raise HubError("handshake failed after transport opened")

        class Info:
            firmware, max_packet_size, max_chunk_size = "1.0.0", 20, 64
        self.info, self.hub_name = Info(), "Hub"

    async def stop_program(self, slot):
        if self.stop_nack:
            raise ProgramStopRejected()

    async def upload(self, src, slot, progress=lambda f: None):
        self.uploaded = (slot, len(src))

    async def close(self):
        self.closed = True


@pytest.fixture
def patched(monkeypatch, settings):
    FakeHub.instances.clear()
    monkeypatch.setattr(hub_tools, "Settings", lambda: settings)
    monkeypatch.setattr(hub_tools, "BleTransport", lambda address: object())

    def use(**kw):
        monkeypatch.setattr(hub_tools, "HubConnection", lambda t: FakeHub(t, **kw))
    return use


def test_b028_handshake_failure_still_closes_transport(patched):
    patched(fail_connect=True)
    with pytest.raises(HubError):
        asyncio.run(hub_tools.main(["start", "--hub", "AA:BB"]))
    assert FakeHub.instances[0].closed


def test_cli_reports_hub_errors_with_exit_code(patched, capsys):
    patched(fail_connect=True)
    assert hub_tools.cli(["start", "--hub", "AA:BB"]) == 1
    assert "handshake failed" in capsys.readouterr().err


def test_upload_tolerates_stop_nack_on_idle_hub(patched):
    patched(stop_nack=True)
    asyncio.run(hub_tools.main(["upload", "--hub", "AA:BB", "--slot", "5"]))
    hub = FakeHub.instances[0]
    assert hub.uploaded[0] == 5 and hub.closed


def test_slot_range_checked_before_connecting(patched):
    patched()
    with pytest.raises(SystemExit):
        asyncio.run(hub_tools.main(["start", "--hub", "AA:BB", "--slot", "42"]))
    assert FakeHub.instances == []
