"""Small private caches. Callers hold the runner lock during preflight."""

import json
from pathlib import Path

from .common import Record
from .journal import store
from .schema import decode


def load_cache(path: Path) -> Record:
    try:
        data = decode(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            # Reject overflowed floats that cannot be serialized again.
            json.dumps(data, allow_nan=False)
            return data
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def remember(path: Path, cache: Record, key: str, value: object, limit: int) -> None:
    if cache.get(key) == value and len(cache) <= limit and next(reversed(cache), None) == key:
        return
    cache.pop(key, None)
    cache[key] = value
    store(path, dict(list(cache.items())[-limit:]), preserve_order=True)
