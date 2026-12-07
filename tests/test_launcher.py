# Python 3.11+; tests/test_launcher.py; real launcher entrypoint on every OS.
"""Start the actual launcher.py process the way a team does, without a robot.

Covers BUG_REPORT B026 (readable startup diagnostics for a broken config.json)
and B029 (port range, port 0, bounded fallback search), plus the first-run
helpers: --check, --reset-config and reuse of an already running copy.
"""
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

import launcher

ROOT = Path(__file__).resolve().parents[1]
URL = re.compile(r"Open (http://127\.0\.0\.1:(\d+)/) in")


def launch(*args, env=None):
    environment = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf8", **(env or {})}
    environment.pop("DRIVE_RECORDER_MAC_HOST", None)
    return subprocess.Popen([sys.executable, str(ROOT / "launcher.py"), "--no-browser", "--direct", *args],
                            cwd=ROOT, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf8")


def run(*args, timeout=60):
    process = launch(*args)
    try:
        output, _ = process.communicate(timeout=timeout)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    return process.returncode, output


def wait_for_url(process, timeout=60):
    deadline = time.monotonic() + timeout
    seen = []
    while time.monotonic() < deadline:
        line = process.stdout.readline()
        if not line:
            if process.poll() is not None:
                break
            continue
        seen.append(line)
        match = URL.search(line)
        if match:
            return match.group(1), int(match.group(2)), "".join(seen)
    raise AssertionError("launcher did not report its URL:\n" + "".join(seen))


def post(url, name):
    request = urllib.request.Request(url + "api/" + name, data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read())


def stop(process):
    try:
        process.wait(timeout=20)
    finally:
        if process.poll() is None:
            process.kill()
        process.stdout.close()


@pytest.fixture
def config(tmp_path):
    return tmp_path / "robot.json"


def test_launch_reuse_and_quit_on_any_free_port(config):
    first = launch("--port", "0", "--config", str(config))
    try:
        url, port, _ = wait_for_url(first)
        assert port != 0
        with urllib.request.urlopen(url + "api/health", timeout=10) as response:
            assert json.loads(response.read())["app"] == "fll-drive-recorder"
        # A second double-click must not start a competing copy for the same hub.
        code, output = run("--port", str(port), "--config", str(config))
        assert code == 0 and "already running" in output and url in output
        assert post(url, "quit") == {"ok": True}
        assert first.wait(timeout=20) == 0
    finally:
        stop(first)


def test_busy_port_falls_back_to_the_next_free_one(config):
    with socket.socket() as blocker:
        blocker.bind(("127.0.0.1", 0))
        blocker.listen()
        busy = blocker.getsockname()[1]
        process = launch("--port", str(busy), "--config", str(config))
        try:
            url, port, output = wait_for_url(process)
            assert port != busy and f"Port {busy} was busy" in output
            post(url, "quit")
        finally:
            stop(process)


@pytest.mark.parametrize("content, problem", [
    ('{"driving": null}', "driving must be an object"),
    ("{not json", "Expecting property name"),
    ('{"hub": {"receiver_slot": 18}}', "slots must be different"),
])
def test_broken_settings_explain_the_fix_without_a_traceback(config, content, problem):
    config.write_text(content, encoding="utf8")
    code, output = run("--config", str(config))
    assert code == 2
    assert "settings file is invalid" in output and problem in output
    assert "--reset-config" in output and str(config) in output
    assert "Traceback" not in output


def test_broken_settings_point_to_the_last_good_backup(config):
    config.write_text("{", encoding="utf8")
    config.with_suffix(".json.bak").write_text("{}", encoding="utf8")
    code, output = run("--config", str(config))
    assert code == 2 and "robot.json.bak" in output


def test_reset_config_keeps_the_broken_file_and_writes_defaults(config):
    config.write_text('{"driving": null}', encoding="utf8")
    code, output = run("--reset-config", "--config", str(config))
    assert code == 0, output
    kept = list(config.parent.glob("robot.broken-*.json"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf8") == '{"driving": null}'
    from app.settings import DEFAULTS, Settings
    assert Settings(config).section("driving") == DEFAULTS["driving"]


def test_check_reports_ready_and_flags_broken_settings(config):
    code, output = run("--check", "--config", str(config))
    assert code == 0, output
    assert "All checks passed." in output and "[OK  ] Python" in output
    config.write_text('{"hub": {"left_port": "Z"}}', encoding="utf8")
    code, output = run("--check", "--config", str(config))
    assert code == 1 and "[FAIL] Settings" in output and "A-F" in output


@pytest.mark.parametrize("port", ["-1", "65536", "99999"])
def test_out_of_range_ports_are_rejected_cleanly(port):
    code, output = run("--port", port)
    assert code == 2 and "--port must be between 0 and 65535" in output
    assert "Traceback" not in output


def test_old_python_gets_an_explanation_before_any_import():
    code = ("import runpy, sys; sys.version_info = (3, 10, 14, 'final', 0); "
            f"sys.argv = ['launcher.py', '--check']; runpy.run_path({str(ROOT / 'launcher.py')!r}, run_name='__main__')")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert result.returncode == 1
    assert "needs Python 3.11 or newer" in result.stdout and "Traceback" not in result.stderr


def test_candidate_ports_are_bounded_and_port_zero_is_ephemeral():
    assert launcher.candidate_ports(0) == [0]
    assert launcher.candidate_ports(8765) == list(range(8765, 8785))
    assert launcher.candidate_ports(65530) == list(range(65530, 65536))
    for bad in (-1, 65536):
        with pytest.raises(ValueError):
            launcher.candidate_ports(bad)


def test_bound_port_reports_the_real_ephemeral_port():
    class Runner:
        addresses = [("127.0.0.1", 50123)]

    assert launcher.bound_port(Runner(), 0) == 50123
    assert launcher.bound_port(Runner(), 8765) == 8765
    with pytest.raises(RuntimeError):
        launcher.bound_port(object(), 0)


def test_running_copy_probe_ignores_other_programs():
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        assert launcher.running_copy_url(other.getsockname()[1], timeout=0.2) is None
    assert launcher.running_copy_url(1, timeout=0.2) is None
