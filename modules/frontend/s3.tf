data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  # Team naming convention: <acronym>-<region>-<context>[-<descriptor>]-<env-type>
  region_code = replace(data.aws_region.current.region, "-", "")
  name_mid    = "${local.region_code}-${var.context}"

  # S3 bucket names are global: the account ID keeps this one unique. The live name has the account last, so
  # it is passed whole to the block (the block would put the account before the environment).
  bucket_name = "bckt-${local.name_mid}-web-${var.env_type}-${data.aws_caller_identity.current.account_id}"

  # Only this distribution reads the objects; the block adds the TLS-only deny (S3.5).
  bucket_policy_statements = [{
    sid        = "AllowCloudFrontServicePrincipalReadOnly"
    principals = { Service = ["cloudfront.amazonaws.com"] }
    actions    = ["s3:GetObject"]
    resources  = ["${module.bucket.bucket_arn}/*"]
    condition  = { StringEquals = { "AWS:SourceArn" = [module.distribution.distribution_arn] } }
  }]
}

# ---------------------------------------------------------
# Private bucket with the compiled Flutter web app. Only CloudFront reads it (OAC). No depends_on between this
# module and the distribution: it would close a cycle (origin and bucket policy need each other).
# ---------------------------------------------------------
module "bucket" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/s3-bucket?ref=v1.0.0"

  context       = var.context
  region_code   = local.region_code
  env_type      = var.env_type
  descriptor    = "web"
  bucket_name   = local.bucket_name
  force_destroy = var.force_destroy

  # AES256, as the template: the content is public through the distribution and rebuildable.
  use_service_managed_key = true

  # Every deploy overwrites the whole site: do not keep old versions forever.
  lifecycle_rules = [{
    id                                     = "expire-noncurrent-versions"
    noncurrent_version_expiration_days     = var.noncurrent_version_retention_days
    abort_incomplete_multipart_upload_days = 7
  }]

  policy_statements = local.bucket_policy_statements
}
