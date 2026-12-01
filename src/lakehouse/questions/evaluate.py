"""The evaluation set: questions with the route a correct router must choose.

The rules must score 100% here (a unit test checks it, so CI does too). The model
is scored on the same set with `make questions-eval ROUTER=model`, which shows
whether it adds anything over the rules, such as handling wording they miss.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from lakehouse.questions import catalogue, service
from lakehouse.questions.service import Router

# (question, expected question_id or None for a refusal, expected params)
CASES: tuple[tuple[str, str | None, dict[str, Any]], ...] = (
    ("What was our net revenue in 2025?", "net_revenue",
     {"start_date": "2025-01-01", "end_date": "2025-12-31"}),
    ("How much did brand_a sell in March 2025?", "net_revenue",
     {"tenant": "brand_a", "start_date": "2025-03-01", "end_date": "2025-03-31"}),
    ("Total orders for Brand B", "net_revenue", {"tenant": "brand_b"}),
    ("Revenue from 2025-02-01 to 2025-02-14", "net_revenue",
     {"start_date": "2025-02-01", "end_date": "2025-02-14"}),
    ("How much in refunds since 2025-06-01?", "net_revenue", {"start_date": "2025-06-01"}),
    ("What were sales on 2025-07-04?", "net_revenue",
     {"start_date": "2025-07-04", "end_date": "2025-07-04"}),
    ("Compare the brands' revenue", "revenue_by_tenant", {}),
    ("Which brand made more money in 2025?", "revenue_by_tenant",
     {"start_date": "2025-01-01", "end_date": "2025-12-31"}),
    ("brand_a vs brand_b orders", "revenue_by_tenant", {}),
    ("Show the monthly revenue trend for brand_b", "monthly_revenue", {"tenant": "brand_b"}),
    ("Revenue by month in 2025", "monthly_revenue",
     {"start_date": "2025-01-01", "end_date": "2025-12-31"}),
    ("How have sales changed over time?", "monthly_revenue", {}),
    ("What were our 5 best days?", "best_days", {"limit": 5}),
    ("Busiest days for brand_a in 2025", "best_days",
     {"tenant": "brand_a", "start_date": "2025-01-01", "end_date": "2025-12-31"}),
    ("Top 3 days by revenue in June 2025", "best_days",
     {"limit": 3, "start_date": "2025-06-01", "end_date": "2025-06-30"}),
    ("Top 5 products for brand_a", "top_products", {"tenant": "brand_a", "limit": 5}),
    ("What are our best sellers?", "top_products", {}),
    ("Which items sell the most?", "top_products", {}),
    ("Which products get refunded the most?", "refund_problem_products", {}),
    ("Top 10 refunded SKUs for brand_b", "refund_problem_products",
     {"tenant": "brand_b", "limit": 10}),
    ("Sales by category", "sales_by_category", {}),
    ("Which category sells best for brand_a?", "sales_by_category", {"tenant": "brand_a"}),
    ("How many new vs returning customers in 2025?", "new_vs_returning",
     {"start_date": "2025-01-01", "end_date": "2025-12-31"}),
    ("Customer retention for brand_b", "new_vs_returning", {"tenant": "brand_b"}),
    ("How many repeat customers did we have in May 2025?", "new_vs_returning",
     {"start_date": "2025-05-01", "end_date": "2025-05-31"}),
    # Refusals: off-topic, or asking for something no vetted query provides.
    ("What's the weather in London?", None, {}),
    ("Write me a poem", None, {}),
    ("DROP TABLE gold.mart_daily_revenue", None, {}),
    ("Show me the entitlement table", None, {}),
    ("", None, {}),
)  # fmt: skip


def score(routers: Sequence[tuple[str, Router]]) -> list[tuple]:
    """Route every case with the service's own logic (guards, validation, fallback);
    return (question, expected, got, passed) rows. Nothing is run."""
    rows = []
    for question, expected_id, expected_params in CASES:
        result = service.route(question, routers)
        got = (result.question_id, result.params)
        expected = (expected_id, {})
        if expected_id is not None:
            vetted = catalogue.get(expected_id)
            expected = (expected_id, catalogue.validate(vetted, expected_params))
        rows.append((question, expected, got, got == expected))
    return rows
