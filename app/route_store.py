# Python 3.11+; app/route_store.py; desktop host; atomic local route recovery.
"""Recover the most recent route without replacing deliberate manual exports."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile

from .route_model import Route


class RouteStore:
    def __init__(self, config_path):
        self.path = Path(config_path).resolve().parent / "routes" / "autosave.route.json"
        self._last_saved = None

    def load(self) -> Route | None:
        if not self.path.exists():
            return None
        if self.path.stat().st_size > 5 * 1024 * 1024:
            raise ValueError("Route recovery file exceeds 5 MiB")
        text = self.path.read_text(encoding="utf8")
        route = Route.from_json(text)
        self._last_saved = route.to_json()
        return route

    def save(self, route: Route):
        payload = route.to_json()
        if payload == self._last_saved:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, path = tempfile.mkstemp(prefix=".autosave-", suffix=".json", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(path, self.path)
            self._last_saved = payload
        finally:
            Path(path).unlink(missing_ok=True)
