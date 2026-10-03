# RDS PostgreSQL 16: encrypted, TLS forced (the app verifies the server against the RDS certificate authorities,
# DOCEXTRACT_DATABASE_CA_CERT_PEM), point-in-time recovery (RPO 5 min, §18), the master password managed by RDS in
# Secrets Manager. The master user only runs `docextract bootstrap-db` once: it creates the admin role (owns the tables;
# RLS through policies, as RDS can't grant BYPASSRLS — D-043) and the app role.

resource "aws_db_subnet_group" "main" {
  name       = var.name
  subnet_ids = aws_subnet.private[*].id
  tags       = local.tags
}

resource "aws_db_parameter_group" "main" {
  name   = "${var.name}-postgres16"
  family = "postgres16"
  tags   = local.tags

  parameter {
    name  = "rds.force_ssl"
    value = "1"
  }
  parameter {
    name  = "log_min_duration_statement"
    value = "1000" # statements slower than 1 s
  }
  parameter {
    name  = "log_connections"
    value = "1"
  }
  parameter {
    name  = "log_disconnections"
    value = "1"
  }
  parameter {
    name  = "idle_in_transaction_session_timeout"
    value = "600000" # a stuck transaction can't hold locks for longer than 10 min
  }
}

resource "aws_db_instance" "main" {
  identifier     = var.name
  engine         = "postgres"
  engine_version = "16"
  instance_class = var.db_instance_class

  allocated_storage     = var.db_allocated_storage_gb
  max_allocated_storage = var.db_max_allocated_storage_gb
  storage_type          = "gp3"
  storage_encrypted     = true
  kms_key_id            = aws_kms_key.data.arn

  db_name                       = "docextract"
  username                      = "postgres"
  manage_master_user_password   = true
  master_user_secret_kms_key_id = aws_kms_key.data.arn

  db_subnet_group_name   = aws_db_subnet_group.main.name
  vpc_security_group_ids = [aws_security_group.db.id]
  parameter_group_name   = aws_db_parameter_group.main.name
  publicly_accessible    = false
  ca_cert_identifier     = "rds-ca-rsa2048-g1"
  multi_az               = var.db_multi_az

  backup_retention_period   = var.db_backup_retention_days
  backup_window             = "02:00-03:00"
  maintenance_window        = "sun:04:00-sun:05:00"
  copy_tags_to_snapshot     = true
  deletion_protection       = var.deletion_protection
  skip_final_snapshot       = false
  final_snapshot_identifier = "${var.name}-final"
  delete_automated_backups  = false

  auto_minor_version_upgrade            = true
  performance_insights_enabled          = true
  performance_insights_kms_key_id       = aws_kms_key.data.arn
  performance_insights_retention_period = 7
  iam_database_authentication_enabled   = true
  enabled_cloudwatch_logs_exports       = ["postgresql"]

  tags = local.tags
}

# The RDS certificate authorities of this region, for `sslmode=verify-full`.
data "http" "rds_ca_bundle" {
  url = "https://truststore.pki.rds.amazonaws.com/${local.region}/${local.region}-bundle.pem"

  lifecycle {
    postcondition {
      condition     = self.status_code == 200 && strcontains(self.response_body, "BEGIN CERTIFICATE")
      error_message = "Could not download the RDS certificate bundle of ${local.region}."
    }
  }
}

# --- database roles (created by `docextract bootstrap-db`; their passwords live only in the app secret) ---------------

resource "random_password" "db_admin" {
  length  = 40
  special = false
}

resource "random_password" "db_app" {
  length  = 40
  special = false
}

locals {
  db_host      = aws_db_instance.main.address
  db_tls       = "sslmode=verify-full"
  db_app_url   = "postgresql+asyncpg://docextract_app:${random_password.db_app.result}@${local.db_host}:5432/docextract?${local.db_tls}"
  db_admin_url = "postgresql+asyncpg://docextract_admin:${random_password.db_admin.result}@${local.db_host}:5432/docextract?${local.db_tls}"
}

# --- ElastiCache for Valkey: the rate-limit backend (fails open, D-027) -----------------------------------------------

resource "aws_elasticache_subnet_group" "main" {
  name       = var.name
  subnet_ids = aws_subnet.private[*].id
  tags       = local.tags
}

resource "random_password" "valkey" {
  length  = 64
  special = false
}

resource "aws_elasticache_replication_group" "valkey" {
  replication_group_id = "${var.name}-valkey"
  description          = "${var.name}: rate limits"
  engine               = "valkey"
  engine_version       = "8.1"
  node_type            = var.valkey_node_type
  num_cache_clusters   = 1 + var.valkey_replicas
  port                 = 6379

  automatic_failover_enabled = var.valkey_replicas > 0
  multi_az_enabled           = var.valkey_replicas > 0
  subnet_group_name          = aws_elasticache_subnet_group.main.name
  security_group_ids         = [aws_security_group.valkey.id]

  at_rest_encryption_enabled = true
  kms_key_id                 = aws_kms_key.data.arn
  transit_encryption_enabled = true
  auth_token                 = random_password.valkey.result

  snapshot_retention_limit = 1 # counters only; a day is plenty
  snapshot_window          = "03:00-04:00"
  maintenance_window       = "sun:05:00-sun:06:00"
  apply_immediately        = false

  tags = local.tags
}
