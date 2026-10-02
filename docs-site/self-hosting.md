# Self-hosting

DocExtract is one Docker image. Every role runs from it: `all` (API, workers and scheduler in one process — small
installs), or `api`, `worker` and `scheduler` separately (larger ones), plus `migrate`, `doctor` and `create-admin`.
The only infrastructure it needs is **PostgreSQL 16+** and somewhere to keep files (a volume, or any S3-compatible,
GCS or Azure bucket). Nothing calls home.

| Size | Topology | Guide |
|---|---|---|
| One server (2 vCPU, 4 GB RAM is plenty: the LLM provider is the bottleneck) | Docker Compose: PostgreSQL + `docextract all` + Caddy for HTTPS | [Docker Compose](#docker-compose) |
| A cluster | Helm: `api` (autoscaled), `worker` (scaled on queue depth), one `scheduler`, external PostgreSQL and object storage | [Kubernetes](#kubernetes-helm) |

The editions: the community edition (AGPL-3.0) has everything a company needs to run DocExtract for itself — the
pipeline, templates, review, API, webhooks, every storage backend and LLM provider, organizations, roles, OIDC sign-in,
2FA, your own storage bucket and LLM keys per organization. An Enterprise licence adds SAML single sign-on, SCIM,
audit-log export and custom roles ([licensing.md](licensing.md)).

## Docker Compose

```sh
git clone https://github.com/drex7001/DocExtract.git && cd DocExtract
cp deploy/.env.example deploy/.env      # fill in every secret: openssl rand -hex 32
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d
```

`deploy/docker-compose.yml` starts PostgreSQL (with the two database roles DocExtract needs, below), runs
`docextract migrate`, then `docextract all`. Missing secrets stop it with the variable's name. The image is built from
the checkout the first time (set `DOCEXTRACT_IMAGE` to use a published one).

### HTTPS with Caddy

Browsers only keep DocExtract's session cookie over HTTPS (unless the address is `localhost`). The `caddy` profile puts
[Caddy](https://caddyserver.com) in front, which gets and renews a certificate by itself:

```sh
# deploy/.env
DOCEXTRACT_DOMAIN=docextract.example.com          # DNS points here; ports 80 and 443 reachable
DOCEXTRACT_PUBLIC_BASE_URL=https://docextract.example.com
DOCEXTRACT_HTTP_PORT=127.0.0.1:8000               # the app itself only on localhost
DOCEXTRACT_FORWARDED_ALLOW_IPS=172.16.0.0/12,192.168.0.0/16,10.0.0.0/8   # trust Caddy's forwarded headers

docker compose -f deploy/docker-compose.yml --env-file deploy/.env --profile caddy up -d
```

`deploy/caddy/Caddyfile` compresses responses, allows 25 MB request bodies and logs as JSON. To use your own proxy
instead (nginx, Traefik, a cloud load balancer): send it to port 8000, allow 25 MB bodies, keep `Host`, and list the
proxy in `DOCEXTRACT_FORWARDED_ALLOW_IPS`. `scripts/smoke-caddy.sh` brings the whole stack up behind Caddy and checks
it.

### First steps

```sh
alias dx='docker compose -f deploy/docker-compose.yml --env-file deploy/.env exec app docextract'
dx doctor                                                   # configuration, database, storage, LLM keys, email…
dx create-admin --email you@example.com --org-name "Acme"   # a platform admin with an organization
```

Then sign in, create an API key (API keys page) and upload a document ([api.md](api.md)). The operator console at
`/admin` is for platform admins.

### What to configure

Everything is a `DOCEXTRACT_*` environment variable; `deploy/.env.example` lists them with comments.

| Area | Variables | Guide |
|---|---|---|
| Address | `DOCEXTRACT_PUBLIC_BASE_URL` (https), `DOCEXTRACT_FORWARDED_ALLOW_IPS` | above |
| Secrets | `DOCEXTRACT_SECRET_KEY`, `DOCEXTRACT_ENCRYPTION_MASTER_KEY` (32+ characters; rotate with `docextract rotate-keys`) — or `DOCEXTRACT_KMS_KEY_ARN` on AWS | [credential-rotation.md](ops/credential-rotation.md) |
| Database TLS | `?sslmode=verify-full&sslrootcert=/path/ca.pem` in both database URLs, or the CA inline in `DOCEXTRACT_DATABASE_CA_CERT_PEM` | [The database roles](#the-database-roles) |
| LLM providers | `DOCEXTRACT_OPENAI_API_KEY`, `…_ANTHROPIC_…`, `…_GEMINI_…`, a local OpenAI-compatible server, your own `llm.yaml` | [llm.md](llm.md) |
| Storage | `DOCEXTRACT_STORAGE_URL`, `DOCEXTRACT_STORAGE_OPTIONS_JSON` (default: the `appdata` volume) | [storage.md](storage.md) |
| Email | `DOCEXTRACT_EMAIL_BACKEND=smtp`, `DOCEXTRACT_SMTP_*` (verification, password reset, invitations) | [authentication.md](authentication.md) |
| Sign-in | `DOCEXTRACT_OIDC_*` (Google, Microsoft, any OIDC provider) | [authentication.md](authentication.md) |
| Rate limits | `DOCEXTRACT_RATE_LIMIT_BACKEND=valkey` + `DOCEXTRACT_VALKEY_URL` when several API processes run | [api.md](api.md) |
| Webhooks to your LAN | `DOCEXTRACT_WEBHOOK_ALLOW_PRIVATE_NETWORKS=true` | [webhooks.md](webhooks.md) |
| Metrics, traces, alerts | `DOCEXTRACT_METRICS_PORT`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `deploy/prometheus/alerts.yml` | [Monitoring](#monitoring) |
| Enterprise | `DOCEXTRACT_LICENSE_KEY` | [licensing.md](licensing.md) |

Without any LLM key the instance still runs: documents are processed by a built-in fake provider and come back empty
(`doctor` warns, the dashboard shows a banner).

### Scaling out on one host or several

`docextract all` is enough for most single-company installs. When it isn't, run the roles separately against the
same database and storage (object storage, not a local volume, once there is more than one host):

```sh
docextract api --port 8000            # behind your load balancer, as many as you like
docextract worker --concurrency 8     # extract, webhooks and email queues; add workers for throughput
docextract scheduler                  # exactly one: periodic jobs and cross-tenant maintenance
```

With several API processes, use Valkey for rate limits (`DOCEXTRACT_RATE_LIMIT_BACKEND=valkey`).

## Kubernetes (Helm)

The chart in `deploy/helm/docextract` runs `api`, `worker` and `scheduler` Deployments with read-only root file
systems as UID 10001. The API pods migrate the database in an init container before they start (pods starting
together take turns on a PostgreSQL advisory lock); workers and the scheduler wait until it's done.

```yaml
# my-values.yaml
image:
  repository: ghcr.io/drex7001/docextract
  tag: "0.1.0"
config:
  publicBaseUrl: https://docextract.example.com
  storageUrl: s3://my-company-docextract/prod      # object storage: several pods share it
  emailBackend: smtp
  smtpHost: smtp.example.com
  emailFrom: DocExtract <docextract@example.com>
secrets:
  existingSecret: docextract                        # create it with your secret manager (below)
ingress:
  enabled: true
  className: nginx
  annotations:
    nginx.ingress.kubernetes.io/proxy-body-size: 25m
    cert-manager.io/cluster-issuer: letsencrypt
  hosts:
    - host: docextract.example.com
      paths: [{path: /, pathType: Prefix}]
  tls:
    - secretName: docextract-tls
      hosts: [docextract.example.com]
serviceAccount:
  annotations:
    eks.amazonaws.com/role-arn: arn:aws:iam::123456789012:role/docextract   # bucket access without keys
worker:
  keda:
    enabled: true            # needs KEDA; scales workers on waiting + running jobs
    maxReplicaCount: 20
podMonitor:
  enabled: true              # needs the Prometheus Operator
```

```sh
kubectl create secret generic docextract \
  --from-literal=DOCEXTRACT_DATABASE_URL='postgresql+asyncpg://docextract_app:…@db:5432/docextract' \
  --from-literal=DOCEXTRACT_ADMIN_DATABASE_URL='postgresql+asyncpg://docextract_admin:…@db:5432/docextract' \
  --from-literal=DOCEXTRACT_SECRET_KEY="$(openssl rand -hex 32)" \
  --from-literal=DOCEXTRACT_ENCRYPTION_MASTER_KEY="$(openssl rand -hex 32)" \
  --from-literal=DOCEXTRACT_OPENAI_API_KEY='sk-…' \
  --from-literal=DOCEXTRACT_KEDA_CONNECTION='postgresql://docextract_app:…@db:5432/docextract?sslmode=require'
helm install docextract deploy/helm/docextract -f my-values.yaml --wait
kubectl exec deploy/docextract-api -- docextract doctor
kubectl exec -it deploy/docextract-api -- docextract create-admin --email you@example.com --org-name Acme
```

| Value | Default | |
|---|---|---|
| `api.autoscaling` | on, 2–6 pods at 70 % CPU | HorizontalPodAutoscaler |
| `api.pdb` | `minAvailable: 1` | PodDisruptionBudget |
| `worker.concurrency`, `worker.queues` | 4, all worker queues | Jobs per pod; a dedicated `extract` pool is `queues: [extract]` |
| `worker.keda` | off | ScaledObject on `procrastinate_jobs` (waiting + running) per `jobsPerReplica` |
| `worker.terminationGracePeriodSeconds` | 130 | Workers finish in-flight jobs for up to 120 s |
| `config.storageUrl` | empty → `file:///data` on a PVC | Use object storage for more than one pod per role |
| `llmRouting` | empty | Your own `llm.yaml`, mounted as a ConfigMap |
| `config.metricsPort` | 9100 | `/metrics` on every pod; `podMonitor.enabled` scrapes it |
| `migrate.enabled` | true | false: run `docextract migrate` yourself; every pod then waits for it |

The chart creates no database. Use a managed PostgreSQL 16+ (with point-in-time recovery) and create the roles below.
`scripts/smoke-helm.sh` installs the chart on a throwaway kind cluster and checks it (CI does too).

## The database roles

DocExtract uses two roles (D-003): `docextract_admin` owns the tables (migrations, `doctor`, the scheduler's
cross-tenant jobs, the operator console) and reads past row-level security through an `admin_access` policy on every
protected table — it needs **no BYPASSRLS**, which managed services such as RDS can't grant (D-043);
`docextract_app` owns nothing and is subject to row-level security on every tenant table — every request and job runs
as it. Compose creates both (`deploy/postgres/init/01-roles.sh`).

On a managed PostgreSQL (RDS, Cloud SQL, Azure), let DocExtract create them as the master user — roles, passwords and
the database come from the two URLs; run it again any time to reset the passwords from them:

```sh
DOCEXTRACT_BOOTSTRAP_USER=postgres DOCEXTRACT_BOOTSTRAP_PASSWORD=… docextract bootstrap-db
docextract migrate
```

or by hand:

```sql
CREATE ROLE docextract_admin LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '…';
CREATE ROLE docextract_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE PASSWORD '…';
GRANT docextract_admin TO CURRENT_USER WITH INHERIT FALSE, SET TRUE;  -- PostgreSQL 16: to own the database
CREATE DATABASE docextract OWNER docextract_admin;
REVOKE ALL ON DATABASE docextract FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE docextract TO docextract_app;
```

`docextract doctor` verifies that the app role can't bypass row-level security (nor inherit the admin role) and that
the admin role passes it on every table.

**TLS to the database**: put libpq's parameters in both URLs — `?sslmode=verify-full&sslrootcert=/etc/ssl/rds.pem`
(`require` encrypts without checking the server; `verify-full` also checks the certificate and host name). They work
for both drivers (the API's asyncpg and the worker's psycopg). Where a file can't be mounted, put the CA certificate's
PEM text in `DOCEXTRACT_DATABASE_CA_CERT_PEM` instead.

## Monitoring

- `/healthz` (liveness) and `/readyz` (database and storage reachable) on the API port.
- Prometheus metrics on `DOCEXTRACT_METRICS_PORT` in every role: HTTP, pipeline, queue depth, LLM calls / latency /
  spend / tokens / breakers, webhooks, billing. Publish the port privately. The Grafana dashboard is in
  `deploy/grafana/docextract.json` ([README](../deploy/grafana/README.md)).
- Traces over OTLP/HTTP when `OTEL_EXPORTER_OTLP_ENDPOINT` is set.
- JSON logs on stdout, one line per request (`request_id`) and per job.
- **Alerts**: `deploy/prometheus/alerts.yml` (Prometheus `rule_files`, or `prometheusRule.enabled` in the Helm chart),
  each linked to its runbook in [ops/](ops/README.md).
- **Status**: `https://<host>/status` (public; `GET /api/internal/status` for status-page services) — extraction shows
  *degraded* while no LLM provider is available; uploads keep being accepted.

## Backups

Back up PostgreSQL (everything except files), the storage (originals, page images) and, separately, the key that
encrypts stored secrets (`DOCEXTRACT_ENCRYPTION_MASTER_KEY`): webhook secrets, 2FA secrets, storage credentials and LLM
keys in the database are unreadable without it. Dump as the admin role with `--enable-row-security` (row-level security
is forced). Commands, restores and the monthly drill (`scripts/backup-restore-drill.sh`):
[ops/backup-restore.md](ops/backup-restore.md).

## Upgrading

See [upgrading.md](upgrading.md): back up, pull the new version, restart (migrations run before the app starts),
`docextract doctor`.

## Telemetry

None. `DOCEXTRACT_TELEMETRY_ENABLED` exists but does nothing; a future opt-in ping would send only the version,
edition and a rough page-volume bucket.
