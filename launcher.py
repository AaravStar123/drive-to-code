"""Start FLL Drive Recorder: a local web app that opens in Chrome/Edge.

    python launcher.py            (or double-click scripts\\run.bat)
    python launcher.py --no-browser --port 8765
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import socket
import sys
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
MAC_RUN = None


def _prepare_mac_host():
    if sys.platform != "darwin" or os.environ.get("DRIVE_RECORDER_MAC_HOST") != "1":
        return None
    from scripts.macos_launcher import HostRun
    run = HostRun(ROOT, os.environ.get("DRIVE_RECORDER_RUN_TOKEN", ""))
    if not run.register():
        raise SystemExit(130)
    return run


if __name__ == "__main__":
    # Publish ownership/check cancellation before importing the app or its dependencies.
    MAC_RUN = _prepare_mac_host()


def _use_venv_or_explain():
    """If the packages are missing here but .venv exists, restart with .venv's Python."""
    try:
        import aiohttp  # noqa: F401
        import bleak  # noqa: F401
        return
    except ModuleNotFoundError as e:
        missing = e.name
    venv_py = ROOT / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if venv_py.exists() and Path(sys.prefix).resolve() != (ROOT / ".venv").resolve():
        import subprocess
        print(f"Using the app's own Python environment: {venv_py}")
        raise SystemExit(subprocess.call([str(venv_py), str(ROOT / "launcher.py"), *sys.argv[1:]]))
    print("=" * 60)
    print(f" Missing Python package: {missing}")
    print(" The app's packages are not installed for this Python:")
    print(f"   {sys.executable}")
    if sys.platform == "win32":
        print(" Fix: run scripts\\install.bat, then scripts\\run.bat.")
    elif sys.platform == "darwin":
        print(" Fix: open scripts/Install.command, then scripts/Launch.command.")
    else:
        print(" Fix: run ./scripts/install.sh, then ./scripts/run.sh.")
    print("=" * 60)
    raise SystemExit(1)


_use_venv_or_explain()

from aiohttp import web  # noqa: E402

from app.ui import QUIT_EVENT_KEY, make_app  # noqa: E402


def free_port(preferred: int) -> int:
    if not 1 <= preferred <= 65535:
        raise ValueError("Port must be between 1 and 65535")
    for port in range(preferred, min(preferred + 20, 65536)):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit("No free port found")


async def main(args):
    if MAC_RUN is not None and MAC_RUN.cancelled():
        return
    app = make_app()
    runner = web.AppRunner(app)
    token = os.environ.get("DRIVE_RECORDER_RUN_TOKEN", "")
    ready = ROOT / ".venv" / f"run-{token}.json" if len(token) == 32 and all(c in "0123456789abcdef" for c in token) else None
    watcher = None
    try:
        if MAC_RUN is not None:
            watcher = asyncio.create_task(_watch_mac_cancellation(MAC_RUN, asyncio.current_task()))
        await runner.setup()
        if MAC_RUN is not None and MAC_RUN.cancelled():
            return
        port = free_port(args.port)
        site = web.TCPSite(runner, "127.0.0.1", port)
        await site.start()
        if MAC_RUN is not None and MAC_RUN.cancelled():
            return
        url = f"http://127.0.0.1:{port}/"
        if ready is not None:
            from scripts.macos_launcher import write_json_atomic
            write_json_atomic(ready, {"pid": os.getpid(), "url": url})
        print("=" * 60)
        print(f" FLL Drive Recorder is running on {sys.platform}")
        print(f" Open {url} in Chrome or Edge")
        print(" Close with the Quit button in the app, or Ctrl+C here.")
        print("=" * 60)
        if not args.no_browser:
            webbrowser.open(url)
        await app[QUIT_EVENT_KEY].wait()
    finally:
        try:
            if watcher is not None:
                watcher.cancel()
            try:
                await _cleanup_runner(runner)   # runs on_shutdown: stops the robot, disconnects
            finally:
                if watcher is not None:
                    await asyncio.gather(watcher, return_exceptions=True)
        finally:
            if ready is not None:
                ready.unlink(missing_ok=True)


async def _watch_mac_cancellation(run, main_task):
    while not run.cancelled():
        await asyncio.sleep(0.1)
    main_task.cancel()


async def _cleanup_runner(runner):
    # Marker cancellation and the parent's SIGINT may arrive together. Let the
    # same shutdown finish; the parent enforces the hard deadline independently.
    cleanup = asyncio.create_task(runner.cleanup())
    interrupted = False
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            interrupted = True
    await cleanup
    if interrupted:
        raise asyncio.CancelledError


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--debug", action="store_true")
    a = parser.parse_args()
    if not 1 <= a.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if sys.version_info < (3, 11):  # noqa: UP036 -- explain unsupported interpreters at the entrypoint
        parser.error("Python 3.11 or newer is required")
    if sys.platform == "darwin" and os.environ.get("DRIVE_RECORDER_MAC_HOST") != "1":
        from scripts.macos_launcher import launch
        raise SystemExit(launch(sys.argv[1:]))
    logging.basicConfig(level=logging.DEBUG if a.debug else logging.INFO,
                        format="%(asctime)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    if sys.platform == "win32":
        # bleak needs the default Proactor loop on Windows; nothing to change.
        pass
    try:
        asyncio.run(main(a))
    except KeyboardInterrupt:
        print("Stopped.")
