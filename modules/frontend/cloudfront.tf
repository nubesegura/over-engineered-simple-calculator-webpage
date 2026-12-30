locals {
  # Content Security Policy (design 3.12). connect-src allows any https URL. The Service URL is now a
  # read-only label derived from the page origin (https://api.<site>/api/v1), so this is wider than needed:
  # it can be narrowed to that host once confirmed in a browser. The build serves CanvasKit and
  # fonts from this origin (--no-web-resources-cdn), so no third-party host is needed.
  # Validate in a browser in dev before prod and loosen only what is blocked.
  # wss: was added for the dev real-time (WebSocket) mode: the browser test of 2026-10-26 showed the
  # previous policy blocked it. Only the scheme is added; the host stays open like https:.
  content_security_policy = "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; worker-src 'self' blob:; connect-src 'self' https: wss:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
}

# CloudFront distribution with one origin access control per origin and the security headers policy. Fixed by
# the block: IPv6, HTTP/2 and HTTP/3, TLS 1.2_2021, requests to both origins always signed (SigV4), HTTPS to
# the function, the managed cache and origin request policies. /auth/* goes to the BFF, nothing cached; the
# 403 of the private bucket for a missing key serves the app shell. No logging (accepted gap CFD-05) and no
# geographic restriction (CFD-13), as the template.
module "distribution" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/cloudfront-distribution?ref=v1.0.0"

  context         = var.context
  region_code     = local.region_code
  env_type        = var.env_type
  descriptor      = "web"
  comment         = "Web page of ${var.context} (${var.env_type})"
  aliases         = [var.domain_name]
  certificate_arn = var.certificate_arn
  price_class     = var.price_class

  # Existing WAFv2 web ACL (global scope), created outside this repository; only prod requires it.
  web_acl_arn           = var.web_acl_arn != "" ? var.web_acl_arn : null
  allow_missing_web_acl = var.env_type != "prod"

  # The keys are the origin ids.
  origins = {
    "s3-web" = {
      type                       = "s3"
      domain_name                = module.bucket.bucket_regional_domain_name
      access_control_descriptor  = "web"
      access_control_description = "OAC of the ${var.context} web page (${var.env_type})"
    }
    "lambda-auth-bff" = {
      type                       = "function_url"
      domain_name                = var.bff_function_url_domain
      access_control_descriptor  = "auth-bff"
      access_control_description = "OAC of the ${var.context} auth BFF function URL (${var.env_type})"
    }
  }
  default_origin = "s3-web"
  routes         = [{ path_pattern = "/auth/*", origin = "lambda-auth-bff" }]
  spa_fallback   = true

  content_security_policy = local.content_security_policy
  headers_comment         = "Security headers of the ${var.context} web page (${var.env_type})"
}

# ---------------------------------------------------------
# Permission for CloudFront to call the BFF function URL. It lives here (not in the
# auth-bff module) because it needs the distribution ARN. Scoped to this distribution
# with source_arn; never a * principal. Since October 2025 a function URL needs both
# lambda:InvokeFunctionUrl and lambda:InvokeFunction (the latter restricted to calls made
# through the function URL).
# ---------------------------------------------------------
resource "aws_lambda_permission" "bff_invoke_function_url" {
  statement_id           = "AllowCloudFrontInvokeFunctionUrl"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = var.bff_function_name
  principal              = "cloudfront.amazonaws.com"
  source_arn             = module.distribution.distribution_arn
  function_url_auth_type = "AWS_IAM"
}

resource "aws_lambda_permission" "bff_invoke_function" {
  statement_id             = "AllowCloudFrontInvokeFunction"
  action                   = "lambda:InvokeFunction"
  function_name            = var.bff_function_name
  principal                = "cloudfront.amazonaws.com"
  source_arn               = module.distribution.distribution_arn
  invoked_via_function_url = true
}
