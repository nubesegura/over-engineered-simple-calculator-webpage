# Backend for frontend (BFF) of the page: one Lambda function behind a function URL with
# AWS_IAM authorization. It is reachable only through the CloudFront distribution (OAC);
# the Lambda permission for CloudFront lives in modules/frontend because it needs the
# distribution ARN. The function runs outside any VPC and calls Cognito unsigned, so its
# role writes logs, reads one Secrets Manager secret (the app client secret) and, when tracing is
# on, writes X-Ray traces. Twin of templates/auth-bff.yaml.
data "aws_region" "current" {}

locals {
  # Team naming convention: <acronym>-<region>-<context>[-<descriptor>]-<env-type>
  region_code   = replace(data.aws_region.current.region, "-", "")
  service       = "auth-bff"
  function_name = "fnc-${local.region_code}-${var.context}-${local.service}-${var.env_type}"
  log_group     = "/aws/lambda/${local.function_name}"

  alarms = {
    errors = {
      descriptor  = "${local.service}-errors"
      metric_name = "Errors"

      comparison_operator = "GreaterThanOrEqualToThreshold"
      threshold           = 1
      evaluation_periods  = 1
      period              = 300
      description         = "The auth BFF function (${local.function_name}) returned errors. Check the log group ${local.log_group}."
    }
    throttles = {
      descriptor  = "${local.service}-throttles"
      metric_name = "Throttles"

      comparison_operator = "GreaterThanOrEqualToThreshold"
      threshold           = 1
      evaluation_periods  = 1
      period              = 300
      description         = "The auth BFF function (${local.function_name}) was throttled: the account concurrency is exhausted (a burst of requests or an attack)."
    }
  }
}

# Function, execution role (with the baseline permissions boundary) and log group. The package is a stored
# object; building and uploading it belongs to the cutover. No alias and no version, as the template.
# The alarms of the block have no OK action, so they are off and declared below.
module "function" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/lambda-function?ref=v1.0.0"

  context                   = var.context
  region_code               = local.region_code
  env_type                  = var.env_type
  service                   = local.service
  description               = "Backend for frontend of the ${var.context} page: login, refresh and logout against Cognito (${var.env_type})"
  runtime                   = "python3.14"
  architecture              = "arm64"
  handler                   = "handler.handler"
  memory_mb                 = 256
  timeout_s                 = 10
  artifact                  = var.artifact
  tracing                   = var.tracing_mode == "Active"
  log_retention_days        = var.log_retention_days
  permissions_boundary_name = var.permissions_boundary_name
  create_alias              = false
  alarms                    = {}
  alarm_topic_arn           = module.alerts.topic_arn

  # AWS_REGION is set by the Lambda runtime. No value is a secret: CLIENT_SECRET_ID is a name; the function
  # reads the secret from Secrets Manager once per execution environment.
  environment = {
    COGNITO_APP_CLIENT_ID = var.app_client_id
    ALLOWED_ORIGIN        = var.allowed_origin
    CLIENT_SECRET_ID      = var.client_secret_name
  }

  statements = [{
    sid       = "ReadClientSecret"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [var.client_secret_arn]
  }]
}

resource "aws_lambda_function_url" "this" {
  function_name      = module.function.function_name
  authorization_type = "AWS_IAM"
}

# Alarms notify only a topic of their own region, and the certificate topic lives in us-east-1: the function
# has its own topic. Accepted gap G8: no customer managed key.
module "alerts" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/sns-topic?ref=v1.0.0"

  context                 = var.context
  region_code             = local.region_code
  env_type                = var.env_type
  descriptor              = "${local.service}-alerts"
  disable_kms_encryption  = true
  allow_cloudwatch_alarms = true
  email_endpoint          = var.alert_email
}

module "alarms" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/cloudwatch-alarm?ref=v1.0.0"

  context     = var.context
  region_code = local.region_code
  env_type    = var.env_type
  alarms = {
    for key, alarm in local.alarms : key => {
      descriptor          = alarm.descriptor
      description         = alarm.description
      comparison_operator = alarm.comparison_operator
      threshold           = alarm.threshold
      evaluation_periods  = alarm.evaluation_periods
      treat_missing_data  = "notBreaching"
      metric = {
        namespace   = "AWS/Lambda"
        metric_name = alarm.metric_name
        statistic   = "Sum"
        period      = alarm.period
        dimensions  = { FunctionName = module.function.function_name }
      }
    }
  }
  alarm_action_arns = [module.alerts.topic_arn]
  ok_action_arns    = [module.alerts.topic_arn]
}
