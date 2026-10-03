# DocExtract Cloud on AWS (ARCHITECTURE.md §3.3; decisions D-043): the same image self-hosters run, with
# DEPLOYMENT_MODE=cloud and ee/ enabled. CloudFront (with the WAF) → ALB (CloudFront only) → ECS Fargate api; workers
# and the scheduler on Fargate; RDS PostgreSQL (TLS verified, point-in-time recovery, no BYPASSRLS needed); S3 with
# SSE-KMS; ElastiCache for Valkey (rate limits); Secrets Manager; KMS (storage keys and the app's envelope key); SES.
# Runbooks: docs-site/ops/. Nothing here only works on AWS in the app itself — it is configuration (§3.3).

data "aws_region" "current" {}
data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

data "aws_availability_zones" "available" {
  state = "available"
}

locals {
  region     = data.aws_region.current.region
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  azs        = slice(data.aws_availability_zones.available.names, 0, var.availability_zones)

  public_url   = "https://${var.domain_name}"
  email_from   = coalesce(var.email_from, "no-reply@${var.domain_name}")
  email_domain = split("@", local.email_from)[1]
  manage_dns   = var.route53_zone_id != null

  # The scheduler's queue-depth metrics (Embedded Metric Format) land in this namespace; workers scale on WorkerJobs.
  metrics_namespace = "DocExtract/${var.name}"

  runbooks = "https://github.com/drex7001/DocExtract/blob/master/docs-site/ops"

  tags = merge({ "app" = "docextract", "docextract:stack" = var.name }, var.tags)
}
