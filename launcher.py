"""Start FLL Drive Recorder: a local web app that opens in Chrome/Edge.

    python launcher.py            (or double-click scripts\\run.bat)
    python launcher.py --no-browser --port 8765
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import socket
import sys
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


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
    print(" Fix: double-click scripts\\install.bat, then start the app")
    print("      with scripts\\run.bat (not by running launcher.py directly).")
    print("=" * 60)
    raise SystemExit(1)


_use_venv_or_explain()

from aiohttp import web  # noqa: E402

from app.ui import make_app  # noqa: E402


def free_port(preferred: int) -> int:
    for port in [preferred] + list(range(preferred + 1, preferred + 20)):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit("No free port found")


async def main(args):
    app = make_app()
    runner = web.AppRunner(app)
    await runner.setup()
    port = free_port(args.port)
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    url = f"http://127.0.0.1:{port}/"
    print("=" * 60)
    print(" FLL Drive Recorder is running")
    print(f" Open {url} in Chrome or Edge")
    print(" Close with the Quit button in the app, or Ctrl+C here.")
    print("=" * 60)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        await app["quit_event"].wait()
    finally:
        await runner.cleanup()   # runs on_shutdown: stops the robot, disconnects


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--debug", action="store_true")
    a = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.debug else logging.INFO,
                        format="%(asctime)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    if sys.platform == "win32":
        # bleak needs the default Proactor loop on Windows; nothing to change.
        pass
    try:
        asyncio.run(main(a))
    except KeyboardInterrupt:
        print("Stopped.")
