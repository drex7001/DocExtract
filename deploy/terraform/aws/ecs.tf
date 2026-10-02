# ECS Fargate: one image, roles selected by command (ARCHITECTURE.md §3.4) — api (behind the load balancer, autoscaled
# on CPU), worker (autoscaled on queue depth per task), scheduler (one). Like the Helm chart (D-042), API tasks migrate
# in an init container (`docextract migrate` serializes concurrent runs) and workers / the scheduler start only once
# `docextract migrate --check` passes. Every container runs as UID 10001 on a read-only root filesystem with /tmp on
# task storage.

data "aws_ip_ranges" "cloudfront" {
  services = ["cloudfront"]
}

resource "aws_ecs_cluster" "main" {
  name = var.name

  setting {
    name  = "containerInsights"
    value = "enabled" # RunningTaskCount for the worker scaling metric
  }

  configuration {
    execute_command_configuration {
      kms_key_id = aws_kms_key.data.arn
      logging    = "OVERRIDE"
      log_configuration {
        cloud_watch_encryption_enabled = true
        cloud_watch_log_group_name     = aws_cloudwatch_log_group.exec.name
      }
    }
  }

  tags = local.tags
}

resource "aws_ecs_cluster_capacity_providers" "main" {
  cluster_name       = aws_ecs_cluster.main.name
  capacity_providers = ["FARGATE"]
  default_capacity_provider_strategy {
    capacity_provider = "FARGATE"
    weight            = 1
  }
}

resource "aws_cloudwatch_log_group" "service" {
  for_each          = toset(["api", "worker", "scheduler", "jobs"])
  name              = "/${var.name}/${each.key}"
  retention_in_days = var.log_retention_days
  kms_key_id        = aws_kms_key.data.arn
  tags              = local.tags
}

resource "aws_cloudwatch_log_group" "exec" {
  name              = "/${var.name}/ecs-exec"
  retention_in_days = var.log_retention_days
  kms_key_id        = aws_kms_key.data.arn
  tags              = local.tags
}

locals {
  environment = merge(
    {
      DOCEXTRACT_DEPLOYMENT_MODE      = "cloud"
      DOCEXTRACT_PUBLIC_BASE_URL      = local.public_url
      DOCEXTRACT_STORAGE_URL          = "s3://${aws_s3_bucket.documents.bucket}/documents"
      DOCEXTRACT_STORAGE_OPTIONS_JSON = jsonencode({ region = local.region })
      DOCEXTRACT_KMS_KEY_ARN          = aws_kms_key.envelope.arn
      DOCEXTRACT_DATABASE_CA_CERT_PEM = data.http.rds_ca_bundle.response_body
      DOCEXTRACT_RATE_LIMIT_BACKEND   = "valkey"
      DOCEXTRACT_EMAIL_BACKEND        = "ses"
      DOCEXTRACT_SMTP_HOST            = "email-smtp.${local.region}.amazonaws.com"
      DOCEXTRACT_SMTP_PORT            = "587"
      DOCEXTRACT_SMTP_USERNAME        = aws_iam_access_key.ses_smtp.id
      DOCEXTRACT_EMAIL_FROM           = "DocExtract <${local.email_from}>"
      DOCEXTRACT_BILLING_PROVIDER     = var.billing.enabled ? "paddle" : "none"
      DOCEXTRACT_PADDLE_ENVIRONMENT   = var.billing.environment
      DOCEXTRACT_LOG_FORMAT           = "json"
      # The load balancer (VPC) and CloudFront's edges are trusted proxies: the client is the first address before
      # them in X-Forwarded-For, which CloudFront appends itself (D-043).
      DOCEXTRACT_FORWARDED_ALLOW_IPS = join(",", concat([var.vpc_cidr], data.aws_ip_ranges.cloudfront.cidr_blocks, data.aws_ip_ranges.cloudfront.ipv6_cidr_blocks))
    },
    var.environment,
  )

  secrets = concat(
    [for key in local.app_secret_keys : { name = key, valueFrom = "${aws_secretsmanager_secret.app.arn}:${key}::" }],
    [for key in local.operator_keys : { name = key, valueFrom = "${aws_secretsmanager_secret.operator.arn}:${key}::" }],
  )

  hardening = {
    user                   = "10001:10001"
    readonlyRootFilesystem = true
    mountPoints            = [{ sourceVolume = "tmp", containerPath = "/tmp", readOnly = false }]
    linuxParameters        = { initProcessEnabled = true }
  }

  migrations_init = {
    name        = "migrate"
    image       = var.image
    essential   = false
    command     = ["migrate"]
    environment = [for key, value in local.environment : { name = key, value = value }]
    secrets     = local.secrets
  }

  wait_for_migrations = {
    name        = "wait-for-migrations"
    image       = var.image
    essential   = false
    command     = ["migrate", "--check"]
    environment = [for key, value in local.environment : { name = key, value = value }]
    secrets     = local.secrets
  }
}

locals {
  logs = {
    for role in ["api", "worker", "scheduler", "jobs"] : role => {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.service[role].name
        awslogs-region        = local.region
        awslogs-stream-prefix = role
        mode                  = "non-blocking"
        max-buffer-size       = "25m"
      }
    }
  }
}

resource "aws_ecs_task_definition" "api" {
  family                   = "${var.name}-api"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.api.cpu
  memory                   = var.api.memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }
  volume {
    name = "tmp"
  }
  container_definitions = jsonencode([
    merge(local.migrations_init, local.hardening, { logConfiguration = local.logs.api }),
    merge(local.hardening, {
      name             = "api"
      image            = var.image
      essential        = true
      command          = ["api", "--host", "0.0.0.0", "--port", "8000"]
      portMappings     = [{ containerPort = 8000, protocol = "tcp", name = "http" }]
      environment      = [for key, value in local.environment : { name = key, value = value }]
      secrets          = local.secrets
      dependsOn        = [{ containerName = "migrate", condition = "SUCCESS" }]
      stopTimeout      = 60
      logConfiguration = local.logs.api
    }),
  ])
  tags = local.tags
}

resource "aws_ecs_task_definition" "worker" {
  family                   = "${var.name}-worker"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.worker.cpu
  memory                   = var.worker.memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }
  volume {
    name = "tmp"
  }
  container_definitions = jsonencode([
    merge(local.wait_for_migrations, local.hardening, { logConfiguration = local.logs.worker }),
    merge(local.hardening, {
      name      = "worker"
      image     = var.image
      essential = true
      command   = ["worker", "--concurrency", tostring(var.worker.concurrency)]
      # Fargate gives a stopping task 120 s at most: finish or hand back running jobs before that.
      environment      = [for key, value in merge(local.environment, { DOCEXTRACT_SHUTDOWN_GRACEFUL_TIMEOUT_S = "100" }) : { name = key, value = value }]
      secrets          = local.secrets
      dependsOn        = [{ containerName = "wait-for-migrations", condition = "SUCCESS" }]
      stopTimeout      = 120
      logConfiguration = local.logs.worker
    }),
  ])
  tags = local.tags
}

resource "aws_ecs_task_definition" "scheduler" {
  family                   = "${var.name}-scheduler"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.scheduler.cpu
  memory                   = var.scheduler.memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }
  volume {
    name = "tmp"
  }
  container_definitions = jsonencode([
    merge(local.wait_for_migrations, local.hardening, { logConfiguration = local.logs.scheduler }),
    merge(local.hardening, {
      name      = "scheduler"
      image     = var.image
      essential = true
      command   = ["scheduler"]
      # The heartbeat prints the worker queue depth as CloudWatch metrics (Embedded Metric Format).
      environment      = [for key, value in merge(local.environment, { DOCEXTRACT_CLOUDWATCH_METRICS_NAMESPACE = local.metrics_namespace }) : { name = key, value = value }]
      secrets          = local.secrets
      dependsOn        = [{ containerName = "wait-for-migrations", condition = "SUCCESS" }]
      stopTimeout      = 60
      logConfiguration = local.logs.scheduler
    }),
  ])
  tags = local.tags
}

# One-off tasks (`aws ecs run-task`, see the `run_task` output): bootstrap-db once, as the RDS master user; doctor and
# rotate-keys when needed (command override).
resource "aws_ecs_task_definition" "jobs" {
  family                   = "${var.name}-jobs"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 512
  memory                   = 1024
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }
  volume {
    name = "tmp"
  }
  container_definitions = jsonencode([
    merge(local.hardening, {
      name        = "docextract"
      image       = var.image
      essential   = true
      command     = ["bootstrap-db"]
      environment = [for key, value in local.environment : { name = key, value = value }]
      secrets = concat(local.secrets, [
        { name = "DOCEXTRACT_BOOTSTRAP_USER", valueFrom = "${aws_db_instance.main.master_user_secret[0].secret_arn}:username::" },
        { name = "DOCEXTRACT_BOOTSTRAP_PASSWORD", valueFrom = "${aws_db_instance.main.master_user_secret[0].secret_arn}:password::" },
      ])
      logConfiguration = local.logs.jobs
    }),
  ])
  tags = local.tags
}

# --- services -----------------------------------------------------------------------------------------------------------

resource "aws_ecs_service" "api" {
  name                              = "api"
  cluster                           = aws_ecs_cluster.main.id
  task_definition                   = aws_ecs_task_definition.api.arn
  desired_count                     = var.api.min_tasks
  health_check_grace_period_seconds = 120
  enable_execute_command            = true
  propagate_tags                    = "SERVICE"

  capacity_provider_strategy {
    capacity_provider = "FARGATE"
    weight            = 1
  }
  network_configuration {
    subnets          = aws_subnet.private[*].id
    security_groups  = [aws_security_group.tasks.id]
    assign_public_ip = false
  }
  load_balancer {
    target_group_arn = aws_lb_target_group.api.arn
    container_name   = "api"
    container_port   = 8000
  }
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
  deployment_minimum_healthy_percent = 100
  deployment_maximum_percent         = 200

  lifecycle {
    ignore_changes = [desired_count] # autoscaling owns it
  }
  depends_on = [aws_lb_listener.https]
  tags       = local.tags
}

resource "aws_ecs_service" "worker" {
  name                   = "worker"
  cluster                = aws_ecs_cluster.main.id
  task_definition        = aws_ecs_task_definition.worker.arn
  desired_count          = var.worker.min_tasks
  enable_execute_command = true
  propagate_tags         = "SERVICE"

  capacity_provider_strategy {
    capacity_provider = "FARGATE"
    weight            = 1
  }
  network_configuration {
    subnets          = aws_subnet.private[*].id
    security_groups  = [aws_security_group.tasks.id]
    assign_public_ip = false
  }
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  lifecycle {
    ignore_changes = [desired_count]
  }
  tags = local.tags
}

resource "aws_ecs_service" "scheduler" {
  name                   = "scheduler"
  cluster                = aws_ecs_cluster.main.id
  task_definition        = aws_ecs_task_definition.scheduler.arn
  desired_count          = 1
  enable_execute_command = true
  propagate_tags         = "SERVICE"

  capacity_provider_strategy {
    capacity_provider = "FARGATE"
    weight            = 1
  }
  network_configuration {
    subnets          = aws_subnet.private[*].id
    security_groups  = [aws_security_group.tasks.id]
    assign_public_ip = false
  }
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
  # Two schedulers for a moment are harmless (periodic tasks take queueing locks); none would stall the queue.
  deployment_minimum_healthy_percent = 100
  deployment_maximum_percent         = 200
  tags                               = local.tags
}

# --- autoscaling --------------------------------------------------------------------------------------------------------

resource "aws_appautoscaling_target" "api" {
  service_namespace  = "ecs"
  resource_id        = "service/${aws_ecs_cluster.main.name}/${aws_ecs_service.api.name}"
  scalable_dimension = "ecs:service:DesiredCount"
  min_capacity       = var.api.min_tasks
  max_capacity       = var.api.max_tasks
}

resource "aws_appautoscaling_policy" "api_cpu" {
  name               = "${var.name}-api-cpu"
  service_namespace  = aws_appautoscaling_target.api.service_namespace
  resource_id        = aws_appautoscaling_target.api.resource_id
  scalable_dimension = aws_appautoscaling_target.api.scalable_dimension
  policy_type        = "TargetTrackingScaling"

  target_tracking_scaling_policy_configuration {
    target_value       = var.api.target_cpu
    scale_in_cooldown  = 300
    scale_out_cooldown = 60
    predefined_metric_specification {
      predefined_metric_type = "ECSServiceAverageCPUUtilization"
    }
  }
}

resource "aws_appautoscaling_target" "worker" {
  service_namespace  = "ecs"
  resource_id        = "service/${aws_ecs_cluster.main.name}/${aws_ecs_service.worker.name}"
  scalable_dimension = "ecs:service:DesiredCount"
  min_capacity       = var.worker.min_tasks
  max_capacity       = var.worker.max_tasks
}

# Waiting + running worker jobs per running worker task (the scheduler publishes WorkerJobs every minute, §3.3).
resource "aws_appautoscaling_policy" "worker_queue" {
  name               = "${var.name}-worker-queue"
  service_namespace  = aws_appautoscaling_target.worker.service_namespace
  resource_id        = aws_appautoscaling_target.worker.resource_id
  scalable_dimension = aws_appautoscaling_target.worker.scalable_dimension
  policy_type        = "TargetTrackingScaling"

  target_tracking_scaling_policy_configuration {
    target_value       = var.worker.jobs_per_task
    scale_in_cooldown  = 300
    scale_out_cooldown = 60

    customized_metric_specification {
      metrics {
        id          = "jobs"
        return_data = false
        metric_stat {
          stat = "Average"
          metric {
            namespace   = local.metrics_namespace
            metric_name = "WorkerJobs"
          }
        }
      }
      metrics {
        id          = "tasks"
        return_data = false
        metric_stat {
          stat = "Average"
          metric {
            namespace   = "ECS/ContainerInsights"
            metric_name = "RunningTaskCount"
            dimensions {
              name  = "ClusterName"
              value = aws_ecs_cluster.main.name
            }
            dimensions {
              name  = "ServiceName"
              value = aws_ecs_service.worker.name
            }
          }
        }
      }
      metrics {
        id          = "jobs_per_task"
        expression  = "IF(tasks > 0, jobs / tasks, jobs)"
        label       = "Worker jobs per running worker task"
        return_data = true
      }
    }
  }
}
