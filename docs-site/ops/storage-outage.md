# Runbook: object storage outage

Alert: **DocExtractNotReady** (page) when the platform store fails `/readyz`'s probe.

Files (originals, page images, exports' temporary files) live in the `BlobStore`: a local directory, S3 (the Cloud),
GCS or Azure — and, for organizations that bring their own bucket (D-042), in that bucket.

## Behaviour (§18)

- **Uploads fail fast** with 503 `storage_unavailable` (a public error code clients retry); nothing is half-written —
  the database row is committed only after the file is stored, and an orphaned file is swept later.
- **Processing**: a worker that can't read a document's file raises an infrastructure error; Procrastinate retries,
  the last attempt fails the extraction (re-run it later).
- **Page images and downloads** fail in the dashboard (signed links point at the store).
- **Retention** leaves documents alone while their store fails and retries next hour.

## Respond

1. `docextract doctor` → `storage` (write, read and delete a probe object) — for the platform store.
2. **S3 (Cloud)**: the AWS Health dashboard for the region; the task role's permissions (`s3:GetObject/PutObject/
   DeleteObject/ListBucket` on the bucket, `kms:GenerateDataKey/Decrypt` on the data key — a changed key policy breaks
   SSE-KMS); the bucket policy (TLS only); the S3 gateway endpoint and route tables if only the VPC can't reach it.
3. **Local directory (Compose)**: disk full or the volume unmounted — `df -h`, `docker compose exec app ls /data`.
4. **S3-compatible / MinIO-like gateways**: credentials expired, clock skew (signatures fail with `RequestTimeTooSkewed`).
5. **One organization's own bucket** (BYO storage): only that organization's uploads and reads fail; others are fine.
   Settings → Storage shows the last probe; the organization fixes its credentials or bucket (the dashboard tests them
   before saving) or switches back to the platform store (documents stay where they were written).

## After

Re-run failed extractions (dashboard → documents → failed → re-run, or the operator console's re-queue by failure
code). If objects were lost (not just unreachable), restore them from versioning or the backup —
[backup-restore.md](backup-restore.md).
