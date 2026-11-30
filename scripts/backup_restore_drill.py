"""Backup / restore drill (ARCHITECTURE.md §18: "backups tested monthly by restoring to a scratch DB"; runbook
docs-site/ops/backup-restore.md). `scripts/backup-restore-drill.sh` runs it end to end on a seeded instance; pointed at
a real deployment (`drill` with the same environment) it backs up, restores into a scratch database next to it and
proves the copy works — nothing is written to the source.

Steps, each timed:
1. **backup** — `pg_dump --format=custom --enable-row-security` as the admin role (no superuser, as on RDS: the
   `admin_access` policies let it read every row, D-043) + a tar of the file storage; a manifest records every
   table's row count and every stored object's size;
2. **restore** — a scratch database owned by the admin role, `pg_restore --no-owner --role=<admin>
   --enable-row-security`, the storage unpacked into a scratch directory;
3. **verify** — the doctor's database, migration, RLS, encryption and storage checks on the copy, row counts equal to
   the manifest, the app role still sees nothing without an organization, every stored secret decrypts with
   the master key, every live document's file exists, and the API answers on the restored copy (/readyz, the
   documents of the seeded key).

pg_dump / pg_restore come from the pinned postgres:16 image (`docker run`), so the drill needs only Docker and uv.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

POSTGRES_IMAGE = "postgres:16-bookworm@sha256:cd0e9518bda5f2ea667ff84d22795d089720c883f288e215d97ce57437e8ef37"


def _pg_tool(args: list[str], url: str, mounts: dict[Path, str]) -> None:
    """Run a PostgreSQL client tool from the pinned image against `url` (asyncpg URL), as its user."""
    parts = urlsplit(url)
    linux = platform.system() == "Linux"
    host = parts.hostname or "127.0.0.1"
    if host in ("127.0.0.1", "localhost") and not linux:
        host = "host.docker.internal"  # Docker Desktop: the host's loopback
    command = ["docker", "run", "--rm", "-e", f"PGPASSWORD={unquote(parts.password or '')}"]
    command += ["--network", "host"] if linux else ["--add-host", "host.docker.internal:host-gateway"]
    for source, target in mounts.items():
        command += ["-v", f"{source}:{target}"]
    command += [POSTGRES_IMAGE, *args, "-h", host, "-p", str(parts.port or 5432), "-U", unquote(parts.username or "")]
    subprocess.run(command, check=True)  # noqa: S603 - fixed tool, arguments from our own settings


def _database(url: str) -> str:
    return urlsplit(url).path.lstrip("/")


def _with_database(url: str, name: str) -> str:
    parts = urlsplit(url)
    return parts._replace(path=f"/{name}").geturl()


async def _counts(admin_url: str) -> dict[str, int]:
    import asyncpg

    connection = await asyncpg.connect(admin_url.replace("postgresql+asyncpg", "postgresql"))
    try:
        await connection.execute("SET row_security = on")  # the admin role reads through its policies
        tables = [
            row["tablename"]
            for row in await connection.fetch(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
            )
        ]
        return {
            table: int(await connection.fetchval(f'SELECT count(*) FROM "{table}"'))  # noqa: S608 - catalog names
            for table in tables
        }
    finally:
        await connection.close()


def _storage_manifest(root: Path) -> dict[str, int]:
    return {str(path.relative_to(root)): path.stat().st_size for path in sorted(root.rglob("*")) if path.is_file()}


def backup(args: argparse.Namespace, timings: dict[str, float]) -> dict[str, Any]:
    out = Path(args.backup_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    _pg_tool(
        [
            "pg_dump",
            "--format=custom",
            "--enable-row-security",
            "--file=/backup/database.dump",
            f"--dbname={_database(args.admin_url)}",
        ],
        args.admin_url,
        {out: "/backup"},
    )
    timings["database dump"] = time.monotonic() - started
    started = time.monotonic()
    storage = Path(args.storage_dir)
    with tarfile.open(out / "storage.tar.gz", "w:gz") as archive:
        archive.add(storage, arcname="storage")
    timings["storage archive"] = time.monotonic() - started
    manifest = {
        "counts": asyncio.run(_counts(args.admin_url)),
        "objects": _storage_manifest(storage),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return manifest


async def _recreate(admin_url: str, superuser_url: str | None, name: str, app_role: str) -> None:
    """The scratch database, owned by the admin role (created by the superuser when given, else by the admin role
    itself, which then needs CREATEDB)."""
    import asyncpg

    owner = unquote(urlsplit(admin_url).username or "")
    maintenance = (superuser_url or admin_url).replace("postgresql+asyncpg", "postgresql")
    connection = await asyncpg.connect(_with_database(maintenance, "postgres"))
    try:
        await connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await connection.execute(f'CREATE DATABASE "{name}" OWNER "{owner}"')
        await connection.execute(f'REVOKE ALL ON DATABASE "{name}" FROM PUBLIC')
        await connection.execute(f'GRANT CONNECT, TEMPORARY ON DATABASE "{name}" TO "{app_role}"')
    finally:
        await connection.close()


def restore(args: argparse.Namespace, timings: dict[str, float]) -> None:
    backup_dir = Path(args.backup_dir).resolve()
    app_role = unquote(urlsplit(args.app_url).username or "")
    admin_role = unquote(urlsplit(args.admin_url).username or "")
    restored_admin, _, _ = _restored(args)
    started = time.monotonic()
    asyncio.run(_recreate(args.admin_url, args.superuser_url, args.scratch_db, app_role))
    _pg_tool(
        [
            "pg_restore",
            "--no-owner",
            f"--role={admin_role}",
            "--enable-row-security",
            "--exit-on-error",
            f"--dbname={args.scratch_db}",
            "/backup/database.dump",
        ],
        restored_admin,
        {backup_dir: "/backup"},
    )
    timings["database restore"] = time.monotonic() - started
    started = time.monotonic()
    storage = Path(args.scratch_storage).resolve()
    storage.mkdir(parents=True, exist_ok=True)
    with tarfile.open(backup_dir / "storage.tar.gz") as archive:
        archive.extractall(storage, filter="data")
    timings["storage restore"] = time.monotonic() - started


async def _verify_database(admin_url: str, app_url: str, manifest: dict[str, Any], storage: Path) -> dict[str, bool]:
    import asyncpg
    from pydantic import SecretStr

    from docextract.config import Settings
    from docextract.doctor import Status, run_doctor
    from docextract.plugins import load_plugins
    from docextract.security.envelope import ENCRYPTED_COLUMNS, Keyring

    checks: dict[str, bool] = {}
    counts = await _counts(admin_url)
    differing = {
        table: (manifest["counts"].get(table), count)
        for table, count in counts.items()
        if manifest["counts"].get(table) != count
    }
    checks["every table has the backed-up row count"] = not differing and set(counts) == set(manifest["counts"])
    if differing:
        print(f"row counts differ: {differing}", file=sys.stderr)

    settings = Settings(
        database_url=app_url,
        admin_database_url=admin_url,
        secret_key=SecretStr(os.environ["DOCEXTRACT_SECRET_KEY"]),
        encryption_master_key=SecretStr(os.environ["DOCEXTRACT_ENCRYPTION_MASTER_KEY"]),
        storage_url=f"file://{storage}",
    )
    results = {result.name: result for result in await run_doctor(settings, load_plugins(settings))}
    for name in (
        "database.app",
        "database.admin",
        "migrations",
        "rls.app_role",
        "rls.tenant_tables",
        "rls.admin_role",
        "encryption",
        "storage",
    ):
        ok = name in results and results[name].status is Status.OK
        checks[f"doctor: {name}"] = ok
        if not ok and name in results:
            print(f"doctor {name}: {results[name].status} {results[name].message}", file=sys.stderr)

    app = await asyncpg.connect(app_url.replace("postgresql+asyncpg", "postgresql"))
    admin = await asyncpg.connect(admin_url.replace("postgresql+asyncpg", "postgresql"))
    try:
        checks["the app role sees no tenant rows without an organization"] = (
            await app.fetchval("SELECT count(*) FROM organizations") == 0
            and await app.fetchval("SELECT count(*) FROM extractions") == 0
        )
        keyring = Keyring.from_settings(settings)
        secrets, broken = 0, 0
        for column in ENCRYPTED_COLUMNS:
            rows = await admin.fetch(
                f'SELECT id, "{column.column}" AS blob FROM "{column.table}" WHERE "{column.column}" IS NOT NULL'  # noqa: S608
            )
            for row in rows:
                secrets += 1
                try:
                    keyring.decrypt(bytes(row["blob"]), context=column.context(row["id"]))
                except Exception:
                    broken += 1
        checks[f"all {secrets} stored secrets decrypt with the master key"] = secrets > 0 and broken == 0
        keys = [
            row["storage_key"]
            for row in await admin.fetch("SELECT storage_key FROM extractions WHERE storage_key IS NOT NULL")
        ]
        missing = [key for key in keys if not (storage / key).is_file()]
        checks[f"all {len(keys)} live documents' files are restored"] = bool(keys) and not missing
    finally:
        await app.close()
        await admin.close()
    return checks


async def _verify_api(api: str, key: str) -> dict[str, bool]:
    import httpx

    async with httpx.AsyncClient(base_url=api, timeout=30) as client:
        ready = await client.get("/readyz")
        listing = await client.get("/v1/extractions", headers={"Authorization": f"Bearer {key}"})
        items = listing.json().get("data", []) if listing.status_code == 200 else []
        detail_ok = False
        if items:
            detail = await client.get(f"/v1/extractions/{items[0]['id']}", headers={"Authorization": f"Bearer {key}"})
            detail_ok = detail.status_code == 200 and detail.json().get("status") in ("completed", "needs_review")
    return {
        "the restored API is ready (/readyz)": ready.status_code == 200,
        "the seeded key lists its documents on the restored copy": len(items) >= 1,
        "a restored document reads back with its result": detail_ok,
    }


def _restored(args: argparse.Namespace) -> tuple[str, str, Path]:
    return (
        _with_database(args.admin_url, args.scratch_db),
        _with_database(args.app_url, args.scratch_db),
        Path(args.scratch_storage).resolve() / "storage",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=["backup", "restore", "verify"])
    parser.add_argument("--admin-url", default=os.environ.get("DOCEXTRACT_ADMIN_DATABASE_URL"))
    parser.add_argument("--app-url", default=os.environ.get("DOCEXTRACT_DATABASE_URL"))
    parser.add_argument("--superuser-url", default=os.environ.get("DRILL_SUPERUSER_URL"))
    parser.add_argument("--storage-dir", help="The file storage to back up (DOCEXTRACT_STORAGE_URL's directory).")
    parser.add_argument("--backup-dir", required=True)
    parser.add_argument("--scratch-db", default="docextract_restore_drill")
    parser.add_argument("--scratch-storage", required=True, help="Where the storage is unpacked.")
    parser.add_argument("--api", help="An API serving the restored copy (verify).")
    parser.add_argument("--api-key", help="A key of the seeded organization (verify).")
    parser.add_argument("--report", help="Write the result as JSON here (verify).")
    args = parser.parse_args()
    timings_file = Path(args.backup_dir) / "timings.json"
    timings: dict[str, float] = json.loads(timings_file.read_text()) if timings_file.exists() else {}
    if args.step == "backup":
        manifest = backup(args, timings)
        print(f"backup: {len(manifest['counts'])} tables, {len(manifest['objects'])} stored objects")
    elif args.step == "restore":
        restore(args, timings)
        print(f"restored into {args.scratch_db} and {args.scratch_storage}")
    else:
        manifest = json.loads((Path(args.backup_dir) / "manifest.json").read_text())
        restored_admin, restored_app, storage = _restored(args)
        started = time.monotonic()
        checks = asyncio.run(_verify_database(restored_admin, restored_app, manifest, storage))
        if args.api and args.api_key:
            checks.update(asyncio.run(_verify_api(args.api, args.api_key)))
        timings["verification"] = time.monotonic() - started
        result = {"timings_s": {key: round(value, 2) for key, value in timings.items()}, "checks": checks}
        print(json.dumps(result, indent=2))
        if args.report:
            Path(args.report).write_text(json.dumps(result, indent=2))
        timings_file.write_text(json.dumps(timings))
        sys.exit(0 if all(checks.values()) else 1)
    timings_file.write_text(json.dumps(timings))


if __name__ == "__main__":
    main()
