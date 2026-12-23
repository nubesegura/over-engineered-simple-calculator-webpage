variable "context" {
  type        = string
  description = "Functional context shared by every resource of the project (naming convention segment)"

  validation {
    condition     = can(regex("^[a-z0-9]+$", var.context))
    error_message = "context must contain only lowercase letters and digits."
  }
}

variable "env_type" {
  type        = string
  description = "Environment tier; always the last segment of every resource name"

  validation {
    condition     = contains(["dev", "qa", "prod"], var.env_type)
    error_message = "env_type must be dev, qa or prod."
  }
}

variable "user_pool_deletion_protection" {
  type        = string
  description = "Deletion protection of the user pool: ACTIVE in prod (COG-04), INACTIVE in dev so the stack can be destroyed"

  validation {
    condition     = contains(["ACTIVE", "INACTIVE"], var.user_pool_deletion_protection)
    error_message = "user_pool_deletion_protection must be ACTIVE or INACTIVE."
  }
}

variable "app_client_id" {
  type        = string
  description = "ID of the confidential app client, created and kept outside Terraform (not a secret)"

  validation {
    condition     = can(regex("^[A-Za-z0-9]{1,128}$", var.app_client_id))
    error_message = "app_client_id must be a Cognito app client id."
  }
}

variable "app_client_secret_arn" {
  type        = string
  description = "ARN of the Secrets Manager secret of the confidential app client, created outside Terraform (the ARN, never the value)"

  validation {
    condition     = can(regex("^arn:aws[a-z-]*:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:sm-[a-z0-9]+-${var.context}-auth-app-client-${var.env_type}-[A-Za-z0-9]{6}$", var.app_client_secret_arn))
    error_message = "app_client_secret_arn must be the ARN of the secret sm-<region>-<context>-auth-app-client-<env> of this environment."
  }
}
