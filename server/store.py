"""Calls held in memory and mirrored to a JSON file."""
import copy
import json
import logging
import os
import pathlib
import threading
from typing import Callable

log = logging.getLogger("kavalis")


class Store:
    def __init__(self, data_dir: pathlib.Path):
        self.data_dir = pathlib.Path(data_dir)
        self.path = self.data_dir / "calls.json"
        self.tts_dir = self.data_dir / "tts"
        self._lock = threading.Lock()
        self._call_locks: dict[str, threading.Lock] = {}
        self._busy_locks: dict[str, threading.Lock] = {}
        self._calls: dict[str, dict] = {}  # insertion order = oldest first
        self._listeners: list[Callable[[str], None]] = []
        if self.path.exists():
            try:
                text = self.path.read_text(encoding="utf-8")
                # A file written with NaN or Infinity in it loads them as null, so it can be saved again.
                for call in json.loads(text, parse_constant=lambda constant: None):
                    self._calls[call["call_id"]] = call
            except (ValueError, KeyError, TypeError):
                # Keep the unreadable file instead of overwriting it on the next save.
                os.replace(self.path, self.path.with_suffix(".json.corrupt"))
                self._calls = {}

    def lock(self, call_id: str) -> threading.Lock:
        """Guards reading and writing one call. Never held while asking Sarvam something."""
        with self._lock:
            return self._call_locks.setdefault(call_id, threading.Lock())

    def busy(self, call_id: str) -> threading.Lock:
        """Turns and summaries of one call take this, so they run one at a time."""
        with self._lock:
            return self._busy_locks.setdefault(call_id, threading.Lock())

    def subscribe(self, listener: Callable[[str], None]) -> None:
        """listener gets the JSON of every call as it is saved. It must not block."""
        with self._lock:
            self._listeners.append(listener)

    def unsubscribe(self, listener: Callable[[str], None]) -> None:
        with self._lock:
            self._listeners.remove(listener)

    def get(self, call_id: str) -> dict | None:
        with self._lock:
            return copy.deepcopy(self._calls.get(call_id))

    def list(self) -> list[dict]:
        """Newest first."""
        with self._lock:
            return copy.deepcopy(list(reversed(self._calls.values())))

    def save(self, call: dict) -> None:
        with self._lock:
            calls = {**self._calls, call["call_id"]: copy.deepcopy(call)}
            # Serialised before anything changes: NaN raises here and is never kept or written.
            text = json.dumps(list(calls.values()), ensure_ascii=False, indent=2, allow_nan=False)
            self._calls = calls
            self.data_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, self.path)
            if self._listeners:
                self._publish(json.dumps(call, ensure_ascii=False, allow_nan=False))

    def _publish(self, data: str) -> None:
        # Under the lock, so that readers hear of changes in the order they were made.
        for listener in self._listeners:
            try:
                listener(data)
            except Exception:  # a reader that has gone must not break saving
                log.warning("Could not tell a listener about a call", exc_info=True)
