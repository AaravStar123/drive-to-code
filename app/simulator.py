"""Simulator mode: runs the REAL hub/receiver.py against a physics model.

The app talks to it through the same ReceiverClient protocol as the real
hub, so the watchdog, drive commands and telemetry behave the same way.
No Bluetooth is used and no motor commands ever leave the laptop.
"""
from __future__ import annotations

import asyncio
import threading

from .robot_connection import ReceiverClient, receiver_source
from .spike_sim_runtime import RealClock, RobotPhysics, SimStop, SpikeRuntime


class SimulatedRobot(ReceiverClient):
    is_simulated = True

    def __init__(self, settings, start=(0.0, 0.0, 0.0)):
        super().__init__()
        self.settings = settings
        sim = settings.section("simulator")
        self.physics = RobotPhysics(
            deg_per_cm=settings.cal["DEG_PER_CM"], track_cm=sim["track_cm"],
            left_sign=sim["left_encoder_sign"], right_sign=sim["right_encoder_sign"],
            x=start[0], y=start[1], heading=start[2])
        self.physics.trace_every = 1e9  # no trace needed in live mode
        self.clock = RealClock()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.runtime = SpikeRuntime(self.physics, self.clock, on_tunnel_send=self._from_hub)
        self.thread: threading.Thread | None = None
        self.hub_name = "SIMULATOR"
        self.battery = 100
        self.error = ""

    def _from_hub(self, data: bytes):
        if self.loop and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.feed, data)

    def _run(self):
        try:
            self.runtime.run_source(receiver_source(self.settings).decode(), "receiver.py")
        except SimStop:
            pass
        except Exception as e:  # pragma: no cover - shown in UI
            self.error = f"{type(e).__name__}: {e}"
            if self.loop:
                self.loop.call_soon_threadsafe(self.on_event, f"Simulator error: {self.error}")

    async def connect(self, progress=lambda m: None):
        self.loop = asyncio.get_running_loop()
        progress("Starting simulator (no hub, no Bluetooth)...")
        self.thread = threading.Thread(target=self._run, name="sim-receiver", daemon=True)
        self.thread.start()
        await asyncio.wait_for(self.ready.wait(), 3.0)
        self.connected = True
        hub_cfg = self.settings.section("hub")
        max_dps = self.settings.pct_to_dps(self.settings.cal["MAX_DRIVE_PCT"])
        await self.configure(max_dps, hub_cfg["watchdog_ms"], hub_cfg["telemetry_ms"])
        progress("Simulator running.")

    async def _send_text(self, text: str):
        if self.thread is None or not self.thread.is_alive():
            raise RuntimeError("simulator is not running")
        self.runtime.tunnel.deliver(text.encode("ascii"))

    def pose(self):
        p = self.physics
        with p.lock:
            return p.x, p.y, p.heading

    def teleport(self, x, y, heading):
        p = self.physics
        with p.lock:
            p.x, p.y, p.heading = x, y, heading

    async def close(self):
        if self.connected and self.thread and self.thread.is_alive():
            try:
                await self.stop(wait=True)      # same as the real robot: stop first
            except Exception:
                pass
        self.connected = False
        self.clock.stopped = True
        if self.thread:
            self.thread.join(timeout=1.0)
