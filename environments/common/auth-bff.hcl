# Backend for frontend (BFF) of the page: Lambda function + function URL (AWS_IAM) + log
# group + alarms. CloudFront reaches it through the frontend unit. Identical for every
# environment; per-environment values are read from env.hcl.
locals {
  env_vars = read_terragrunt_config(find_in_parent_folders("env.hcl"))
}

terraform {
  source = "${get_repo_root()}/modules/auth-bff"
}

dependency "auth" {
  config_path  = "${get_terragrunt_dir()}/../auth"
  skip_outputs = true # offline only, see the guard in root.hcl

  mock_outputs = {
    app_client_id          = "mockappclientid"
    app_client_secret_name = "sm-useast2-mock-auth-app-client-dev"
    app_client_secret_arn  = "arn:aws:secretsmanager:us-east-2:000000000000:secret:sm-useast2-mock-auth-app-client-dev-AbCdEf"
  }
  mock_outputs_allowed_terraform_commands = ["init", "validate", "plan", "show"]
}

inputs = {
  # Stored package of the function. Building and uploading it belongs to the cutover: offline runs use placeholders.
  artifact = {
    bucket     = get_env("BFF_ARTIFACT_BUCKET", "offline-placeholder")
    key        = get_env("BFF_ARTIFACT_KEY", "offline-placeholder.zip")
    sha256_b64 = get_env("BFF_ARTIFACT_SHA256", "${format("%043d", 0)}=")
  }

  app_client_id      = dependency.auth.outputs.app_client_id
  client_secret_name = dependency.auth.outputs.app_client_secret_name
  client_secret_arn  = dependency.auth.outputs.app_client_secret_arn
  allowed_origin     = "https://${local.env_vars.locals.web_domain_name}"
  log_retention_days = local.env_vars.locals.bff_log_retention_days
  tracing_mode       = local.env_vars.locals.bff_tracing_mode
  alert_email        = local.env_vars.locals.alert_email
}
