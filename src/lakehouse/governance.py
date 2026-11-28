"""Per-tenant row-level security in Unity Catalog, and a test that proves it.

    python -m lakehouse.governance setup                       # make governance
    python -m lakehouse.governance grant  you@x.com brand_a    # make tenant-access ...
    python -m lakehouse.governance revoke you@x.com
    python -m lakehouse.governance verify                      # make governance-verify

How it works:

- `governance.tenant_access` is the entitlement table: one row per person and the
  tenant they may see, or `*` for every tenant. No row means no data: deny by default.
- `governance.tenant_filter(row_tenant)` returns true only when the current user has
  a matching row. dbt attaches it as a ROW FILTER to every Gold table, on every build,
  so no query, however written, returns another tenant's rows.
- Grants: `account users` may read Gold only. Bronze, Silver and the entitlement
  table are never granted to them.

`verify` switches the caller's own access to each tenant in turn, then to none,
checks what every Gold table returns each time, and always restores the caller's
original access afterwards.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Callable, Iterable
from typing import Any

from lakehouse.landing import KNOWN_TENANTS
from lakehouse.setup_workspace import (
    SetupError,
    check_identifier,
    fetch_rows,
    make_client,
    pick_warehouse,
    run_sql,
)

ALL_TENANTS = "*"
READERS = "account users"
GOLD_TABLES = ("mart_daily_revenue", "mart_customer_retention", "mart_product_performance")

EMAIL = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


# ---------------------------------------------------------------- validation


def check_principal(principal: str) -> str:
    """A user's email, or a service principal's application ID. Goes into SQL."""
    if EMAIL.fullmatch(principal or "") or UUID.fullmatch(principal or ""):
        return principal
    raise SetupError(f"not a user email or service principal ID: {principal!r}")


def check_access_tenant(tenant: str) -> str:
    if tenant == ALL_TENANTS or tenant in KNOWN_TENANTS:
        return tenant
    raise SetupError(f"unknown tenant {tenant!r}; use one of {sorted(KNOWN_TENANTS)} or '*'")


# ---------------------------------------------------------------- SQL


def setup_statements(catalog: str) -> list[str]:
    c = check_identifier(catalog)
    return [
        f"CREATE SCHEMA IF NOT EXISTS {c}.governance "
        "COMMENT 'Who may see which tenant, and the row filter that enforces it'",
        f"CREATE TABLE IF NOT EXISTS {c}.governance.tenant_access (\n"
        "  principal STRING NOT NULL COMMENT 'User email or service principal ID',\n"
        "  tenant_id STRING NOT NULL COMMENT 'A tenant, or * for every tenant',\n"
        "  granted_by STRING,\n"
        "  granted_at TIMESTAMP\n"
        ") COMMENT 'Entitlements: no row means no data'",
        f"CREATE OR REPLACE FUNCTION {c}.governance.tenant_filter(row_tenant STRING)\n"
        "RETURNS BOOLEAN\n"
        "COMMENT 'Row filter: true only if the current user may see this tenant'\n"
        "RETURN EXISTS (\n"
        f"  SELECT 1 FROM {c}.governance.tenant_access AS a\n"
        "  WHERE a.principal = current_user()\n"
        f"    AND (a.tenant_id = '{ALL_TENANTS}' OR a.tenant_id = row_tenant)\n"
        ")",
        f"GRANT USE CATALOG ON CATALOG {c} TO `{READERS}`",
        f"GRANT USE SCHEMA, SELECT ON SCHEMA {c}.gold TO `{READERS}`",
        f"REVOKE ALL PRIVILEGES ON SCHEMA {c}.bronze FROM `{READERS}`",
        f"REVOKE ALL PRIVILEGES ON SCHEMA {c}.silver FROM `{READERS}`",
        f"REVOKE ALL PRIVILEGES ON SCHEMA {c}.governance FROM `{READERS}`",
    ]


def grant_statements(catalog: str, principal: str, tenant: str) -> list[str]:
    """Replace the principal's access with one tenant, or every tenant."""
    c = check_identifier(catalog)
    p, t = check_principal(principal), check_access_tenant(tenant)
    return [
        *revoke_statements(c, p),
        f"INSERT INTO {c}.governance.tenant_access "
        f"VALUES ('{p}', '{t}', current_user(), current_timestamp())",
    ]


def revoke_statements(catalog: str, principal: str) -> list[str]:
    c, p = check_identifier(catalog), check_principal(principal)
    return [f"DELETE FROM {c}.governance.tenant_access WHERE principal = '{p}'"]


# ---------------------------------------------------------------- verification

Query = Callable[[str], list[dict[str, Any]]]


def visible_tenants(query: Query, catalog: str, table: str) -> set[str]:
    rows = query(f"SELECT DISTINCT tenant_id FROM {catalog}.gold.{table}")
    return {r["tenant_id"] for r in rows}


def verify(
    query: Query,
    execute: Callable[[Iterable[str]], None],
    catalog: str,
    tenants: Iterable[str] = sorted(KNOWN_TENANTS),
    tables: Iterable[str] = GOLD_TABLES,
) -> list[tuple[str, str, set[str], bool]]:
    """Switch the caller's access through every case and record what each table shows.

    Returns (access, table, tenants seen, passed) rows. The caller's original access
    is restored even if a check fails or a query errors.
    """
    c = check_identifier(catalog)
    me = check_principal(query("SELECT current_user() AS me")[0]["me"])
    original = [
        r["tenant_id"]
        for r in query(
            f"SELECT tenant_id FROM {c}.governance.tenant_access WHERE principal = '{me}'"
        )
    ]
    tenants, tables = list(tenants), list(tables)
    cases = [(t, {t}) for t in tenants] + [("none", set()), (ALL_TENANTS, set(tenants))]

    results = []
    try:
        for access, expected in cases:
            if access == "none":
                execute(revoke_statements(c, me))
            else:
                execute(grant_statements(c, me, access))
            for table in tables:
                seen = visible_tenants(query, c, table)
                results.append((access, table, seen, seen == expected))
    finally:
        execute(revoke_statements(c, me))
        for tenant in original:
            execute(
                [
                    f"INSERT INTO {c}.governance.tenant_access "
                    f"VALUES ('{me}', '{check_access_tenant(tenant)}', "
                    "current_user(), current_timestamp())"
                ]
            )
    return results


# ---------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:  # pragma: no cover
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--catalog", default=os.environ.get("LAKEHOUSE_CATALOG", "ecommerce"))
    parser.add_argument("--profile", default=os.environ.get("DATABRICKS_CONFIG_PROFILE"))
    parser.add_argument("--warehouse-id", default=os.environ.get("DATABRICKS_WAREHOUSE_ID"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup")
    grant = commands.add_parser("grant")
    grant.add_argument("principal")
    grant.add_argument("tenant")
    revoke = commands.add_parser("revoke")
    revoke.add_argument("principal")
    commands.add_parser("verify")
    args = parser.parse_args(argv)

    try:
        client = make_client(args.profile)
        warehouse = pick_warehouse(client, args.warehouse_id)

        def execute(statements: Iterable[str]) -> None:
            for statement in statements:
                run_sql(client, warehouse, statement)

        def query(statement: str) -> list[dict[str, Any]]:
            return fetch_rows(run_sql(client, warehouse, statement))

        if args.command == "setup":
            execute(setup_statements(args.catalog))
            print(f"Governance ready: {args.catalog}.governance.tenant_access and tenant_filter")
        elif args.command == "grant":
            execute(grant_statements(args.catalog, args.principal, args.tenant))
            print(f"{args.principal} may now see: {args.tenant}")
        elif args.command == "revoke":
            execute(revoke_statements(args.catalog, args.principal))
            print(f"{args.principal} may now see: nothing")
        else:
            results = verify(query, execute, args.catalog)
            for access, table, seen, passed in results:
                shown = ", ".join(sorted(seen)) or "(no rows)"
                verdict = "OK" if passed else "FAIL"
                print(f"  access {access:<8} {table:<26} sees {shown:<18} {verdict}")
            if not all(r[3] for r in results):
                print(
                    "\nIsolation check FAILED: a table showed rows it should not.", file=sys.stderr
                )
                return 1
            print("\nIsolation check passed: every Gold table shows only the tenants allowed.")
    except SetupError as exc:
        print(f"Governance failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
