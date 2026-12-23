output "user_pool_id" {
  description = "ID of the Cognito user pool (hand-off value COGNITO_USER_POOL_ID for the backends)"
  value       = module.user_pool.user_pool_id
}

output "user_pool_arn" {
  description = "ARN of the Cognito user pool"
  value       = module.user_pool.user_pool_arn
}

output "issuer_url" {
  description = "Issuer (iss claim) of the tokens issued by the user pool"
  value       = module.user_pool.issuer_url
}

output "app_client_id" {
  description = "ID of the confidential app client, managed outside Terraform (hand-off value COGNITO_APP_CLIENT_ID; not a secret)"
  value       = var.app_client_id
}

output "public_app_client_id" {
  description = "ID of the public app client (hand-off value COGNITO_PUBLIC_APP_CLIENT_ID; not a secret)"
  value       = module.user_pool.client_ids["public"]
}

output "app_client_secret_name" {
  description = "Name of the Secrets Manager secret that holds the app client secret (a name, not the secret)"
  value       = "sm-${local.region_code}-${var.context}-auth-app-client-${var.env_type}"
}

output "app_client_secret_arn" {
  description = "ARN of the Secrets Manager secret that holds the app client secret (for the BFF role policy)"
  value       = var.app_client_secret_arn
}
