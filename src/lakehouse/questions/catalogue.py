"""The vetted questions: the only queries the question service can ever run.

Each question has a fixed SQL statement over the Gold tables. Routers (a model or
rules) only choose a question and fill in its parameters; they never write SQL.

Parameters reach the SQL in two ways:

- tenant and dates are bound as :name markers, so Databricks treats them as values,
  never as SQL text;
- limit and min_orders are plain integers, checked against a range before they are
  placed in the statement (LIMIT takes a number, not a marker).

Every question runs as the person asking, so the tenant row filter on Gold
(feature/08) still decides which rows come back. A tenant parameter only narrows
what you may already see; it can never widen it.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any

from lakehouse.landing import KNOWN_TENANTS


class QuestionError(ValueError):
    """A question ID or parameter that the catalogue does not allow."""


@dataclass(frozen=True)
class Param:
    name: str
    kind: str  # "tenant", "date" or "int"
    help: str
    default: int | None = None
    minimum: int | None = None
    maximum: int | None = None

    @property
    def bound(self) -> bool:
        """True when the value is bound as a :marker; False when it is a checked int."""
        return self.kind in {"tenant", "date"}


@dataclass(frozen=True)
class Question:
    id: str
    summary: str
    examples: tuple[str, ...]
    params: tuple[Param, ...]
    sql: str
    note: str = ""
    param_names: tuple[str, ...] = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "param_names", tuple(p.name for p in self.params))

    def param(self, name: str) -> Param:
        for p in self.params:
            if p.name == name:
                return p
        raise QuestionError(f"{self.id} takes no parameter {name!r}")


TENANT = Param("tenant", "tenant", "brand_a or brand_b; leave out for every tenant you may see")
START = Param("start_date", "date", "first day, YYYY-MM-DD; leave out for no lower bound")
END = Param("end_date", "date", "last day, YYYY-MM-DD; leave out for no upper bound")
LIMIT = Param("limit", "int", "how many rows", default=10, minimum=1, maximum=50)
MIN_ORDERS = Param(
    "min_orders", "int", "ignore products with fewer orders", default=5, minimum=1, maximum=1000
)

WHERE_TENANT = "(:tenant IS NULL OR tenant_id = :tenant)"
WHERE_DATES = (
    "(:start_date IS NULL OR activity_date >= :start_date)"
    " AND (:end_date IS NULL OR activity_date <= :end_date)"
)

QUESTIONS: tuple[Question, ...] = (
    Question(
        id="net_revenue",
        summary="Total orders, net sales, refunds and net revenue for a period",
        examples=("What was our net revenue in 2025?", "How much did brand_a sell in March 2025?"),
        params=(TENANT, START, END),
        sql=f"""SELECT sum(total_orders) AS orders,
       round(sum(total_net_sales), 2) AS net_sales,
       round(sum(total_refunds), 2) AS refunds,
       round(sum(net_revenue), 2) AS net_revenue,
       min(activity_date) AS first_day,
       max(activity_date) AS last_day
FROM {{catalog}}.gold.mart_daily_revenue
WHERE {WHERE_TENANT} AND {WHERE_DATES}""",
    ),
    Question(
        id="revenue_by_tenant",
        summary="Net revenue and orders for each tenant, side by side",
        examples=("Compare the brands' revenue", "Which brand made more money in 2025?"),
        params=(START, END),
        sql=f"""SELECT tenant_id,
       sum(total_orders) AS orders,
       round(sum(net_revenue), 2) AS net_revenue
FROM {{catalog}}.gold.mart_daily_revenue
WHERE {WHERE_DATES}
GROUP BY tenant_id
ORDER BY net_revenue DESC""",
        note="Only tenants you are allowed to see appear.",
    ),
    Question(
        id="monthly_revenue",
        summary="Net revenue and orders month by month",
        examples=("Show the monthly revenue trend for brand_b", "Revenue by month in 2025"),
        params=(TENANT, START, END),
        sql=f"""SELECT date_format(activity_date, 'yyyy-MM') AS month,
       sum(total_orders) AS orders,
       round(sum(net_revenue), 2) AS net_revenue
FROM {{catalog}}.gold.mart_daily_revenue
WHERE {WHERE_TENANT} AND {WHERE_DATES}
GROUP BY 1
ORDER BY 1
LIMIT 120""",
    ),
    Question(
        id="best_days",
        summary="The days with the highest net revenue",
        examples=("What were our 5 best days?", "Busiest days for brand_a in 2025"),
        params=(TENANT, START, END, LIMIT),
        sql=f"""SELECT activity_date, tenant_id,
       total_orders AS orders,
       round(net_revenue, 2) AS net_revenue
FROM {{catalog}}.gold.mart_daily_revenue
WHERE {WHERE_TENANT} AND {WHERE_DATES}
ORDER BY net_revenue DESC
LIMIT {{limit}}""",
    ),
    Question(
        id="top_products",
        summary="Best-selling products by net sales, all time",
        examples=("Top 5 products for brand_a", "What are our best sellers?"),
        params=(TENANT, LIMIT),
        sql=f"""SELECT tenant_id, product_name, sku, category,
       total_units_sold AS units,
       round(total_net_sales, 2) AS net_sales
FROM {{catalog}}.gold.mart_product_performance
WHERE {WHERE_TENANT}
ORDER BY total_net_sales DESC
LIMIT {{limit}}""",
        note="Product figures cover all time; the Gold table has no dates.",
    ),
    Question(
        id="refund_problem_products",
        summary="Products whose orders are refunded most often",
        examples=("Which products get refunded the most?", "Problem SKUs for brand_b"),
        params=(TENANT, LIMIT, MIN_ORDERS),
        sql=f"""SELECT tenant_id, product_name, sku,
       total_orders AS orders,
       orders_with_refund AS refunded_orders,
       round(refund_rate * 100, 1) AS refund_rate_pct
FROM {{catalog}}.gold.mart_product_performance
WHERE {WHERE_TENANT} AND total_orders >= {{min_orders}}
ORDER BY refund_rate DESC, total_orders DESC
LIMIT {{limit}}""",
        note="Refund rate = share of orders containing the product that had any refund.",
    ),
    Question(
        id="sales_by_category",
        summary="Units and net sales for each product category, all time",
        examples=("Sales by category", "Which category sells best for brand_a?"),
        params=(TENANT,),
        sql=f"""SELECT category,
       sum(total_units_sold) AS units,
       round(sum(total_net_sales), 2) AS net_sales
FROM {{catalog}}.gold.mart_product_performance
WHERE {WHERE_TENANT}
GROUP BY category
ORDER BY net_sales DESC""",
    ),
    Question(
        id="new_vs_returning",
        summary="New customers and returning-customer days for a period",
        examples=("How many new vs returning customers in 2025?", "Customer retention for brand_b"),
        params=(TENANT, START, END),
        sql=f"""SELECT tenant_id,
       sum(new_customers) AS new_customers,
       sum(returning_customers) AS returning_customer_days
FROM {{catalog}}.gold.mart_customer_retention
WHERE {WHERE_TENANT} AND {WHERE_DATES}
GROUP BY tenant_id
ORDER BY tenant_id""",
        note="Returning customers are counted once per day they ordered.",
    ),
)

BY_ID = {q.id: q for q in QUESTIONS}

IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


def get(question_id: Any) -> Question:
    if not isinstance(question_id, str) or question_id not in BY_ID:
        raise QuestionError(f"not a vetted question: {question_id!r}")
    return BY_ID[question_id]


# ---------------------------------------------------------------- parameters


def _tenant(value: Any) -> str:
    text = str(value).strip().lower().replace(" ", "_").replace("-", "_")
    if text not in KNOWN_TENANTS:
        raise QuestionError(f"unknown tenant {value!r}: use one of {sorted(KNOWN_TENANTS)}")
    return text


def _date(name: str, value: Any) -> str:
    try:
        return dt.date.fromisoformat(str(value).strip()).isoformat()
    except ValueError:
        raise QuestionError(f"{name} must be a date like 2025-03-31, not {value!r}") from None


def _int(param: Param, value: Any) -> int:
    if isinstance(value, bool) or not re.fullmatch(r"\d{1,6}", str(value).strip()):
        raise QuestionError(f"{param.name} must be a whole number, not {value!r}")
    number = int(str(value).strip())
    if not (param.minimum or 0) <= number <= (param.maximum or number):
        raise QuestionError(
            f"{param.name} must be between {param.minimum} and {param.maximum}, not {number}"
        )
    return number


def validate(question: Question, raw: dict[str, Any] | None) -> dict[str, Any]:
    """Check every value; refuse unknown names. Missing ints get their default,
    missing tenant and dates become None (no filter)."""
    raw = dict(raw or {})
    unknown = sorted(set(raw) - set(question.param_names))
    if unknown:
        raise QuestionError(f"{question.id} takes no parameter(s) {unknown}")
    clean: dict[str, Any] = {}
    for p in question.params:
        value = raw.get(p.name)
        if value is None or value == "":
            clean[p.name] = p.default
        elif p.kind == "tenant":
            clean[p.name] = _tenant(value)
        elif p.kind == "date":
            clean[p.name] = _date(p.name, value)
        else:
            clean[p.name] = _int(p, value)
    start, end = clean.get("start_date"), clean.get("end_date")
    if start and end and start > end:
        raise QuestionError(f"start_date {start} is after end_date {end}")
    return clean


SQL_TYPES = {"tenant": "STRING", "date": "DATE"}


def build(question: Question, params: dict[str, Any], catalog: str) -> tuple[str, list[dict]]:
    """The statement to run and its bound parameters, as plain dicts:
    {"name": ..., "value": ... or None, "type": ...}. None means SQL NULL."""
    if not IDENTIFIER.fullmatch(catalog or ""):
        raise QuestionError(f"invalid catalog name {catalog!r}")
    inline = {p.name: int(params[p.name]) for p in question.params if not p.bound}
    statement = question.sql.format(catalog=catalog, **inline)
    bound = [
        {
            "name": p.name,
            "value": None if params.get(p.name) is None else str(params[p.name]),
            "type": SQL_TYPES[p.kind],
        }
        for p in question.params
        if p.bound
    ]
    return statement, bound


def describe() -> str:
    """The catalogue as text, for people (make questions) and for the model's prompt."""
    lines = []
    for q in QUESTIONS:
        params = ", ".join(f"{p.name} ({p.help})" for p in q.params) or "none"
        lines.append(f"- {q.id}: {q.summary}.\n    parameters: {params}")
        lines.append("    for example: " + " | ".join(q.examples))
    return "\n".join(lines)
