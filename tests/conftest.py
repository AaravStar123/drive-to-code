import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.settings import Settings  # noqa: E402


@pytest.fixture
def settings(tmp_path):
    """Fresh default settings that never touch the real config.json."""
    return Settings(tmp_path / "config.json")
