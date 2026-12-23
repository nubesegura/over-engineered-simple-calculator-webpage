# Static web page: private S3 bucket + CloudFront (OAC) with the certificate of the cert unit. No DNS
# resource: the alias records are published as DNS contract records. The same compiled Flutter app is uploaded in every environment; the only
# per-environment differences are the ones read from env.hcl.
locals {
  env_vars = read_terragrunt_config(find_in_parent_folders("env.hcl"))
}

terraform {
  source = "${get_repo_root()}/modules/frontend"
}

# The certificate comes from the cert unit; its output exists only once the certificate is issued.
dependency "cert" {
  config_path  = "${get_terragrunt_dir()}/../cert"
  skip_outputs = true # offline only, see the guard in root.hcl

  mock_outputs = {
    certificate_arn = "arn:aws:acm:us-east-1:000000000000:certificate/00000000-0000-0000-0000-000000000000"
  }
  mock_outputs_allowed_terraform_commands = ["init", "validate", "plan", "show"]
}

# CloudFront routes /auth/* to the BFF function URL and is allowed to invoke it.
dependency "auth_bff" {
  config_path  = "${get_terragrunt_dir()}/../auth-bff"
  skip_outputs = true # offline only, see the guard in root.hcl

  mock_outputs = {
    function_name       = "mock-function-name"
    function_url_domain = "mock.lambda-url.us-east-2.on.aws"
  }
  mock_outputs_allowed_terraform_commands = ["init", "validate", "plan", "show"]
}

inputs = {
  domain_name   = local.env_vars.locals.web_domain_name
  price_class   = local.env_vars.locals.cloudfront_price_class
  force_destroy = local.env_vars.locals.bucket_force_destroy
  web_acl_arn   = local.env_vars.locals.web_acl_arn

  certificate_arn = dependency.cert.outputs.certificate_arn

  bff_function_name       = dependency.auth_bff.outputs.function_name
  bff_function_url_domain = dependency.auth_bff.outputs.function_url_domain
}
