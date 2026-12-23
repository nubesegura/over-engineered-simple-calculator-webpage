# IaC resource mapping - Terraform and CloudFormation

The AWS infrastructure of this repository is written twice: CloudFormation with the SAM transform (`templates/`, values in
`parameters/`) and Terraform with Terragrunt (`environments/`, `modules/`). The Terraform components call blocks of
[`nubesegura-terraform-modules`](https://github.com/nubesegura/nubesegura-terraform-modules). This page shows where each
piece of one tool is in the other, so a change can be carried across.

CloudFormation deploys both environments. The Terraform code is validated offline only, see
[ADR 0008](adr/0008-dual-iac-terraform-and-cloudformation.md).

## Units and stacks

| Terragrunt unit (`environments/<env>/edge/`) | Terraform component (`modules/`) | CloudFormation stack (`templates/`) |
|---|---|---|
| `cert` (us-east-1 provider) | `cert` | `cert.yaml`, its own stack in us-east-1 |
| `auth` | `auth` | `auth.yaml` (`AuthStack`) |
| `auth-bff` | `auth-bff` | `auth-bff.yaml` (`AuthBffStack`) |
| `frontend` | `frontend` | `frontend.yaml` (`FrontendStack`) |
| `root.hcl` and the `dependency` blocks | - | `root.yaml` (the three `AWS::CloudFormation::Stack` resources, wired by `Outputs` and `Parameters`) |

The certificate ARN reaches the frontend through a `dependency` block in Terragrunt and through the `CertificateArn`
parameter of the root stack in CloudFormation.

## Blocks

The pins are recorded in `block-pins.txt` (release tag and commit).

| Block (`blocks/`) | Tag | Module names (component) | CloudFormation resources it replaces |
|---|---|---|---|
| `acm-certificate` | `v0.8.0` | `certificate` (cert) | `AWS::CertificateManager::Certificate` |
| `sns-topic` | `v0.8.0` | `alerts` (cert, auth-bff) | `AWS::SNS::Topic`, `AWS::SNS::TopicPolicy`, `AWS::SNS::Subscription` |
| `cloudwatch-alarm` | `v0.5.0` | `certificate_expiry_alarms` (cert), `alarms` (auth-bff) | `AWS::CloudWatch::Alarm` |
| `lambda-function` | `v0.8.0` | `function` (auth-bff) | `AWS::Serverless::Function`, `AWS::IAM::Role`, `AWS::IAM::RolePolicy`, `AWS::Logs::LogGroup` |
| `cognito-user-pool` | `v0.9.0` | `user_pool` (auth) | `AWS::Cognito::UserPool`, `AWS::Cognito::UserPoolClient` (public) |
| `cloudfront-distribution` | `v0.9.0` | `distribution` (frontend) | `AWS::CloudFront::Distribution`, `OriginAccessControl`, `ResponseHeadersPolicy` |
| `s3-bucket` | `v0.9.0` | `bucket` (frontend) | `AWS::S3::Bucket`, `AWS::S3::BucketPolicy` |

## Resource types

How to read the **Kind** column:

- **1:1** - one resource in each tool.
- **Property** - a separate resource in Terraform, a property of another resource in CloudFormation.
- **SAM** - CloudFormation creates it from a SAM resource (`AWS::Serverless::*`).
- **Terraform only** / **CloudFormation only** - no counterpart, see the last section.

### cert

| Terraform address | Block | CloudFormation logical id and type, or property | Kind |
|---|---|---|---|
| `module.certificate` -> `aws_acm_certificate.this` | `acm-certificate` | `Certificate` `AWS::CertificateManager::Certificate` | 1:1 |
| `module.certificate` -> `aws_acm_certificate_validation.this` | `acm-certificate` | the stack waits for the issuance of `Certificate` | Terraform only |
| `module.alerts` -> `aws_sns_topic.this` | `sns-topic` | `AlertsTopic` `AWS::SNS::Topic` | 1:1 |
| `module.alerts` -> `aws_sns_topic_policy.this` | `sns-topic` | `AlertsTopicPolicy` `AWS::SNS::TopicPolicy` | 1:1 |
| `module.alerts` -> `aws_sns_topic_subscription.email` | `sns-topic` | `AlertsEmailSubscription` `AWS::SNS::Subscription` | 1:1 |
| `module.certificate_expiry_alarms` -> `aws_cloudwatch_metric_alarm.this` | `cloudwatch-alarm` | `CertificateExpiry30dAlarm`, `CertificateExpiry7dAlarm` `AWS::CloudWatch::Alarm` | 1:1 |

### auth

| Terraform address | Block | CloudFormation logical id and type, or property | Kind |
|---|---|---|---|
| `module.user_pool` -> `aws_cognito_user_pool.this` | `cognito-user-pool` | `UserPoolNonProd` or `UserPoolProd` `AWS::Cognito::UserPool` (one per environment) | 1:1 |
| `module.user_pool` -> `aws_cognito_user_pool_client.this` | `cognito-user-pool` | `PublicAppClient` `AWS::Cognito::UserPoolClient` | 1:1 |
| - | - | `AppClient` `AWS::Cognito::UserPoolClient` (confidential client) | CloudFormation only |
| - | - | `AppClientSecret` `AWS::SecretsManager::Secret` | CloudFormation only |
| - | - | `AppClientSecretPolicy` `AWS::SecretsManager::ResourcePolicy` | CloudFormation only |

### auth-bff

| Terraform address | Block | CloudFormation logical id and type, or property | Kind |
|---|---|---|---|
| `module.function` -> `aws_lambda_function.this` | `lambda-function` | `AuthBffFunction` `AWS::Serverless::Function` | SAM |
| `module.function` -> `aws_iam_role.this` | `lambda-function` | `FunctionRole` `AWS::IAM::Role` | 1:1 |
| `module.function` -> `aws_iam_role_policy.this` | `lambda-function` | `FunctionRolePolicy` `AWS::IAM::RolePolicy` | 1:1 |
| `module.function` -> `aws_cloudwatch_log_group.this` | `lambda-function` | `FunctionLogGroup` `AWS::Logs::LogGroup` | 1:1 |
| `aws_lambda_function_url.this` | component | `FunctionUrl` `AWS::Lambda::Url` | 1:1 |
| `module.alerts` -> `aws_sns_topic.this` | `sns-topic` | `AlertsTopic` `AWS::SNS::Topic` | 1:1 |
| `module.alerts` -> `aws_sns_topic_policy.this` | `sns-topic` | `AlertsTopicPolicy` `AWS::SNS::TopicPolicy` | 1:1 |
| `module.alerts` -> `aws_sns_topic_subscription.email` | `sns-topic` | `AlertsEmailSubscription` `AWS::SNS::Subscription` | 1:1 |
| `module.alarms` -> `aws_cloudwatch_metric_alarm.this` | `cloudwatch-alarm` | `ErrorsAlarm`, `ThrottlesAlarm` `AWS::CloudWatch::Alarm` | 1:1 |

The `lambda-function` block also declares `aws_lambda_alias.live`, `aws_lambda_event_source_mapping.queue`,
`aws_lambda_event_source_mapping.stream` and `aws_cloudwatch_metric_alarm.this`; this component creates none of them.

### frontend

| Terraform address | Block | CloudFormation logical id and type, or property | Kind |
|---|---|---|---|
| `module.bucket` -> `aws_s3_bucket.this` | `s3-bucket` | `WebBucket` `AWS::S3::Bucket` | 1:1 |
| `module.bucket` -> `aws_s3_bucket_public_access_block.this` | `s3-bucket` | `PublicAccessBlockConfiguration` of `WebBucket` | Property |
| `module.bucket` -> `aws_s3_bucket_ownership_controls.this` | `s3-bucket` | `OwnershipControls` of `WebBucket` | Property |
| `module.bucket` -> `aws_s3_bucket_versioning.this` | `s3-bucket` | `VersioningConfiguration` of `WebBucket` | Property |
| `module.bucket` -> `aws_s3_bucket_server_side_encryption_configuration.this` | `s3-bucket` | `BucketEncryption` of `WebBucket` | Property |
| `module.bucket` -> `aws_s3_bucket_lifecycle_configuration.this` | `s3-bucket` | `LifecycleConfiguration` of `WebBucket` | Property |
| `module.bucket` -> `aws_s3_bucket_policy.this` | `s3-bucket` | `WebBucketPolicy` `AWS::S3::BucketPolicy` | 1:1 |
| `module.distribution` -> `aws_cloudfront_origin_access_control.this` | `cloudfront-distribution` | `WebOriginAccessControl`, `BffOriginAccessControl` `AWS::CloudFront::OriginAccessControl` | 1:1 |
| `module.distribution` -> `aws_cloudfront_response_headers_policy.this` | `cloudfront-distribution` | `SecurityHeadersPolicy` `AWS::CloudFront::ResponseHeadersPolicy` | 1:1 |
| `module.distribution` -> `aws_cloudfront_distribution.this` | `cloudfront-distribution` | `Distribution` `AWS::CloudFront::Distribution` | 1:1 |
| `aws_lambda_permission.bff_invoke_function_url` | component | `BffInvokeFunctionUrlPermission` `AWS::Lambda::Permission` | 1:1 |
| `aws_lambda_permission.bff_invoke_function` | component | `BffInvokeFunctionPermission` `AWS::Lambda::Permission` | 1:1 |

Not created here: `aws_s3_bucket_notification.this` of `s3-bucket`, and `aws_cloudwatch_log_delivery_source.this`,
`aws_cloudwatch_log_delivery_destination.this` and `aws_cloudwatch_log_delivery.this` of `cloudfront-distribution`.

## Inputs and outputs

Only the names that differ between the tools.

| Terraform input or output | CloudFormation parameter or output |
|---|---|
| `domain_name` | `DomainName` |
| `alert_email` | `AlertEmail` |
| `user_pool_deletion_protection` | `UserPoolDeletionProtection` |
| `app_client_id` (input of `auth`, from `APP_CLIENT_ID`) | created by `AppClient`, output `AppClientId` |
| `app_client_secret_arn` (input of `auth`, from `APP_CLIENT_SECRET_ARN`) | created by `AppClientSecret`, output `AppClientSecretArn` of the `auth` stack |
| `artifact` (from `BFF_ARTIFACT_BUCKET`, `BFF_ARTIFACT_KEY`, `BFF_ARTIFACT_SHA256`) | `CodeUri`, built and uploaded by SAM |
| `log_retention_days`, `tracing_mode` | `LogRetentionDays`, `TracingMode` |
| `price_class`, `web_acl_arn` | `PriceClass`, `WebAclArn` |
| `bff_function_url_domain` | `BffFunctionUrlHost`, from the output `FunctionUrlHost` |
| `function_url_domain` | `FunctionUrlHost` |
| `user_pool_id`, `public_app_client_id`, `issuer_url` | `UserPoolId`, `PublicAppClientId`, `IssuerUrl` |
| `certificate_arn` | `CertificateArn` |
| `bucket_name`, `distribution_id`, `distribution_domain_name`, `website_url` | `WebBucketName`, `DistributionId`, `DistributionDomainName`, `WebsiteUrl` |

## Only in one tool

- `aws_acm_certificate_validation.this` (Terraform): CloudFormation waits for the certificate inside the resource itself.
- `alerts_topic_arn`, `pending_certificate_arn` and `validation_record` (Terraform outputs of `cert`): `cert.yaml` outputs only
  `CertificateArn`.
- `AppClient`, `AppClientSecret`, `AppClientSecretPolicy` (CloudFormation): Terraform receives the client id and the secret
  ARN as inputs, so the client secret is never part of its state.
- `aws_cognito_user_pool.this` has no `Retain` counterpart: the deletion policy of `UserPoolProd` exists only in CloudFormation.
- Stack policies (`templates/stack-policy-*.json`) exist only in CloudFormation.
- The BFF package is built by SAM for CloudFormation; Terraform takes a stored object and builds nothing.
