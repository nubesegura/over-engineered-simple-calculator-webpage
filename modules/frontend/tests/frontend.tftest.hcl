# Offline: the AWS provider is mocked, nothing is created. Values of templates/frontend.yaml and parameters/.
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
  mock_resource "aws_s3_bucket" {
    defaults = {
      bucket_regional_domain_name = "mock-web.s3.us-east-2.amazonaws.com"
    }
  }
  mock_resource "aws_cloudfront_distribution" {
    defaults = {
      id          = "EOFFLINE"
      arn         = "arn:aws:cloudfront::000000000000:distribution/EOFFLINE"
      domain_name = "offline.cloudfront.net"
    }
  }
}

variables {
  context                 = "oecalc"
  env_type                = "dev"
  domain_name             = "over-engineered-simple-calculator.dev.nube-segura.com"
  certificate_arn         = "arn:aws:acm:us-east-1:000000000000:certificate/00000000-0000-0000-0000-000000000000"
  price_class             = "PriceClass_100"
  force_destroy           = true
  web_acl_arn             = ""
  bff_function_name       = "fnc-useast2-oecalc-auth-bff-dev"
  bff_function_url_domain = "offline.lambda-url.us-east-2.on.aws"
}

run "dev" {
  command = apply

  assert {
    condition     = module.bucket.bucket_name == "bckt-useast2-oecalc-web-dev-000000000000"
    error_message = "Bucket name equal to the live pattern (account last)."
  }

  assert {
    condition = (
      module.bucket.effective_settings.sse_algorithm == "AES256" &&
      module.bucket.effective_settings.versioning == "Enabled" &&
      module.bucket.effective_settings.public_access_block &&
      module.bucket.effective_settings.force_destroy &&
      join(",", module.bucket.effective_settings.lifecycle_rule_ids) == "expire-noncurrent-versions" &&
      join(",", module.bucket.effective_settings.policy_sids) == "DenyInsecureTransport,AllowCloudFrontServicePrincipalReadOnly"
    )
    error_message = "Private, encrypted, versioned bucket with a TLS-only policy."
  }

  assert {
    condition     = join(",", local.bucket_policy_statements[0].actions) == "s3:GetObject" && join(",", local.bucket_policy_statements[0].principals.Service) == "cloudfront.amazonaws.com" && join(",", local.bucket_policy_statements[0].condition.StringEquals["AWS:SourceArn"]) == module.distribution.distribution_arn && endswith(local.bucket_policy_statements[0].resources[0], "/*")
    error_message = "Only this distribution reads the objects."
  }

  assert {
    condition = (
      module.distribution.effective_settings.minimum_tls == "TLSv1.2_2021" &&
      module.distribution.effective_settings.price_class == "PriceClass_100" &&
      module.distribution.effective_settings.web_acl_arn == null &&
      module.distribution.effective_settings.spa_fallback &&
      !module.distribution.effective_settings.access_logs &&
      length(module.distribution.effective_settings.blocked_countries) == 0 &&
      module.distribution.effective_settings.origins["s3-web"] == "s3" &&
      module.distribution.effective_settings.origins["lambda-auth-bff"] == "function_url" &&
      module.distribution.effective_settings.routes[0].path_pattern == "/auth/*" &&
      module.distribution.effective_settings.routes[0].origin == "lambda-auth-bff"
    )
    error_message = "Signed S3 and function origins, /auth/* route and settings of the template."
  }

  # The security headers are fixed by the block and tested there; the policy text belongs to this component.
  assert {
    condition     = strcontains(file("${path.module}/../../templates/frontend.yaml"), "ContentSecurityPolicy: \"${local.content_security_policy}\"")
    error_message = "The content security policy differs from the template."
  }

  assert {
    condition = (
      aws_lambda_permission.bff_invoke_function_url.source_arn == module.distribution.distribution_arn &&
      aws_lambda_permission.bff_invoke_function_url.function_url_auth_type == "AWS_IAM" &&
      aws_lambda_permission.bff_invoke_function.source_arn == module.distribution.distribution_arn &&
      aws_lambda_permission.bff_invoke_function.invoked_via_function_url
    )
    error_message = "CloudFront may invoke the BFF only through its URL, from this distribution."
  }

  assert {
    condition     = output.website_url == "https://over-engineered-simple-calculator.dev.nube-segura.com" && output.distribution_id == "EOFFLINE" && output.distribution_domain_name == "offline.cloudfront.net" && output.bucket_name == module.bucket.bucket_name
    error_message = "Every output keeps its name and format."
  }
}

run "prod" {
  command = apply

  variables {
    env_type          = "prod"
    domain_name       = "over-engineered-simple-calculator.nube-segura.com"
    price_class       = "PriceClass_All"
    force_destroy     = false
    web_acl_arn       = "arn:aws:wafv2:us-east-1:000000000000:global/webacl/offline/00000000-0000-0000-0000-000000000000"
    bff_function_name = "fnc-useast2-oecalc-auth-bff-prod"
  }

  assert {
    condition     = module.bucket.bucket_name == "bckt-useast2-oecalc-web-prod-000000000000" && !module.bucket.effective_settings.force_destroy
    error_message = "Prod never empties the bucket."
  }

  assert {
    condition     = module.distribution.effective_settings.web_acl_arn == var.web_acl_arn && module.distribution.effective_settings.price_class == "PriceClass_All"
    error_message = "Prod uses the web ACL and every edge location."
  }
}

run "prod_without_web_acl_is_refused" {
  command = plan

  variables {
    env_type    = "prod"
    web_acl_arn = ""
  }

  expect_failures = [var.web_acl_arn]
}

run "certificate_outside_us_east_1_is_refused" {
  command = plan

  variables {
    certificate_arn = "arn:aws:acm:us-east-2:000000000000:certificate/00000000-0000-0000-0000-000000000000"
  }

  expect_failures = [var.certificate_arn]
}
