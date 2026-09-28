"""Decimal-safe JSON.

Money is never a float (ARCHITECTURE.md §7): JSON is parsed with `parse_float=Decimal` and Decimals
are written verbatim as JSON numbers (`12.50` stays `12.50`). Non-finite numbers are rejected.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import orjson
from pydantic import BaseModel

_DUMPS_OPTIONS = orjson.OPT_UTC_Z


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


def _default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        if not obj.is_finite():
            raise TypeError(f"non-finite Decimal {obj} cannot be represented in JSON")
        # str() keeps the exact digits and scale; exponent forms ("1E+2") are valid JSON numbers.
        return orjson.Fragment(str(obj))
    if isinstance(obj, BaseModel):
        return obj.model_dump(mode="python")
    if isinstance(obj, (set, frozenset)):
        return sorted(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def dumps(obj: Any) -> bytes:
    return orjson.dumps(obj, default=_default, option=_DUMPS_OPTIONS)


def dumps_str(obj: Any) -> str:
    return dumps(obj).decode()


def loads(data: str | bytes | bytearray) -> Any:
    return json.loads(data, parse_float=Decimal, parse_constant=_reject_constant)
