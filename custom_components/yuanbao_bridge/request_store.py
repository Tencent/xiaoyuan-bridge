"""Small persistent request-id cache used to avoid duplicate device commands."""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, Optional

DEFAULT_TTL_SECONDS = 24 * 60 * 60
MAX_ENTRIES = 100


class RequestDeduplicator:
    """Cache recent JSON-RPC responses by globally unique request id.

    Only responses are stored, never credentials or request arguments. The cache
    is local to HA, capped at 100 entries and expires after 24 hours.
    """

    def __init__(self, path: Optional[str] = None) -> None:
        self._path = Path(path) if path else None
        self._entries: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()

    async def load(self) -> None:
        if self._path is None or not self._path.exists():
            return
        async with self._lock:
            entries = await asyncio.to_thread(self._read)
            now = time.time()
            self._entries = {
                key: value for key, value in entries.items()
                if now - value.get("at", 0) < DEFAULT_TTL_SECONDS
            }

    async def get(self, request_id: str) -> Optional[dict[str, Any]]:
        async with self._lock:
            entry = self._entries.get(request_id)
            if entry is None:
                return None
            if time.time() - entry["at"] >= DEFAULT_TTL_SECONDS:
                self._entries.pop(request_id, None)
                return None
            return entry["response"]

    async def put(self, request_id: str, response: dict[str, Any]) -> None:
        async with self._lock:
            self._entries[request_id] = {"at": time.time(), "response": response}
            self._prune()
            if self._path is not None:
                await asyncio.to_thread(self._write)

    def _prune(self) -> None:
        while len(self._entries) > MAX_ENTRIES:
            oldest = min(self._entries, key=lambda key: self._entries[key]["at"])
            self._entries.pop(oldest)

    def _read(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _write(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self._entries, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, self._path)
        os.chmod(self._path, 0o600)
