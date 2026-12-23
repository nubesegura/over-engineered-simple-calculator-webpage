# Offline: both AWS providers are mocked, nothing is created. Values of templates/cert.yaml.
mock_provider "aws" {}

mock_provider "aws" {
  alias = "us_east_1"

  mock_data "aws_region" {
    defaults = {
      region = "us-east-1"
    }
  }
  mock_data "aws_partition" {
    defaults = {
      partition  = "aws"
      dns_suffix = "amazonaws.com"
    }
  }
  mock_resource "aws_sns_topic" {
    defaults = {
      arn = "arn:aws:sns:us-east-1:000000000000:sns-useast1-oecalc-web-alerts-dev"
    }
  }
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "000000000000"
    }
  }
  # Marker: only an alarm created with this provider gets it.
  mock_resource "aws_cloudwatch_metric_alarm" {
    defaults = {
      arn = "arn:aws:cloudwatch:us-east-1:000000000000:alarm:offline"
    }
  }
  mock_resource "aws_acm_certificate" {
    defaults = {
      arn = "arn:aws:acm:us-east-1:000000000000:certificate/00000000-0000-0000-0000-000000000000"
      domain_validation_options = [{
        domain_name           = "over-engineered-simple-calculator.dev.nube-segura.com"
        resource_record_name  = "_a.example.com."
        resource_record_type  = "CNAME"
        resource_record_value = "_b.acm-validations.aws."
      }]
    }
  }
}

variables {
  context     = "oecalc"
  env_type    = "dev"
  domain_name = "over-engineered-simple-calculator.dev.nube-segura.com"
  alert_email = "alerts@offline.local"
}

run "dev" {
  command = apply

  assert {
    condition = (
      module.certificate.effective_settings.validation_method == "DNS" &&
      module.certificate.effective_settings.key_algorithm == "RSA_2048" &&
      module.certificate.effective_settings.wait_for_issuance &&
      module.certificate.effective_settings.issuance_timeout_minutes == 45 &&
      module.certificate.effective_settings.name_tag == "acm-useast1-oecalc-web-dev"
    )
    error_message = "DNS validation, RSA 2048, bounded wait and Name tag of the template."
  }

  assert {
    condition     = output.validation_record.name == "_a.example.com." && output.validation_record.type == "CNAME" && output.validation_record.value == "_b.acm-validations.aws." && startswith(output.certificate_arn, "arn:aws:acm:us-east-1:") && output.pending_certificate_arn == output.certificate_arn
    error_message = "One validation record and a us-east-1 certificate."
  }

  assert {
    condition     = output.alerts_topic_arn == "arn:aws:sns:us-east-1:000000000000:sns-useast1-oecalc-web-alerts-dev" && module.alerts.effective_settings.has_subscription && module.alerts.effective_settings.kms_key_id == null && contains(module.alerts.effective_settings.policy_sids, "DenyInsecureTransport")
    error_message = "Topic in us-east-1 with TLS-only policy and e-mail subscription."
  }

  assert {
    condition     = join(",", [for k, a in local.expiry_alarms : "${k}:${a.descriptor}:${a.threshold}:${a.comparison_operator}:${a.metric.statistic}:${a.metric.period}:${a.treat_missing_data}"]) == "30:web-cert-expiry-30d:30:LessThanOrEqualToThreshold:Minimum:86400:notBreaching,7:web-cert-expiry-7d:7:LessThanOrEqualToThreshold:Minimum:86400:notBreaching"
    error_message = "Thresholds and metric of the two expiry alarms."
  }

  assert {
    condition     = module.certificate_expiry_alarms.alarm_names["30"] == "alrm-useast1-oecalc-web-cert-expiry-30d-dev" && module.certificate_expiry_alarms.alarm_names["7"] == "alrm-useast1-oecalc-web-cert-expiry-7d-dev" && module.certificate_expiry_alarms.effective_settings.alarm_count == 2
    error_message = "Two expiry alarms named as in the template."
  }

  assert {
    condition     = alltrue([for k in ["30", "7"] : module.certificate_expiry_alarms.alarm_arns[k] == "arn:aws:cloudwatch:us-east-1:000000000000:alarm:offline"])
    error_message = "The expiry alarms must be created in us-east-1."
  }
}

run "prod" {
  command = apply

  variables {
    env_type    = "prod"
    domain_name = "over-engineered-simple-calculator.nube-segura.com"
  }

  assert {
    condition     = module.certificate.effective_settings.name_tag == "acm-useast1-oecalc-web-prod" && module.certificate.domain_name == "over-engineered-simple-calculator.nube-segura.com" && output.alerts_topic_arn == "arn:aws:sns:us-east-1:000000000000:sns-useast1-oecalc-web-alerts-prod"
    error_message = "Prod names, certificate and topic in us-east-1."
  }
}
