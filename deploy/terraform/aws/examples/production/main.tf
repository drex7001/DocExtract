# DocExtract Cloud — a production root configuration (copy it next to your other infrastructure and fill in
# terraform.tfvars; see deploy/terraform/aws/README.md for the first deployment's steps).

terraform {
  required_version = ">= 1.9.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.60.0, < 7.0.0"
    }
    random = {
      source  = "hashicorp/random"
      version = ">= 3.9.0, < 4.0.0"
    }
    http = {
      source  = "hashicorp/http"
      version = ">= 3.6.0, < 4.0.0"
    }
  }

  # Keep state remote, encrypted and locked, e.g.:
  # backend "s3" {
  #   bucket       = "my-terraform-state"
  #   key          = "docextract/production.tfstate"
  #   region       = "eu-west-1"
  #   encrypt      = true
  #   use_lockfile = true
  # }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { environment = "production" }
  }
}

# CloudFront's certificate and WAF live in us-east-1.
provider "aws" {
  alias  = "us_east_1"
  region = "us-east-1"
  default_tags {
    tags = { environment = "production" }
  }
}

module "docextract" {
  source = "../.."
  providers = {
    aws           = aws
    aws.us_east_1 = aws.us_east_1
  }

  name            = var.name
  domain_name     = var.domain_name
  route53_zone_id = var.route53_zone_id
  image           = var.image
  alarm_email     = var.alarm_email
  db_multi_az     = var.db_multi_az
  billing         = { enabled = var.billing_enabled }
}

variable "region" {
  description = "AWS region of the stack."
  type        = string
  default     = "eu-west-1"
}

variable "name" {
  description = "Resource name prefix."
  type        = string
  default     = "docextract-prod"
}

variable "domain_name" {
  description = "The app's hostname."
  type        = string
}

variable "route53_zone_id" {
  description = "Hosted zone of domain_name (certificates, DNS, SES records)."
  type        = string
  default     = null
}

variable "image" {
  description = "The DocExtract image, pinned (ghcr.io/drex7001/docextract:<version> or @sha256:…)."
  type        = string
}

variable "alarm_email" {
  description = "Receives the alarms (confirm the SNS subscription)."
  type        = string
  default     = null
}

variable "db_multi_az" {
  description = "A database standby in a second availability zone."
  type        = bool
  default     = false
}

variable "billing_enabled" {
  description = "Paddle billing (set the Paddle keys in the operator secret first)."
  type        = bool
  default     = false
}

output "url" {
  value = module.docextract.url
}

output "dns_records" {
  value = module.docextract.dns_records
}

output "operator_secret_arn" {
  value = module.docextract.operator_secret_arn
}

output "alarm_topic_arn" {
  value = module.docextract.alarm_topic_arn
}

output "run_task" {
  value = module.docextract.run_task
}
