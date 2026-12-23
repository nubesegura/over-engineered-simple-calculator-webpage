# Spec 011: CloudFormation deploys this repository; this Terraform tree is prepared offline only. Every command not
# listed below (plan included, unknown ones too) stops here.
locals {
  offline_commands = ["fmt", "init", "validate", "render"]
  backend_args = [
    for arg in get_terraform_cli_args() : arg
    if length(regexall("^--?(backend|migrate-state|force-copy)", arg)) > 0 && arg != "-backend=false"
  ]
  checked_command = (
    contains(local.offline_commands, get_terraform_command()) && length(local.backend_args) == 0 ? get_terraform_command() :
    tonumber("blocked by spec 011: only offline commands are allowed")
  )

  # Read environment variables
  env_vars = read_terragrunt_config(find_in_parent_folders("env.hcl"))
  env      = local.env_vars.locals.env
  region   = local.env_vars.locals.aws_region

  # Naming convention: <acronym>-<region>-<context>[-<descriptor>]-<env-type>.
  # `context` is the same in every environment and in every version of the project
  # (sls, ecs, eks), so it lives here and not in env.hcl.
  context = "oecalc"

  # Mandatory business tags (team standard). The CI checks that repo-name matches the
  # GitHub repository name.
  mandatory_tags = {
    "team-owner"   = "nube-segura"
    "project-name" = "over-engineered-calculator"
    "app-name"     = "calc-web"
    "repo-name"    = "over-engineered-simple-calculator-webpage"
    "env-type"     = local.env
  }
}

# A plain init reaches the backend: every init, automatic ones included, runs without it.
terraform {
  extra_arguments "offline_init" {
    commands  = ["init"]
    arguments = ["-backend=false"]
  }
}

generate "provider" {
  path      = "provider.tf"
  if_exists = "overwrite_terragrunt"
  contents  = <<EOF
provider "aws" {
  region = "${local.region}"

  default_tags {
    tags = {
      "team-owner"   = "${local.mandatory_tags["team-owner"]}"
      "project-name" = "${local.mandatory_tags["project-name"]}"
      "app-name"     = "${local.mandatory_tags["app-name"]}"
      "repo-name"    = "${local.mandatory_tags["repo-name"]}"
      "env-type"     = "${local.mandatory_tags["env-type"]}"
    }
  }
}

# CloudFront only accepts ACM certificates issued in us-east-1.
provider "aws" {
  alias  = "us_east_1"
  region = "us-east-1"

  default_tags {
    tags = {
      "team-owner"   = "${local.mandatory_tags["team-owner"]}"
      "project-name" = "${local.mandatory_tags["project-name"]}"
      "app-name"     = "${local.mandatory_tags["app-name"]}"
      "repo-name"    = "${local.mandatory_tags["repo-name"]}"
      "env-type"     = "${local.mandatory_tags["env-type"]}"
    }
  }
}
EOF
}

# State bucket: created and managed by the account add-ons, published in SSM at /addons/org/tfstate/bucket-name
# (us-east-2). The caller exports its name as TF_STATE_BUCKET; there is no default, so an unset variable fails.
# The bucket default (SSE-KMS) applies: no encrypt and no kms_key_id here. disable_init = true: Terragrunt never
# creates or updates the bucket. The Region is us-east-2 for every unit, also for edge/cert (its provider is us-east-1).
remote_state {
  backend      = "s3"
  disable_init = true
  generate = {
    path      = "backend.tf"
    if_exists = "overwrite_terragrunt"
  }
  config = {
    bucket = get_env("TF_STATE_BUCKET")
    # Forward slashes on every OS: on Windows path_relative_to_include() returns backslashes, which would point a local run
    # at a different state key than the CI.
    key          = "over-engineered-simple-calculator-webpage/${replace(path_relative_to_include(), "\\", "/")}/terraform.tfstate"
    region       = "us-east-2"
    use_lockfile = true # Use native S3 locking
  }
}

# Naming inputs shared by every unit (merged with the unit and common inputs).
inputs = {
  context  = local.context
  env_type = local.env

  # Account baseline permissions boundary for the roles this repository creates (module auth-bff); the ARN is built in the module.
  permissions_boundary_name = "iamp-useast2-baseline-boundary-org"
}
