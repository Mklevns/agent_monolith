"""Shared evidence encoding and validation primitives."""

import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeAlias

MODEL_FAILURE = re.compile(r"truncated = 1|out of memory|context shift -", re.I)


def ensure(condition: object, why: str, error: type[Exception] = RuntimeError) -> None:
    if not condition:
        raise error(why)


def require(condition: object, why: str) -> None:
    ensure(condition, why, ValueError)


def encoded(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


# Tree entries are JSON arrays [executable, content], checked by snapshot.validate.
Tree: TypeAlias = dict[str, list[Any]]
Record: TypeAlias = dict[str, Any]
Clock: TypeAlias = Callable[[], float]
