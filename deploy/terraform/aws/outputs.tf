output "url" {
  description = "The app (DOCEXTRACT_PUBLIC_BASE_URL)."
  value       = local.public_url
}

output "cloudfront_domain_name" {
  description = "Point domain_name here (CNAME, or an alias record in Route 53) when this stack doesn't manage DNS."
  value       = aws_cloudfront_distribution.main.domain_name
}

output "dns_records" {
  description = "Records to create yourself when route53_zone_id is null: the app alias and SES's DKIM / MAIL FROM records."
  value = local.manage_dns ? [] : concat(
    [{ name = var.domain_name, type = "CNAME", value = aws_cloudfront_distribution.main.domain_name }],
    [for token in local.dkim_tokens :
    { name = "${token}._domainkey.${local.email_domain}", type = "CNAME", value = "${token}.dkim.amazonses.com" }],
    [
      { name = "mail.${local.email_domain}", type = "MX", value = "10 feedback-smtp.${local.region}.amazonses.com" },
      { name = "mail.${local.email_domain}", type = "TXT", value = "v=spf1 include:amazonses.com -all" },
    ],
  )
}

output "documents_bucket" {
  description = "The documents bucket (DOCEXTRACT_STORAGE_URL s3://<bucket>/documents)."
  value       = aws_s3_bucket.documents.bucket
}

output "database_endpoint" {
  description = "RDS PostgreSQL endpoint."
  value       = aws_db_instance.main.address
}

output "database_master_secret_arn" {
  description = "The RDS-managed master credentials (used by bootstrap-db only)."
  value       = aws_db_instance.main.master_user_secret[0].secret_arn
}

output "app_secret_arn" {
  description = "Generated settings (database URLs, SECRET_KEY, Valkey URL, SMTP password)."
  value       = aws_secretsmanager_secret.app.arn
}

output "operator_secret_arn" {
  description = "Set the LLM provider and Paddle keys here (JSON keys DOCEXTRACT_*), then redeploy the services."
  value       = aws_secretsmanager_secret.operator.arn
}

output "envelope_key_arn" {
  description = "DOCEXTRACT_KMS_KEY_ARN."
  value       = aws_kms_key.envelope.arn
}

output "alarm_topic_arn" {
  description = "Subscribe the on-call channel to this SNS topic."
  value       = aws_sns_topic.alarms.arn
}

output "cluster" {
  description = "The ECS cluster."
  value       = aws_ecs_cluster.main.name
}

output "run_task" {
  description = "Run a one-off command (bootstrap-db first, once; then doctor, rotate-keys, create-admin …) in the VPC."
  value = join(" ", [
    "aws ecs run-task --cluster ${aws_ecs_cluster.main.name} --task-definition ${aws_ecs_task_definition.jobs.family}",
    "--launch-type FARGATE --network-configuration",
    "'awsvpcConfiguration={subnets=[${join(",", aws_subnet.private[*].id)}],securityGroups=[${aws_security_group.tasks.id}],assignPublicIp=DISABLED}'",
    "--overrides '{\"containerOverrides\":[{\"name\":\"docextract\",\"command\":[\"bootstrap-db\"]}]}'",
  ])
}
