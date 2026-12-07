# Python 3.11+; tests/test_release_macos_launcher.py; offline macOS launch ownership.
import ast
import asyncio
import ctypes
import errno
import importlib.util
import json
import os
import signal
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "a" * 32
PID = 900002
UID = 501
AUDIT = [UID, UID, 20, UID, 20, PID, 42, 1234]
MAC_SIGKILL = getattr(signal, "SIGKILL", 9)  # Mock the Darwin constant on Windows CI.


class Clock:
    def __init__(self):
        self.now = 0.0
        self.on_sleep = lambda: None

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.on_sleep()


@pytest.fixture
def mac(tmp_path):
    spec = importlib.util.spec_from_file_location("offline_macos_launcher", ROOT / "scripts/macos_launcher.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ROOT = tmp_path / "project with 'quotes' & spaces"
    (module.ROOT / ".venv").mkdir(parents=True)
    module.BUNDLE = module.ROOT / ".venv/FLL Drive Recorder.app"
    module.os = SimpleNamespace(environ={}, getpid=lambda: 900001, geteuid=lambda: UID,
                                fsdecode=os.fsdecode, pathsep=os.pathsep)
    module.signal = SimpleNamespace(SIGINT=signal.SIGINT, SIGTERM=signal.SIGTERM,
                                    SIGKILL=MAC_SIGKILL, SIG_IGN=signal.SIG_IGN,
                                    signal=Mock(return_value="original-handler"))
    module.subprocess = SimpleNamespace(
        Popen=Mock(side_effect=AssertionError("Unmocked process launch")),
        run=Mock(side_effect=AssertionError("Unmocked subprocess")),
        TimeoutExpired=subprocess.TimeoutExpired)
    module.ctypes = SimpleNamespace(**{name: getattr(ctypes, name) for name in
                                       ("c_uint32", "c_int", "c_void_p", "POINTER", "byref",
                                        "create_string_buffer", "get_errno")},
                                   CDLL=Mock(side_effect=AssertionError("Unmocked native API")))
    module._current_audit_token = Mock(return_value=AUDIT.copy())
    module.time = Clock()
    return module


def owner_record(token=TOKEN):
    return {"token": token, "pid": PID, "audit": AUDIT.copy()}


def publish_owner(mac, run):
    mac.write_json_atomic(run.owner, owner_record())


def launcher_namespace(mac):
    """Execute definitions only: no app, BLE, dependency bootstrap, or sockets."""
    tree = ast.parse((ROOT / "launcher.py").read_text())
    definitions = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    namespace = {"ROOT": mac.ROOT, "MAC_RUN": None, "asyncio": asyncio, "os": mac.os,
                 "sys": SimpleNamespace(platform="darwin"), "print": Mock()}
    exec(compile(ast.Module(body=definitions, type_ignores=[]), "isolated-launcher", "exec"), namespace)  # noqa: S102
    return namespace


@pytest.mark.parametrize("token", ["", "A" * 32, "g" * 32, "a" * 31, "a" * 33, "../" * 11, None])
def test_invalid_launch_tokens_are_rejected(mac, token):
    with pytest.raises(ValueError):
        mac.HostRun(mac.ROOT, token)


def test_atomic_records_have_private_permissions_and_no_temporary_files(mac):
    run = mac.HostRun(mac.ROOT, TOKEN)
    run.cancel_startup()
    assert json.loads(run.cancel.read_text()) == {"token": TOKEN}
    # This Darwin helper is mocked on Windows, whose ACLs are not POSIX mode bits.
    if os.name == "posix":
        assert run.cancel.stat().st_mode & 0o777 == 0o600
    assert list(run.cancel.parent.iterdir()) == [run.cancel]


def test_late_child_observes_cancellation_before_identity_or_app_imports(mac, monkeypatch):
    import sys

    run = mac.HostRun(mac.ROOT, TOKEN)
    run.cancel_startup()
    namespace = launcher_namespace(mac)
    mac.os.environ.update(DRIVE_RECORDER_MAC_HOST="1", DRIVE_RECORDER_RUN_TOKEN=TOKEN)
    monkeypatch.setitem(sys.modules, "scripts.macos_launcher", mac)
    with pytest.raises(SystemExit) as error:
        namespace["_prepare_mac_host"]()
    assert error.value.code == 130
    mac._current_audit_token.assert_not_called()
    assert not run.owner.exists() and run.cancel.exists()
    tree = ast.parse((ROOT / "launcher.py").read_text())
    preparation = next(node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call)
                       and isinstance(node.func, ast.Name) and node.func.id == "_prepare_mac_host")
    dependency_call = next(node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call)
                           and isinstance(node.func, ast.Name) and node.func.id == "_use_venv_or_explain")
    app_import = next(node.lineno for node in tree.body if isinstance(node, ast.ImportFrom)
                      and node.module == "app.ui")
    assert preparation < dependency_call < app_import


def test_cancellation_racing_identity_publication_is_seen(mac):
    run = mac.HostRun(mac.ROOT, TOKEN)
    mac._current_audit_token.side_effect = lambda: (run.cancel_startup(), AUDIT.copy())[1]
    assert run.register() is False
    assert run.owner.exists() and run.cancelled()


@pytest.mark.parametrize("change", [
    {"token": "b" * 32}, {"pid": True}, {"pid": "900002"}, {"pid": -1}, {"pid": 0},
    {"pid": 1}, {"pid": 900001}, {"pid": 900003}, {"audit": []}, {"audit": [0] * 8},
    {"audit": AUDIT[:5] + [PID + 1] + AUDIT[6:]},
    {"audit": [UID, UID + 1] + AUDIT[2:]},
    {"audit": AUDIT[:7] + [0]}, {"audit": AUDIT[:7] + [True]},
    {"audit": AUDIT[:7] + [2**32]},
])
def test_cancellation_rejects_unowned_pid_or_token(mac, change):
    run = mac.HostRun(mac.ROOT, TOKEN)
    record = owner_record()
    record.update(change)
    mac.write_json_atomic(run.owner, record)
    assert run.read_owner(900003) is None


@pytest.mark.parametrize("record", ['{"pid":', "[]", "null"])
def test_partial_or_wrong_shape_owner_is_not_signal_authority(mac, record):
    run = mac.HostRun(mac.ROOT, TOKEN)
    run.owner.write_text(record)
    assert run.read_owner(900003) is None


def test_readyfile_alone_cannot_authorize_a_signal(mac):
    run = mac.HostRun(mac.ROOT, TOKEN)
    run.ready.write_text(json.dumps({"pid": PID, "url": "http://127.0.0.1:8765/"}))
    assert run.read_owner(900003) is None


def native_control(mac):
    library = SimpleNamespace(proc_pidpath_audittoken=Mock(), proc_signal_with_audittoken=Mock(return_value=0))
    mac.ctypes.CDLL = Mock(return_value=library)
    control = mac._ProcessControl(mac.BUNDLE / "Contents/MacOS/Python")

    def path(audit, output, size):
        assert list(audit) == AUDIT
        output.value = os.fsencode(control.binary)
        return len(output.value)

    library.proc_pidpath_audittoken.side_effect = path
    return control, library


def test_native_signal_is_bound_to_audit_generation_not_raw_pid(mac):
    control, library = native_control(mac)
    assert control.send(owner_record(), signal.SIGTERM)
    audit, sent = library.proc_signal_with_audittoken.call_args.args
    assert list(audit) == AUDIT and sent == signal.SIGTERM


def test_pid_reuse_between_check_and_signal_is_not_retried_by_pid(mac):
    control, library = native_control(mac)
    library.proc_signal_with_audittoken.return_value = errno.ESRCH
    assert control.send(owner_record(), MAC_SIGKILL) is False
    library.proc_signal_with_audittoken.assert_called_once()


def test_stale_process_generation_is_not_signalled(mac):
    control, library = native_control(mac)
    library.proc_pidpath_audittoken.side_effect = None
    library.proc_pidpath_audittoken.return_value = 0
    mac.ctypes.get_errno = lambda: errno.ESRCH
    assert control.send(owner_record(), signal.SIGINT) is False
    library.proc_signal_with_audittoken.assert_not_called()


def test_other_executable_is_never_signalled(mac):
    control, library = native_control(mac)

    def wrong_path(audit, output, size):
        output.value = b"/unrelated/application"
        return len(output.value)

    library.proc_pidpath_audittoken.side_effect = wrong_path
    with pytest.raises(RuntimeError, match="different executable"):
        control.send(owner_record(), signal.SIGTERM)
    library.proc_signal_with_audittoken.assert_not_called()


def test_native_api_errors_fail_closed(mac):
    control, library = native_control(mac)
    library.proc_signal_with_audittoken.return_value = errno.EPERM
    with pytest.raises(OSError) as error:
        control.send(owner_record(), signal.SIGINT)
    assert error.value.errno == errno.EPERM


def wrapper(mac, monkeypatch, owner=True):
    run = mac.HostRun(mac.ROOT, TOKEN)
    if owner:
        publish_owner(mac, run)
    control = Mock()
    control.send.return_value = True
    control.alive.return_value = False
    monkeypatch.setattr(mac, "_ProcessControl", Mock(return_value=control))
    monkeypatch.setattr(mac, "build_host", lambda: (mac.BUNDLE / "Contents/MacOS/Python", {
        "PYTHONHOME": "home with spaces", "PYTHONPATH": "path:'quotes'", "DRIVE_RECORDER_MAC_HOST": "1"}))
    monkeypatch.setattr(mac, "uuid", SimpleNamespace(uuid4=lambda: SimpleNamespace(hex=TOKEN)))
    child = Mock(pid=900003)
    child.wait.side_effect = [KeyboardInterrupt(), 0]
    mac.subprocess.Popen = Mock(return_value=child)
    return run, child, control


@pytest.mark.parametrize("partial", [False, True])
def test_interrupt_before_owner_keeps_marker_for_late_child(mac, monkeypatch, partial):
    run, _child, control = wrapper(mac, monkeypatch, owner=False)
    if partial:
        run.owner.write_text('{"pid":')
    assert mac.launch([]) == 130
    assert run.cancelled()
    control.send.assert_not_called()
    assert run.register() is False
    assert mac.time.now < mac.STARTUP_CANCEL_TIMEOUT + mac.POLL_INTERVAL * 2
    assert mac.signal.signal.call_args.args == (signal.SIGINT, "original-handler")


def test_identity_arriving_after_interrupt_is_signalled(mac, monkeypatch):
    run, _child, control = wrapper(mac, monkeypatch, owner=False)
    mac.time.on_sleep = lambda: publish_owner(mac, run)
    assert mac.launch([]) == 130
    control.send.assert_called_once_with(owner_record(), signal.SIGINT)
    assert not run.cancel.exists() and not run.owner.exists()


@pytest.mark.parametrize("exit_signal", [signal.SIGINT, signal.SIGTERM, MAC_SIGKILL, None])
def test_graceful_then_bounded_shutdown_targets_owned_process(mac, monkeypatch, exit_signal):
    run, child, control = wrapper(mac, monkeypatch)
    run.ready.write_text('{"pid":900002,"url":"http://127.0.0.1:8765/"}')
    sent = []

    def send(owner, signum):
        assert owner == owner_record()
        assert run.cancelled()
        sent.append(signum)
        return True

    control.send.side_effect = send
    control.alive.side_effect = lambda owner: not sent or sent[-1] != exit_signal
    child.wait.side_effect = [KeyboardInterrupt(), subprocess.TimeoutExpired("mock-open", 2), 0]
    assert mac.launch([]) == 130
    expected = [signal.SIGINT, signal.SIGTERM, MAC_SIGKILL]
    if exit_signal is not None:
        expected = expected[:expected.index(exit_signal) + 1]
    assert sent == expected
    child.terminate.assert_called_once()
    assert run.owner.exists() is (exit_signal is None)
    assert run.ready.exists() is (exit_signal is None)
    assert run.cancel.exists() is (exit_signal is None)
    assert mac.time.now <= mac.GRACEFUL_TIMEOUT + 2 * mac.TERMINATE_TIMEOUT + 0.2


def test_unverifiable_identity_is_retained_without_signalling(mac, monkeypatch):
    run, _child, control = wrapper(mac, monkeypatch)
    control.send.side_effect = RuntimeError("executable mismatch")
    assert mac.launch([]) == 130
    assert run.cancelled() and run.owner.exists()
    assert control.send.call_count == 1


@pytest.mark.parametrize("owner", [False, True])
def test_interruption_inside_popen_also_cancels_launch(mac, monkeypatch, owner):
    run, _child, control = wrapper(mac, monkeypatch, owner=owner)
    mac.subprocess.Popen.side_effect = KeyboardInterrupt()
    assert mac.launch([]) == 130
    if owner:
        control.send.assert_called_once_with(owner_record(), signal.SIGINT)
    else:
        assert run.cancelled()
        control.send.assert_not_called()


def test_launchservices_argv_environment_and_normal_cleanup(mac, monkeypatch):
    run, child, control = wrapper(mac, monkeypatch)
    child.wait.side_effect = [0]
    arguments = ["--no-browser", "space argument", "'quote'", "$(not-a-command); &"]
    assert mac.launch(arguments) == 0
    command = mac.subprocess.Popen.call_args.args[0]
    assert command[:5] == ["/usr/bin/open", "-n", "-g", "-W", "--stdout"]
    assert command[command.index("--args") + 1:] == ["-u", str(mac.ROOT / "launcher.py"), *arguments]
    assert f"DRIVE_RECORDER_RUN_TOKEN={TOKEN}" in command
    assert str(mac.BUNDLE) in command
    for key, value in mac.subprocess.Popen.call_args.kwargs["env"].items():
        assert f"{key}={value}" in command
    assert mac.subprocess.Popen.call_args.kwargs["start_new_session"] is True
    assert not run.ready.exists() and not run.owner.exists() and not run.cancel.exists()
    control.send.assert_not_called()



@pytest.mark.parametrize("result", [0, 2])
def test_failed_host_shows_its_startup_log_in_terminal(mac, monkeypatch, capsys, result):
    _run, child, _control = wrapper(mac, monkeypatch)
    child.wait.side_effect = [result]
    (mac.ROOT / ".venv/drive-recorder.log").write_text(
        "old line\n" * 40 + " FLL Drive Recorder could not start: the settings file is invalid.\n", encoding="utf8")
    (mac.ROOT / ".venv/drive-recorder.err.log").write_text("", encoding="utf8")
    assert mac.launch([]) == result
    shown = capsys.readouterr().out
    if result:
        assert "settings file is invalid" in shown and "drive-recorder.log" in shown
        assert shown.count("old line") == 24 and "drive-recorder.err.log ---" not in shown
    else:
        assert "settings file is invalid" not in shown

def fake_main(mac, monkeypatch):
    import sys

    namespace = launcher_namespace(mac)
    monkeypatch.setitem(sys.modules, "scripts.macos_launcher", mac)
    run = mac.HostRun(mac.ROOT, TOKEN)
    mac.os.environ["DRIVE_RECORDER_RUN_TOKEN"] = TOKEN
    event = SimpleNamespace(wait=AsyncMock())
    runner = SimpleNamespace(setup=AsyncMock(), cleanup=AsyncMock())
    site = SimpleNamespace(start=AsyncMock())
    namespace.update(MAC_RUN=run, make_app=Mock(return_value={"quit": event}), QUIT_EVENT_KEY="quit",
                     web=SimpleNamespace(AppRunner=Mock(return_value=runner), TCPSite=Mock(return_value=site)),
                     free_port=Mock(return_value=8765), webbrowser=SimpleNamespace(open=Mock()))
    return namespace, run, runner, site, event


@pytest.mark.parametrize("when", ["before_main", "during_setup", "during_start"])
async def test_cancellation_prevents_startup_or_immediately_cleans_it(mac, monkeypatch, when):
    namespace, run, runner, site, event = fake_main(mac, monkeypatch)
    if when == "before_main":
        run.cancel_startup()
    elif when == "during_setup":
        runner.setup.side_effect = run.cancel_startup
    else:
        site.start.side_effect = run.cancel_startup
    await namespace["main"](SimpleNamespace(port=8765, no_browser=False))
    if when != "during_start":
        site.start.assert_not_awaited()
    if when != "before_main":
        runner.cleanup.assert_awaited_once()
    else:
        namespace["make_app"].assert_not_called()
    namespace["webbrowser"].open.assert_not_called()
    event.wait.assert_not_awaited()
    assert not run.ready.exists()


async def test_marker_cancels_pending_setup_without_listening(mac, monkeypatch):
    namespace, run, runner, site, _event = fake_main(mac, monkeypatch)
    entered = asyncio.Event()

    async def setup():
        entered.set()
        await asyncio.Event().wait()

    runner.setup.side_effect = setup
    task = asyncio.create_task(namespace["main"](SimpleNamespace(port=8765, no_browser=True)))
    await entered.wait()
    run.cancel_startup()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 1)
    site.start.assert_not_awaited()
    runner.cleanup.assert_awaited_once()


async def test_overlapping_marker_and_sigint_cannot_cancel_shutdown(mac, monkeypatch):
    namespace, run, runner, _site, event = fake_main(mac, monkeypatch)
    entered, cleanup_entered, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def wait():
        entered.set()
        await asyncio.Event().wait()

    async def cleanup():
        cleanup_entered.set()
        await release.wait()

    event.wait.side_effect = wait
    runner.cleanup.side_effect = cleanup
    task = asyncio.create_task(namespace["main"](SimpleNamespace(port=8765, no_browser=True)))
    await entered.wait()
    run.cancel_startup()
    await asyncio.wait_for(cleanup_entered.wait(), 1)
    # Model asyncio.Runner's SIGINT callback, without sending any actual signal.
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done() and run.ready.exists()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 1)
    runner.cleanup.assert_awaited_once()
    assert not run.ready.exists()


@pytest.mark.parametrize("failure", ["setup", "start", "browser", "cleanup", "cancel", None])
async def test_main_cleans_readyfile_on_every_exit(mac, monkeypatch, failure):
    namespace, run, runner, site, event = fake_main(mac, monkeypatch)
    if failure == "setup":
        runner.setup.side_effect = RuntimeError("setup failed")
    elif failure == "start":
        site.start.side_effect = RuntimeError("start failed")
    elif failure == "browser":
        namespace["webbrowser"].open.side_effect = RuntimeError("browser failed")
    elif failure == "cleanup":
        runner.cleanup.side_effect = RuntimeError("cleanup failed")
    elif failure == "cancel":
        event.wait.side_effect = asyncio.CancelledError()
    else:
        def assert_ready():
            assert json.loads(run.ready.read_text()) == {"pid": 900001, "url": "http://127.0.0.1:8765/"}
        event.wait.side_effect = assert_ready
    if failure:
        with pytest.raises(asyncio.CancelledError if failure == "cancel" else RuntimeError):
            await namespace["main"](SimpleNamespace(port=8765, no_browser=False))
    else:
        await namespace["main"](SimpleNamespace(port=8765, no_browser=True))
    runner.cleanup.assert_awaited_once()
    assert not run.ready.exists()


@pytest.mark.parametrize("platform", ["win32", "linux"])
async def test_other_platform_startup_has_no_macos_control(mac, monkeypatch, platform):
    namespace, _run, runner, site, _event = fake_main(mac, monkeypatch)
    namespace["sys"].platform = platform
    mac.os.environ.clear()
    namespace["MAC_RUN"] = namespace["_prepare_mac_host"]()
    assert namespace["MAC_RUN"] is None
    await namespace["main"](SimpleNamespace(port=8765, no_browser=True))
    site.start.assert_awaited_once()
    runner.cleanup.assert_awaited_once()
    mac.ctypes.CDLL.assert_not_called()
