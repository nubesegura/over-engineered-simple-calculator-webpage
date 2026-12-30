# ---------------------------------------------------------
# Certificate expiry alerts (team standard ACM-03: 30 and 7 days, no more).
#
# The CloudFront certificate lives in us-east-1 and ACM publishes its DaysToExpiry
# metric only there. CloudWatch alarms can only watch metrics of their own region, so the
# alarms and the SNS topic they notify are created in us-east-1 too (aws.us_east_1).
# ---------------------------------------------------------
locals {
  expiry_alarms = {
    for days in [30, 7] : tostring(days) => {
      descriptor          = "web-cert-expiry-${days}d"
      description         = "Certificate of ${var.domain_name} expires in less than ${days} days. DNS-validated certificates renew by themselves: check the validation CNAME if this does not clear."
      comparison_operator = "LessThanOrEqualToThreshold"
      threshold           = days
      evaluation_periods  = 1
      treat_missing_data  = "notBreaching"
      metric = {
        namespace   = "AWS/CertificateManager"
        metric_name = "DaysToExpiry"
        statistic   = "Minimum"
        period      = 86400
        dimensions  = { CertificateArn = module.certificate.pending_certificate_arn }
      }
    }
  }
}

# Accepted gap G8: no customer managed key for the topic, as in the template.
module "alerts" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/sns-topic?ref=v1.0.0"

  providers = {
    aws = aws.us_east_1
  }

  context                 = var.context
  region_code             = local.region_code
  env_type                = var.env_type
  descriptor              = "web-alerts"
  disable_kms_encryption  = true
  allow_cloudwatch_alarms = true
  email_endpoint          = var.alert_email
}

module "certificate_expiry_alarms" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/cloudwatch-alarm?ref=v1.0.0"

  providers = {
    aws = aws.us_east_1
  }

  context           = var.context
  region_code       = local.region_code
  env_type          = var.env_type
  alarms            = local.expiry_alarms
  alarm_action_arns = [module.alerts.topic_arn]
  ok_action_arns    = [module.alerts.topic_arn]
}
