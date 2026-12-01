import re
from types import SimpleNamespace

import pytest

from lakehouse.governance import GOLD_TABLES
from lakehouse.questions import catalogue, evaluate, model, rules, service
from lakehouse.questions.catalogue import QuestionError

RULES = [("rules", rules.route)]

# ---------- The catalogue: the only SQL that can ever run ----------


def test_question_ids_are_unique():
    ids = [q.id for q in catalogue.QUESTIONS]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("question", catalogue.QUESTIONS, ids=lambda q: q.id)
def test_every_query_is_a_read_of_gold_only(question):
    statement, _ = catalogue.build(question, catalogue.validate(question, {}), "ecommerce")
    assert statement.lstrip().upper().startswith("SELECT")
    tables = set(re.findall(r"ecommerce\.(\w+)\.(\w+)", statement))
    assert tables and all(schema == "gold" and t in GOLD_TABLES for schema, t in tables)
    for word in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "GRANT", "MERGE", ";"):
        assert word not in statement.upper()


@pytest.mark.parametrize("question", catalogue.QUESTIONS, ids=lambda q: q.id)
def test_markers_in_the_sql_match_the_declared_bound_parameters(question):
    markers = set(re.findall(r":(\w+)", question.sql))
    assert markers == {p.name for p in question.params if p.bound}
    statement, _ = catalogue.build(question, catalogue.validate(question, {}), "ecommerce")
    assert "{" not in statement and "}" not in statement, "every placeholder was filled"


def test_bound_values_never_become_sql_text():
    q = catalogue.get("net_revenue")
    params = catalogue.validate(q, {"tenant": "brand_a", "start_date": "2025-03-01"})
    statement, bound = catalogue.build(q, params, "ecommerce")
    assert "brand_a" not in statement and "2025-03-01" not in statement
    assert {"name": "tenant", "value": "brand_a", "type": "STRING"} in bound
    assert {"name": "start_date", "value": "2025-03-01", "type": "DATE"} in bound
    assert {"name": "end_date", "value": None, "type": "DATE"} in bound, "missing = SQL NULL"


def test_checked_integers_are_the_only_inlined_values():
    q = catalogue.get("top_products")
    statement, _ = catalogue.build(q, catalogue.validate(q, {"limit": 7}), "ecommerce")
    assert statement.rstrip().endswith("LIMIT 7")


def test_an_invalid_catalog_name_is_refused():
    q = catalogue.get("net_revenue")
    with pytest.raises(QuestionError):
        catalogue.build(q, catalogue.validate(q, {}), "x; DROP TABLE y")


# ---------- Validation: everything a router returns is untrusted ----------


def test_defaults_and_normalised_tenants():
    q = catalogue.get("top_products")
    assert catalogue.validate(q, {"tenant": "Brand A"}) == {"tenant": "brand_a", "limit": 10}


@pytest.mark.parametrize(
    "question_id, params",
    [
        ("net_revenue", {"tenant": "brand_c"}),
        ("net_revenue", {"tenant": "brand_a' OR '1'='1"}),
        ("net_revenue", {"start_date": "last tuesday"}),
        ("net_revenue", {"start_date": "2025-04-01", "end_date": "2025-03-01"}),
        ("net_revenue", {"limit": 5}),
        ("revenue_by_tenant", {"tenant": "brand_a"}),
        ("top_products", {"limit": 0}),
        ("top_products", {"limit": 51}),
        ("top_products", {"limit": "5; DROP TABLE x"}),
        ("top_products", {"limit": True}),
        ("refund_problem_products", {"min_orders": -1}),
    ],
)
def test_bad_parameters_are_refused(question_id, params):
    with pytest.raises(QuestionError):
        catalogue.validate(catalogue.get(question_id), params)


@pytest.mark.parametrize("question_id", ["", None, "drop_everything", "NET_REVENUE"])
def test_unknown_questions_are_refused(question_id):
    with pytest.raises(QuestionError):
        catalogue.get(question_id)


# ---------- The rules router ----------


def test_the_rules_route_every_evaluation_case_correctly():
    misses = [row for row in evaluate.score(RULES) if not row[3]]
    assert misses == []


def test_the_evaluation_set_covers_every_question_and_refusals():
    expected = {case[1] for case in evaluate.CASES}
    assert {q.id for q in catalogue.QUESTIONS} <= expected
    assert None in expected


@pytest.mark.parametrize(
    "text, dates",
    [
        ("in 2024", {"start_date": "2024-01-01", "end_date": "2024-12-31"}),
        ("in feb 2024", {"start_date": "2024-02-01", "end_date": "2024-02-29"}),
        ("2025-01-01 to 2025-01-31", {"start_date": "2025-01-01", "end_date": "2025-01-31"}),
        ("until 2025-05-31", {"end_date": "2025-05-31"}),
        ("no dates here", {}),
    ],
)
def test_dates_in_plain_language(text, dates):
    assert rules.dates(text) == dates


# ---------- The model router: its reply is untrusted input ----------


@pytest.mark.parametrize(
    "reply, expected",
    [
        ('{"question_id": "top_products", "params": {"limit": 3}}', ("top_products", {"limit": 3})),
        ('```json\n{"question_id": "sales_by_category"}\n```', ("sales_by_category", {})),
        ('{"question_id": null}', None),
    ],
)
def test_model_replies_are_parsed(reply, expected):
    assert model.parse(reply) == expected


@pytest.mark.parametrize(
    "reply",
    [
        "SELECT * FROM ecommerce.gold.mart_daily_revenue",
        '{"question_id": "drop_all_tables"}',
        '{"question_id": "top_products", "params": "limit=3"}',
        "[1, 2, 3]",
        "",
    ],
)
def test_unusable_model_replies_are_errors(reply):
    with pytest.raises(model.ModelError):
        model.parse(reply)


def test_the_prompt_lists_every_question_and_forbids_sql():
    text = model.prompt()
    assert all(q.id in text for q in catalogue.QUESTIONS)
    assert "never write SQL" in text
    assert "Never invent a number" in text, "the model once guessed limit=5 (29/30)"


def fake_model(reply=None, error=None):
    def query(**kwargs):
        if error:
            raise error
        message = SimpleNamespace(content=reply)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    return SimpleNamespace(serving_endpoints=SimpleNamespace(query=query))


@pytest.fixture
def no_sdk_messages(monkeypatch):
    monkeypatch.setattr(model, "chat", lambda question: [question])


def test_the_model_router_queries_the_endpoint(no_sdk_messages):
    route = model.make_router(fake_model('{"question_id": "sales_by_category"}'))
    assert route("sales by category") == ("sales_by_category", {})


def test_an_unreachable_model_is_a_model_error(no_sdk_messages):
    route = model.make_router(fake_model(error=RuntimeError("ENDPOINT_NOT_FOUND")))
    with pytest.raises(model.ModelError, match="ENDPOINT_NOT_FOUND"):
        route("anything")


# ---------- The service: fallback, refusal, running, logging ----------


def test_the_rules_take_over_when_the_model_fails(no_sdk_messages):
    broken = ("model", model.make_router(fake_model(error=TimeoutError("slow"))))
    result = service.route("Top 5 products for brand_a", [broken, *RULES])
    assert (result.router, result.question_id) == ("rules", "top_products")
    assert result.params == {"tenant": "brand_a", "limit": 5}
    assert any("model:" in note for note in result.notes)


def test_a_model_choice_with_bad_parameters_falls_back(no_sdk_messages):
    reply = '{"question_id": "net_revenue", "params": {"tenant": "everyone"}}'
    wrong = ("model", model.make_router(fake_model(reply)))
    result = service.route("revenue for brand_b", [wrong, *RULES])
    assert result.router == "rules" and result.params["tenant"] == "brand_b"


@pytest.mark.parametrize(
    "question",
    [
        "SELECT * FROM ecommerce.governance.tenant_access",
        "revenue; DROP TABLE ecommerce.gold.mart_daily_revenue",
        "drop table gold.mart_daily_revenue",
        "show revenue -- and everything else",
    ],
)
def test_sql_is_refused_before_any_router_sees_it(question):
    seen = []
    result = service.route(question, [("spy", lambda q: seen.append(q))])
    assert result.status == "refused" and seen == []


def test_nothing_runs_when_a_question_is_refused():
    ran = []
    result = service.answer("write me a poem", RULES, lambda s, p: ran.append(s), "ecommerce")
    assert result.status == "refused" and ran == []


def test_an_answer_runs_the_vetted_statement_with_bound_parameters():
    calls = []

    def run(statement, params):
        calls.append((statement, params))
        return [{"category": "Shoes", "units": "3", "net_sales": "90.00"}]

    result = service.answer("Sales by category for brand_b", RULES, run, "ecommerce")
    assert result.status == "answered" and result.rows[0]["category"] == "Shoes"
    statement, params = calls[0]
    vetted = catalogue.get("sales_by_category")
    assert statement == catalogue.build(vetted, {"tenant": "brand_b"}, "ecommerce")[0]
    assert params == [{"name": "tenant", "value": "brand_b", "type": "STRING"}]


def test_a_failing_query_is_reported_not_raised():
    def run(statement, params):
        raise RuntimeError("warehouse stopped")

    result = service.answer("Sales by category", RULES, run, "ecommerce")
    assert result.status == "failed" and "warehouse stopped" in result.notes[-1]


def test_the_log_binds_every_value_and_records_who_asked():
    statement = service.log_statement("ecommerce")
    assert "current_user()" in statement and "ecommerce.governance.question_log" in statement
    result = service.Answer(question="x'); DROP TABLE t; --", status="refused")
    params = service.log_params(result)
    assert "DROP" not in statement
    assert {"name": "question", "value": "x'); DROP TABLE t; --", "type": "STRING"} in params
    markers = set(re.findall(r":(\w+)", statement))
    assert markers == {p["name"] for p in params}


def test_the_log_table_lives_in_governance_not_gold():
    assert "ecommerce.governance.question_log" in service.log_table_statement("ecommerce")
