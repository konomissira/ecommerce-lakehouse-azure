# ecommerce-lakehouse-azure

**The same governed AI pattern, now on the enterprise stack UK employers use.**

The multi-tenant ecommerce KPI platform, rebuilt as a lakehouse on **Azure Databricks**.

The original runs on BigQuery with a dbt medallion pipeline. This port keeps the same
data (customers, orders, products and refunds for two brands), the same tenants and the
same Gold metrics, so the two can be compared honestly on cost, developer experience
and governance.

Built one feature branch at a time. **How the two compare, with measured costs:
[docs/comparison.md](docs/comparison.md).**

## Planned architecture

```
Mock Shopify CSV ──► Landing (volume / ADLS) ──► Bronze Delta ──► Silver ──► Gold marts
                      contract-checked            Auto Loader      dbt-databricks
                                                │
                                   Unity Catalog: catalog, schemas, grants,
                                   per-tenant row filters, lineage
Infrastructure: Terraform · Orchestration: Databricks Workflows · CI/CD: GitHub Actions
```

## Roadmap

Databricks work first on the free tier, then the Azure infrastructure in one short burst,
then the governed AI layer that ties this project to the rest of the portfolio.

| Branch | What it adds |
|---|---|
| `feature/01-repo-bootstrap` | Layout, tooling, CI, landing-path contract |
| `feature/02-databricks-setup` | Databricks Free Edition workspace: catalog, Bronze/Silver/Gold schemas, raw data in a volume |
| `feature/03-bronze-ingestion` | `COPY INTO` Bronze Delta tables (all strings + load metadata), reconciled per tenant |
| `feature/04-dbt-databricks` | Silver (typed, deduplicated) and Gold models ported to `dbt-databricks`, reconciled to Bronze |
| `feature/05-orchestration` | Databricks Asset Bundle: one job runs Auto Loader ingest, then dbt |
| `feature/06-azure-infra` | Terraform: resource group, ADLS Gen2, access connector, premium workspace, subscription budget |
| `feature/07-unity-catalog-azure` | Storage credential, external location and the `ecommerce` catalog on our own lake; the pipeline on Azure |
| `feature/08-governance` | Entitlement table, per-tenant row filter on every Gold table, Gold-only grants, isolation check |
| `feature/09-cicd` | GitHub Actions deploys the job as a service principal through OIDC: no stored secrets |
| `feature/10-governed-questions` | Natural-language questions over Gold: the model picks a vetted question, deterministic code runs parameterised SQL |
| `feature/11-comparison` | [BigQuery vs Databricks on Azure](docs/comparison.md): cost, developer experience, governance |
| `feature/12-web-app` | A React UI for the governed questions, deployed on Hetzner |

## Quick start

Requires Python 3.11+ and `make`.

```bash
make setup     # install the package and the git hooks
make check     # lint and tests, the same as CI
make data      # generate the mock Shopify data
```

### Databricks workspace

Requires the [Databricks CLI](https://docs.databricks.com/dev-tools/cli/install.html),
signed in once with `databricks auth login --host <your-workspace-url>`.

```bash
make workspace-plan   # check the CSVs against the contract; changes nothing
make workspace        # create catalog, schemas and volume; upload the CSVs
```

This creates `ecommerce.bronze`, `ecommerce.silver`, `ecommerce.gold` and the volume
`ecommerce.bronze.landing`. Set `LAKEHOUSE_CATALOG=workspace` to use the catalog that
Databricks Free Edition creates for you instead.

### Bronze

```bash
make bronze-plan      # print the CREATE TABLE and COPY INTO statements
make bronze           # load Bronze, then check row counts per tenant against the files
```

Bronze keeps every source column as a `STRING`, plus `_source_file`,
`_source_modified_at` and `_ingested_at`. `COPY INTO` skips files it has already
loaded, so the load is safe to re-run.

### Silver and Gold (dbt)

The dbt project lives in `transform/`. Copy `.env.example` to `.env` and fill in
`DBT_DATABRICKS_HOST` and `DBT_DATABRICKS_HTTP_PATH` (the SQL warehouse's
Connection details tab). The local dbt profile is `transform/profiles/profiles.yml`. There is no access token to store: `make dbt-build`
fetches a short-lived one from your Databricks CLI login.

```bash
make dbt-deps     # install dbt_utils
make dbt-parse    # check the project compiles, offline
make dbt-build    # build Silver and Gold, then run every test
```

| Layer | Models | Lands in |
|---|---|---|
| Silver | `stg_shopify__customers`, `__orders`, `__products`, `__refunds` (views) | `ecommerce.silver` |
| Gold | `mart_daily_revenue`, `mart_customer_retention`, `mart_product_performance` (Delta tables) | `ecommerce.gold` |

Silver applies types with `try_cast` and lists any value that failed in
`_cast_errors`, which a test requires to be empty, so nothing is lost silently. Two
reconciliation tests check that Silver holds every Bronze key once, and that Gold's
revenue adds up to Silver's, per tenant, to the penny.

### The pipeline job (Databricks Asset Bundle)

`databricks.yml` defines one job, `lakehouse-pipeline`, on serverless compute:

1. `bronze_autoloader`: Auto Loader picks up new landing files, checks every batch's
   tenants against the contract, and appends to Bronze (`src/lakehouse/autoloader.py`).
2. `dbt_build`: only if ingestion succeeded, `dbt build` builds and tests Silver and Gold.

```bash
make bundle-validate   # check databricks.yml against the workspace
make bundle-deploy     # upload the code and create or update the job
make bundle-run        # run it now
```

Set `BUNDLE_VAR_warehouse_id` in `.env`. The daily 06:00 schedule (London time) is
created paused. Auto Loader starts with a cutover: it skips files that `COPY INTO`
already loaded, so nothing is loaded twice. On an empty workspace, run the job once
with `include_existing_files=true`.

### Azure (Terraform)

`infra/` creates the Azure side: a resource group, an ADLS Gen2 data lake, the
managed identity Unity Catalog uses to reach it, a premium Azure Databricks
workspace, and a subscription budget that emails at 50%, 80% and a forecast 100%.

Set `ARM_SUBSCRIPTION_ID` and `TF_VAR_budget_email` in `.env`, sign in with
`az login`, then:

```bash
make tf-init      # once: download the providers
make tf-plan      # review what would change
make tf-apply     # apply exactly that plan
make tf-output    # workspace URL, storage account, lakehouse root
make tf-destroy   # at the end of every session: costs stop
```

Terraform also creates the Unity Catalog side: a storage credential for the access
connector's managed identity, an external location on `abfss://lakehouse@<lake>/`,
and the `ecommerce` catalog with its storage root there, so every table and volume
lives in our own ADLS Gen2 lake.

### Running the pipeline on Azure

Every `make` command runs against Azure with `ENV=azure`:

```bash
make tf-plan && make tf-apply   # bring the Azure side up (about 6 minutes)
make azure-login                # sign the CLI in to the new workspace, as profile `azure`
make azure-env                  # write .env.azure: workspace URL and warehouse ID
make workspace ENV=azure        # schemas, volume, contract-checked upload
make bronze ENV=azure           # COPY INTO Bronze, reconciled per tenant
make dbt-build ENV=azure        # Silver and Gold, every test
make tf-destroy                 # end of the session
```

> **Cost:** the workspace's secure cluster connectivity adds a NAT gateway, billed
> by the hour while the workspace exists. Everything here is reproducible with
> `make`, so destroy after each session and re-apply next time.

### Governance: per-tenant row-level security

`governance.tenant_access` says who may see which tenant (`*` for all); no row means
no data. A row filter, `governance.tenant_filter`, is attached by dbt to every Gold
table on every build, so no query returns another tenant's rows. `account users` may
read Gold only.

```bash
make governance                                          # once per workspace
make tenant-access PRINCIPAL=you@example.com TENANT='*'  # give yourself access
make dbt-build                                           # rebuild Gold with the filter
make governance-verify                                   # prove isolation, per tenant
```

### CI/CD: deploy with no secrets

`.github/workflows/deploy.yml` deploys the job after CI passes on `main`, or from the
Actions tab. Terraform creates an Entra ID app for the deployer with a federated
credential that trusts only this repository's `azure-dev` environment. GitHub signs in
to Azure with a short-lived OIDC token per run, then the Databricks CLI uses that Azure
login: no secret is stored anywhere. When no Azure workspace is up, the deploy skips.

Set `TF_VAR_github_repository=<owner>/ecommerce-lakehouse-azure` in `.env`, then:

```bash
make tf-apply && make azure-login && make azure-env
make ci-vars                  # tell GitHub the workspace and deployer IDs
make governance ENV=azure && make ci-entitle ENV=azure
# merge a PR, or Actions -> Deploy -> Run workflow
make tf-destroy               # also tells GitHub no workspace is up
```

### Governed questions: ask in plain English

```bash
make questions-setup                              # once: the question log table
make questions                                    # what you can ask
make ask Q="Top 5 products for brand_a"           # the model routes, rules as fallback
make ask Q="Compare the brands' revenue" ROUTER=rules
make questions-eval                               # score the rules offline (CI does too)
make questions-eval ROUTER=model                  # score the model on the same set
```

The pattern from the BigQuery project, on Databricks:

- **The model never writes SQL.** A Databricks-hosted model (`QUESTION_MODEL_ENDPOINT`)
  only picks one of 8 vetted questions and fills in its parameters, as JSON.
- **Everything it returns is checked.** Unknown questions, unknown parameters, bad
  dates, unknown tenants and out-of-range numbers are refused. If the model is missing,
  slow or wrong, deterministic rules route the question instead.
- **Values are bound, not pasted.** Tenants and dates go to Databricks as named
  parameters; only range-checked integers (`LIMIT`) are written into the SQL.
- **Questions run as you.** The tenant row filter on Gold still decides what comes
  back: restrict yourself to `brand_a` and "compare the brands" shows only `brand_a`.
- **Every question is logged** in `governance.question_log`: who, what, which router,
  which question, how many rows.

## BigQuery vs Databricks: the short version

| | BigQuery original | Databricks on Azure |
|---|---|---|
| Platform cost, whole project | £0 (free tier) | £9.24 (all Azure sessions; Free Edition for the rest) |
| Idle cost | None | Hourly while the workspace exists, so destroy after each session; rebuild in 6–10 minutes |
| Tenant isolation | In the API | In the data: row filters on every Gold table |
| Data tests / Python tests | 52 / 55 | 66 / 271 |
| Deploy credentials | A service account | None stored: OIDC |

The full comparison, with the blockers we hit and when to choose which:
[docs/comparison.md](docs/comparison.md).

## Landing-zone contract

Raw CSV files land as `<entity>/<file>.csv`, for `customers`, `orders`, `products` and
`refunds`. Before Bronze accepts a file, the contract checks:

- the path: a known entity folder and a `.csv` file;
- the header: exactly the expected columns, in any order;
- every `tenant_id`: well formed and one of the known tenants.

Anything that fails is rejected rather than guessed. See `src/lakehouse/landing.py`.
