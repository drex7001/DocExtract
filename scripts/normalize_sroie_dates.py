"""Normalize non-slash SROIE source dates written by fetch_eval_receipts.sh."""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path


FORMATS = ("%Y-%m-%d", "%y-%m-%d", "%d-%m-%y", "%d-%m-%Y", "%d.%m.%y", "%d %b %y", "%d %b %Y")


def main(root: Path) -> None:
    for path in root.glob("real-sroie-receipt-*/expected.json"):
        data = json.loads(path.read_text())
        value = data.get("transaction_date")
        if not isinstance(value, str):
            continue
        raw = value.removeprefix("null-null-").strip()
        if len(raw) == 10 and raw[4] == raw[7] == "-" and raw[0:4].isdigit() and raw[5:7].isdigit() and raw[8:10].isdigit():
            continue
        for fmt in FORMATS:
            try:
                data["transaction_date"] = datetime.strptime(raw, fmt).date().isoformat()
                path.write_text(json.dumps(data, indent=2) + "\n")
                break
            except ValueError:
                pass
        else:
            raise ValueError(f"Unsupported SROIE date {raw!r} in {path}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
