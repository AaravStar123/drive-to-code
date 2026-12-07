"""Start FLL Drive Recorder: a local web app that opens in Chrome/Edge.

    python launcher.py                 start the app and open the browser
    python launcher.py --check         check this computer's setup without starting
    python launcher.py --reset-config  move a broken config.json aside and use defaults
    python launcher.py --no-browser --port 8765
"""
from __future__ import annotations

import sys

if sys.version_info < (3, 11):  # noqa: UP036 -- explain unsupported interpreters before any import
    print("FLL Drive Recorder needs Python 3.11 or newer; this is Python "
          f"{sys.version.split()[0]} at {sys.executable}.")
    print("Install Python 3.11+ from https://www.python.org/downloads/ and run the installer again.")
    raise SystemExit(1)

import argparse  # noqa: E402
import asyncio  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
import os  # noqa: E402
import time  # noqa: E402
import webbrowser  # noqa: E402
from pathlib import Path  # noqa: E402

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


def candidate_ports(preferred: int, search: int = 20) -> list[int]:
    """The preferred port, then the next few; 0 asks the OS for any free port."""
    if preferred == 0:
        return [0]
    if not 1 <= preferred <= 65535:
        raise ValueError("Port must be between 0 and 65535")
    return list(range(preferred, min(preferred + search, 65536)))


def running_copy_url(port: int, timeout: float = 1.0, app_id: str = "fll-drive-recorder") -> str | None:
    """URL of an FLL Drive Recorder already serving on this port, else None."""
    import urllib.request

    url = f"http://127.0.0.1:{port}/"
    try:
        with urllib.request.urlopen(url + "api/health", timeout=timeout) as response:  # noqa: S310 - fixed loopback URL
            payload = json.loads(response.read(4096).decode("utf8"))
    except (OSError, ValueError):
        return None
    return url if isinstance(payload, dict) and payload.get("app") == app_id else None


def bound_port(runner, requested: int) -> int:
    """Actual listening port; differs from the request only for port 0."""
    if requested:
        return requested
    for address in getattr(runner, "addresses", ()):
        if isinstance(address, tuple) and len(address) >= 2:
            return int(address[1])
    raise RuntimeError("Could not determine the listening port")


def settings_help(error) -> str:
    """A plain explanation of an unreadable config.json and how to recover."""
    path = Path(getattr(error, "path", ROOT / "config.json"))
    problem = getattr(error, "problem", str(error))
    backup = path.with_suffix(".json.bak")
    lines = [
        "=" * 60,
        " FLL Drive Recorder could not start: the settings file is invalid.",
        f"   File:    {path}",
        f"   Problem: {problem}",
        "",
        " Fix one of these ways, then start the app again:",
        "   1. Correct the value named above in a text editor.",
    ]
    if backup.exists():
        lines.append(f"   2. Restore the last good copy: replace it with {backup.name}")
    option = "--reset-config" if path == ROOT / "config.json" else f'--reset-config --config "{path}"'
    lines.append(f"   {'3' if backup.exists() else '2'}. Start fresh with defaults (your file is kept as a copy):")
    if sys.platform == "win32":
        lines.append(f"        scripts\\run.bat {option}")
    else:
        lines.append(f"        ./scripts/run.sh {option}")
    lines.append("=" * 60)
    return "\n".join(lines)


def reset_config(path):
    """Move an existing config aside (never delete it) and write defaults."""
    from app.settings import Settings

    moved = None
    if path.exists():
        moved = path.with_name(f"{path.stem}.broken-{time.strftime('%Y%m%d-%H%M%S')}{path.suffix}")
        path.replace(moved)
    Settings(path).save()
    return moved


def run_checks(args) -> int:
    """Offline readiness check for a new install; never touches a robot."""
    import importlib.metadata
    import platform
    import socket

    failures = 0

    def report(ok, label, detail=""):
        nonlocal failures
        status = {True: "OK  ", False: "FAIL", None: "WARN"}[ok]
        failures += ok is False
        print(f" [{status}] {label}" + (f": {detail}" if detail else ""))

    print(f"FLL Drive Recorder setup check ({platform.system()} {platform.machine()})")
    report(sys.version_info >= (3, 11), "Python", f"{sys.version.split()[0]} at {sys.executable}")
    in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    report(True if in_venv else None, "Private environment",
           sys.prefix if in_venv else "not using .venv; run the installer for an isolated setup")
    pins = {}
    for line in (ROOT / "requirements.txt").read_text(encoding="utf8").splitlines():
        name, _, version = line.split("#")[0].strip().partition("==")
        if name:
            pins[name] = version
    for name, wanted in pins.items():
        try:
            installed = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            report(False, f"Package {name}", "missing; run the installer again")
            continue
        report(True if not wanted or installed == wanted else None, f"Package {name}",
               installed if not wanted or installed == wanted else f"{installed} (tested with {wanted})")
    from app.settings import Settings, SettingsError

    config = Path(args.config) if getattr(args, "config", None) else ROOT / "config.json"
    try:
        Settings(config)
        report(True, "Settings", str(config) if config.exists() else "defaults (no config.json yet)")
    except SettingsError as exc:
        report(False, "Settings", f"{exc.problem}. Fix it, or start over with --reset-config")
    missing = [name for name in ("index.html", "app.js", "setup.js")
               if not (ROOT / "app" / "web" / name).is_file()]
    report(not missing, "Web page files", "missing " + ", ".join(missing) if missing else "present")
    for folder in ("routes", "exports"):
        target = ROOT / folder
        try:
            target.mkdir(exist_ok=True)
            probe = target / f".write-check-{os.getpid()}"
            probe.write_text("ok", encoding="utf8")
            probe.unlink()
            report(True, f"Can save to {folder}/")
        except OSError as exc:
            report(False, f"Can save to {folder}/", str(exc))
    try:
        import bleak  # noqa: F401
        report(True, "Bluetooth library", "bleak imported (a hub scan happens only in the app)")
    except Exception as exc:  # noqa: BLE001 - any backend import failure is reported
        report(False, "Bluetooth library", str(exc))
    port = args.port or 8765
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
            report(True, f"Port {port}", "free")
        except OSError:
            existing = running_copy_url(port)
            report(True if existing else None, f"Port {port}",
                   f"FLL Drive Recorder is already running at {existing}" if existing
                   else "in use by another program; the app will pick the next free port")
    print("All checks passed." if not failures else f"{failures} check(s) failed. See the fixes above.")
    return 1 if failures else 0


async def main(args):
    if MAC_RUN is not None and MAC_RUN.cancelled():
        return
    from app.settings import SettingsError

    try:
        config = getattr(args, "config", None)
        if config:
            from app.controller import Controller
            from app.settings import Settings
            app = make_app(Controller(Settings(Path(config))))
        else:
            app = make_app()
    except SettingsError as exc:
        print(settings_help(exc))
        raise SystemExit(2) from None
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
        port = None
        busy = []
        # Bind directly instead of probing first, so no other program can take
        # the port between a check and the real listen.
        for candidate in candidate_ports(args.port):
            site = web.TCPSite(runner, "127.0.0.1", candidate)
            try:
                await site.start()
            except OSError:
                existing = await asyncio.to_thread(running_copy_url, candidate)
                if existing:
                    print(f"FLL Drive Recorder is already running at {existing}")
                    print("Using that window. Quit it first to start a fresh copy.")
                    if not args.no_browser:
                        webbrowser.open(existing)
                    return
                busy.append(candidate)
                continue
            port = bound_port(runner, candidate)
            break
        if port is None:
            raise SystemExit(f"Ports {busy[0]}-{busy[-1]} are all in use. Close other programs "
                             "or choose one with --port 9000.")
        if MAC_RUN is not None and MAC_RUN.cancelled():
            return
        url = f"http://127.0.0.1:{port}/"
        if ready is not None:
            from scripts.macos_launcher import write_json_atomic
            write_json_atomic(ready, {"pid": os.getpid(), "url": url})
        print("=" * 60)
        print(f" FLL Drive Recorder is running on {sys.platform}")
        if busy:
            print(f" Port {args.port} was busy, so this copy uses port {port}.")
        print(f" Open {url} in Chrome or Edge")
        print(" Close with the Quit button in the app, or Ctrl+C here.")
        print("=" * 60, flush=True)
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


def build_parser():
    parser = argparse.ArgumentParser(description="FLL Drive Recorder: drive a SPIKE Prime robot, get Python.")
    parser.add_argument("--port", type=int, default=8765,
                        help="local port (default 8765; the next free one is used if busy; 0 = any)")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    parser.add_argument("--debug", action="store_true", help="verbose logging")
    parser.add_argument("--check", action="store_true", help="check this computer's setup and exit")
    parser.add_argument("--reset-config", action="store_true",
                        help="move config.json aside (kept as a copy) and start over with defaults")
    parser.add_argument("--config", metavar="PATH", help="use another settings file, e.g. one per robot")
    parser.add_argument("--direct", action="store_true",
                        help="macOS: run in this Python instead of the Bluetooth-enabled app host "
                             "(for scripts and CI; Bluetooth may be refused)")
    return parser


if __name__ == "__main__":
    parser = build_parser()
    a = parser.parse_args()
    if not 0 <= a.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    if a.check:
        raise SystemExit(run_checks(a))
    if a.reset_config:
        target = Path(a.config) if a.config else ROOT / "config.json"
        moved = reset_config(target)
        print(f"Saved your previous settings as {moved}" if moved else "There was no settings file.")
        print(f"Wrote default settings to {target}. Start the app again to use them.")
        raise SystemExit(0)
    if sys.platform == "darwin" and os.environ.get("DRIVE_RECORDER_MAC_HOST") != "1" and not a.direct:
        from scripts.macos_launcher import launch
        raise SystemExit(launch(sys.argv[1:]))
    logging.basicConfig(level=logging.DEBUG if a.debug else logging.INFO,
                        format="%(asctime)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    try:
        asyncio.run(main(a))
    except KeyboardInterrupt:
        print("Stopped.")
