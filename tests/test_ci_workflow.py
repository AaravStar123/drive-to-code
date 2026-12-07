# Python 3.11+; tests/test_ci_workflow.py; keep CI running what a release depends on.
"""Text-level guards (no YAML dependency) so CI cannot silently stop covering an OS or suite."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/desktop-tests.yml").read_text(encoding="utf8")


def test_matrix_covers_every_desktop_os_and_the_minimum_python():
    matrix = re.search(r"os: \[([^\]]+)\]", WORKFLOW).group(1)
    assert {name.strip() for name in matrix.split(",")} == {"ubuntu-latest", "macos-latest", "windows-latest"}
    assert "'3.11'" in WORKFLOW
    assert "fail-fast: false" in WORKFLOW


def test_ci_runs_every_suite_and_the_installer_check():
    for command in ("python -m pytest", "node scripts/run_node_tests.cjs", "python launcher.py --check",
                    "ruff check", "node --check", "bash -n"):
        assert command in WORKFLOW, command


def test_ci_is_read_only_and_bounded():
    assert re.search(r"^permissions:\n  contents: read$", WORKFLOW, flags=re.MULTILINE)
    assert WORKFLOW.count("timeout-minutes:") >= 2


def test_pytest_collects_only_the_tests_folder_and_nothing_is_left_outside():
    ini = (ROOT / "pytest.ini").read_text(encoding="utf8")
    assert re.search(r"^testpaths = tests$", ini, flags=re.MULTILINE)
    stray = [path for path in ROOT.rglob("*test*.py")
             if ".venv" not in path.parts and path.parent.name != "tests" and "audit" not in path.parts]
    assert stray == [], f"tests outside tests/ never run in CI: {stray}"


def test_lint_version_matches_the_documented_one():
    pinned = re.search(r"ruff==([\d.]+)", WORKFLOW).group(1)
    assert f"ruff=={pinned}" in (ROOT / "README.md").read_text(encoding="utf8")
