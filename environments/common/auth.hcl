# Cognito user pool and app client used by the BFF. Identical for every environment;
# the per-environment values are read from env.hcl.
locals {
  env_vars = read_terragrunt_config(find_in_parent_folders("env.hcl"))
}

terraform {
  source = "${get_repo_root()}/modules/auth"
}

inputs = {
  user_pool_deletion_protection = local.env_vars.locals.user_pool_deletion_protection

  # The confidential client and its secret are managed outside Terraform: only the id and the ARN come in.
  # Offline runs use placeholders.
  app_client_id         = get_env("APP_CLIENT_ID", "offlineplaceholderclientid")
  app_client_secret_arn = get_env("APP_CLIENT_SECRET_ARN", "arn:aws:secretsmanager:us-east-2:000000000000:secret:sm-useast2-oecalc-auth-app-client-${local.env_vars.locals.env}-AbCdEf")
}
