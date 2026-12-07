# Python 3.11+; scripts/macos_launcher.py; macOS; private Bluetooth-aware host.
"""Give the app its own Bluetooth usage description without editing system Python.

Framework Python can be killed by macOS TCC when its generic Python.app has no
Bluetooth usage description. Copy its small executable into a project-local
app bundle; keep using the same framework and this project's venv packages.
"""
from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import sysconfig
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / ".venv" / "FLL Drive Recorder.app"
PURPOSE = "FLL Drive Recorder uses Bluetooth to find and control your LEGO SPIKE Prime hub."
STARTUP_CANCEL_TIMEOUT = 5.0
GRACEFUL_TIMEOUT = 5.0
TERMINATE_TIMEOUT = 2.0
POLL_INTERVAL = 0.05


def valid_run_token(token):
    return isinstance(token, str) and len(token) == 32 and all(c in "0123456789abcdef" for c in token)


def write_json_atomic(path, value):
    """Publish complete records with private permissions, including on interruption."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent,
                                         prefix=path.name + ".", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _current_audit_token():
    library = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    task = ctypes.c_uint32.in_dll(library, "mach_task_self_").value
    audit = (ctypes.c_uint32 * 8)()
    count = ctypes.c_uint32(8)
    task_info = library.task_info
    task_info.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.POINTER(ctypes.c_uint32),
                          ctypes.POINTER(ctypes.c_uint32)]
    task_info.restype = ctypes.c_int
    if task_info(task, 15, audit, ctypes.byref(count)) or count.value != 8:  # TASK_AUDIT_TOKEN
        raise RuntimeError("Could not identify the macOS host process")
    return list(audit)


class HostRun:
    """Per-launch identity; the public readyfile remains {pid, url}."""

    def __init__(self, root, token):
        if not valid_run_token(token):
            raise ValueError("Invalid macOS launch token")
        self.token = token
        self.ready = root / ".venv" / f"run-{token}.json"
        self.owner = self.ready.with_suffix(".owner.json")
        self.cancel = self.ready.with_suffix(".cancel.json")

    def cancel_startup(self):
        write_json_atomic(self.cancel, {"token": self.token})

    def cancelled(self):
        try:
            return json.loads(self.cancel.read_text(encoding="utf8")) == {"token": self.token}
        except FileNotFoundError:
            return False

    def register(self):
        if self.cancelled():
            return False
        write_json_atomic(self.owner, {"token": self.token, "pid": os.getpid(),
                                       "audit": _current_audit_token()})
        return not self.cancelled()

    def read_owner(self, waiter_pid):
        try:
            owner = json.loads(self.owner.read_text(encoding="utf8"))
        except (OSError, ValueError):
            return None
        if not isinstance(owner, dict) or owner.get("token") != self.token:
            return None
        pid, audit = owner.get("pid"), owner.get("audit")
        if (type(pid) is not int or not 1 < pid <= 0x7fffffff
                or pid in (os.getpid(), waiter_pid)
                or not isinstance(audit, list) or len(audit) != 8
                or any(type(word) is not int or not 0 <= word <= 0xffffffff for word in audit)
                or audit[5] != pid or audit[1] != os.geteuid() or audit[7] == 0):
            return None
        return owner

    def cleanup(self):
        for path in (self.ready, self.owner, self.cancel):
            path.unlink(missing_ok=True)


class _ProcessControl:
    """Signal a process generation, never a PID that could have been recycled."""

    def __init__(self, binary):
        self.binary = str(binary.resolve())
        library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        self._path = library.proc_pidpath_audittoken
        self._path.argtypes = [ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p, ctypes.c_uint32]
        self._path.restype = ctypes.c_int
        self._signal = library.proc_signal_with_audittoken
        self._signal.argtypes = [ctypes.POINTER(ctypes.c_uint32), ctypes.c_int]
        self._signal.restype = ctypes.c_int

    def alive(self, owner):
        audit = (ctypes.c_uint32 * 8)(*owner["audit"])
        path = ctypes.create_string_buffer(4096)
        if not self._path(audit, path, len(path)):
            error = ctypes.get_errno()
            if error == errno.ESRCH:
                return False
            raise OSError(error, "Could not verify the macOS host executable")
        if os.fsdecode(path.value) != self.binary:
            raise RuntimeError("macOS launch identity belongs to a different executable")
        return True

    def send(self, owner, signum):
        if not self.alive(owner):
            return False
        audit = (ctypes.c_uint32 * 8)(*owner["audit"])
        # libproc returns errno directly; the kernel checks PID + pidversion atomically.
        error = self._signal(audit, signum)
        if error == errno.ESRCH:
            return False
        if error:
            raise OSError(error, "Could not signal the owned macOS host")
        return True


def _wait_for_exit(control, owner, timeout):
    deadline = time.monotonic() + timeout
    while control.alive(owner):
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_INTERVAL)
    return True


def _cancel_launch(run, waiter, control):
    # Repeated Ctrl+C must not interrupt identity publication or bounded shutdown.
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        run.cancel_startup()
        deadline = time.monotonic() + STARTUP_CANCEL_TIMEOUT
        waiter_pid = waiter.pid if waiter is not None else None
        owner = run.read_owner(waiter_pid)
        while owner is None and time.monotonic() < deadline:
            time.sleep(POLL_INTERVAL)
            owner = run.read_owner(waiter_pid)
        if owner is not None:
            for signum, timeout in ((signal.SIGINT, GRACEFUL_TIMEOUT),
                                    (signal.SIGTERM, TERMINATE_TIMEOUT),
                                    (signal.SIGKILL, TERMINATE_TIMEOUT)):
                if not control.send(owner, signum) or _wait_for_exit(control, owner, timeout):
                    run.cleanup()
                    break
            else:
                print("macOS host exit is unconfirmed; retaining its cancellation identity.", file=sys.stderr)
        # With no identity, retain the marker: LaunchServices may deliver the launch later.
    except (OSError, RuntimeError) as error:
        print(f"macOS cancellation: {error}; retaining launch records.", file=sys.stderr)
    finally:
        try:
            if waiter is not None:
                try:
                    waiter.wait(timeout=TERMINATE_TIMEOUT)
                except subprocess.TimeoutExpired:
                    waiter.terminate()
                    try:
                        waiter.wait(timeout=TERMINATE_TIMEOUT)
                    except subprocess.TimeoutExpired:
                        waiter.kill()
                        waiter.wait(timeout=TERMINATE_TIMEOUT)
        finally:
            signal.signal(signal.SIGINT, previous)
    return 130


def build_host():
    if sys.platform != "darwin":
        raise RuntimeError("The macOS host is only needed on macOS")
    framework = Path(sys.base_prefix) / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
    source = framework if framework.is_file() else Path(sys.executable).resolve()
    binary = BUNDLE / "Contents" / "MacOS" / "Python"
    manifest = BUNDLE.with_suffix(".host.json")
    info = BUNDLE / "Contents" / "Info.plist"
    identity = {"source": str(source.resolve()), "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                "base": sys.base_prefix, "purpose": PURPOSE, "version": 1}
    try:
        installed = json.loads(manifest.read_text())
    except (OSError, ValueError):
        installed = None
    if installed != identity or not binary.is_file() or not info.is_file():
        binary.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, binary)
        binary.chmod(0o755)
        info.write_bytes(plistlib.dumps({
            "CFBundleIdentifier": "org.fll.driverecorder.desktop",
            "CFBundleName": "FLL Drive Recorder", "CFBundleDisplayName": "FLL Drive Recorder",
            "CFBundleExecutable": "Python", "CFBundlePackageType": "APPL",
            "CFBundleVersion": "1", "CFBundleShortVersionString": "1.0",
            "LSUIElement": True, "NSHighResolutionCapable": True,
            "NSBluetoothAlwaysUsageDescription": PURPOSE,
            "NSBluetoothPeripheralUsageDescription": PURPOSE,
        }))
        signed = subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(BUNDLE)],
                                check=False, capture_output=True, text=True, timeout=30)
        if signed.returncode:
            raise RuntimeError(f"Could not prepare the macOS Bluetooth host: {signed.stderr.strip()}")
        manifest.write_text(json.dumps(identity), encoding="utf8")
    environment = dict(os.environ)
    environment.pop("__PYVENV_LAUNCHER__", None)
    environment["PYTHONHOME"] = sys.base_prefix
    paths = [str(ROOT), sysconfig.get_path("purelib"), sysconfig.get_path("platlib")]
    if environment.get("PYTHONPATH"):
        paths.append(environment["PYTHONPATH"])
    environment["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(paths))
    environment["DRIVE_RECORDER_MAC_HOST"] = "1"
    return binary, environment


def launch(arguments):
    binary, environment = build_host()
    control = _ProcessControl(binary)
    token = uuid.uuid4().hex
    run = HostRun(ROOT, token)
    # LaunchServices gives this bundle its own privacy attribution. Directly
    # exec-ing its binary can still attribute Bluetooth to an embedding editor.
    command = ["/usr/bin/open", "-n", "-g", "-W",
               "--stdout", str(ROOT / ".venv" / "drive-recorder.log"),
               "--stderr", str(ROOT / ".venv" / "drive-recorder.err.log")]
    for key in ("PYTHONHOME", "PYTHONPATH", "DRIVE_RECORDER_MAC_HOST"):
        command += ["--env", f"{key}={environment[key]}"]
    command += ["--env", f"DRIVE_RECORDER_RUN_TOKEN={token}", str(BUNDLE),
                "--args", "-u", str(ROOT / "launcher.py"), *arguments]
    print("Starting FLL Drive Recorder through macOS LaunchServices.", flush=True)
    print(f"Startup log: {ROOT / '.venv' / 'drive-recorder.log'}", flush=True)
    child = None
    try:
        child = subprocess.Popen(command, cwd=ROOT, env=environment, start_new_session=True)
        result = child.wait()
    except KeyboardInterrupt:
        # Even interruption inside Popen can leave a delivered LaunchServices request.
        return _cancel_launch(run, child, control)
    run.cleanup()
    if result:
        # The host's output went to log files; show why it stopped right here.
        show_log_tail(ROOT / ".venv" / "drive-recorder.log", ROOT / ".venv" / "drive-recorder.err.log")
    return result


def show_log_tail(*paths, lines=25):
    """Print the end of each nonempty startup log so failures are visible in Terminal."""
    for path in paths:
        try:
            text = path.read_text(encoding="utf8", errors="replace").rstrip()
        except OSError:
            continue
        if text:
            print(f"--- last lines of {path.name} ---", flush=True)
            print("\n".join(text.splitlines()[-lines:]), flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--build-only"]:
        print(build_host()[0])
    else:
        raise SystemExit(launch(sys.argv[1:]))
