# Python 3.10+, audit/repro_controller.py; offline macOS/Linux/Windows repro harness.
"""Assert C01-C06 are reproducible; exit 0 means bugs reproduced, not fixed.

Run: .venv/bin/python -B audit/repro_controller.py
Only in-memory fake transports and the shipped simulator are used. Each case
has a deadline, cancels controller tasks, and stops/joins its simulator workers.
"""
from __future__ import annotations

import asyncio
from contextlib import suppress
from copy import deepcopy
import json
from pathlib import Path
import sys
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import lego_protocol as L
from app.controller import Controller
from app.route_model import Movement
from app.settings import DEFAULTS, Settings
from app.simulator import SimulatedRobot
from tests.fake_hub import FakeHubTransport

CASE_TIMEOUT = 16.0
EVENT_TIMEOUT = 3.0


async def wait_until(predicate, timeout=EVENT_TIMEOUT):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"Condition not reached within {timeout} seconds")
        await asyncio.sleep(0.005)


def pose(physics):
    with physics.lock:
        return list(physics.target), physics.y


class TracedHub(FakeHubTransport):
    """Keep production framing/receiver execution; instrument only fake I/O."""

    def __init__(self, loop):
        super().__init__(loop)
        self.flow = []
        self.lines = []
        self.workers = []
        self.persist_on_close = False
        self.drop_ready = False
        self.ready_dropped = asyncio.Event()
        self.block_next_write = False
        self.write_entered = asyncio.Event()
        self.write_release = asyncio.Event()

    async def write(self, payload):
        if self.block_next_write:
            self.block_next_write = False
            self.write_entered.set()
            await asyncio.wait_for(self.write_release.wait(), EVENT_TIMEOUT)
        await super().write(payload)

    def _handle(self, message):
        if message[0] == L.PROGRAM_FLOW_REQUEST:
            action = "stop" if message[1] == L.PROGRAM_ACTION_STOP else "start"
            self.flow.append((action, message[2]))
        elif message[0] == L.TUNNEL_MESSAGE:
            self.lines.append(L.parse_tunnel(message).decode().strip())
        super()._handle(message)

    def _reply(self, payload):
        if (self.drop_ready and payload[0] == L.TUNNEL_MESSAGE
                and L.parse_tunnel(payload).startswith(b"READY ")):
            self.loop.call_soon_threadsafe(self.ready_dropped.set)
            return
        super()._reply(payload)

    def _start_program(self, source):
        super()._start_program(source)
        self.workers.append(self.running)

    async def close(self):
        if self.persist_on_close:
            # BLE close does not issue ProgramFlow STOP. The stock fake does,
            # which would incorrectly hide C03's autonomous shutdown failure.
            self.connected = False
        else:
            await super().close()


class Lab:
    """Own every background task and worker, including replaced connections."""

    async def __aenter__(self):
        self.baseline_tasks = asyncio.all_tasks()
        self.hub = TracedHub(asyncio.get_running_loop())
        self.simulators = []
        self.configure_simulator = lambda robot: None
        settings = Settings.__new__(Settings)
        settings.data = deepcopy(DEFAULTS)
        settings.path = ROOT / "audit" / "unused-repro-config.json"
        self.controller = Controller(settings)

        def tracked_simulator(settings):
            robot = SimulatedRobot(settings)
            self.simulators.append(robot)
            self.configure_simulator(robot)
            return robot

        self.patches = [
            patch("app.controller.BleTransport", lambda address: self.hub),
            patch("app.controller.SerialTransport", lambda address: self.hub),
            patch("app.controller.SimulatedRobot", tracked_simulator),
        ]
        for replacement in self.patches:
            replacement.start()
        return self

    async def connect(self, mode="real"):
        await asyncio.wait_for(
            self.controller.connect(mode, "offline-fake"), 5.0)
        assert self.controller.status == "connected", self.controller.events
        assert self.controller.robot is not None
        return self.controller

    async def cancel_owned_tasks(self):
        tasks = (asyncio.all_tasks() - self.baseline_tasks
                 - {asyncio.current_task()})
        for task in tasks:
            task.cancel()
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=2.0)
            for task in done:
                with suppress(asyncio.CancelledError):
                    task.exception()  # Consume exceptions during failed-case cleanup.
            assert not pending, f"Unfinished background tasks: {pending}"

    async def __aexit__(self, exc_type, exc, traceback):
        self.controller.loop = None
        try:
            await self.cancel_owned_tasks()  # Includes _tick_loop and _apply_drive.
            await asyncio.wait_for(self.controller.disconnect(), 3.0)
        finally:
            # Do this even if disconnect fails or no longer owns the robot.
            for worker in self.hub.workers:
                worker["clock"].stopped = True
            for robot in self.simulators:
                robot.clock.stopped = True
            threads = [worker["thread"] for worker in self.hub.workers]
            threads.extend(robot.thread for robot in self.simulators if robot.thread)
            try:
                for thread in threads:
                    thread.join(timeout=1.0)
                self.hub.connected = False
                self.hub.running = None
                await asyncio.sleep(0)  # Drain notifications from stopped workers.
                await self.cancel_owned_tasks()
                assert not any(thread.is_alive() for thread in threads), "Worker leak"
            finally:
                for replacement in reversed(self.patches):
                    replacement.stop()


def long_route(controller):
    controller.route.add(Movement("forward", distance_cm=1000, speed=25))


async def moving_program(hub):
    await wait_until(lambda: hub.running is not None
                     and any(pose(hub.running["physics"])[0]))
    return hub.running


async def c01_latched_estop():
    async with Lab() as lab:
        c = await lab.connect()
        long_route(c)
        line_count = len(lab.hub.lines)
        c.emergency_stop()
        await wait_until(lambda: any(line.startswith("S ")
                                    for line in lab.hub.lines[line_count:]))
        await asyncio.wait_for(c.run_on_robot(True), 4.0)
        worker = await moving_program(lab.hub)
        targets, _ = pose(worker["physics"])
        assert c.estop and lab.hub.flow[-1] == ("start", 18)
        assert targets == [275.0, 275.0], targets
        return {"estop": c.estop, "last_flow": lab.hub.flow[-1], "targets": targets}


async def c02_estop_during_upload():
    async with Lab() as lab:
        c = await lab.connect()
        long_route(c)
        upload_entered, upload_release, stop_done = (
            asyncio.Event(), asyncio.Event(), asyncio.Event())
        upload = c.robot.hub.upload
        stop_program = c.robot.stop_program

        async def gated_upload(*args, **kwargs):
            upload_entered.set()
            await asyncio.wait_for(upload_release.wait(), EVENT_TIMEOUT)
            return await upload(*args, **kwargs)

        async def observed_stop(slot):
            await stop_program(slot)
            stop_done.set()

        c.robot.hub.upload = gated_upload
        c.robot.stop_program = observed_stop
        run = asyncio.create_task(c.run_on_robot(True))
        await asyncio.wait_for(upload_entered.wait(), EVENT_TIMEOUT)
        c.emergency_stop()
        await asyncio.wait_for(stop_done.wait(), EVENT_TIMEOUT)
        assert lab.hub.flow[-1] == ("stop", 18)
        upload_release.set()
        await asyncio.wait_for(run, 4.0)
        worker = await moving_program(lab.hub)
        assert c.estop and lab.hub.flow[-2:] == [("stop", 18), ("start", 18)]
        return {"estop": c.estop, "flow": lab.hub.flow[-2:],
                "targets": pose(worker["physics"])[0]}


async def c03_autonomous_stop_paths():
    async with Lab() as lab:
        lab.hub.persist_on_close = True
        c = await lab.connect()
        long_route(c)
        await asyncio.wait_for(c.run_on_robot(True), 4.0)
        worker = await moving_program(lab.hub)
        physics = worker["physics"]
        original_flow = list(lab.hub.flow)
        line_count = len(lab.hub.lines)
        _, before_stop = pose(physics)
        c.stop_now("Stop (Esc).")
        await wait_until(lambda: any(line.startswith("S ")
                                    for line in lab.hub.lines[line_count:]))
        await asyncio.sleep(0.65)  # Longer than the receiver's 500 ms watchdog.
        targets, after_stop = pose(physics)
        assert any(targets) and after_stop > before_stop
        assert lab.hub.flow == original_flow

        assert c.last_cmd[0] == "idle" and not c.keys
        c.focus_lost()
        await asyncio.sleep(0.1)
        assert any(pose(physics)[0]) and lab.hub.flow == original_flow

        _, before_shutdown = pose(physics)
        await asyncio.wait_for(c.shutdown(), 3.0)
        await asyncio.sleep(0.1)
        targets, after_shutdown = pose(physics)
        assert c.status == "disconnected" and c.robot is None
        assert worker["thread"].is_alive() and any(targets)
        assert after_shutdown > before_shutdown and lab.hub.flow == original_flow
        return {"esc_extra_cm": round(after_stop - before_stop, 2),
                "focus_loss_targets": targets, "shutdown_status": c.status,
                "program_alive_after_shutdown": True, "new_program_flow": []}


async def c04_stale_manual_drive():
    async with Lab() as lab:
        c = await lab.connect()
        c._tick_task.cancel()
        with suppress(asyncio.CancelledError):
            await asyncio.wait_for(c._tick_task, 1.0)
        # Isolate input/STOP ordering; a later production tick can only correct it.
        lab.hub.lines.clear()
        lab.hub.block_next_write = True
        c.set_keys(["w", "e"])
        await asyncio.wait_for(lab.hub.write_entered.wait(), EVENT_TIMEOUT)
        c.emergency_stop()
        await asyncio.sleep(0)  # Queue STOP behind M in the production frame lock.
        lab.hub.write_release.set()
        await wait_until(lambda: len(lab.hub.lines) >= 3)
        wire = lab.hub.lines[:3]
        assert [line.split()[0] for line in wire] == ["M", "S", "D"], wire
        assert wire[2].split()[2:4] == ["275", "275"], wire
        worker = await moving_program(lab.hub)
        targets = pose(worker["physics"])[0]
        assert c.estop and c.last_cmd[0] == "forward" and any(targets)
        await asyncio.wait_for(c._apply_drive(), EVENT_TIMEOUT)
        await wait_until(lambda: pose(worker["physics"])[0] == [0.0, 0.0])
        return {"wire": wire, "estop": c.estop, "post_stop_targets": targets,
                "targets_after_next_tick": pose(worker["physics"])[0]}


async def c05_false_telemetry_recovery():
    async with Lab() as lab:
        c = await lab.connect("sim")
        robot = c.robot
        await wait_until(lambda: robot.telemetry is not None)
        old_telemetry = robot.telemetry
        feed = robot.feed
        transitions = []
        dropped = 0

        def drop_telemetry(payload):
            nonlocal dropped
            for line in payload.splitlines(keepends=True):
                if line.startswith(b"T "):
                    dropped += 1
                else:
                    feed(line)

        robot.feed = drop_telemetry
        c.listeners.append(lambda message: transitions.append(message["status"])
                           if message.get("type") == "status" else None)
        await wait_until(lambda: len(transitions) >= 2, 3.0)
        assert transitions[:2] == ["link_lost", "connected"], transitions
        assert robot.telemetry is old_telemetry and dropped > 0
        assert c.controls_enabled
        c.set_keys(["w"])
        await wait_until(lambda: any(pose(robot.physics)[0]))
        assert robot.telemetry is old_telemetry
        return {"transitions": list(transitions), "telemetry_unchanged": True,
                "dropped_telemetry": dropped, "targets": pose(robot.physics)[0]}


async def c06_superseded_connection_failure():
    async with Lab() as lab:
        c = lab.controller
        lab.hub.drop_ready = True
        first = asyncio.create_task(c.connect("real", "offline-fake"))
        await asyncio.wait_for(lab.hub.ready_dropped.wait(), EVENT_TIMEOUT)
        await lab.connect("sim")
        replacement = c.robot
        assert replacement.connected
        # Keep the production six-second READY timeout; only READY was filtered.
        await asyncio.wait_for(first, 7.0)
        assert c.status == "disconnected" and c.robot is None
        assert not replacement.connected
        return {"replacement_was_connected": True, "final_status": c.status,
                "robot": c.robot, "replacement_closed": not replacement.connected}


async def c06_late_success_after_disconnect():
    async with Lab() as lab:
        configured, release = asyncio.Event(), asyncio.Event()

        def gate_configuration(robot):
            configure = robot.configure

            async def delayed_completion(*args, **kwargs):
                result = await configure(*args, **kwargs)
                configured.set()
                await asyncio.wait_for(release.wait(), EVENT_TIMEOUT)
                return result

            robot.configure = delayed_completion

        lab.configure_simulator = gate_configuration
        c = lab.controller
        connecting = asyncio.create_task(c.connect("sim"))
        await asyncio.wait_for(configured.wait(), EVENT_TIMEOUT)
        await asyncio.wait_for(c.disconnect(), EVENT_TIMEOUT)
        release.set()
        await asyncio.wait_for(connecting, EVENT_TIMEOUT)
        assert c.status == "connected" and c.robot is None
        assert c.controls_enabled and c.mode == "none"
        return {"status": c.status, "robot": c.robot,
                "controls_enabled": c.controls_enabled, "mode": c.mode}


CASES = [
    ("C01", c01_latched_estop),
    ("C02", c02_estop_during_upload),
    ("C03", c03_autonomous_stop_paths),
    ("C04", c04_stale_manual_drive),
    ("C05", c05_false_telemetry_recovery),
    ("C06a", c06_superseded_connection_failure),
    ("C06b", c06_late_success_after_disconnect),
]


async def main():
    for name, repro in CASES:
        evidence = await asyncio.wait_for(repro(), CASE_TIMEOUT)
        print(f"REPRODUCED {name}: {json.dumps(evidence)}", flush=True)
    print("7/7 cases reproduced (C01-C06); all owned tasks and workers cleaned up.",
          flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O: this harness requires assertions.")
    asyncio.run(main())
