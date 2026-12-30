# ---------------------------------------------------------
# CloudFront certificate (us-east-1), validated by DNS. This unit creates no DNS record: the validation
# record is an output, published as a DNS contract record and applied by the DNS repository. Twin of
# templates/cert.yaml.
# ---------------------------------------------------------
locals {
  # The certificate, its topic and its alarms live in us-east-1 whatever the region of the other units.
  region_code = "useast1"
}

# No subject alternative names. The block waits until ACM sees the CNAME in public DNS, for 45 minutes at most
# (the role session of a pipeline lasts 60), and returns the ARN only once the certificate is issued.
module "certificate" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/acm-certificate?ref=v1.0.0"

  providers = {
    aws = aws.us_east_1
  }

  context     = var.context
  region_code = local.region_code
  env_type    = var.env_type
  descriptor  = "web"
  domain_name = var.domain_name
}
