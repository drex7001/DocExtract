"""Refresh the vendored disposable-email domain list (`backend/src/docextract/auth/disposable_domains.txt`).

Source: https://github.com/disposable-email-domains/disposable-email-domains (CC0-1.0), pinned to a commit so the
list only changes in a reviewed commit. Sign-ups from these domains are refused when billing is on (the free tier's
abuse guard, §14.2).

    uv run python scripts/update_disposable_domains.py [<commit sha>]   # default: the current main
"""

from __future__ import annotations

import sys
from pathlib import Path

import httpx

REPO = "disposable-email-domains/disposable-email-domains"
TARGET = Path(__file__).resolve().parents[1] / "backend" / "src" / "docextract" / "auth" / "disposable_domains.txt"


def main() -> None:
    with httpx.Client(timeout=30, follow_redirects=True) as client:
        sha = (
            sys.argv[1]
            if len(sys.argv) > 1
            else client.get(f"https://api.github.com/repos/{REPO}/commits/main").json()["sha"]
        )
        response = client.get(f"https://raw.githubusercontent.com/{REPO}/{sha}/disposable_email_blocklist.conf")
        response.raise_for_status()
    domains = sorted(
        {line.strip().lower() for line in response.text.splitlines() if line.strip() and not line.startswith("#")}
    )
    header = [
        "# Disposable email domains — https://github.com/disposable-email-domains/disposable-email-domains",
        f"# commit {sha}, CC0-1.0 (public domain dedication)",
        "# Refresh: uv run python scripts/update_disposable_domains.py",
    ]
    TARGET.write_text("\n".join([*header, *domains]) + "\n")
    print(f"{len(domains)} domains from {sha[:12]} -> {TARGET}")


if __name__ == "__main__":
    main()
