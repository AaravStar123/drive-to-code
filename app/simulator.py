"""Simulator mode: runs the REAL hub/receiver.py against a physics model.

The app talks to it through the same ReceiverClient protocol as the real
hub, so the watchdog, drive commands and telemetry behave the same way.
No Bluetooth is used and no motor commands ever leave the laptop.
"""
from __future__ import annotations

import asyncio
import threading

from .robot_connection import HubError, ReceiverClient, receiver_source
from .spike_sim_runtime import RealClock, RobotPhysics, SimStop, SpikeRuntime


class SimulatedRobot(ReceiverClient):
    is_simulated = True

    def __init__(self, settings, start=(0.0, 0.0, 0.0)):
        super().__init__()
        self.settings = settings
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread: threading.Thread | None = None
        self._generation = 0
        self._closing = False
        self._lifecycle_lock = asyncio.Lock()
        self._ended = asyncio.Event()
        self.receiver_active = False
        self.on_disconnect = lambda: None
        self._new_runtime(start)
        self.hub_name = "SIMULATOR"
        self.battery = 100
        self.error = ""

    def _new_runtime(self, start):
        settings = self.settings
        sim = settings.section("simulator")
        hub = settings.section("hub")
        self.physics = RobotPhysics(
            deg_per_cm=settings.cal["DEG_PER_CM"], track_cm=sim["track_cm"],
            left_sign=sim["left_encoder_sign"], right_sign=sim["right_encoder_sign"],
            left_port="ABCDEF".index(hub["left_port"]), right_port="ABCDEF".index(hub["right_port"]),
            x=start[0], y=start[1], heading=start[2])
        self.physics.trace_every = float("inf")
        self.clock = RealClock()
        generation = self._generation
        self.runtime = SpikeRuntime(self.physics, self.clock,
                                    on_tunnel_send=lambda data: self._from_hub(data, generation))

    def _schedule(self, callback, *args):
        loop = self.loop
        if loop and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(callback, *args)
            except RuntimeError:
                pass  # the event loop can close between the check and enqueue

    def _from_hub(self, data: bytes, generation):
        self._schedule(self._feed_current, data, generation)

    def _feed_current(self, data, generation):
        if generation == self._generation and not self._closing:
            self.feed(data)

    def _worker_ended(self, generation, error):
        if generation != self._generation:
            return
        was_connected = self.connected
        self.connected = self.receiver_active = False
        self.error = error
        self._ended.set()
        if not self._closing:
            self._reset_receiver_state("simulator receiver stopped")
            if error:
                self._notify(self.on_event, f"Simulator error: {error}")
            if was_connected:
                self.on_disconnect()

    def _run(self, runtime, source, generation):
        error = ""
        try:
            runtime.run_source(source, "receiver.py")
        except SimStop:
            pass
        except BaseException as e:
            error = f"{type(e).__name__}: {e}"
        finally:
            self._schedule(self._worker_ended, generation, error)

    async def connect(self, progress=lambda m: None):
        async with self._lifecycle_lock:
            if self.thread and self.thread.is_alive():
                if self.connected:
                    return
                raise HubError("simulator receiver is still stopping")
            self.loop = asyncio.get_running_loop()
            if self.thread is not None or self.clock.stopped:
                self._generation += 1
                self._new_runtime(self.pose())
            else:
                self.clock = RealClock()
                self.runtime.clock = self.clock
            self._closing = False
            self.error = ""
            self._ended.clear()
            self._reset_receiver_state("starting simulator")
            progress("Starting simulator (no hub, no Bluetooth)...")
            waits = []
            try:
                source = receiver_source(self.settings).decode()
                self.thread = threading.Thread(target=self._run,
                                               args=(self.runtime, source, self._generation),
                                               name="sim-receiver", daemon=True)
                self.thread.start()
                waits = [asyncio.create_task(self.ready.wait()), asyncio.create_task(self._ended.wait())]
                await asyncio.wait(waits, timeout=3.0, return_when=asyncio.FIRST_COMPLETED)
                if self._ended.is_set() or not self.ready.is_set():
                    raise HubError(self.error or "simulator receiver did not report READY")
                if self.ready_error:
                    raise HubError(self.ready_error)
                hub_cfg = self.settings.section("hub")
                max_dps = self.settings.pct_to_dps(self.settings.cal["MAX_DRIVE_PCT"])
                if not await self.configure(max_dps, hub_cfg["watchdog_ms"], hub_cfg["telemetry_ms"]):
                    raise HubError("simulator receiver did not confirm its settings")
                if self._ended.is_set() or not self.thread.is_alive():
                    raise HubError(self.error or "simulator receiver stopped during startup")
                self.connected = self.receiver_active = True
                progress("Simulator running.")
            except BaseException:
                await self._close_locked(send_stop=False)
                raise
            finally:
                for wait in waits:
                    wait.cancel()
                if waits:
                    await asyncio.gather(*waits, return_exceptions=True)

    async def _send_text(self, text: str):
        if self.clock.stopped or self.thread is None or not self.thread.is_alive():
            raise RuntimeError("simulator is not running")
        guard = self._route_guard.get()
        if guard is not None:
            guard()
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
        async with self._lifecycle_lock:
            await self._close_locked()

    async def _close_locked(self, send_stop=True):
        try:
            if send_stop and self.connected and self.thread and self.thread.is_alive():
                try:
                    await self.stop(wait=True)  # same as the real robot: stop first
                except Exception:
                    pass
        finally:
            self._closing = True
            self.connected = self.receiver_active = False
            self.clock.stopped = True
            self._reset_receiver_state("simulator disconnected")
        if self.thread:
            # The known receiver cooperates via clock operations; don't block
            # the application's event loop with Thread.join during shutdown.
            deadline = asyncio.get_running_loop().time() + 1.0
            while self.thread.is_alive() and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.005)
            if self.thread.is_alive():
                raise HubError("simulator receiver did not stop")
            self.thread.join(timeout=0)
