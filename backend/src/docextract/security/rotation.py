"""Key rotation (ARCHITECTURE.md §17, D-024, D-043): re-wrap every stored data key under the current key-encryption
key — a new `ENCRYPTION_MASTER_KEY`, or `KMS_KEY_ARN` (moving values from the master key onto KMS, or between KMS
keys). Encrypted values themselves are untouched. Runs as the admin role because it spans every tenant
(`docextract rotate-keys`); the doctor uses `key_status` to report leftovers."""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from docextract.security.envelope import ENCRYPTED_COLUMNS, KID_LEN, EncryptedColumn, Keyring

BATCH_SIZE = 500


@dataclass
class KeyStatus:
    current: int = 0
    previous: int = 0  # decryptable, wrapped by a key listed in ENCRYPTION_PREVIOUS_KEYS
    unknown: int = 0  # wrapped by a key this instance doesn't have
    by_column: dict[str, dict[str, int]] = field(default_factory=dict)


def _kid_sql(column: EncryptedColumn) -> str:
    return f"substring({column.column} from 2 for {KID_LEN})"


async def key_status(engine: AsyncEngine, keyring: Keyring) -> KeyStatus:
    status = KeyStatus()
    async with engine.connect() as connection:
        for column in ENCRYPTED_COLUMNS:
            rows = (
                await connection.execute(
                    text(
                        f"SELECT {_kid_sql(column)} AS kid, count(*) FROM {column.table} "  # noqa: S608 - fixed identifiers
                        f"WHERE {column.column} IS NOT NULL GROUP BY 1"
                    )
                )
            ).all()
            counts = {"current": 0, "previous": 0, "unknown": 0}
            for kid, count in rows:
                kid_bytes = bytes(kid)
                bucket = (
                    "current"
                    if kid_bytes == keyring.current_kid
                    else ("previous" if keyring.knows(kid_bytes) else "unknown")
                )
                counts[bucket] += int(count)
            status.by_column[f"{column.table}.{column.column}"] = counts
            status.current += counts["current"]
            status.previous += counts["previous"]
            status.unknown += counts["unknown"]
    return status


async def rewrap_all(engine: AsyncEngine, keyring: Keyring, *, dry_run: bool = False) -> KeyStatus:
    """Re-wrap values under previous keys. Values under unknown keys are left alone (and counted)."""
    before = await key_status(engine, keyring)
    if dry_run or before.previous == 0:
        return before
    for column in ENCRYPTED_COLUMNS:
        last_id = None
        while True:
            async with engine.begin() as connection:
                rows = (
                    await connection.execute(
                        text(
                            f"SELECT id, {column.column} FROM {column.table} "  # noqa: S608 - fixed identifiers
                            f"WHERE {column.column} IS NOT NULL AND {_kid_sql(column)} <> :kid "
                            "AND (CAST(:after AS uuid) IS NULL OR id > CAST(:after AS uuid)) "
                            f"ORDER BY id LIMIT {BATCH_SIZE} FOR UPDATE"
                        ),
                        {"kid": keyring.current_kid, "after": last_id},
                    )
                ).all()
                for row_id, blob in rows:
                    if not keyring.knows(bytes(blob)[1 : 1 + KID_LEN]):
                        continue
                    rewrapped = keyring.rewrap(bytes(blob), context=column.context(row_id))
                    if rewrapped is not None:
                        await connection.execute(
                            text(f"UPDATE {column.table} SET {column.column} = :blob WHERE id = :id"),  # noqa: S608
                            {"blob": rewrapped, "id": row_id},
                        )
            if len(rows) < BATCH_SIZE:
                break
            last_id = rows[-1][0]
    return await key_status(engine, keyring)
