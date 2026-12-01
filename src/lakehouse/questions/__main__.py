"""Ask the lakehouse a question in plain English.

    python -m lakehouse.questions list                     # make questions
    python -m lakehouse.questions setup                    # make questions-setup
    python -m lakehouse.questions ask "top 5 products"     # make ask Q="..."
    python -m lakehouse.questions evaluate --router rules  # make questions-eval

--router: auto (the model, then the rules if the model fails), model, or rules.
Every question runs as you, so you only ever see the tenants you are entitled to.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

from lakehouse.questions import catalogue, evaluate, service
from lakehouse.questions.model import DEFAULT_ENDPOINT, make_router
from lakehouse.questions.rules import route as rules_route
from lakehouse.setup_workspace import SetupError, fetch_rows, make_client, pick_warehouse, run_sql


def routers_for(choice: str, client: Any, endpoint: str) -> list[tuple[str, service.Router]]:
    rules = ("rules", rules_route)
    if choice == "rules":
        return [rules]
    model = ("model", make_router(client, endpoint))
    return [model] if choice == "model" else [model, rules]


def bind(params: list[dict]) -> list[Any]:
    from databricks.sdk.service.sql import StatementParameterListItem

    return [StatementParameterListItem(**p) for p in params]


def show(result: service.Answer) -> None:
    if result.status == "refused":
        print("Sorry, that isn't one of the questions I can answer reliably.")
        for note in result.notes:
            print(f"  ({note})")
        print("\nI can answer:")
        for q in catalogue.QUESTIONS:
            print(f'  - {q.summary}, e.g. "{q.examples[0]}"')
        return

    vetted = catalogue.get(result.question_id)
    chosen = ", ".join(f"{k}={v}" for k, v in result.params.items() if v is not None) or "none"
    print(f"Question: {vetted.summary}  [{vetted.id}, chosen by the {result.router}]")
    print(f"Parameters: {chosen}")
    if result.status == "failed":
        print("The query failed:", "; ".join(result.notes), file=sys.stderr)
        return
    if not result.rows:
        print("\nNo rows. Either no data matches, or your tenant access does not include it.")
    else:
        columns = list(result.rows[0])
        widths = {c: max(len(c), *(len(str(r[c] or "")) for r in result.rows)) for c in columns}
        print()
        print("  ".join(c.ljust(widths[c]) for c in columns))
        print("  ".join("-" * widths[c] for c in columns))
        for row in result.rows:
            print("  ".join(str(row[c] or "").ljust(widths[c]) for c in columns))
    if vetted.note:
        print(f"\nNote: {vetted.note}")
    fallbacks = [n for n in result.notes if not n.startswith("query failed")]
    if fallbacks:
        print("(" + "; ".join(fallbacks) + ")")


def main(argv: list[str] | None = None) -> int:  # pragma: no cover
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--catalog", default=os.environ.get("LAKEHOUSE_CATALOG", "ecommerce"))
    common.add_argument("--profile", default=os.environ.get("DATABRICKS_CONFIG_PROFILE"))
    common.add_argument("--warehouse-id", default=os.environ.get("DATABRICKS_WAREHOUSE_ID"))
    common.add_argument(
        "--router", choices=("auto", "model", "rules"),
        default=os.environ.get("QUESTION_ROUTER", "auto"),
    )  # fmt: skip
    common.add_argument(
        "--endpoint", default=os.environ.get("QUESTION_MODEL_ENDPOINT", DEFAULT_ENDPOINT)
    )
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", parents=[common])
    commands.add_parser("setup", parents=[common])
    ask = commands.add_parser("ask", parents=[common])
    ask.add_argument("question")
    commands.add_parser("evaluate", parents=[common])
    args = parser.parse_args(argv)

    if args.command == "list":
        print(catalogue.describe())
        return 0
    if args.command == "evaluate" and args.router == "rules":
        return report(evaluate.score(routers_for("rules", None, args.endpoint)))

    try:
        client = make_client(args.profile)
        if args.command == "evaluate":
            return report(evaluate.score(routers_for(args.router, client, args.endpoint)))
        warehouse = pick_warehouse(client, args.warehouse_id)
        if args.command == "setup":
            run_sql(client, warehouse, service.log_table_statement(args.catalog))
            print(f"Question log ready: {args.catalog}.governance.question_log")
            return 0

        def run(statement: str, params: list[dict]) -> list[dict]:
            return fetch_rows(run_sql(client, warehouse, statement, parameters=bind(params)))

        routers = routers_for(args.router, client, args.endpoint)
        result = service.answer(args.question, routers, run, args.catalog)
        show(result)
        try:
            run_sql(
                client, warehouse, service.log_statement(args.catalog),
                parameters=bind(service.log_params(result)),
            )  # fmt: skip
        except SetupError as exc:
            print(f"\n(Not logged: {exc}. Run `make questions-setup` once.)", file=sys.stderr)
        return 1 if result.status == "failed" else 0
    except SetupError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def report(rows: list[tuple]) -> int:
    passed = sum(1 for *_, ok in rows if ok)
    for question, expected, got, ok in rows:
        if not ok:
            print(f"MISS  {question!r}\n      expected {expected}\n      got      {got}")
    print(f"{passed}/{len(rows)} routed correctly")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
