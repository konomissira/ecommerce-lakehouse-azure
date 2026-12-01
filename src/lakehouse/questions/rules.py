"""The deterministic router: keywords pick the question, patterns pick the parameters.

It needs no model and no network, so it is the fallback when the model is missing,
slow or wrong, and the baseline the model is scored against (make questions-eval).
It returns None when nothing fits, and the service then refuses the question.
"""

from __future__ import annotations

import calendar
import datetime as dt
import re
from typing import Any

from lakehouse.questions.catalogue import BY_ID

MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
MONTHS.update({name.lower(): i for i, name in enumerate(calendar.month_abbr) if name})

ISO = r"(\d{4}-\d{2}-\d{2})"
ISO_RANGE = re.compile(ISO + r"\s*(?:to|and|until|till|through|-|–)\s*" + ISO)
ISO_SINCE = re.compile(r"\b(?:since|from|after)\s+" + ISO)
ISO_UNTIL = re.compile(r"\b(?:until|till|before|up to)\s+" + ISO)
ISO_ON = re.compile(r"\bon\s+" + ISO)
MONTH_NAMES = "|".join(sorted(MONTHS, key=len, reverse=True))
MONTH_YEAR = re.compile(r"\b(" + MONTH_NAMES + r")\s+(20\d{2})\b")
YEAR = re.compile(r"\b(20\d{2})\b")
TENANT = re.compile(r"\bbrand[\s_-]?([ab])\b")
TOP_N = re.compile(
    r"\b(?:top|best|worst|first)\s+(\d{1,3})\b|\b(\d{1,3})\s+(?:best|top|worst|busiest)\b"
)

# Checked in order: the first rule whose words all appear wins.
RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("refund_problem_products", (r"refund", r"product|sku|item")),
    ("sales_by_category", (r"categor",)),
    ("top_products", (r"product|sku|\bitems?\b|best[- ]?sell|seller",)),
    ("new_vs_returning", (r"returning|retention|repeat|new customer|customers",)),
    (
        "revenue_by_tenant",
        (r"compar|\bvs\b|versus|each brand|by brand|per brand|which brand|brands|tenants",),
    ),
    ("monthly_revenue", (r"month|trend|over time",)),
    ("best_days", (r"\bdays?\b",)),
    ("net_revenue", (r"revenue|sales|\bsold\b|\bsell\b|orders|refund|turnover|money|income|earn",)),
)


def dates(text: str) -> dict[str, str]:
    """start_date / end_date from the text, or nothing."""
    if m := ISO_RANGE.search(text):
        return {"start_date": m.group(1), "end_date": m.group(2)}
    found: dict[str, str] = {}
    if m := ISO_ON.search(text):
        return {"start_date": m.group(1), "end_date": m.group(1)}
    if m := ISO_SINCE.search(text):
        found["start_date"] = m.group(1)
    if m := ISO_UNTIL.search(text):
        found["end_date"] = m.group(1)
    if found:
        return found
    if m := MONTH_YEAR.search(text):
        month, year = MONTHS[m.group(1)], int(m.group(2))
        last = calendar.monthrange(year, month)[1]
        return {
            "start_date": dt.date(year, month, 1).isoformat(),
            "end_date": dt.date(year, month, last).isoformat(),
        }
    if m := YEAR.search(text):
        return {"start_date": f"{m.group(1)}-01-01", "end_date": f"{m.group(1)}-12-31"}
    return {}


def route(question: str) -> tuple[str, dict[str, Any]] | None:
    text = " ".join(question.lower().split())
    chosen = next(
        (qid for qid, patterns in RULES if all(re.search(p, text) for p in patterns)), None
    )
    if chosen is None:
        return None

    found: dict[str, Any] = dict(dates(text))
    tenants = {f"brand_{m}" for m in TENANT.findall(text)}
    if len(tenants) == 1:
        found["tenant"] = tenants.pop()
    if m := TOP_N.search(text):
        found["limit"] = int(m.group(1) or m.group(2))

    # Keep only what the chosen question accepts: "compare brand_a and brand_b"
    # names tenants, but revenue_by_tenant has no tenant parameter.
    accepted = set(BY_ID[chosen].param_names)
    return chosen, {k: v for k, v in found.items() if k in accepted}
