terraform {
  required_version = "~> 1.16.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.37.0, < 7.0.0"

      # CloudFront only accepts ACM certificates issued in us-east-1.
      configuration_aliases = [aws.us_east_1]
    }
  }
}
