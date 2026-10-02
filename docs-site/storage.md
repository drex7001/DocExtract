# Storage configuration

DocExtract stores each uploaded original, and (from the processing pipeline) rendered page images and
page text, in one object store. Pick it with `DOCEXTRACT_STORAGE_URL`; everything else about the backend
goes into `DOCEXTRACT_STORAGE_OPTIONS_JSON`.

| `DOCEXTRACT_STORAGE_URL` | Backend | Works with |
|---|---|---|
| `file:///data` (default) | Local directory | Single-node self-host (the Compose `appdata` volume) |
| `s3://bucket/optional/prefix` | S3 API | AWS S3, Cloudflare R2, Backblaze B2, Wasabi, DigitalOcean Spaces, Hetzner, SeaweedFS, Garage, Ceph RGW |
| `gs://bucket/optional/prefix` | Google Cloud Storage | GCS |
| `az://container/optional/prefix` | Azure Blob Storage | Azure |

Never put credentials in the URL; the settings refuse it.

## Options

`DOCEXTRACT_STORAGE_OPTIONS_JSON` is a JSON object of [obstore](https://developmentseed.org/obstore/)
settings for the backend, plus HTTP client options (`allow_http`, `timeout`, `connect_timeout`,
`proxy_url`, …). Values may be strings, numbers or booleans.

```sh
# Cloudflare R2
DOCEXTRACT_STORAGE_URL=s3://invoices
DOCEXTRACT_STORAGE_OPTIONS_JSON={"endpoint": "https://<account>.r2.cloudflarestorage.com", "region": "auto", "access_key_id": "…", "secret_access_key": "…"}

# AWS S3 with an IAM role (ECS task role, EKS IRSA, instance profile): no keys needed
DOCEXTRACT_STORAGE_URL=s3://docextract-prod/uploads
DOCEXTRACT_STORAGE_OPTIONS_JSON={"region": "eu-west-1"}

# Google Cloud Storage with a service-account key (or workload identity: omit the key)
DOCEXTRACT_STORAGE_URL=gs://docextract-prod
DOCEXTRACT_STORAGE_OPTIONS_JSON={"service_account_key": "<the key file's JSON, as a string>"}

# Azure Blob Storage
DOCEXTRACT_STORAGE_URL=az://docextract
DOCEXTRACT_STORAGE_OPTIONS_JSON={"account_name": "mystorage", "account_key": "…"}
```

Platform credentials (IAM roles, workload identity, managed identity) are picked up automatically from
the standard `AWS_*`, `GOOGLE_*` and `AZURE_*` environment variables.

The credentials need: put, get, list and delete on the bucket or prefix. DocExtract never creates or
deletes buckets.

## Page images in the browser

The review screen loads page images through short-lived presigned URLs, so the browser must be able to
reach the storage endpoint. If the API reaches storage at an internal address (for example
`http://seaweedfs:8333` inside Compose), set the address browsers use:

```sh
DOCEXTRACT_STORAGE_PUBLIC_ENDPOINT=https://s3.docextract.example.com
```

It is used to sign URLs and is added to the dashboard's Content-Security-Policy `img-src`. With
`file://` storage, images and downloads come from the app itself (`/files/<token>`, an HMAC-signed,
five-minute link), so there is nothing to configure.

Originals are always served as downloads (`Content-Disposition: attachment`), never rendered inline.

## Bundled S3-compatible storage (SeaweedFS)

`deploy/docker-compose.s3.yml` adds [SeaweedFS](https://github.com/seaweedfs/seaweedfs) (Apache-2.0) and
points the app at it:

```sh
# in deploy/.env
DOCEXTRACT_S3_ACCESS_KEY_ID=docextract
DOCEXTRACT_S3_SECRET_ACCESS_KEY=<openssl rand -hex 24>
DOCEXTRACT_STORAGE_PUBLIC_ENDPOINT=http://localhost:8333   # or your public https URL

docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.s3.yml --env-file deploy/.env up -d
```

For the development stack: `docker compose -f compose.yaml -f deploy/docker-compose.s3.yml up` with the
two `DOCEXTRACT_S3_*` variables exported. MinIO is not shipped: its community edition is in
source-only maintenance.

## Object layout

The same for every backend and for bring-your-own buckets:

```
<prefix>/org_<organization id>/ext_<extraction id>/original.<pdf|jpg|png|webp|heic>
<prefix>/org_<organization id>/ext_<extraction id>/pages/p001.jpg
<prefix>/org_<organization id>/ext_<extraction id>/text/p001.txt
```

`DELETE /v1/extractions/{id}` removes the extraction's whole folder immediately.

## Your organization's own bucket

Settings → Storage (owners and admins; the Scale and Enterprise plans in the cloud, every organization self-hosted):
an organization keeps its new documents in its own S3, S3-compatible, GCS or Azure bucket. Enter the URL and its
credentials; DocExtract writes, reads back and deletes a test object, stores the options encrypted
(`storage_configs`, rotated by `docextract rotate-keys`) and sends new documents there. **Test connection** runs the
check without saving.

- Every document is read, linked, deleted and purged where it was written (`extractions.storage_config_id`):
  switching buckets, or back to the platform store, leaves existing documents where they are and readable.
  Saving the same URL again replaces its credentials (rotation; secrets left as `••••` keep their value).
- Page images and downloads from an organization's bucket go through the app (`/files/byo/<token>`, five
  minutes), so the bucket stays private and needs no CORS or public endpoint.
- Accepted options are an allow-list: credentials, region, endpoint, server-side encryption, path/virtual-host
  style; nothing that reads files on the server or redirects credential lookups. Custom endpoints never resolve to
  cloud-metadata or link-local addresses. In the cloud the bucket's own credentials are required (the platform's are
  never used for it), endpoints must be `https://` on public addresses, and `allow_http` is refused; self-hosted
  instances may use LAN endpoints, plain HTTP and ambient credentials. (The endpoint's addresses are checked when the
  store is opened; DNS that changes afterwards is the bucket owner's responsibility.)
- If an organization's bucket fails, only its documents are affected: uploads answer `503 storage_unavailable`,
  and the retention purge skips it and retries next hour. The orphan sweep doesn't list organizations' buckets: add a
  lifecycle rule there if you want a second safety net.

## Checking the configuration

`docextract doctor` writes, reads back and deletes a probe object (under `.docextract-healthcheck/`)
and reports what failed. `/readyz` checks that storage is reachable (no writes) and returns 503 when it
isn't. While storage is down, uploads fail fast with `503 storage_unavailable`; nothing half-written is
left behind.
