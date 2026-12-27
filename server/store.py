"""Calls held in memory and mirrored to JSON files, one per visitor's session."""
from __future__ import annotations

import copy
import json
import logging
import os
import pathlib
import threading
import time
from datetime import datetime
from typing import Callable

log = logging.getLogger("kavalis")

MAX_AGE = 24 * 3600  # a session with no newer call than this is pruned
MAX_CALLS = 500  # saving past this many prunes again


def timestamp(iso: str) -> float:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def _public(call: dict) -> dict:
    """A copy without the session it belongs to, which is nobody else's business."""
    return {key: copy.deepcopy(value) for key, value in call.items() if key != "session_id"}


class Store:
    def __init__(self, data_dir: pathlib.Path):
        self.data_dir = pathlib.Path(data_dir)
        self.path = self.data_dir / "calls.json"  # calls of no session: no visitor can reach them
        self.sessions_dir = self.data_dir / "sessions"
        self.tts_dir = self.data_dir / "tts"
        self._lock = threading.Lock()
        self._call_locks: dict[str, threading.Lock] = {}
        self._busy_locks: dict[str, threading.Lock] = {}
        self._calls: dict[str, dict] = {}  # insertion order = oldest first
        self._listeners: list[tuple[Callable[[str], None], str]] = []
        for call in self._load(self.path):
            self._calls[call["call_id"]] = call
        for path in sorted(self.sessions_dir.glob("*.json")):
            for call in self._load(path):
                self._calls[call["call_id"]] = {**call, "session_id": path.stem}
        self._prune()

    def _load(self, path: pathlib.Path) -> list[dict]:
        if not path.exists():
            return []
        try:
            # A file written with NaN or Infinity in it loads them as null, so it can be saved again.
            calls = json.loads(path.read_text(encoding="utf-8"), parse_constant=lambda constant: None)
            return list({call["call_id"]: call for call in calls}.values())
        except (ValueError, KeyError, TypeError):
            # Keep the unreadable file instead of overwriting it on the next save.
            os.replace(path, path.with_suffix(".json.corrupt"))
            return []

    def lock(self, call_id: str) -> threading.Lock:
        """Guards reading and writing one call. Never held while asking Sarvam something."""
        with self._lock:
            return self._call_locks.setdefault(call_id, threading.Lock())

    def busy(self, call_id: str) -> threading.Lock:
        """Turns and summaries of one call take this, so they run one at a time."""
        with self._lock:
            return self._busy_locks.setdefault(call_id, threading.Lock())

    def subscribe(self, listener: Callable[[str], None], session: str) -> None:
        """listener gets the JSON of every call of this session as it is saved. It must not block."""
        with self._lock:
            self._listeners.append((listener, session))

    def unsubscribe(self, listener: Callable[[str], None]) -> None:
        with self._lock:
            self._listeners = [entry for entry in self._listeners if entry[0] != listener]

    def owns(self, call_id: str, session: str) -> bool:
        """Whether this call exists and belongs to this session. Ask before showing or touching it."""
        with self._lock:
            call = self._calls.get(call_id)
            return call is not None and call.get("session_id") == session

    def get(self, call_id: str) -> dict | None:
        """Any session's call: routes check owns() first."""
        with self._lock:
            call = self._calls.get(call_id)
            return None if call is None else _public(call)

    def list(self, *sessions: str) -> list[dict]:
        """These sessions' calls, newest first."""
        with self._lock:
            calls = [_public(c) for c in reversed(self._calls.values()) if c.get("session_id") in sessions]
        # Read back from disk, sessions are not interleaved in the order their calls were made.
        return sorted(calls, key=lambda call: call.get("started_at", ""), reverse=True)

    def all_calls(self) -> list[dict]:
        """Every session's calls, for the server's own bookkeeping. Never answer a request with it."""
        with self._lock:
            return [_public(c) for c in reversed(self._calls.values())]

    def save(self, call: dict, session: str | None = None) -> None:
        """session is for a new call. A call already stored stays with the session it has."""
        with self._lock:
            call_id = call["call_id"]
            old = self._calls.get(call_id)
            owner = old.get("session_id") if old else session
            public = _public(call)
            stored = public if owner is None else {**public, "session_id": owner}
            calls = {**self._calls, call_id: stored}
            # Serialised before anything changes: NaN raises here and is never kept or written.
            text = _dumps([c for c in calls.values() if c.get("session_id") == owner])
            self._calls = calls
            self._write(owner, text)
            if len(calls) > MAX_CALLS:
                self._prune(keep=owner)
            listening = [listener for listener, wanted in self._listeners if wanted == owner]
            if listening:
                self._publish(listening, json.dumps(public, ensure_ascii=False, allow_nan=False))

    def _file(self, session: str | None) -> pathlib.Path:
        return self.path if session is None else self.sessions_dir / f"{session}.json"

    def _write(self, session: str | None, text: str) -> None:
        path = self._file(session)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

    def _prune(self, keep: str | None = None) -> None:
        """Forget sessions whose newest call is over a day old. Call with the lock, or before sharing."""
        newest: dict[str | None, float] = {}
        for call in self._calls.values():
            if call.get("started_at"):
                owner = call.get("session_id")
                newest[owner] = max(newest.get(owner, 0), timestamp(call["started_at"]))
        stale = {owner for owner, started in newest.items() if started < time.time() - MAX_AGE}
        stale.discard(keep)
        if not stale:
            return
        gone = [call_id for call_id, c in self._calls.items() if c.get("session_id") in stale]
        for call_id in gone:
            del self._calls[call_id]
            self._call_locks.pop(call_id, None)
            self._busy_locks.pop(call_id, None)
            for audio in (self.data_dir / "briefings").glob(f"{call_id}.*"):
                audio.unlink(missing_ok=True)
        for owner in stale:
            self._file(owner).unlink(missing_ok=True)

    def _publish(self, listeners: list[Callable[[str], None]], data: str) -> None:
        # Under the lock, so that readers hear of changes in the order they were made.
        for listener in listeners:
            try:
                listener(data)
            except Exception:  # a reader that has gone must not break saving
                log.warning("Could not tell a listener about a call", exc_info=True)


def _dumps(calls: list[dict]) -> str:
    return json.dumps(calls, ensure_ascii=False, indent=2, allow_nan=False)
