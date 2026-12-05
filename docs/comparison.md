# BigQuery vs Databricks on Azure: an honest comparison

The same multi-tenant ecommerce KPI platform, built twice:

- **The original**, [ecommerce-kpi-platform](https://github.com/konomissira/ecommerce-kpi-platform):
  BigQuery, dbt, a FastAPI backend and a React dashboard, live at
  [kpi.kono-dev.co.uk](https://kpi.kono-dev.co.uk).
- **This port**, ecommerce-lakehouse-azure: Azure Databricks, Unity Catalog, dbt,
  Terraform and GitHub Actions.

Both use the same mock Shopify data (2,000 orders, 200 customers, 30 products, refunds on
about 7% of orders), the same two tenants (`brand_a` and `brand_b`, split 70/30) and the
same three Gold marts: `mart_daily_revenue`, `mart_customer_retention` and
`mart_product_performance`. The differences below come from the platforms and the
choices made on them, not from the data.

All costs and counts were measured on this project, between April and December 2026.

## At a glance

| Layer | BigQuery (original) | Databricks on Azure (this port) |
|---|---|---|
| Storage | BigQuery managed storage, EU | Delta tables on our own ADLS Gen2, an open format |
| Ingestion | `dbt seed` loads the CSVs | Landing-zone contract, then `COPY INTO` / Auto Loader into all-STRING Bronze with load metadata, reconciled per tenant (3,377 rows) |
| Transformation | dbt-bigquery: staging views, mart tables | dbt-databricks: Silver views (`try_cast`, cast-error columns, `QUALIFY`), Gold Delta tables |
| Data tests | 52 dbt tests | 66 dbt tests, including reconciliation from Bronze to Silver to Gold |
| Orchestration | dbt run by hand | A Databricks Asset Bundle job: Auto Loader, then `dbt build` |
| Tenant isolation | In the API: the tenant comes from a Clerk JWT and is bound as `@tenant_id` | In the data: a Unity Catalog row filter on every Gold table, driven by an entitlement table |
| Infrastructure | GCP console and dbt | Terraform: workspace, lake, Unity Catalog objects, deployer identity, warehouse, budget |
| CI/CD | GitHub Actions: ruff and pytest | CI: lint, 271 tests, dbt parse, terraform validate. CD: OIDC deploy as a service principal, no stored secret |
| AI layer | Separate project (Vertex AI routing over BigQuery) | Built in: a Databricks-hosted Llama model routes to 8 vetted queries, 30/30 on the evaluation set |
| App | React + FastAPI, live | Command line for now; a React UI is feature/12 |
| Python tests | 55 | 271 |

## Cost

| | BigQuery | Databricks on Azure |
|---|---|---|
| Platform cost for the whole project | **£0**: everything stayed in the free tier | **£9.24**: every Azure session combined |
| Building without paying | BigQuery free tier | Databricks Free Edition: Bronze, dbt, the job and governed questions were all built at £0 |
| Cost of sitting idle | None: storage and queries are billed, not time | A premium workspace bills by the hour while it exists: NAT gateway, public IP, the SQL warehouse while awake |
| How idle cost is controlled | Nothing to do | `make tf-destroy` after every session; rebuild in 6–10 minutes |
| Hosting the live demo | About £12 a month (Vercel, Render, Cloudflare) | Not hosted yet (feature/12) |

**What the numbers say.** At this data size BigQuery is effectively free, and it costs
nothing while nobody is using it. Azure Databricks charges for simply existing, so the
port only stayed cheap because all of it is in Terraform: destroy after each session,
rebuild in minutes. The one expensive moment proves the point: on 29 November the
workspace stayed up during a few hours at the gym, and the running total reached £6.47
before the destroy.

**What they don't say.** At company scale both platforms charge mainly for compute, and
the comparison turns on workload, not idle time. This project is too small to measure
that.

## Governance

**Where tenant isolation lives is the biggest difference.**

- **BigQuery original: the application enforces it.** Every request goes through one
  FastAPI chokepoint that binds the caller's tenant. That's simple and testable, but it
  only protects that path. Anyone given read access to the dataset directly, through the
  console, a notebook or a BI tool, sees every tenant.
- **Databricks port: the data enforces it.** A row filter on each Gold table checks
  `governance.tenant_access` for the current user. It applies to every path: the SQL
  editor, BI tools, the job, the AI service, and even the table's owner. Giving or
  removing access is a row in a table, not a code change. `make governance-verify`
  checks 12 cases, and the governed questions demo showed it end to end: restricted to
  `brand_a`, "compare the brands" returned only `brand_a`.

To be fair to BigQuery: it has row-level access policies that work the same way. The
original simply enforced isolation in the API. The lesson is about the pattern, not the
vendor: **put isolation in the data, and let the application add to it, not replace it.**

| | BigQuery (original) | Databricks on Azure |
|---|---|---|
| Who may read | A least-privilege service account (BigQuery Data Viewer and Job User) | Grants on Gold only, to `account users`; Bronze and Silver stay private |
| Pipeline identity | A GCP service account | An Entra ID service principal; the job runs as it |
| Deployment credentials | A service account used by the hosted backend | None stored: GitHub signs in through OIDC each run |
| Audit of AI questions | n/a | `governance.question_log`: who, what, which router, how many rows |

## Developer experience

**BigQuery was faster to get right.** There's nothing to provision: create a dataset,
`dbt seed`, `dbt build`, done. One sign-in (`gcloud auth application-default login`), no
networking, no idle bill. Feedback is quick, and the failure modes are mostly in your
own SQL.

**Azure Databricks had more moving parts, and each one failed once.** These are the
blockers we actually hit, each now fixed in code and covered by a test or a make
target:

| Problem | Cause |
|---|---|
| `CREATE CATALOG` failed with a metastore storage-root error | The Azure metastore has no default storage; the catalog needs a managed location on our own lake |
| 403 right after `terraform apply` | Azure role assignments take a minute or two to apply everywhere (fixed with a 90-second wait) |
| A resource group left behind after destroy | Databricks creates a managed resource group that is deleted separately |
| AADSTS500200 | The Databricks account console doesn't accept personal Microsoft accounts, so Databricks-side OIDC was impossible; we moved the trust to Entra ID |
| AADSTS700213 | GitHub's OIDC subject for new repos includes immutable owner and repo IDs |
| Expired or conflicting CLI profiles | Each rebuilt workspace has a new URL; the saved profile has to be forgotten first |
| The job ran 64 of 66 dbt tests | A bundle sync exclude (`tests/**`) also matched `transform/tests` |

**What Databricks gave back for that effort:**

- **Open storage.** The data sits as Delta files in our own storage account, readable by
  other engines, not locked inside the warehouse.
- **Real ingestion.** Auto Loader with a landing contract replaces seeds; files arrive,
  are checked, and are tracked by a checkpoint.
- **One place for governance.** Catalog, grants, row filters and lineage in Unity
  Catalog, enforced for every tool.
- **The pipeline as code.** One `databricks.yml` defines the job; CI deploys it as a
  service principal.
- **Models next to the data.** The governed questions call a model hosted in the same
  workspace, so the AI layer needed no second cloud.
- **A free tier that covers real work.** Databricks Free Edition carried most of the
  build.

## When I would choose which

**BigQuery** when the team is SQL-first and small, usage is spiky or light, the company
is on Google Cloud, and nobody wants to run infrastructure. Zero idle cost is a real
advantage.

**Databricks on Azure** when the company already runs on Microsoft (common in UK
enterprises), when workloads mix batch, streaming, ML and AI, when governance must hold
across many tools and teams, or when data should stay in an open format on storage the
company owns.

**Either way**, the decisions that mattered most were the same:

1. A contract at the landing zone, and reject rather than guess.
2. Reconcile row counts between every layer.
3. Enforce tenant isolation in the data, not only in the app.
4. Everything in code, so it can be destroyed and rebuilt.
5. Federated identity (OIDC) instead of stored keys.
6. For AI: the model routes, tested SQL answers, and an evaluation set keeps it honest.
