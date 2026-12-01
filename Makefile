.PHONY: setup lint format test check data workspace-plan workspace bronze-plan bronze dbt-deps dbt-parse dbt-build bundle-validate bundle-deploy bundle-run tf-init tf-plan tf-apply tf-destroy tf-output azure-login azure-env governance tenant-access tenant-revoke governance-verify questions questions-setup ask questions-eval ci-vars ci-vars-clear ci-entitle

# Local settings (not secrets) such as DBT_DATABRICKS_HOST; see .env.example.
# `make <target> ENV=azure` also loads .env.azure on top, so the same commands
# run against the Azure workspace instead of Databricks Free Edition.
ENV ?=
-include .env
ifneq ($(ENV),)
$(if $(wildcard .env.$(ENV)),,$(error .env.$(ENV) is missing: run `make azure-env` first))
include .env.$(ENV)
endif
export

# dbt gets a short-lived OAuth token from your Databricks CLI login, so no
# long-lived access token is ever created or stored.
DBT_TOKEN = $$(databricks auth token --host "https://$$DBT_DATABRICKS_HOST" \
	| python -c 'import json, sys; print(json.load(sys.stdin)["access_token"])')

setup:  ## Install the package in editable mode with dev tools, and the git hooks
	python -m pip install -e ".[dev]"
	pre-commit install

lint:  ## Lint and check formatting without changing files
	ruff check .
	ruff format --check .

format:  ## Fix lint issues and format
	ruff check --fix .
	ruff format .

test:
	python -m pytest

check: lint test  ## What CI runs

data:  ## Generate the mock Shopify data (copied from the original project)
	cd data_generator && python generate_shopify_data.py

workspace-plan:  ## Check the CSVs against the landing contract and print the plan; changes nothing
	python -m lakehouse.setup_workspace --dry-run

workspace:  ## Create catalog, schemas and landing volume, then upload the checked CSVs
	python -m lakehouse.setup_workspace

bronze-plan:  ## Print the Bronze SQL (CREATE TABLE + COPY INTO); changes nothing
	python -m lakehouse.bronze --plan

bronze:  ## Load the landing CSVs into Bronze Delta tables and reconcile counts per tenant
	python -m lakehouse.bronze

dbt-deps:  ## Install dbt packages (dbt_utils)
	cd transform && dbt deps

dbt-parse:  ## Check the dbt project compiles; needs no Databricks connection (CI runs this)
	cd transform && DBT_DATABRICKS_HOST=ci DBT_DATABRICKS_HTTP_PATH=ci DBT_DATABRICKS_TOKEN=ci \
		dbt parse --profiles-dir profiles

dbt-build:  ## Build Silver and Gold on Databricks and run every dbt test, in dependency order
	cd transform && DBT_DATABRICKS_TOKEN="$(DBT_TOKEN)" dbt build --profiles-dir profiles

bundle-validate:  ## Check databricks.yml against your workspace
	databricks bundle validate

bundle-deploy:  ## Upload src/ and transform/ and create or update the job
	databricks bundle deploy

bundle-run:  ## Run the pipeline job now and follow its progress
	databricks bundle run lakehouse_pipeline

# ---------------------------------------------------------------- Azure (Terraform)
# Costs money while it exists: run `make tf-destroy` at the end of every session.
TF = terraform -chdir=infra

# GitHub's OIDC subject for repos created after 15 July 2026 carries immutable IDs:
# repo:owner@owner_id/name@repo_id:... This asks the GitHub API for that form.
GH_IMMUTABLE_REPO = gh api repos/$(TF_VAR_github_repository) --jq '"\(.owner.login)@\(.owner.id)/\(.name)@\(.id)"'

tf-init:  ## Download the Terraform providers (once, and after version changes)
	$(TF) init

tf-plan:  ## Show what Terraform would create, change or delete; changes nothing
	TF_VAR_github_immutable_repository="$$($(GH_IMMUTABLE_REPO))" $(TF) plan -out=tfplan

tf-apply:  ## Apply exactly the plan you just reviewed
	$(TF) apply tfplan

tf-destroy:  ## Delete every Azure resource of this project, so costs stop
	TF_VAR_github_immutable_repository="$$($(GH_IMMUTABLE_REPO))" $(TF) destroy
	-$(MAKE) --no-print-directory ci-vars-clear

tf-output:  ## Show the workspace URL, storage account and other outputs
	$(TF) output

azure-login:  ## Sign the Databricks CLI in to the new Azure workspace, as profile `azure`
	python -m lakehouse.azure_env --forget-profile
	databricks auth login --host "$$($(TF) output -raw workspace_url)" --profile azure

azure-env:  ## Write .env.azure from Terraform and the Azure workspace (after every tf-apply)
	python -m lakehouse.azure_env

# ---------------------------------------------------------------- governance
# Order on a fresh workspace: make governance, then give yourself access
# (make tenant-access PRINCIPAL=you@example.com TENANT='*'), then make dbt-build.

governance:  ## Create the entitlement table and tenant row filter; grant Gold only to account users
	python -m lakehouse.governance setup

tenant-access:  ## Let PRINCIPAL see TENANT (brand_a, brand_b or '*'): make tenant-access PRINCIPAL=... TENANT=...
	python -m lakehouse.governance grant "$(PRINCIPAL)" "$(TENANT)"

tenant-revoke:  ## Remove all of PRINCIPAL's access: make tenant-revoke PRINCIPAL=...
	python -m lakehouse.governance revoke "$(PRINCIPAL)"

governance-verify:  ## Prove isolation: switch your own access per tenant and check every Gold table
	python -m lakehouse.governance verify

# ---------------------------------------------------------------- governed questions
# A model (or the rules) picks one of the vetted questions; fixed SQL runs as you,
# so the tenant row filter still applies. ROUTER=auto|model|rules (default auto).

questions:  ## List the vetted questions you can ask
	python -m lakehouse.questions list

questions-setup:  ## Create the question log table (once per workspace, after make governance)
	python -m lakehouse.questions setup

ask:  ## Ask in plain English: make ask Q="top 5 products for brand_a" [ROUTER=rules]
	python -m lakehouse.questions ask "$(Q)" $(if $(ROUTER),--router $(ROUTER))

questions-eval:  ## Score a router on the evaluation set: ROUTER=rules (offline, default) or model
	python -m lakehouse.questions evaluate --router $(or $(ROUTER),rules)

# ---------------------------------------------------------------- CI/CD (GitHub Actions)
# The Deploy workflow reads these GitHub environment variables. None is a secret.
GH_ENV = azure-dev

ci-vars:  ## Tell GitHub the current Azure workspace and deployer IDs (run after every tf-apply)
	gh api --method PUT "repos/{owner}/{repo}/environments/$(GH_ENV)" --silent
	gh variable set DATABRICKS_HOST --env $(GH_ENV) --body "$$($(TF) output -raw workspace_url)"
	gh variable set DATABRICKS_WAREHOUSE_ID --env $(GH_ENV) --body "$$($(TF) output -raw warehouse_id)"
	gh variable set AZURE_CLIENT_ID --env $(GH_ENV) --body "$$($(TF) output -raw deployer_client_id)"
	gh variable set AZURE_TENANT_ID --env $(GH_ENV) --body "$$($(TF) output -raw tenant_id)"

ci-vars-clear:  ## Tell GitHub no workspace is up, so deploys skip (tf-destroy runs this)
	-gh variable delete DATABRICKS_HOST --env $(GH_ENV)
	-gh variable delete DATABRICKS_WAREHOUSE_ID --env $(GH_ENV)
	-gh variable delete AZURE_CLIENT_ID --env $(GH_ENV)

ci-entitle:  ## Give the deployer service principal access to every tenant (after make governance ENV=azure)
	python -m lakehouse.governance grant "$$($(TF) output -raw deployer_client_id)" '*'
