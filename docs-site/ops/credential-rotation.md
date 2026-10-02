# Runbook: credential rotation

Rotate on schedule (yearly at least), when someone with access leaves, and at once after a suspected leak. Cloud names
refer to the Terraform ([deploy/terraform/aws](../../deploy/terraform/aws/README.md)): generated values live in the
`<name>/app` secret, human-provided ones in `<name>/operator`; after changing a secret, redeploy the services
(`aws ecs update-service --cluster <name> --service <api|worker|scheduler> --force-new-deployment`).

| Credential | Effect of rotating | How |
|---|---|---|
| `SECRET_KEY` (sessions' signing, signed links and tokens) | every session ends, email links and signed file links in flight stop working | new random value (`openssl rand -hex 32`); Cloud: `terraform apply -replace=random_password.secret_key`; redeploy |
| `ENCRYPTION_MASTER_KEY` (self-host envelope key) | none if done in order | old key → `DOCEXTRACT_ENCRYPTION_PREVIOUS_KEYS`, new key in `ENCRYPTION_MASTER_KEY`, restart, `docextract rotate-keys`, `doctor` (encryption: all current), then remove the old key |
| AWS KMS envelope key (`KMS_KEY_ARN`) | none | KMS rotates the key material yearly by itself (the ARN stays). To change keys: new ARN in `KMS_KEY_ARN`, old one in `DOCEXTRACT_KMS_PREVIOUS_KEY_ARNS`, deploy, `rotate-keys` (re-encrypts inside KMS), remove the old ARN. Moving from a master key to KMS: set `KMS_KEY_ARN`, keep the master key until `rotate-keys` has run |
| Database roles' passwords | none if done in order | Cloud: `terraform apply -replace=random_password.db_app` (or `db_admin`) — the `app` secret gets the new URL — then run `bootstrap-db` (sets the roles' passwords from the URLs), then redeploy. Self-host: `ALTER ROLE … PASSWORD …` as the superuser, update the URLs, restart |
| RDS master password | none (used by `bootstrap-db` only) | managed by RDS in Secrets Manager: rotate there (`aws secretsmanager rotate-secret`) |
| Valkey auth token | rate limits fail open for a moment | `terraform apply -replace=random_password.valkey` (ElastiCache rotates the token in place), redeploy |
| SES SMTP credentials | email queued meanwhile, retried | `terraform apply -replace=aws_iam_access_key.ses_smtp`, redeploy |
| LLM provider keys (platform) | none if the new key works first | create the new key at the provider, put it in the `operator` secret (or `DOCEXTRACT_*_API_KEY`), redeploy, check `doctor` (pings every model), revoke the old key |
| Paddle API key, webhook secret | webhooks rejected while they differ | Paddle dashboard: new API key / notification secret → `operator` secret → redeploy. A webhook missed meanwhile is retried by Paddle and reconciled nightly |
| OIDC client secrets | sign-ins with that provider fail until updated | the identity provider's console → `DOCEXTRACT_OIDC_*_CLIENT_SECRET` → restart |
| Enterprise licence (self-host) | none | `DOCEXTRACT_LICENSE_KEY` with the new key; restart ([licensing.md](../licensing.md)) |

Customers rotate their own credentials in the dashboard: API keys (create the new one, switch, revoke), webhook
secrets (the previous secret keeps signing for 24 hours, D-031), SCIM tokens, their LLM keys and bucket credentials
(tested before saving). A customer's key leaked and its owners unreachable: revoke it as the admin role
(`UPDATE api_keys SET revoked_at = now() WHERE prefix = 'dx_live_…'`), note it in the incident record and tell the
owners — impersonation is read-only by design (D-040).

## After a leak

1. Rotate the credential (above) and revoke the old one at its source.
2. Look for use: the audit log (organization actions, operator actions), API key `last_used_at`, CloudTrail (KMS
   decrypts, Secrets Manager reads), provider usage dashboards.
3. Record what happened and when in the operator log / incident notes; customers' data affected → their owners are
   told (contractual and legal notification duties apply).
