"""Small thread-safe TTL cache used to deduplicate CV parsing."""

import threading
import time
from typing import Any, Optional


class TTLCache:
    def __init__(self, ttl_seconds: int = 86400, max_entries: int = 500):
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._items: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Optional[Any]:
        now = time.time()
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return None
            created_at, value = entry
            if now - created_at > self.ttl_seconds:
                self._items.pop(key, None)
                return None
            return value

    def set(self, key: str, value: Any) -> None:
        now = time.time()
        with self._lock:
            self._drop_expired(now)
            if key not in self._items and len(self._items) >= self.max_entries:
                oldest = min(self._items, key=lambda k: self._items[k][0])
                self._items.pop(oldest, None)
            self._items[key] = (now, value)

    def purge_expired(self) -> int:
        """Drop every entry past its TTL. Without this, an entry nobody asks
        for again would stay in memory until the cache filled up."""
        with self._lock:
            return self._drop_expired(time.time())

    def _drop_expired(self, now: float) -> int:
        expired = [k for k, (created, _) in self._items.items() if now - created > self.ttl_seconds]
        for k in expired:
            self._items.pop(k, None)
        return len(expired)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
