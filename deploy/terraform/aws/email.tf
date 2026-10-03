# SES: the sender domain with DKIM, sent through SES's SMTP endpoint (EMAIL_BACKEND=ses, D-018). New SES accounts start
# in the sandbox — request production access before launch (docs-site/ops/README.md).

resource "aws_sesv2_email_identity" "domain" {
  email_identity = local.email_domain
  dkim_signing_attributes {
    next_signing_key_length = "RSA_2048_BIT"
  }
  tags = local.tags
}

# DKIM tokens, read back once the identity exists (`depends_on` defers the read on the first apply).
data "aws_sesv2_email_identity" "domain" {
  email_identity = aws_sesv2_email_identity.domain.email_identity
  depends_on     = [aws_sesv2_email_identity.domain]
}

locals {
  dkim_tokens = data.aws_sesv2_email_identity.domain.dkim_signing_attributes[0].tokens
}

resource "aws_sesv2_email_identity_mail_from_attributes" "domain" {
  email_identity         = aws_sesv2_email_identity.domain.email_identity
  mail_from_domain       = "mail.${local.email_domain}"
  behavior_on_mx_failure = "USE_DEFAULT_VALUE"
}

resource "aws_route53_record" "dkim" {
  count   = local.manage_dns ? 3 : 0
  zone_id = var.route53_zone_id
  name    = "${local.dkim_tokens[count.index]}._domainkey.${local.email_domain}"
  type    = "CNAME"
  ttl     = 1800
  records = ["${local.dkim_tokens[count.index]}.dkim.amazonses.com"]
}

resource "aws_route53_record" "mail_from_mx" {
  count   = local.manage_dns ? 1 : 0
  zone_id = var.route53_zone_id
  name    = "mail.${local.email_domain}"
  type    = "MX"
  ttl     = 1800
  records = ["10 feedback-smtp.${local.region}.amazonses.com"]
}

resource "aws_route53_record" "mail_from_spf" {
  count   = local.manage_dns ? 1 : 0
  zone_id = var.route53_zone_id
  name    = "mail.${local.email_domain}"
  type    = "TXT"
  ttl     = 1800
  records = ["v=spf1 include:amazonses.com -all"]
}
