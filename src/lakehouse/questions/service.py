"""Answering a question: route it, check it, run the vetted SQL, log it.

    question -> router(s) -> (question_id, params) -> validate -> build -> run as you

Questions that look like SQL are refused before any router sees them: people ask in
plain language, and nothing they type is ever run.

Routers are tried in order. A router that fails (ModelError, a bad parameter) or
finds nothing hands over to the next one. If none gives a valid route, the question
is refused with the catalogue as suggestions, and nothing runs.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from lakehouse.questions import catalogue
from lakehouse.questions.catalogue import QuestionError

SQL_LIKE = re.compile(
    r"\bselect\b.+\bfrom\b|\b(drop|alter|truncate)\s+(table|schema|catalog|view)\b"
    r"|\bdelete\s+from\b|\binsert\s+into\b|\bupdate\s+\S+\s+set\b|\bgrant\s+\w+\s+on\b"
    r"|;|--|/\*",
    re.IGNORECASE,
)

Router = Callable[[str], tuple[str, dict[str, Any]] | None]


@dataclass
class Answer:
    question: str
    status: str  # "answered", "refused" or "failed"
    router: str | None = None
    question_id: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    statement: str | None = None
    rows: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def route(question: str, routers: Sequence[tuple[str, Router]]) -> Answer:
    """The first valid route, or a refusal. Runs nothing."""
    answer = Answer(question=question, status="refused")
    if not question.strip():
        answer.notes.append("empty question")
        return answer
    if SQL_LIKE.search(question):
        answer.notes.append("looks like SQL: ask in plain language")
        return answer
    for name, router in routers:
        try:
            found = router(question)
            if found is None:
                answer.notes.append(f"{name}: no vetted question fits")
                continue
            question_id, raw = found
            vetted = catalogue.get(question_id)
            params = catalogue.validate(vetted, raw)
        except Exception as exc:  # any router failure falls through to the next one
            answer.notes.append(f"{name}: {exc}")
            continue
        answer.status, answer.router = "answered", name
        answer.question_id, answer.params = vetted.id, params
        return answer
    return answer


def answer(
    question: str,
    routers: Sequence[tuple[str, Router]],
    run: Callable[[str, list[dict]], list[dict[str, Any]]],
    catalog: str,
) -> Answer:
    """Route, then run the vetted statement with bound parameters through `run`."""
    result = route(question, routers)
    if result.status != "answered":
        return result
    vetted = catalogue.get(result.question_id)
    statement, bound = catalogue.build(vetted, result.params, catalog)
    result.statement = statement
    try:
        result.rows = run(statement, bound)
    except Exception as exc:
        result.status = "failed"
        result.notes.append(f"query failed: {exc}")
    return result


# ---------------------------------------------------------------- the log


def log_table_statement(catalog: str) -> str:
    _check(catalog)
    return f"""CREATE TABLE IF NOT EXISTS {catalog}.governance.question_log (
  asked_at TIMESTAMP,
  asked_by STRING,
  question STRING,
  status STRING,
  router STRING,
  question_id STRING,
  params STRING,
  row_count INT,
  notes STRING
) COMMENT 'Every question asked through lakehouse.questions: who, what, which router, result'"""


def log_statement(catalog: str) -> str:
    """Every value is a bound parameter: the question text is never part of the SQL."""
    _check(catalog)
    return (
        f"INSERT INTO {catalog}.governance.question_log VALUES "
        "(current_timestamp(), current_user(), :question, :status, :router, :question_id, "
        ":params, :row_count, :notes)"
    )


def log_params(result: Answer) -> list[dict]:
    def text(name: str, value: str | None) -> dict:
        return {"name": name, "value": value, "type": "STRING"}

    return [
        text("question", result.question[:2000]),
        text("status", result.status),
        text("router", result.router),
        text("question_id", result.question_id),
        text("params", json.dumps(result.params, sort_keys=True)),
        {"name": "row_count", "value": str(len(result.rows)), "type": "INT"},
        text("notes", "; ".join(result.notes)[:2000] or None),
    ]


def _check(catalog: str) -> None:
    if not catalogue.IDENTIFIER.fullmatch(catalog or ""):
        raise QuestionError(f"invalid catalog name {catalog!r}")
