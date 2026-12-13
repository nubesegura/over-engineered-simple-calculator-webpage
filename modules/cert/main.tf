# ---------------------------------------------------------
# CloudFront certificate (us-east-1), validated by DNS. This unit creates no DNS record: the validation
# record is an output, published as a DNS contract record and applied by the DNS repository. Twin of
# templates/cert.yaml.
# ---------------------------------------------------------
data "aws_caller_identity" "current" {}

locals {
  # The certificate, its topic and its alarms live in us-east-1 whatever the region of the other units.
  name_mid = "useast1-${var.context}"
}

resource "aws_acm_certificate" "web" {
  provider = aws.us_east_1

  domain_name       = var.domain_name
  validation_method = "DNS" # Automatic renewal (ACM-01)
  key_algorithm     = "RSA_2048"

  # ACM certificates have no name attribute: the convention goes in the Name tag.
  tags = {
    Name = "acm-${local.name_mid}-web-${var.env_type}"
  }

  lifecycle {
    create_before_destroy = true

    # No subject alternative names are set, so ACM returns exactly one validation option; the
    # validation_record output relies on it.
    postcondition {
      condition     = length(self.domain_validation_options) == 1
      error_message = "The certificate must have exactly one domain validation option (no subject alternative names)."
    }
  }
}

# No validation_record_fqdns: the resource waits until ACM sees the CNAME in public DNS and issues the
# certificate. The certificate, topic and alarms above exist before this wait ends.
resource "aws_acm_certificate_validation" "web" {
  provider = aws.us_east_1

  certificate_arn = aws_acm_certificate.web.arn

  # Same bound as the CloudFormation path (task 2.4, A16): CERT_WAIT_MINUTES defaults to 45 and
  # the role session lasts 60 minutes minus 5. Without it the provider default would hold the
  # run far past the session. The wait only ends in time if the DNS repository applied the record.
  timeouts {
    create = "45m"
  }
}
