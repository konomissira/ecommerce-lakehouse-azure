"""The model router: a Databricks-hosted model picks the question and its parameters.

The model sees only the question text and the catalogue. It never sees data, never
writes SQL, and its answer is a small JSON object that is checked like any other
untrusted input. Anything unexpected raises ModelError, and the service falls back
to the rules.
"""

from __future__ import annotations

import json
import re
from typing import Any

from lakehouse.questions.catalogue import BY_ID, describe

DEFAULT_ENDPOINT = "databricks-meta-llama-3-3-70b-instruct"

SYSTEM_PROMPT = """You route questions about an ecommerce KPI warehouse to a fixed catalogue.
You never write SQL and never answer the question yourself.

Catalogue:
{catalogue}

Reply with one JSON object and nothing else:
{{"question_id": "<id from the catalogue>", "params": {{"<name>": <value>}}}}
Use only parameters listed for that question. Dates are YYYY-MM-DD; a year means
YYYY-01-01 to YYYY-12-31; a month means its first to last day. Leave out any
parameter the question does not state. Never invent a number: include limit or
min_orders only when the question contains that number. Tenants are brand_a and brand_b.
If no catalogue question fits, reply {{"question_id": null}}."""


class ModelError(RuntimeError):
    """The model could not be reached or gave an answer we cannot use."""


def prompt() -> str:
    return SYSTEM_PROMPT.format(catalogue=describe())


def parse(reply: str) -> tuple[str, dict[str, Any]] | None:
    """The model's reply as (question_id, params), or None when it says nothing fits."""
    text = (reply or "").strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise ModelError(f"not JSON: {reply[:120]!r}") from None
    if not isinstance(data, dict) or "question_id" not in data:
        raise ModelError(f"expected an object with question_id: {reply[:120]!r}")
    question_id = data["question_id"]
    if question_id is None:
        return None
    if question_id not in BY_ID:
        raise ModelError(f"not a catalogue question: {question_id!r}")
    params = data.get("params") or {}
    if not isinstance(params, dict):
        raise ModelError(f"params must be an object: {params!r}")
    return question_id, params


def chat(question: str) -> list[Any]:
    """The system prompt and the question, as the SDK's chat messages."""
    from databricks.sdk.service.serving import ChatMessage, ChatMessageRole

    return [
        ChatMessage(role=ChatMessageRole.SYSTEM, content=prompt()),
        ChatMessage(role=ChatMessageRole.USER, content=question),
    ]


def make_router(client: Any, endpoint: str = DEFAULT_ENDPOINT):
    """A route(question) function that asks the serving endpoint."""

    def route(question: str) -> tuple[str, dict[str, Any]] | None:
        try:
            response = client.serving_endpoints.query(
                name=endpoint,
                messages=chat(question),
                temperature=0.0,
                max_tokens=200,
            )
            reply = response.choices[0].message.content
        except Exception as exc:  # network, permissions, missing endpoint, quota
            raise ModelError(f"{endpoint}: {exc}") from exc
        return parse(reply)

    return route
