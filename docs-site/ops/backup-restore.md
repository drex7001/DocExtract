# Runbook: backup and restore

Targets (§18): RPO 5 minutes (point-in-time recovery), RTO 4 hours; backups **tested monthly by restoring to a scratch
database** — `scripts/backup-restore-drill.sh` does it end to end and runs in CI (job `backup-drill`).

## What makes a complete backup

| Part | Why | Cloud (Terraform) | Self-host |
|---|---|---|---|
| PostgreSQL | everything but files | RDS automated backups + PITR (14 days), snapshots | `pg_dump` (below), or your managed service's PITR |
| Object storage | originals, page images | S3 versioning (previous versions 30 days); add cross-region replication or AWS Backup for disasters | copy of the storage directory / bucket |
| The key that wraps stored secrets | without it TOTP secrets, webhook secrets, organizations' LLM keys and bucket credentials are unreadable | the KMS envelope key (never delete it; deletion has a 30-day window) | `DOCEXTRACT_ENCRYPTION_MASTER_KEY` (+ previous keys), kept apart from the database backup |
| Configuration | to run the restored copy | Terraform state + the two secrets | `.env`, `llm.yaml`, Helm values |

`SECRET_KEY` needn't be identical after a restore (sessions and links simply end); the encryption key must be.

## Self-hosted: dump and restore

Dump **as the admin role** — it owns the tables and passes Row-Level Security through its policies (D-043). With
FORCE RLS a dump must say `--enable-row-security`: without it `pg_dump` refuses (or, as a role with no policy,
dumps nothing), which is the trap the drill guards against.

```sh
# Compose: the postgres service has the client tools
docker compose exec -T postgres pg_dump -U docextract_admin --format=custom --enable-row-security docextract \
  > docextract-$(date -u +%Y%m%dT%H%MZ).dump
docker run --rm -v docextract_appdata:/data:ro -v "$PWD:/backup" busybox tar czf /backup/storage.tgz -C /data .
```

Restore into an empty database owned by the admin role, with both roles present (`deploy/postgres/init/01-roles.sh` or
`docextract bootstrap-db`):

```sh
pg_restore --no-owner --role=docextract_admin --enable-row-security --exit-on-error -d docextract docextract.dump
tar xzf storage.tgz -C /path/of/DOCEXTRACT_STORAGE_URL
docextract doctor          # database, migrations, RLS, encryption (keys known), storage
```

Then start the app on the restored copy — `docextract migrate` first if the image is newer than the backup.

## AWS: RDS and S3

**Point-in-time restore** creates a new instance (the old one stays until you delete it):

```sh
aws rds restore-db-instance-to-point-in-time --source-db-instance-identifier <name> \
  --target-db-instance-identifier <name>-restored --restore-time 2026-10-02T09:55:00Z \
  --db-subnet-group-name <name> --vpc-security-group-ids <db security group> --db-parameter-group-name <name>-postgres16 \
  --no-publicly-accessible
aws rds wait db-instance-available --db-instance-identifier <name>-restored
```

Swap it in by renaming (`modify-db-instance --new-db-instance-identifier`: rename the broken one away, the restored one
to `<name>` — the endpoint follows the name, so the URLs in the `app` secret stay valid), or bring it under Terraform
with `terraform import` / `moved` blocks after the incident. Restart the services; `doctor` (run task) checks it.

**A deleted or overwritten object**: S3 keeps previous versions for 30 days.

```sh
aws s3api list-object-versions --bucket <name>-documents-<account> --prefix documents/org_…/ext_…/
aws s3api copy-object --bucket <bucket> --key <key> --copy-source "<bucket>/<key>?versionId=<id>"
```

Documents purged by retention are meant to be gone: don't restore them into production (their database rows say
`purged_at`).

## The monthly drill

On a scratch copy, never the production database:

- **Self-host / CI**: `bash scripts/backup-restore-drill.sh` — seeds an instance (documents through the pipeline, an
  encrypted secret), dumps it as the admin role, restores into a scratch database and directory, serves it with
  `docextract api` and checks row counts, the doctor's database / migration / RLS / encryption / storage checks, the
  app role's isolation, that every secret decrypts, every live file exists, and the API reads documents back. Point
  `scripts/backup_restore_drill.py backup|restore|verify` at your own deployment's URLs to drill real data.
- **Cloud**: restore the latest snapshot to a scratch instance (above, `--target-db-instance-identifier <name>-drill`),
  run the jobs task's `doctor` against it with the scratch URLs, compare a few row counts with production, check a
  sample of documents' files exist in S3, then delete the scratch instance. Record the time taken — that's the RTO.

Results of 2026-10-02 (CI and local): dump 0.3 s, restore 0.4 s, all 15 checks green, on a seeded instance; real
databases scale roughly with their size (pg_restore ~ 100–300 MB/min on small instances).
