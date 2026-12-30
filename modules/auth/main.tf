# Cognito user pool and the public app client for command-line tools and end-to-end tests (spec 007). Twin of
# templates/auth.yaml. No hosted UI, no domain, no identity pool, no OAuth flows.
#
# The confidential client used by the BFF and its Secrets Manager secret are kept outside Terraform (spec 011,
# decision 2 B): only the client id and the secret ARN come in, so no client secret reaches a resource, an
# output or the state.
#
# Accepted gap G1 (security design review): local users only, no federation, so the team rules COG-01 and
# COG-02 are reported by the audit and are not worked around.
data "aws_region" "current" {}

locals {
  # Team naming convention: <acronym>-<region>-<context>[-<descriptor>]-<env-type>
  region_code = replace(data.aws_region.current.region, "-", "")

  # The key is the Terraform address of the client: changing it replaces the client and its id.
  clients = {
    public = {
      descriptor          = "wscli"
      explicit_auth_flows = ["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]
      access_token_hours  = 1
      id_token_hours      = 1
      refresh_token_hours = 24
    }
  }
}

# Fixed by the block: users created and recovered by an administrator only, four character classes, temporary
# password of 7 days, token revocation, no user enumeration, clients without a secret.
module "user_pool" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/cognito-user-pool?ref=v1.0.0"

  context             = var.context
  region_code         = local.region_code
  env_type            = var.env_type
  deletion_protection = var.user_pool_deletion_protection == "ACTIVE"
  user_pool_tier      = "LITE"
  username_attributes = ["email"]
  mfa_configuration   = "OFF"

  password_minimum_length = 12

  clients = local.clients

}
