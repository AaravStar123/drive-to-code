# Python 3.11+; tests/test_scripts.py; static checks of the double-click install/run scripts.
"""The scripts are what a new team touches first, and Windows ones are not executed in CI.

Covers BUG_REPORT B027 (install.bat reported success after failing tests) and
guards line endings, executable bits and exit-status propagation.
"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
BATCH = sorted(SCRIPTS.glob("*.bat"))
BASH = sorted([*SCRIPTS.glob("*.sh"), *SCRIPTS.glob("*.command")])
VENV_PYTHON = '".venv\\Scripts\\python.exe"'


def batch_lines(path):
    return [line.strip() for line in path.read_text(encoding="ascii").splitlines()]


def test_every_script_kind_exists():
    names = {path.name for path in SCRIPTS.iterdir()}
    assert {"install.bat", "run.bat", "run_tests.bat", "install.sh", "run.sh", "run_tests.sh",
            "Install.command", "Launch.command", "upload_receiver.sh", "start_receiver.sh"} <= names


@pytest.mark.parametrize("path", BATCH, ids=lambda path: path.name)
def test_batch_files_check_every_step_before_continuing(path):
    lines = batch_lines(path)
    assert lines[0].lower() == "@echo off"
    assert lines[-1] == "exit /b %RESULT%", "the window's exit code must reflect failures"
    for index, line in enumerate(lines):
        if line.startswith(VENV_PYTHON) and ">nul" not in line:
            following = lines[index + 1:index + 3]
            assert following and following[0] == 'set "RESULT=%ERRORLEVEL%"', (path.name, line)
            if "launcher.py" not in line and "hub_tools" not in line and "-m pytest -v" not in line:
                assert re.match(r'if not "%RESULT%"=="0" goto \w+', following[1]), (path.name, line)


def test_install_bat_reports_failed_self_tests_instead_of_success():  # B027
    lines = batch_lines(SCRIPTS / "install.bat")
    pytest_line = next(i for i, line in enumerate(lines) if "-m pytest" in line)
    success = next(i for i, line in enumerate(lines) if line.startswith("echo Install finished"))
    assert pytest_line < success
    between = lines[pytest_line + 1:success]
    assert between[:2] == ['set "RESULT=%ERRORLEVEL%"', 'if not "%RESULT%"=="0" goto tests_failed']
    check = next(i for i, line in enumerate(lines) if "launcher.py --check" in line)
    assert check < pytest_line and lines[check + 2] == 'if not "%RESULT%"=="0" goto check_failed'
    for label in ("tests_failed", "check_failed", "package_failed", "missing_python", "cleanup"):
        assert f":{label}" in lines


def test_batch_labels_exist_for_every_goto():
    for path in BATCH:
        lines = batch_lines(path)
        labels = {line[1:].lower() for line in lines if line.startswith(":")}
        for line in lines:
            for target in re.findall(r"goto (\w+)", line, flags=re.IGNORECASE):
                assert target.lower() in labels, (path.name, target)


@pytest.mark.parametrize("path", BATCH, ids=lambda path: path.name)
def test_batch_files_use_crlf_on_disk(path):
    data = path.read_bytes()
    assert data.count(b"\n") == data.count(b"\r\n"), "cmd.exe misparses labels in LF-only batch files"


@pytest.mark.parametrize("path", BASH, ids=lambda path: path.name)
def test_bash_scripts_are_strict_lf_and_executable_in_git(path):
    text = path.read_bytes()
    assert b"\r" not in text
    assert text.startswith(b"#!/usr/bin/env bash\n")
    if path.suffix == ".sh":
        assert b"set -euo pipefail" in text
    git = shutil.which("git")
    if git is None or not (ROOT / ".git").exists():
        pytest.skip("git metadata unavailable")
    mode = subprocess.run([git, "ls-files", "-s", "--", str(path.relative_to(ROOT).as_posix())], cwd=ROOT,
                          capture_output=True, text=True).stdout.split()
    if not mode:
        pytest.skip("script not yet tracked")
    assert mode[0] == "100755", "macOS double-click and ./script need the executable bit"


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize("path", BASH, ids=lambda path: path.name)
def test_bash_scripts_parse(path):
    result = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_install_sh_fails_loudly_when_self_tests_fail():
    text = (SCRIPTS / "install.sh").read_text(encoding="utf8")
    assert "launcher.py --check" in text
    assert re.search(r"if ! \.venv/bin/python -m pytest[^\n]*; then\n[^\n]*\n\s*exit 1", text)


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize("name", ["run.sh", "run_tests.sh", "upload_receiver.sh", "start_receiver.sh"])
def test_run_scripts_explain_a_missing_install(tmp_path, name):
    copy = tmp_path / "scripts"
    copy.mkdir()
    shutil.copy(SCRIPTS / name, copy / name)
    result = subprocess.run(["bash", str(copy / name)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 1 and "Install first" in result.stderr


def test_python_minimum_is_consistent_everywhere():
    for path in [*BATCH, *BASH]:
        text = path.read_text(encoding="utf8")
        for found in re.findall(r"version_info < \((\d+), ?(\d+)\)", text):
            assert found == ("3", "11"), path.name
    assert "sys.version_info < (3, 11)" in (ROOT / "launcher.py").read_text(encoding="utf8")
    readme = (ROOT / "README.md").read_text(encoding="utf8")
    assert "3.11" in readme


def test_readme_only_points_to_scripts_and_options_that_exist():
    readme = (ROOT / "README.md").read_text(encoding="utf8")
    for name in set(re.findall(r"scripts[\\/]([\w.]+\.(?:bat|sh|command|cjs|py))", readme)):
        assert (SCRIPTS / name).is_file(), name
    launcher = (ROOT / "launcher.py").read_text(encoding="utf8")
    for option in set(re.findall(r"`(--[a-z-]+)", readme)):
        if option not in ("--hub", "--version"):
            assert f'"{option}"' in launcher, option
