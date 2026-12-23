# Offline: the AWS provider is mocked, nothing is created. Values of templates/auth-bff.yaml and parameters/.
mock_provider "aws" {
  mock_data "aws_region" {
    defaults = {
      region = "us-east-2"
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
      arn = "arn:aws:sns:us-east-2:000000000000:sns-useast2-oecalc-auth-bff-alerts-dev"
    }
  }
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "000000000000"
    }
  }
  mock_resource "aws_iam_role" {
    defaults = {
      arn = "arn:aws:iam::000000000000:role/mock"
    }
  }
  mock_resource "aws_lambda_function_url" {
    defaults = {
      function_url = "https://mock.lambda-url.us-east-2.on.aws/"
    }
  }
}

variables {
  context                   = "oecalc"
  env_type                  = "dev"
  permissions_boundary_name = "iamp-useast2-baseline-boundary-org"
  artifact                  = { bucket = "offline-placeholder", key = "offline-placeholder.zip", sha256_b64 = "0000000000000000000000000000000000000000000=" }
  app_client_id             = "offlineplaceholderclientid"
  client_secret_name        = "sm-useast2-oecalc-auth-app-client-dev"
  client_secret_arn         = "arn:aws:secretsmanager:us-east-2:000000000000:secret:sm-useast2-oecalc-auth-app-client-dev-AbCdEf"
  allowed_origin            = "https://over-engineered-simple-calculator.dev.nube-segura.com"
  log_retention_days        = 30
  tracing_mode              = "PassThrough"
  alert_email               = "alerts@offline.local"
}

run "dev" {
  command = apply

  assert {
    condition = (
      module.function.effective_settings.function_name == "fnc-useast2-oecalc-auth-bff-dev" &&
      module.function.effective_settings.runtime == "python3.14" &&
      join(",", module.function.effective_settings.architectures) == "arm64" &&
      module.function.effective_settings.memory_size == 256 &&
      module.function.effective_settings.timeout == 10 &&
      module.function.effective_settings.handler == "handler.handler" &&
      !module.function.effective_settings.publish &&
      module.function.effective_settings.log_format == "JSON" &&
      module.function.effective_settings.log_group_retention == 30 &&
      module.function.effective_settings.tracing_mode == "PassThrough" &&
      module.function.effective_settings.role_name == "iamr-useast2-oecalc-auth-bff-dev" &&
      module.function.effective_settings.policy_name == "iamp-useast2-oecalc-auth-bff-dev" &&
      module.function.effective_settings.role_boundary == "arn:aws:iam::000000000000:policy/iamp-useast2-baseline-boundary-org" &&
      module.function.effective_settings.s3_key == "offline-placeholder.zip"
    )
    error_message = "Function, role and log settings of the template."
  }

  assert {
    condition = (
      length(module.function.effective_settings.environment) == 3 &&
      module.function.effective_settings.environment.COGNITO_APP_CLIENT_ID == "offlineplaceholderclientid" &&
      module.function.effective_settings.environment.ALLOWED_ORIGIN == "https://over-engineered-simple-calculator.dev.nube-segura.com" &&
      module.function.effective_settings.environment.CLIENT_SECRET_ID == "sm-useast2-oecalc-auth-app-client-dev"
    )
    error_message = "Environment variables of the template; no secret value."
  }

  assert {
    condition     = join(",", [for s in module.function.effective_settings.policy_document.Statement : s.Sid]) == "WriteOwnLogs,ReadClientSecret" && module.function.effective_settings.policy_document.Statement[0].Resource == "arn:aws:logs:us-east-2:000000000000:log-group:/aws/lambda/fnc-useast2-oecalc-auth-bff-dev:*" && module.function.effective_settings.policy_document.Statement[1].Resource == var.client_secret_arn
    error_message = "In dev the role writes its own log group and reads one secret, nothing else."
  }

  assert {
    condition     = aws_lambda_function_url.this.authorization_type == "AWS_IAM" && output.function_url_domain == "mock.lambda-url.us-east-2.on.aws" && output.function_name == "fnc-useast2-oecalc-auth-bff-dev"
    error_message = "IAM-authorized function URL and the output formats."
  }

  assert {
    condition     = module.alerts.topic_arn == "arn:aws:sns:us-east-2:000000000000:sns-useast2-oecalc-auth-bff-alerts-dev" && module.alerts.effective_settings.has_subscription && contains(module.alerts.effective_settings.policy_sids, "DenyInsecureTransport")
    error_message = "Topic in the region of the function, TLS-only policy and e-mail subscription."
  }

  assert {
    condition     = module.alarms.effective_settings.alarm_count == 2 && module.alarms.alarm_names.errors == "alrm-useast2-oecalc-auth-bff-errors-dev" && module.alarms.alarm_names.throttles == "alrm-useast2-oecalc-auth-bff-throttles-dev" && local.alarms.errors.metric_name == "Errors" && local.alarms.throttles.metric_name == "Throttles"
    error_message = "Errors and Throttles alarms of the template."
  }

  assert {
    condition     = join(",", [for k, a in local.alarms : "${k}:${a.comparison_operator}:${a.threshold}:${a.evaluation_periods}:${a.period}"]) == "errors:GreaterThanOrEqualToThreshold:1:1:300,throttles:GreaterThanOrEqualToThreshold:1:1:300"
    error_message = "Threshold and period of the alarms, as the template."
  }
}

run "prod" {
  command = apply

  variables {
    env_type           = "prod"
    client_secret_name = "sm-useast2-oecalc-auth-app-client-prod"
    client_secret_arn  = "arn:aws:secretsmanager:us-east-2:000000000000:secret:sm-useast2-oecalc-auth-app-client-prod-AbCdEf"
    allowed_origin     = "https://over-engineered-simple-calculator.nube-segura.com"
    log_retention_days = 365
    tracing_mode       = "Active"
  }

  assert {
    condition     = module.function.effective_settings.tracing_mode == "Active" && module.function.effective_settings.log_group_retention == 365 && module.function.effective_settings.function_name == "fnc-useast2-oecalc-auth-bff-prod"
    error_message = "Prod traces and keeps the logs for 365 days."
  }

  assert {
    condition     = join(",", [for s in module.function.effective_settings.policy_document.Statement : s.Sid]) == "WriteOwnLogs,WriteTraces,ReadClientSecret" && module.function.effective_settings.policy_document.Statement[2].Resource == var.client_secret_arn
    error_message = "In prod the role adds only the trace statement."
  }
}
