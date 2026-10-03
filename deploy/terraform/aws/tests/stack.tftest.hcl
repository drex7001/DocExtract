# `terraform test` with mocked providers (no AWS account, nothing created, D-043): the stack's security and wiring
# properties, checked on the values Terraform would send.

mock_provider "aws" {
  mock_data "aws_region" {
    defaults = { region = "eu-west-1", name = "eu-west-1" }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws", dns_suffix = "amazonaws.com" }
  }
  mock_data "aws_availability_zones" {
    defaults = { names = ["eu-west-1a", "eu-west-1b", "eu-west-1c"] }
  }
  mock_data "aws_ip_ranges" {
    defaults = { cidr_blocks = ["130.176.0.0/17", "64.252.64.0/18"], ipv6_cidr_blocks = ["2600:9000::/28"] }
  }
  mock_data "aws_ec2_managed_prefix_list" {
    defaults = { id = "pl-4fa04526" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:eu-west-1:123456789012:key/11111111-2222-3333-4444-555555555555" }
  }
  mock_resource "aws_secretsmanager_secret" {
    defaults = { arn = "arn:aws:secretsmanager:eu-west-1:123456789012:secret:docextract-AbCdEf" }
  }
  mock_resource "aws_db_instance" {
    defaults = {
      address            = "docextract.c0ffee.eu-west-1.rds.amazonaws.com"
      master_user_secret = [{ secret_arn = "arn:aws:secretsmanager:eu-west-1:123456789012:secret:rds!db-1-AbCdEf", kms_key_id = "k", secret_status = "active" }]
    }
  }
  mock_resource "aws_lb" {
    defaults = { arn = "arn:aws:elasticloadbalancing:eu-west-1:123456789012:loadbalancer/app/docextract/1", arn_suffix = "app/docextract/1", dns_name = "docextract-1.eu-west-1.elb.amazonaws.com" }
  }
  mock_resource "aws_sesv2_email_identity" {
    defaults = { arn = "arn:aws:ses:eu-west-1:123456789012:identity/docextract.example" }
  }
  mock_data "aws_sesv2_email_identity" {
    defaults = {
      dkim_signing_attributes = [{
        tokens                        = ["tok1", "tok2", "tok3"]
        next_signing_key_length       = "RSA_2048_BIT"
        current_signing_key_length    = "RSA_2048_BIT"
        domain_signing_private_key    = ""
        domain_signing_selector       = ""
        last_key_generation_timestamp = "2026-10-01T00:00:00Z"
        signing_attributes_origin     = "AWS_SES"
        status                        = "SUCCESS"
      }]
    }
  }
  mock_resource "aws_s3_bucket" {
    defaults = { arn = "arn:aws:s3:::docextract-documents-123456789012", bucket_domain_name = "docextract-logs-123456789012.s3.amazonaws.com" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:eu-west-1:123456789012:log-group:/docextract" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/docextract" }
  }
  mock_resource "aws_wafv2_web_acl" {
    defaults = { arn = "arn:aws:wafv2:us-east-1:123456789012:global/webacl/docextract/1" }
  }
  mock_resource "aws_acm_certificate" {
    override_during = plan
    defaults = {
      arn = "arn:aws:acm:eu-west-1:123456789012:certificate/mock"
      domain_validation_options = [{
        domain_name           = "app.docextract.example"
        resource_record_name  = "_x1.app.docextract.example."
        resource_record_type  = "CNAME"
        resource_record_value = "_x2.acm-validations.aws."
      }]
    }
  }
  mock_resource "aws_acm_certificate_validation" {
    defaults = { certificate_arn = "arn:aws:acm:eu-west-1:123456789012:certificate/mock" }
  }
  mock_resource "aws_sns_topic" {
    defaults = { arn = "arn:aws:sns:eu-west-1:123456789012:docextract-alarms" }
  }
  mock_resource "aws_lb_target_group" {
    defaults = { arn = "arn:aws:elasticloadbalancing:eu-west-1:123456789012:targetgroup/docextract-api/1", arn_suffix = "targetgroup/docextract-api/1" }
  }
  mock_resource "aws_lb_listener" {
    defaults = { arn = "arn:aws:elasticloadbalancing:eu-west-1:123456789012:listener/app/docextract/1/1" }
  }
}

mock_provider "aws" {
  alias = "us_east_1"
  mock_resource "aws_acm_certificate" {
    override_during = plan
    defaults = {
      arn = "arn:aws:acm:us-east-1:123456789012:certificate/mock"
      domain_validation_options = [{
        domain_name           = "app.docextract.example"
        resource_record_name  = "_x1.app.docextract.example."
        resource_record_type  = "CNAME"
        resource_record_value = "_x2.acm-validations.aws."
      }]
    }
  }
  mock_resource "aws_acm_certificate_validation" {
    defaults = { certificate_arn = "arn:aws:acm:us-east-1:123456789012:certificate/mock" }
  }
  mock_resource "aws_wafv2_web_acl" {
    defaults = { arn = "arn:aws:wafv2:us-east-1:123456789012:global/webacl/docextract/1" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:us-east-1:123456789012:log-group:aws-waf-logs-docextract" }
  }
}

mock_provider "random" {
  mock_resource "random_password" {
    defaults = { result = "mockedPasswordValue0123456789abcdefABCDEF" }
  }
}

mock_provider "http" {
  mock_data "http" {
    defaults = {
      status_code   = 200
      response_body = "-----BEGIN CERTIFICATE-----\nMIIBtest\n-----END CERTIFICATE-----\n"
    }
  }
}

variables {
  domain_name                = "app.docextract.example"
  alb_certificate_arn        = "arn:aws:acm:eu-west-1:123456789012:certificate/alb"
  cloudfront_certificate_arn = "arn:aws:acm:us-east-1:123456789012:certificate/cloudfront"
  image                      = "ghcr.io/drex7001/docextract:1.0.0"
}

run "data_at_rest_is_encrypted_and_private" {
  assert {
    condition     = aws_db_instance.main.storage_encrypted && !aws_db_instance.main.publicly_accessible
    error_message = "The database must be encrypted and private."
  }
  assert {
    condition     = aws_db_instance.main.backup_retention_period >= 7 && aws_db_instance.main.deletion_protection
    error_message = "Point-in-time recovery for at least 7 days and deletion protection (RPO 5 min, §18)."
  }
  assert {
    condition     = one([for p in aws_db_parameter_group.main.parameter : p.value if p.name == "rds.force_ssl"]) == "1"
    error_message = "The database must refuse connections without TLS."
  }
  assert {
    condition     = one(aws_s3_bucket_server_side_encryption_configuration.documents.rule).apply_server_side_encryption_by_default[0].sse_algorithm == "aws:kms"
    error_message = "Documents must be encrypted with SSE-KMS (§3.3)."
  }
  assert {
    condition = alltrue([
      aws_s3_bucket_public_access_block.documents.block_public_acls,
      aws_s3_bucket_public_access_block.documents.block_public_policy,
      aws_s3_bucket_public_access_block.documents.restrict_public_buckets,
    ])
    error_message = "The documents bucket must never be public."
  }
  assert {
    condition     = aws_s3_bucket_versioning.documents.versioning_configuration[0].status == "Enabled"
    error_message = "Documents are versioned (restores within 30 days)."
  }
  assert {
    condition     = aws_elasticache_replication_group.valkey.transit_encryption_enabled && aws_elasticache_replication_group.valkey.at_rest_encryption_enabled
    error_message = "Valkey must be encrypted in transit and at rest."
  }
  assert {
    condition     = aws_kms_key.envelope.enable_key_rotation && aws_kms_key.data.enable_key_rotation
    error_message = "KMS keys rotate."
  }
}

run "the_edge_admits_cloudfront_only_and_rate_limits_clients" {
  assert {
    condition     = aws_vpc_security_group_ingress_rule.alb_from_cloudfront.prefix_list_id == "pl-4fa04526"
    error_message = "The load balancer must accept CloudFront's origin-facing addresses only."
  }
  assert {
    condition     = length([for r in [aws_vpc_security_group_ingress_rule.alb_from_cloudfront] : r if r.cidr_ipv4 != null]) == 0
    error_message = "No CIDR ingress on the load balancer."
  }
  assert {
    condition     = aws_lb_listener.https.default_action[0].type == "fixed-response" && one(one(aws_lb_listener_rule.from_cloudfront.condition).http_header).http_header_name == "X-Origin-Verify"
    error_message = "Requests without the distribution's secret header get 403."
  }
  assert {
    condition     = aws_wafv2_web_acl.main.scope == "CLOUDFRONT" && aws_cloudfront_distribution.main.web_acl_id == aws_wafv2_web_acl.main.arn
    error_message = "The WAF sits on CloudFront (D-043)."
  }
  assert {
    condition     = length([for rule in aws_wafv2_web_acl.main.rule : rule if length(rule.statement[0].rate_based_statement) > 0]) == 2
    error_message = "Per-IP rate limits: everything, and the auth endpoints."
  }
  assert {
    condition     = aws_cloudfront_distribution.main.viewer_certificate[0].minimum_protocol_version == "TLSv1.2_2021" && aws_lb_listener.https.ssl_policy == "ELBSecurityPolicy-TLS13-1-2-2021-06"
    error_message = "TLS 1.2+ at both hops."
  }
  assert {
    condition     = aws_lb.main.drop_invalid_header_fields
    error_message = "The load balancer drops invalid headers."
  }
}

run "tasks_run_the_cloud_configuration_hardened" {
  assert {
    condition = alltrue([
      for container in jsondecode(aws_ecs_task_definition.api.container_definitions) :
      container.readonlyRootFilesystem && container.user == "10001:10001"
    ])
    error_message = "Every container runs as UID 10001 on a read-only root filesystem."
  }
  assert {
    condition = alltrue([
      for variable in jsondecode(aws_ecs_task_definition.api.container_definitions)[1].environment :
      variable.value == "cloud" if variable.name == "DOCEXTRACT_DEPLOYMENT_MODE"
    ])
    error_message = "DEPLOYMENT_MODE=cloud."
  }
  assert {
    condition = contains(
      [for variable in jsondecode(aws_ecs_task_definition.api.container_definitions)[1].environment : variable.name],
      "DOCEXTRACT_KMS_KEY_ARN",
    )
    error_message = "Stored secrets are wrapped by the envelope KMS key (D-043)."
  }
  assert {
    condition = alltrue([
      for secret in jsondecode(aws_ecs_task_definition.api.container_definitions)[1].secrets :
      startswith(secret.valueFrom, "arn:aws:secretsmanager:")
    ])
    error_message = "Secrets come from Secrets Manager, never from plain environment values."
  }
  assert {
    condition     = !strcontains(aws_ecs_task_definition.api.container_definitions, random_password.db_app.result)
    error_message = "No password in the task definition."
  }
  assert {
    condition     = strcontains(aws_secretsmanager_secret_version.app.secret_string, "sslmode=verify-full")
    error_message = "The app verifies the database's certificate."
  }
  assert {
    condition     = jsondecode(aws_ecs_task_definition.api.container_definitions)[1].dependsOn[0].condition == "SUCCESS"
    error_message = "The API starts after migrations succeed."
  }
  assert {
    condition     = jsondecode(aws_ecs_task_definition.worker.container_definitions)[0].command == ["migrate", "--check"]
    error_message = "Workers wait for migrations."
  }
  assert {
    condition = contains(
      [for variable in jsondecode(aws_ecs_task_definition.scheduler.container_definitions)[1].environment : variable.name],
      "DOCEXTRACT_CLOUDWATCH_METRICS_NAMESPACE",
    )
    error_message = "The scheduler publishes the queue metric the workers scale on."
  }
}

run "workers_scale_on_queue_depth" {
  assert {
    condition = contains(flatten([
      for query in one(one(aws_appautoscaling_policy.worker_queue.target_tracking_scaling_policy_configuration).customized_metric_specification).metrics :
      [for stat in query.metric_stat : [for metric in stat.metric : metric.metric_name]]
    ]), "WorkerJobs")
    error_message = "Workers scale on WorkerJobs (§3.3)."
  }
  assert {
    condition     = aws_appautoscaling_target.worker.min_capacity >= 1 && aws_appautoscaling_target.api.min_capacity >= 2
    error_message = "At least one worker, two API tasks (§3.3)."
  }
}

run "without_a_hosted_zone_certificates_are_required" {
  command = plan
  variables {
    alb_certificate_arn = null
  }
  expect_failures = [aws_lb.main]
}

run "variables_are_validated" {
  command = plan
  variables {
    environment = { SECRET = "x" }
  }
  expect_failures = [var.environment]
}

run "a_hosted_zone_gets_certificates_and_dns_records" {
  command = plan # the certificates' validation records are keyed by plan-time values
  variables {
    route53_zone_id            = "Z0123456789ABCDEFGHIJ"
    alb_certificate_arn        = null
    cloudfront_certificate_arn = null
  }
  assert {
    condition     = length(aws_acm_certificate.alb) == 1 && length(aws_acm_certificate.cloudfront) == 1
    error_message = "Both certificates are requested (the CloudFront one in us-east-1)."
  }
  assert {
    condition     = toset(keys(aws_route53_record.app)) == toset(["A", "AAAA"]) && length(aws_route53_record.dkim) == 3
    error_message = "The app alias and SES's DKIM records are created."
  }
  assert {
    condition     = length(output.dns_records) == 0
    error_message = "Nothing is left to create by hand."
  }
}
