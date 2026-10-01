"""Regular expressions of template `regex` rules, on RE2 (D-035).

Patterns are written by clients and run on our workers, so they must not be able to backtrack
catastrophically: RE2 matches in time linear in the input, whatever the pattern. The price is RE2's
syntax — no backreferences and no lookarounds — which is checked when a definition is parsed, so a
stored template never holds a pattern the engine can't run. A memory cap bounds what one compiled
pattern may use (huge counted repetitions are refused).
"""

from __future__ import annotations

import functools
from typing import Any

import re2

MAX_PROGRAM_MEMORY = 1 << 20  # bytes per compiled pattern


class PatternError(ValueError):
    pass


@functools.lru_cache(maxsize=512)
def compile_pattern(pattern: str) -> Any:
    """The compiled RE2 program of `pattern`; raises PatternError when RE2 can't run it."""
    options = re2.Options()
    options.log_errors = False  # RE2 would otherwise print every refused pattern to stderr
    options.max_mem = MAX_PROGRAM_MEMORY
    try:
        return re2.compile(pattern, options)
    except re2.error as exc:
        reason = exc.args[0] if exc.args else "invalid pattern"
        if isinstance(reason, bytes):
            reason = reason.decode("utf-8", "replace")
        raise PatternError(f"not a valid RE2 regular expression: {reason}") from None


def search(pattern: str, value: str) -> bool:
    """Whether `pattern` matches anywhere in `value` (anchor with ^ and $ for a full match)."""
    return compile_pattern(pattern).search(value) is not None
