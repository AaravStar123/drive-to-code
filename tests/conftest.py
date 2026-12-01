import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.settings import Settings  # noqa: E402

PID_PATH = ROOT / "hub" / "robot_pid.py"


@pytest.fixture
def settings(tmp_path):
    """Fresh default settings that never touch the real config.json."""
    s = Settings(tmp_path / "config.json")
    s.data["pid_file"] = str(PID_PATH)
    return s


@pytest.fixture
def pid_source():
    return PID_PATH.read_text(encoding="utf8")
