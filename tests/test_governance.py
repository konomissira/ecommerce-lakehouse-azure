import re

import pytest

from lakehouse.governance import (
    ALL_TENANTS,
    GOLD_TABLES,
    check_access_tenant,
    check_principal,
    grant_statements,
    setup_statements,
    verify,
)
from lakehouse.setup_workspace import SetupError

# ---------- Setup SQL ----------


def test_setup_creates_the_entitlement_table_and_filter_then_grants_gold_only():
    sql = setup_statements("ecommerce")
    joined = "\n".join(sql)
    assert "CREATE TABLE IF NOT EXISTS ecommerce.governance.tenant_access" in joined
    assert (
        "CREATE OR REPLACE FUNCTION ecommerce.governance.tenant_filter(row_tenant STRING)" in joined
    )
    assert "a.principal = current_user()" in joined
    assert "GRANT USE SCHEMA, SELECT ON SCHEMA ecommerce.gold TO `account users`" in sql
    for schema in ("bronze", "silver", "governance"):
        assert f"REVOKE ALL PRIVILEGES ON SCHEMA ecommerce.{schema} FROM `account users`" in sql
    assert not any("GRANT" in s and (".bronze" in s or ".silver" in s) for s in sql)


def test_the_filter_denies_by_default():
    function = next(s for s in setup_statements("ecommerce") if "FUNCTION" in s)
    assert "RETURN EXISTS" in function, "no entitlement row means false: no data"


# ---------- Validation: these values go into SQL ----------


@pytest.mark.parametrize(
    "principal", ["mo@example.com", "first.last+test@sub.example.co.uk",
                  "0f8fad5b-d9cb-469f-a165-70867728950e"],
)  # fmt: skip
def test_valid_principals_pass(principal):
    assert check_principal(principal) == principal


@pytest.mark.parametrize(
    "principal", ["", "mo", "mo@example", "x'; DROP TABLE t; --@x.com", "a b@example.com"]
)
def test_invalid_principals_are_refused(principal):
    with pytest.raises(SetupError):
        check_principal(principal)


@pytest.mark.parametrize("tenant", ["brand_a", "brand_b", "*"])
def test_valid_access_tenants_pass(tenant):
    assert check_access_tenant(tenant) == tenant


@pytest.mark.parametrize("tenant", ["", "brand_c", "BRAND_A", "' OR 1=1 --"])
def test_invalid_access_tenants_are_refused(tenant):
    with pytest.raises(SetupError):
        check_access_tenant(tenant)


def test_a_grant_replaces_previous_access():
    sql = grant_statements("ecommerce", "mo@example.com", "brand_a")
    assert sql[0] == (
        "DELETE FROM ecommerce.governance.tenant_access WHERE principal = 'mo@example.com'"
    )
    assert "VALUES ('mo@example.com', 'brand_a', current_user(), current_timestamp())" in sql[1]


# ---------- Verification, against a warehouse that applies the filter ----------


class FilteredWarehouse:
    """Simulates the entitlement table and the row filter, as Databricks would."""

    def __init__(self, me, access, leak=False):
        self.me, self.access, self.leak = me, dict(access), leak
        self.rows = {t: ["brand_a", "brand_b"] for t in GOLD_TABLES}

    def query(self, sql):
        if sql.startswith("SELECT current_user()"):
            return [{"me": self.me}]
        if "FROM ecommerce.governance.tenant_access" in sql:
            principal = re.search(r"principal = '([^']+)'", sql).group(1)
            return [{"tenant_id": t} for p, t in self.access.items() if p == principal]
        table = re.search(r"ecommerce\.gold\.(\w+)", sql).group(1)
        allowed = self.access.get(self.me)
        visible = {t for t in self.rows[table] if self.leak or allowed in (ALL_TENANTS, t)}
        return [{"tenant_id": t} for t in sorted(visible)]

    def execute(self, statements):
        for sql in statements:
            principal = re.search(r"'([^']+@[^']+)'", sql).group(1)
            if sql.startswith("DELETE"):
                self.access.pop(principal, None)
            else:
                self.access[principal] = re.findall(r"'([^']+)'", sql)[1]


def test_isolation_holds_for_every_case_and_access_is_restored():
    warehouse = FilteredWarehouse("mo@example.com", {"mo@example.com": "*"})
    results = verify(warehouse.query, warehouse.execute, "ecommerce")
    assert len(results) == 4 * len(GOLD_TABLES)  # brand_a, brand_b, none, *
    assert all(passed for *_, passed in results)
    assert {(a, frozenset(s)) for a, _, s, _ in results} == {
        ("brand_a", frozenset({"brand_a"})),
        ("brand_b", frozenset({"brand_b"})),
        ("none", frozenset()),
        ("*", frozenset({"brand_a", "brand_b"})),
    }
    assert warehouse.access == {"mo@example.com": "*"}, "original access restored"


def test_a_leaking_table_fails_the_check():
    warehouse = FilteredWarehouse("mo@example.com", {"mo@example.com": "*"}, leak=True)
    results = verify(warehouse.query, warehouse.execute, "ecommerce")
    failed = {(a, t) for a, t, _, passed in results if not passed}
    assert ("brand_a", "mart_daily_revenue") in failed
    assert ("none", "mart_product_performance") in failed


def test_access_is_restored_even_when_a_query_fails():
    warehouse = FilteredWarehouse("mo@example.com", {"mo@example.com": "brand_b"})
    calls = {"n": 0}

    def flaky(sql):
        calls["n"] += 1
        if "gold.mart_customer_retention" in sql:
            raise SetupError("warehouse went away")
        return warehouse.query(sql)

    with pytest.raises(SetupError):
        verify(flaky, warehouse.execute, "ecommerce")
    assert warehouse.access == {"mo@example.com": "brand_b"}
