# Two secrets, both encrypted with the data key and injected into the tasks by ECS (`secrets` → environment):
# - `app`: everything Terraform generates (database URLs with the roles' passwords, SECRET_KEY, the Valkey URL, the
#   SES SMTP password). Terraform owns it; rotating = `terraform apply -replace=random_password.<name>`, then
#   `bootstrap-db` again for the database roles (docs-site/ops/credential-rotation.md);
# - `operator`: what humans provide — LLM provider keys, Paddle keys. Terraform creates it with empty values and never
#   overwrites it afterwards (`ignore_changes`); empty variables count as unset (D-025).

resource "random_password" "secret_key" {
  length  = 64
  special = false
}

resource "aws_secretsmanager_secret" "app" {
  name                    = "${var.name}/app"
  description             = "${var.name}: generated settings (database URLs, SECRET_KEY, Valkey URL, SMTP password)"
  kms_key_id              = aws_kms_key.data.arn
  recovery_window_in_days = 7
  tags                    = local.tags
}

resource "aws_secretsmanager_secret_version" "app" {
  secret_id = aws_secretsmanager_secret.app.id
  secret_string = jsonencode({
    DOCEXTRACT_DATABASE_URL       = local.db_app_url
    DOCEXTRACT_ADMIN_DATABASE_URL = local.db_admin_url
    DOCEXTRACT_SECRET_KEY         = random_password.secret_key.result
    DOCEXTRACT_VALKEY_URL         = "rediss://:${random_password.valkey.result}@${aws_elasticache_replication_group.valkey.primary_endpoint_address}:6379/0"
    DOCEXTRACT_SMTP_PASSWORD      = aws_iam_access_key.ses_smtp.ses_smtp_password_v4
  })
}

locals {
  operator_keys = [
    "DOCEXTRACT_OPENAI_API_KEY",
    "DOCEXTRACT_ANTHROPIC_API_KEY",
    "DOCEXTRACT_GEMINI_API_KEY",
    "DOCEXTRACT_PADDLE_API_KEY",
    "DOCEXTRACT_PADDLE_WEBHOOK_SECRET",
    "DOCEXTRACT_PADDLE_CLIENT_TOKEN",
  ]
  app_secret_keys = [
    "DOCEXTRACT_DATABASE_URL",
    "DOCEXTRACT_ADMIN_DATABASE_URL",
    "DOCEXTRACT_SECRET_KEY",
    "DOCEXTRACT_VALKEY_URL",
    "DOCEXTRACT_SMTP_PASSWORD",
  ]
}

resource "aws_secretsmanager_secret" "operator" {
  name                    = "${var.name}/operator"
  description             = "${var.name}: LLM provider and Paddle keys, set by an operator (docs-site/ops/credential-rotation.md)"
  kms_key_id              = aws_kms_key.data.arn
  recovery_window_in_days = 7
  tags                    = local.tags
}

resource "aws_secretsmanager_secret_version" "operator" {
  secret_id     = aws_secretsmanager_secret.operator.id
  secret_string = jsonencode({ for key in local.operator_keys : key => "" })

  lifecycle {
    ignore_changes = [secret_string]
  }
}
