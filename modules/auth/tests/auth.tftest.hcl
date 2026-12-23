# Offline: the AWS provider is mocked, nothing is created. Values of templates/auth.yaml and parameters/.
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
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "000000000000"
    }
  }
  mock_resource "aws_cognito_user_pool" {
    defaults = {
      id       = "us-east-2_offline"
      arn      = "arn:aws:cognito-idp:us-east-2:000000000000:userpool/us-east-2_offline"
      endpoint = "cognito-idp.us-east-2.amazonaws.com/us-east-2_offline"
    }
  }
  mock_resource "aws_cognito_user_pool_client" {
    defaults = {
      id = "offlinepublicclientid"
    }
  }
}

variables {
  context                       = "oecalc"
  env_type                      = "dev"
  user_pool_deletion_protection = "INACTIVE"
  app_client_id                 = "offlineplaceholderclientid"
  app_client_secret_arn         = "arn:aws:secretsmanager:us-east-2:000000000000:secret:sm-useast2-oecalc-auth-app-client-dev-AbCdEf"
}

run "dev" {
  command = apply

  assert {
    condition = (
      module.user_pool.effective_settings.name == "cgnp-useast2-oecalc-dev" &&
      module.user_pool.effective_settings.deletion_protection == "INACTIVE" &&
      module.user_pool.effective_settings.tier == "LITE" &&
      module.user_pool.effective_settings.mfa_configuration == "OFF" &&
      join(",", module.user_pool.effective_settings.username_attributes) == "email"
    )
    error_message = "Pool settings of the template."
  }

  assert {
    condition     = length(module.user_pool.client_ids) == 1 && module.user_pool.effective_settings.client_names.public == "cgnc-useast2-oecalc-wscli-dev"
    error_message = "One public client, without secret."
  }

  assert {
    condition = (
      join(",", local.clients.public.explicit_auth_flows) == "ALLOW_USER_PASSWORD_AUTH,ALLOW_REFRESH_TOKEN_AUTH" &&
      local.clients.public.access_token_hours == 1 &&
      local.clients.public.id_token_hours == 1 &&
      local.clients.public.refresh_token_hours == 24
    )
    error_message = "Flows and token validity of the public client, as the template."
  }

  assert {
    condition     = alltrue([for f in fileset(path.module, "*.tf") : length(regexall("aws_secretsmanager|generate_secret|client_secret *=", file("${path.module}/${f}"))) == 0])
    error_message = "The component must not manage or read a client secret."
  }

  assert {
    condition = (
      output.user_pool_id == "us-east-2_offline" &&
      output.issuer_url == "https://cognito-idp.us-east-2.amazonaws.com/us-east-2_offline" &&
      output.app_client_id == "offlineplaceholderclientid" &&
      output.public_app_client_id == "offlinepublicclientid" &&
      output.app_client_secret_name == "sm-useast2-oecalc-auth-app-client-dev" &&
      output.app_client_secret_arn == var.app_client_secret_arn
    )
    error_message = "Every output keeps its name and format."
  }
}

run "prod" {
  command = apply

  variables {
    env_type                      = "prod"
    user_pool_deletion_protection = "ACTIVE"
    app_client_secret_arn         = "arn:aws:secretsmanager:us-east-2:000000000000:secret:sm-useast2-oecalc-auth-app-client-prod-AbCdEf"
  }

  assert {
    condition     = module.user_pool.effective_settings.name == "cgnp-useast2-oecalc-prod" && module.user_pool.effective_settings.deletion_protection == "ACTIVE" && output.app_client_secret_name == "sm-useast2-oecalc-auth-app-client-prod"
    error_message = "Prod protects the pool."
  }
}
