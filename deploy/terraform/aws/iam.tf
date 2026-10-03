# Two roles per task (ECS):
# - execution role: pull the image, write logs, read the two secrets (and the RDS master secret, for bootstrap-db);
# - task role: what the app does at runtime — the documents bucket, the envelope key (DOCEXTRACT_KMS_KEY_ARN).
# Organizations' own buckets and LLM keys use their credentials, never these roles (D-042).

data "aws_iam_policy_document" "ecs_tasks_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "execution" {
  name               = "${var.name}-ecs-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
  tags               = local.tags
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

data "aws_iam_policy_document" "execution_secrets" {
  statement {
    sid     = "ReadSecrets"
    actions = ["secretsmanager:GetSecretValue"]
    resources = [
      aws_secretsmanager_secret.app.arn,
      aws_secretsmanager_secret.operator.arn,
      aws_db_instance.main.master_user_secret[0].secret_arn,
    ]
  }
  statement {
    sid       = "DecryptSecrets"
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.data.arn]
  }
}

resource "aws_iam_role_policy" "execution_secrets" {
  name   = "read-secrets"
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution_secrets.json
}

resource "aws_iam_role" "task" {
  name               = "${var.name}-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
  tags               = local.tags
}

data "aws_iam_policy_document" "task" {
  statement {
    sid       = "DocumentsBucket"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.documents.arn}/*"]
  }
  statement {
    sid       = "ListDocumentsBucket" # the orphan sweep walks org_*/ext_*/ folders (D-029)
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.documents.arn]
  }
  statement {
    sid       = "DocumentsEncryption"
    actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
    resources = [aws_kms_key.data.arn]
  }
  statement {
    sid = "EnvelopeKey" # DOCEXTRACT_KMS_KEY_ARN: wrap and unwrap stored secrets' data keys, rotate-keys
    actions = [
      "kms:GenerateDataKey", "kms:Encrypt", "kms:Decrypt", "kms:ReEncryptFrom", "kms:ReEncryptTo", "kms:DescribeKey",
    ]
    resources = [aws_kms_key.envelope.arn]
  }
  statement {
    sid       = "EcsExec" # `aws ecs execute-command` for `docextract doctor` / `rotate-keys` in a running task
    actions   = ["ssmmessages:CreateControlChannel", "ssmmessages:CreateDataChannel", "ssmmessages:OpenControlChannel", "ssmmessages:OpenDataChannel"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "task" {
  name   = "docextract"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task.json
}

# --- SES SMTP credentials (DOCEXTRACT_EMAIL_BACKEND=ses is SES's SMTP endpoint, D-018) ---------------------------------

#trivy:ignore:AWS-0143 SES SMTP credentials can only belong to an IAM user; its one policy allows sending from the domain only
resource "aws_iam_user" "ses_smtp" {
  name = "${var.name}-ses-smtp"
  tags = local.tags
}

data "aws_iam_policy_document" "ses_send" {
  statement {
    actions   = ["ses:SendRawEmail"]
    resources = [aws_sesv2_email_identity.domain.arn]
    condition {
      test     = "StringLike"
      variable = "ses:FromAddress"
      values   = ["*@${local.email_domain}"]
    }
  }
}

resource "aws_iam_user_policy" "ses_send" {
  name   = "send-email"
  user   = aws_iam_user.ses_smtp.name
  policy = data.aws_iam_policy_document.ses_send.json
}

resource "aws_iam_access_key" "ses_smtp" {
  user = aws_iam_user.ses_smtp.name
}
