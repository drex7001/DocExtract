variable "name" {
  description = "Prefix of every resource name, e.g. docextract-prod."
  type        = string
  default     = "docextract"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,30}[a-z0-9]$", var.name))
    error_message = "Lower-case letters, digits and hyphens, 3-32 characters."
  }
}

variable "domain_name" {
  description = "The public hostname of the app (DOCEXTRACT_PUBLIC_BASE_URL is https://<domain_name>)."
  type        = string
}

variable "route53_zone_id" {
  description = "A Route 53 hosted zone for domain_name: certificates, the CloudFront alias and SES DNS records are then created there. Without it, pass both certificate ARNs and create the DNS records from the outputs yourself."
  type        = string
  default     = null
}

variable "alb_certificate_arn" {
  description = "An issued ACM certificate for domain_name in this region (only without route53_zone_id)."
  type        = string
  default     = null
}

variable "cloudfront_certificate_arn" {
  description = "An issued ACM certificate for domain_name in us-east-1 (only without route53_zone_id)."
  type        = string
  default     = null
}

variable "image" {
  description = "The DocExtract image — the same one self-hosters run (ARCHITECTURE.md §3.3). Pin a version or a digest."
  type        = string
  default     = "ghcr.io/drex7001/docextract:latest"
}

# --- network ----------------------------------------------------------------------------------------------------------

variable "vpc_cidr" {
  description = "CIDR of the VPC."
  type        = string
  default     = "10.40.0.0/16"
}

variable "availability_zones" {
  description = "How many availability zones to spread subnets over (2 or 3)."
  type        = number
  default     = 2

  validation {
    condition     = var.availability_zones >= 2 && var.availability_zones <= 3
    error_message = "2 or 3."
  }
}

variable "nat_gateway_per_az" {
  description = "One NAT gateway per availability zone (resilient) instead of one shared (cheaper)."
  type        = bool
  default     = false
}

# --- database ---------------------------------------------------------------------------------------------------------

variable "db_instance_class" {
  description = "RDS PostgreSQL instance class."
  type        = string
  default     = "db.t4g.medium"
}

variable "db_allocated_storage_gb" {
  description = "Initial storage; it grows automatically up to db_max_allocated_storage_gb."
  type        = number
  default     = 50
}

variable "db_max_allocated_storage_gb" {
  description = "Storage autoscaling ceiling."
  type        = number
  default     = 500
}

variable "db_multi_az" {
  description = "A standby in a second availability zone (ARCHITECTURE.md §3.3: once revenue justifies it)."
  type        = bool
  default     = false
}

variable "db_backup_retention_days" {
  description = "Automated backups and point-in-time recovery window (RPO 5 min, §18)."
  type        = number
  default     = 14

  validation {
    condition     = var.db_backup_retention_days >= 7 && var.db_backup_retention_days <= 35
    error_message = "7 to 35 days."
  }
}

variable "deletion_protection" {
  description = "Protect the database and the documents bucket from `terraform destroy`."
  type        = bool
  default     = true
}

# --- cache ------------------------------------------------------------------------------------------------------------

variable "valkey_node_type" {
  description = "ElastiCache for Valkey node type (rate limits, §3.3)."
  type        = string
  default     = "cache.t4g.micro"
}

variable "valkey_replicas" {
  description = "Replicas next to the primary (1 = automatic failover across availability zones)."
  type        = number
  default     = 1
}

# --- services ---------------------------------------------------------------------------------------------------------

variable "api" {
  description = "API tasks: size and autoscaling on CPU (§3.3: 2+ tasks behind the load balancer)."
  type = object({
    cpu        = optional(number, 1024)
    memory     = optional(number, 2048)
    min_tasks  = optional(number, 2)
    max_tasks  = optional(number, 10)
    target_cpu = optional(number, 60)
  })
  default = {}
}

variable "worker" {
  description = "Worker tasks: size, concurrency and autoscaling on the queue (WorkerJobs per task, published by the scheduler)."
  type = object({
    cpu           = optional(number, 2048)
    memory        = optional(number, 4096)
    concurrency   = optional(number, 4)
    min_tasks     = optional(number, 1)
    max_tasks     = optional(number, 20)
    jobs_per_task = optional(number, 8)
  })
  default = {}
}

variable "scheduler" {
  description = "The scheduler task (always one)."
  type = object({
    cpu    = optional(number, 512)
    memory = optional(number, 1024)
  })
  default = {}
}

variable "environment" {
  description = "Extra non-secret DOCEXTRACT_* settings for every task (e.g. DOCEXTRACT_MODEL_CHEAP_OPENAI)."
  type        = map(string)
  default     = {}

  validation {
    condition     = alltrue([for key in keys(var.environment) : startswith(key, "DOCEXTRACT_") || startswith(key, "OTEL_")])
    error_message = "Only DOCEXTRACT_* and OTEL_* variables (D-002)."
  }
}

variable "billing" {
  description = "Paddle billing (cloud plans, §14): turns on DOCEXTRACT_BILLING_PROVIDER=paddle. Its keys go in the operator secret."
  type = object({
    enabled     = optional(bool, false)
    environment = optional(string, "production")
  })
  default = {}
}

# --- edge -------------------------------------------------------------------------------------------------------------

variable "waf_rate_limit_per_5min" {
  description = "Requests per client IP per 5 minutes before the WAF blocks it (the app's own per-organization limits apply as well)."
  type        = number
  default     = 3000
}

variable "waf_auth_rate_limit_per_5min" {
  description = "Requests per client IP per 5 minutes to the sign-in, sign-up and password-reset endpoints."
  type        = number
  default     = 100
}

variable "cloudfront_price_class" {
  description = "CloudFront price class."
  type        = string
  default     = "PriceClass_100"
}

# --- email and alerting -----------------------------------------------------------------------------------------------

variable "email_from" {
  description = "Sender of DocExtract's emails; its domain is verified in SES (default: no-reply@<domain_name>)."
  type        = string
  default     = null
}

variable "alarm_email" {
  description = "Subscribed to the alarm topic (confirm the subscription email). Null: subscribe something else to the topic output."
  type        = string
  default     = null
}

variable "log_retention_days" {
  description = "CloudWatch Logs retention of the tasks' logs."
  type        = number
  default     = 90
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
  default     = {}
}
