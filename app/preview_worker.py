"""Bounded preview execution and JSON-only IPC, using a fresh Python process.

The process boundary provides cancellation and separates interpreter state. It
is not a security sandbox: preview code still runs with the user's OS account.
No multiprocessing pickle, forked event loop, or worker thread is required.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time


MAX_SOURCE_BYTES = 1024 * 1024
MAX_REQUEST_BYTES = 2 * 1024 * 1024
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
ROOT = Path(__file__).resolve().parent.parent


class _SettingsSnapshot:
    def __init__(self, values):
        self.data = values

    @property
    def cal(self):
        return self.data["calibration"]

    def section(self, name):
        return self.data[name]


def _failure(status, message, start):
    return {"status": status, "error": str(message)[:2048], "seconds": 0.0,
            "trace": [], "final": list(start), "console": []}


def _decode_result(payload):
    """Validate the worker's bounded, finite JSON before handing it to the UI."""
    from .spike_sim_runtime import MAX_CONSOLE_CHARS, MAX_CONSOLE_LINES, MAX_TRACE_POINTS

    result = json.loads(payload)
    if not isinstance(result, dict) or result.get("status") not in ("finished", "error", "timeout", "stopped"):
        raise ValueError("invalid preview status")
    if not isinstance(result.get("error"), str) or len(result["error"]) > MAX_CONSOLE_CHARS:
        raise ValueError("invalid preview error")

    def finite(value):
        try:
            return type(value) in (int, float) and math.isfinite(value)
        except OverflowError:
            return False

    if not finite(result.get("seconds")) or result["seconds"] < 0:
        raise ValueError("invalid preview duration")
    final, trace, console = result.get("final"), result.get("trace"), result.get("console")
    if not isinstance(final, list) or len(final) != 3 or not all(map(finite, final)):
        raise ValueError("invalid preview final pose")
    if not isinstance(trace, list) or len(trace) > MAX_TRACE_POINTS:
        raise ValueError("invalid preview trace")
    previous = -1.0
    for point in trace:
        if not isinstance(point, list) or len(point) != 4 or not all(map(finite, point)) or point[0] < previous:
            raise ValueError("invalid preview trace point")
        previous = point[0]
    if not isinstance(console, list) or len(console) > MAX_CONSOLE_LINES or any(
            not isinstance(line, str) or len(line) > MAX_CONSOLE_CHARS for line in console):
        raise ValueError("invalid preview console")
    return {key: result[key] for key in ("status", "error", "seconds", "trace", "final", "console")}


async def _reap(process):
    """Kill first, then drain/reap with a finite cleanup budget."""
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    if process.stdin:
        process.stdin.close()

    async def drain():
        if process.stdout:
            while await process.stdout.read(65536):
                pass
        await process.wait()

    try:
        await asyncio.wait_for(drain(), timeout=1.0)
    except (asyncio.TimeoutError, ConnectionError):
        # Closing pipe transports also releases a paused StreamReader after an
        # oversized response. The OS child watcher still reaps the killed child.
        transport = getattr(process, "_transport", None)
        if transport is not None:
            transport.close()


async def simulate_program_isolated(source, settings, start=(0.0, 0.0, 0.0), wall_timeout=10):
    """Return the synchronous simulator result shape from a bounded worker.

    Timeout includes launch, execution and JSON exchange. Task cancellation is
    propagated after child cleanup. Settings are snapshotted before launch so
    changes in the UI cannot alter an in-flight preview. Windows uses a hidden
    console-less child; macOS/Linux launch an independent interpreter as well.
    """
    started = time.monotonic()
    start = tuple(float(value) for value in start)
    if len(start) != 3 or not all(math.isfinite(value) for value in start):
        raise ValueError("preview start must be three finite coordinates")
    wall_timeout = float(wall_timeout)
    if not math.isfinite(wall_timeout) or wall_timeout <= 0:
        raise ValueError("wall_timeout must be positive and finite")
    if not isinstance(source, str):
        raise TypeError("preview source must be text")
    if len(source) > MAX_SOURCE_BYTES or len(source.encode("utf8")) > MAX_SOURCE_BYTES:
        return _failure("error", "Preview source exceeds the 1 MiB limit", start)
    try:
        request = json.dumps({"source": source, "settings": settings.to_dict(), "start": start},
                             ensure_ascii=True, allow_nan=False).encode("utf8")
    except (ValueError, TypeError) as exc:
        return _failure("error", f"Invalid preview settings: {exc}", start)
    if len(request) > MAX_REQUEST_BYTES:
        return _failure("error", "Preview request exceeds the 2 MiB limit", start)

    process = None

    async def exchange():
        nonlocal process
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-B", "-m", "app.preview_worker", cwd=str(ROOT),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=65536, **options)
        process.stdin.write(request)
        await process.stdin.drain()
        process.stdin.close()
        payload = bytearray()
        while True:
            chunk = await process.stdout.read(min(65536, MAX_RESPONSE_BYTES + 1 - len(payload)))
            if not chunk:
                break
            payload.extend(chunk)
            if len(payload) > MAX_RESPONSE_BYTES:
                raise ValueError("Preview response exceeds the 2 MiB limit")
        await process.wait()
        if process.returncode:
            raise ValueError(f"Preview worker exited with code {process.returncode}")
        return _decode_result(payload)

    try:
        result = await asyncio.wait_for(exchange(), timeout=wall_timeout)
    except asyncio.TimeoutError:
        result = _failure("timeout", f"Preview exceeded {wall_timeout:g} wall-clock seconds", start)
    except (OSError, ValueError, TypeError, ConnectionError) as exc:
        result = _failure("error", f"Preview worker: {exc}", start)
    finally:
        if process is not None:
            cleanup = asyncio.create_task(_reap(process))
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                # A second cancellation must not abandon an already-started
                # reap; it remains bounded and the child has already been killed.
                await asyncio.shield(cleanup)
                raise
    result["wall_seconds"] = round(time.monotonic() - started, 3)
    return result


def main():
    """Child entry point: one bounded request, one bounded JSON response."""
    from .spike_sim_runtime import simulate_program

    start = (0.0, 0.0, 0.0)
    try:
        raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            raise ValueError("preview request is too large")
        request = json.loads(raw)
        source = request["source"]
        if not isinstance(source, str) or len(source.encode("utf8")) > MAX_SOURCE_BYTES:
            raise ValueError("invalid preview source")
        start = tuple(float(value) for value in request["start"])
        if len(start) != 3 or not all(math.isfinite(value) for value in start):
            start = (0.0, 0.0, 0.0)
            raise ValueError("invalid preview starting pose")
        result = simulate_program(source, _SettingsSnapshot(request["settings"]), start)
        payload = json.dumps(result, ensure_ascii=True, allow_nan=False).encode("utf8")
        if len(payload) > MAX_RESPONSE_BYTES:
            raise ValueError("preview response is too large")
    except BaseException as exc:
        payload = json.dumps(_failure("error", f"{type(exc).__name__}: {exc}", start)).encode("utf8")
    sys.stdout.buffer.write(payload)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
