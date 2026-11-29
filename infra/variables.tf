variable "location" {
  description = "Azure region for every resource."
  type        = string
  default     = "uksouth"
}

variable "environment" {
  description = "Short environment name, used in resource names and tags."
  type        = string
  default     = "dev"

  validation {
    condition     = can(regex("^[a-z]{2,8}$", var.environment))
    error_message = "environment must be 2 to 8 lower-case letters, such as dev."
  }
}

variable "monthly_budget" {
  description = "Monthly budget for the whole subscription, in your billing currency."
  type        = number
  default     = 20

  validation {
    condition     = var.monthly_budget > 0
    error_message = "monthly_budget must be above zero."
  }
}

variable "budget_email" {
  description = "Where budget alerts are sent. Set TF_VAR_budget_email in .env."
  type        = string

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.budget_email))
    error_message = "budget_email must be an email address."
  }
}

variable "catalog" {
  description = "The Unity Catalog catalog of the lakehouse."
  type        = string
  default     = "ecommerce"

  validation {
    condition     = can(regex("^[a-z][a-z0-9_]{0,62}$", var.catalog))
    error_message = "catalog must be a lower-case identifier, such as ecommerce."
  }
}

variable "github_repository" {
  description = "owner/name of the GitHub repository allowed to deploy. Set TF_VAR_github_repository in .env."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$", var.github_repository))
    error_message = "github_repository must look like owner/name."
  }
}

variable "github_immutable_repository" {
  description = "The same repository as owner@owner_id/name@repo_id, GitHub's immutable OIDC subject. `make tf-plan` fills it from the GitHub API; never typed by hand."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9-]+@[0-9]+/[A-Za-z0-9._-]+@[0-9]+$", var.github_immutable_repository))
    error_message = "github_immutable_repository must look like owner@123/name@456. Run Terraform through make (it asks gh for the IDs), and check that `gh auth status` works."
  }
}
