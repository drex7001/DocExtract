terraform {
  required_version = ">= 1.9.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.60.0, < 7.0.0"
      # CloudFront certificates and its WAF live in us-east-1 whatever the region.
      configuration_aliases = [aws.us_east_1]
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
}
