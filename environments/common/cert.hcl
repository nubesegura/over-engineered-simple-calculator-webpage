# CloudFront certificate (us-east-1) with its SNS topic and expiry alarms. No DNS resource: the validation
# record is an output, published as a DNS contract record. Identical for every environment; per-environment
# values are read from env.hcl. The certificate must be issued before the frontend unit runs.
locals {
  env_vars = read_terragrunt_config(find_in_parent_folders("env.hcl"))
}

terraform {
  source = "${get_repo_root()}/modules/cert"
}

inputs = {
  domain_name = local.env_vars.locals.web_domain_name
  alert_email = local.env_vars.locals.alert_email
}
