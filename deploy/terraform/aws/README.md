# DocExtract Cloud on AWS (Terraform)

The Cloud deployment of [ARCHITECTURE.md §3.3](../../../ARCHITECTURE.md) as a Terraform module — the same image
self-hosters run, with `DEPLOYMENT_MODE=cloud`. Decisions: D-043 (KMS-wrapped secrets, no BYPASSRLS, the WAF on
CloudFront). Runbooks: [docs-site/ops/](../../../docs-site/ops/README.md).

```
            ┌──────────── us-east-1 ────────────┐
client ───► │ CloudFront (cache /assets/*) + WAF │ ───► ALB (CloudFront prefix list + secret header only)
            └────────────────────────────────────┘          │
                                                            ▼            private subnets
                         ┌──────────────── ECS Fargate (arm64) ───────────────────────┐
                         │ api ×2-10 (CPU)   worker ×1-20 (WorkerJobs/task)   scheduler │
                         └─────┬──────────────────┬─────────────────────┬──────────────┘
                               ▼                  ▼                     ▼
              RDS PostgreSQL 16 (TLS verify-full, PITR)   S3 (SSE-KMS, versioned)   ElastiCache Valkey (TLS)
              Secrets Manager · KMS (data key, envelope key) · SES · CloudWatch alarms → SNS
```

| Component | Resource |
|---|---|
| api / worker / scheduler | ECS Fargate services; migrations in the API task's init container, workers and the scheduler wait for `migrate --check` |
| worker autoscaling | target tracking on `WorkerJobs ÷ running tasks` — the scheduler prints `WorkerJobs` as CloudWatch Embedded Metric Format (`DOCEXTRACT_CLOUDWATCH_METRICS_NAMESPACE`) |
| database | RDS PostgreSQL 16, encrypted, `rds.force_ssl`, point-in-time recovery (14 days), the master password managed by RDS |
| storage | S3 with SSE-KMS and a bucket key, versioned (30 days of previous versions), TLS only, access logs |
| rate limits | ElastiCache for Valkey, TLS + auth token |
| secrets | Secrets Manager: `<name>/app` (generated) and `<name>/operator` (LLM and Paddle keys you set) |
| encryption | KMS: `data` (storage at rest) and `envelope` (`DOCEXTRACT_KMS_KEY_ARN`: the app's stored secrets, D-043) |
| email | SES domain identity with DKIM and a MAIL FROM domain; SMTP credentials of a send-only IAM user |
| edge | CloudFront (TLS 1.2+, HTTP/3) with WAF (IP reputation, common rules, known bad inputs, per-IP rate limits); ALB with TLS 1.3 policy |
| alarms | 5xx ratio, latency, unhealthy targets, queue backlog, silent scheduler, database CPU / storage / memory, Valkey memory → SNS |

## First deployment

1. **Copy** [`examples/production`](examples/production/main.tf), configure a remote state backend and fill in
   `terraform.tfvars` (see `terraform.tfvars.example`; pin `image` to a release, ideally by digest).
2. `terraform init && terraform apply`. With `route53_zone_id` the certificates, the app's alias and SES's DNS
   records are created; without it, pass both certificate ARNs and create the records listed in the `dns_records`
   output yourself.
3. **Create the database roles** — once, as the RDS master user (no superuser, no BYPASSRLS needed, D-043):
   run the `run_task` output (`docextract bootstrap-db`). The API tasks then migrate on start.
4. **Set the provider keys** in the `operator` secret (JSON keys `DOCEXTRACT_OPENAI_API_KEY`, …, and the Paddle keys
   when `billing.enabled`), then `aws ecs update-service --force-new-deployment` for api, worker and scheduler.
5. **Check**: run `doctor` with the same `run_task` command (override the command with `["doctor"]`): database,
   migrations, RLS, KMS round trip, storage, email, LLM. Open `https://<domain_name>/status`.
6. **Before launch**: request SES production access (new accounts are in the sandbox), confirm the alarm topic's email
   subscription, create the first platform admin (`run_task` with `["create-admin", "--email", "…",
   "--password-stdin"]` or sign up and promote), and run the backup drill against a restored snapshot
   ([backup-restore.md](../../../docs-site/ops/backup-restore.md)).

Upgrades: change `image` and apply; the API tasks migrate before serving (forward-only migrations,
[upgrading.md](../../../docs-site/upgrading.md)).

## Verification without an AWS account

The module is checked offline in CI (job `terraform`): `terraform fmt -check`, `terraform validate` (through the
example), `terraform test` with mocked providers ([tests/stack.tftest.hcl](tests/stack.tftest.hcl): encryption,
privacy, TLS, the CloudFront-only edge, the WAF, hardened tasks, secrets never in plain environment, worker scaling),
`tflint` with the AWS ruleset, and Trivy's IaC checks (accepted findings carry `#trivy:ignore` with the reason).

```sh
cd deploy/terraform/aws
terraform init -backend=false && terraform test
(cd examples/production && terraform init -backend=false && terraform validate)
tflint --init && tflint --recursive
```

Nothing here has been applied to a real account yet: the first apply is the time to watch for quota limits (Fargate
vCPUs, Elastic IPs), SES sandbox, and CloudFront's propagation (15-20 minutes).
