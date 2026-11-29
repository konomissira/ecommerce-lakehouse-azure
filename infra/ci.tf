# The identity GitHub Actions deploys as (feature/09), with no secret anywhere.
#
#   Entra ID app + service principal   the deployer's identity in Azure
#   federated identity credential      "trust GitHub's OIDC tokens, but only for
#                                       jobs of this repo in the azure-dev environment"
#   Databricks service principal       the same identity, let into this workspace
#
# GitHub signs in to Azure with a short-lived OIDC token per run, then uses that
# Azure login to reach Databricks. Everything here is recreated with the
# workspace, and `make ci-vars` tells GitHub the new IDs after each apply.

data "azuread_client_config" "current" {}

resource "azuread_application" "deployer" {
  display_name = "sp-${local.name}-deployer"
  owners       = [data.azuread_client_config.current.object_id]
}

resource "azuread_service_principal" "deployer" {
  client_id = azuread_application.deployer.client_id
  owners    = [data.azuread_client_config.current.object_id]
}

resource "azuread_application_federated_identity_credential" "github" {
  application_id = azuread_application.deployer.id
  display_name   = "github-azure-dev"
  description    = "GitHub Actions jobs of ${var.github_repository} in the azure-dev environment"
  audiences      = ["api://AzureADTokenExchange"]
  issuer         = "https://token.actions.githubusercontent.com"
  # GitHub's immutable subject (repos created after 15 July 2026): names plus the
  # numeric owner and repo IDs, so a deleted-and-recreated repo with the same name
  # can never inherit this trust. `make tf-plan` looks the IDs up with gh.
  subject = "repo:${var.github_immutable_repository}:environment:azure-dev"
}

# Lets the deployer into this workspace, by its Entra application (client) ID.
resource "databricks_service_principal" "deployer" {
  application_id        = azuread_service_principal.deployer.client_id
  display_name          = azuread_application.deployer.display_name
  workspace_access      = true
  databricks_sql_access = true
}

# The job writes Bronze, Silver and Gold, and creates checkpoints. ALL_PRIVILEGES
# on the dev catalog keeps that simple; production would grant per schema.
# databricks_grant (singular) adds this one grant without removing the grants
# `make governance` gives to `account users`.
resource "databricks_grant" "deployer_catalog" {
  catalog    = databricks_catalog.lakehouse.name
  principal  = databricks_service_principal.deployer.application_id
  privileges = ["ALL_PRIVILEGES"]
}

# A small serverless warehouse for dbt, managed here so its ID is known and the
# deployer can be allowed to use it. It stops itself after 10 idle minutes.
resource "databricks_sql_endpoint" "lakehouse" {
  name                      = "wh-${local.name}"
  cluster_size              = "2X-Small"
  min_num_clusters          = 1
  max_num_clusters          = 1
  auto_stop_mins            = 10
  enable_serverless_compute = true
  warehouse_type            = "PRO"
}

resource "databricks_permissions" "warehouse" {
  sql_endpoint_id = databricks_sql_endpoint.lakehouse.id

  access_control {
    service_principal_name = databricks_service_principal.deployer.application_id
    permission_level       = "CAN_USE"
  }
}
