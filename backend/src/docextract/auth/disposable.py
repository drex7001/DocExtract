"""Disposable email addresses (§14.2: the free tier's abuse guard, deferred from M8). With billing on, sign-ups from
the domains in `disposable_domains.txt` — a CC0 list vendored at a pinned commit, refreshed by
`scripts/update_disposable_domains.py` — are refused, subdomains included. Invitations and identity-provider sign-ins
are not affected: an organization chose those people."""

from __future__ import annotations

import functools
from pathlib import Path

_LIST = Path(__file__).with_name("disposable_domains.txt")


@functools.cache
def disposable_domains() -> frozenset[str]:
    lines = _LIST.read_text().splitlines()
    return frozenset(line.strip() for line in lines if line.strip() and not line.startswith("#"))


def is_disposable(email: str) -> bool:
    domain = email.rpartition("@")[2].strip().lower().rstrip(".")
    labels = domain.split(".")
    domains = disposable_domains()
    return any(".".join(labels[index:]) in domains for index in range(len(labels) - 1))
