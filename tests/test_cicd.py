"""Static checks on the CI/CD set-up (feature/09): no secrets, the right identity."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_TEXT = (ROOT / ".github" / "workflows" / "deploy.yml").read_text()
DEPLOY = yaml.safe_load(DEPLOY_TEXT)
JOB = DEPLOY["jobs"]["deploy"]
BUNDLE = yaml.safe_load((ROOT / "databricks.yml").read_text())
CI_TF = (ROOT / "infra" / "ci.tf").read_text()


def triggers() -> dict:
    # PyYAML reads the key `on` as the boolean True.
    return DEPLOY.get("on") or DEPLOY[True]


def test_no_secret_is_used_anywhere_in_the_deploy():
    assert "secrets." not in DEPLOY_TEXT
    assert "DATABRICKS_TOKEN" not in DEPLOY_TEXT
    assert "DATABRICKS_CLIENT_SECRET" not in DEPLOY_TEXT


def test_the_deploy_signs_in_to_azure_with_oidc_then_uses_that_login():
    assert DEPLOY["permissions"]["id-token"] == "write"
    assert DEPLOY["permissions"]["contents"] == "read"
    login = next(s for s in JOB["steps"] if s.get("uses", "").startswith("azure/login@"))
    assert login["with"]["client-id"] == "${{ vars.AZURE_CLIENT_ID }}"
    assert login["with"]["tenant-id"] == "${{ vars.AZURE_TENANT_ID }}"
    assert "client-secret" not in login["with"]
    assert JOB["env"]["DATABRICKS_AUTH_TYPE"] == "azure-cli"


def test_the_job_runs_in_the_environment_the_federation_policy_trusts():
    assert JOB["environment"] == "azure-dev"


def test_it_deploys_only_after_ci_passes_on_main_or_by_hand():
    on = triggers()
    assert on["workflow_run"]["workflows"] == ["CI"]
    assert on["workflow_run"]["branches"] == ["main"]
    assert "workflow_dispatch" in on
    assert "conclusion == 'success'" in JOB["if"]


def test_it_skips_instead_of_failing_when_no_workspace_is_up():
    steps = JOB["steps"]
    assert steps[0]["id"] == "workspace"
    assert all(s.get("if") == "steps.workspace.outputs.up == 'true'" for s in steps[1:])


def test_it_deploys_the_ci_target_and_never_two_at_once():
    commands = " ".join(s.get("run", "") for s in JOB["steps"])
    assert "bundle validate --target azure_ci" in commands
    assert "bundle deploy --target azure_ci" in commands
    assert DEPLOY["concurrency"]["cancel-in-progress"] is False


def test_the_ci_target_runs_as_the_service_principal_in_production_mode():
    target = BUNDLE["targets"]["azure_ci"]
    assert target["mode"] == "production"
    assert target["run_as"] == {"service_principal_name": "${var.deployer_application_id}"}
    assert target["workspace"]["root_path"].startswith("/Workspace/Shared/")
    assert BUNDLE["targets"]["dev"]["mode"] == "development", "local deploys stay personal"


def test_the_federated_credential_trusts_only_this_repo_and_environment():
    assert 'issuer         = "https://token.actions.githubusercontent.com"' in CI_TF
    assert 'subject = "repo:${var.github_immutable_repository}:environment:azure-dev"' in CI_TF
    assert "repo:${var.github_repository}:" not in CI_TF, (
        "GitHub sends the immutable owner@id/name@id subject for this repo; "
        "a name-only subject fails with AADSTS700213"
    )
    assert 'audiences      = ["api://AzureADTokenExchange"]' in CI_TF
    assert "azuread_application_password" not in CI_TF, "no client secret, ever"


def test_terraform_lets_the_deployer_into_each_new_workspace():
    assert "application_id        = azuread_service_principal.deployer.client_id" in CI_TF
    assert 'resource "databricks_grant" "deployer_catalog"' in CI_TF
    assert 'resource "databricks_grants"' not in CI_TF, (
        "the plural resource is authoritative and would remove the account users grants"
    )
    assert 'permission_level       = "CAN_USE"' in CI_TF


def test_the_warehouse_is_serverless_small_and_stops_itself():
    assert re.search(r'cluster_size\s+=\s+"2X-Small"', CI_TF)
    assert re.search(r"enable_serverless_compute\s+=\s+true", CI_TF)
    assert re.search(r"auto_stop_mins\s+=\s+10", CI_TF)


def test_destroying_the_workspace_tells_github_to_stop_deploying():
    makefile = (ROOT / "Makefile").read_text()
    destroy = makefile.split("tf-destroy:")[1].split("\n\n")[0]
    assert "ci-vars-clear" in destroy
    assert "gh variable delete DATABRICKS_HOST" in makefile


def test_terraform_gets_the_immutable_repo_ids_from_github():
    makefile = (ROOT / "Makefile").read_text()
    assert "(.owner.login)@" in makefile and "(.owner.id)/" in makefile and "(.name)@" in makefile
    for target in ("tf-plan:", "tf-destroy:"):
        recipe = makefile.split(target, 1)[1].split("\n\n", 1)[0]
        assert 'TF_VAR_github_immutable_repository="$$($(GH_IMMUTABLE_REPO))"' in recipe, target
    variables = (ROOT / "infra" / "variables.tf").read_text()
    assert 'variable "github_immutable_repository"' in variables
