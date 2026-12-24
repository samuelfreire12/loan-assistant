"""Tests without AI: a scripted model takes the decisions, and everything else is real.

They need the database created by `python -m scripts.setup_database`.
"""

import json

import psycopg
import pytest
from fastapi.testclient import TestClient

from assistant import agent, config, db, loans, main, numbers, policies
from assistant.demo import EXAMPLES, RecordedModel
from assistant.llm import Call, Turn
from evals.run import grade, questions, says


class Script:
    """A model that follows a list of tool calls and remembers what it was told."""

    name = "script"

    def __init__(self, *steps):
        self.steps, self.seen = list(steps), []

    def respond(self, instructions, items, tools):
        self.seen = items
        step = self.steps.pop(0)
        return Turn([Call(str(len(self.steps)), *step)] if step else [], cost=0.001)


def final(answer, answered=True, sections=()):
    return ("give_answer", {"answer": answer, "answered": answered, "sections": list(sections)})


COUNT = ("query_loans", {"sql": "SELECT count(*) AS n FROM loans"})


@pytest.fixture
def client(monkeypatch):
    with db.owner().connection() as conn:
        conn.execute("TRUNCATE app.answers, app.usage")
    monkeypatch.setattr(main, "OPENAI_API_KEY", "")
    main.model.cache_clear()
    return TestClient(main.app)


# --- The SQL written by the model ---


@pytest.mark.parametrize("sql", [
    "SELECT count(*) FROM loans",
    "WITH t AS (SELECT state FROM lending.loans) SELECT * FROM t",
    "SELECT 1 FROM loans UNION SELECT 2 FROM installments",
    "SELECT round(avg(amount), 2), to_char(max(disbursed_on), 'YYYY-MM') FROM loans",
    "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY amount) FROM loans;",
])
def test_reading_is_allowed(sql):
    assert "error" not in loans.run(sql)


@pytest.mark.parametrize("sql", [
    "DELETE FROM loans",
    "SELECT 1; DROP TABLE loans",
    "WITH gone AS (DELETE FROM loans RETURNING *) SELECT * FROM gone",
    "SELECT * INTO copy FROM loans",
    "SELECT * FROM loans FOR UPDATE",
    "SELECT * FROM app.answers",
    "SELECT * FROM pg_catalog.pg_roles",
    "SELECT * FROM information_schema.tables",
    "WITH loans AS (SELECT 1) SELECT * FROM app.loans",
    "SELECT pg_sleep(60)",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT set_config('statement_timeout', '0', false)",
    "SELECT query_to_xml('SELECT * FROM app.answers', true, true, '')",
    "SET ROLE postgres",
    "COPY loans TO '/tmp/x'",
    "this is not SQL",
    "",
])
def test_everything_else_is_refused(sql):
    with pytest.raises(loans.RefusedQuery):
        loans.check(sql)


@pytest.mark.parametrize("sql", [
    "DELETE FROM lending.loans", "UPDATE lending.loans SET amount = 0", "SELECT * FROM app.answers", "CREATE TABLE x (a int)",
])
def test_the_database_user_cannot_do_it_either(sql):
    """If the parser had a bug, the permissions would still stop the query."""
    with psycopg.connect(config.READER_DATABASE_URL) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(sql)


def test_slow_queries_are_stopped(monkeypatch):
    result = loans.run("SELECT count(*) FROM installments a, installments b, installments c WHERE a.amount < b.amount + c.amount")
    assert "timeout" in result["error"]


def test_long_results_are_cut():
    result = loans.run("SELECT * FROM installments")
    assert len(result["rows"]) == loans.MAX_ROWS and result["more_rows"]


# --- Numbers and their source ---


@pytest.mark.parametrize("answer, real, found", [
    ("33 loans", 33, True), ("34 loans", 33, False), ("$2,671,700", 2671700.0, True), ("$2.7 million", 2671700.0, True),
    ("$56,100", 56100, True), ("$2.6 million", 2671700.0, False), ("10.4%", 10.4167, True), ("10%", 10.4167, True), ("6.6%", 0.066, True),
    ("about 5,343", 5343.4, True), ("5,344", 5343.4, False),
])
def test_numbers_are_traced_to_the_results(answer, real, found):
    traced = numbers.trace(answer, "", [{"rows": [[real]]}], [])
    assert (traced[0]["source"] is not None) == found


def test_the_last_day_of_the_data_needs_no_source():
    traced = numbers.trace("On December 1, 2026, 7 loans.", "", [{"rows": [[7]]}], [])
    assert [(n["text"], n["start"]) for n in traced] == [("7", 21)]


def test_dates_and_policies_are_sources():
    section = {"id": "a#b", "content": "The fee is 5%, with a minimum of $15."}
    traced = numbers.trace("15 on June 3, 2026", "", [{"rows": [["2026-06-03"]]}], [section])
    assert [n["source"] for n in traced] == [{"section": "a#b"}] + [{"query": 0, "row": 0, "column": 0}] * 2


# --- The conversation with the model ---


def test_answer_with_its_evidence():
    result = agent.ask("How many loans?", Script(COUNT, final("There are 500 loans.")))
    assert result["answer"] == "There are 500 loans." and result["answered"]
    assert result["queries"][0]["rows"] == [[500]]
    assert result["numbers"][0]["source"] == {"query": 0, "row": 0, "column": 0}
    assert result["cost"] == 0.002


def test_invented_numbers_get_one_chance():
    model = Script(COUNT, final("There are 512 loans."), final("There are 500 loans."))
    assert agent.ask("How many loans?", model)["answer"] == "There are 500 loans."
    assert "512" in model.seen[-2]["output"]


def test_numbers_that_stay_invented_are_marked():
    result = agent.ask("How many loans?", Script(COUNT, final("There are 512."), final("There are 512.")))
    assert result["numbers"][0]["source"] is None


def test_the_model_can_fix_its_sql():
    model = Script(("query_loans", {"sql": "SELECT total FROM loans"}), COUNT, final("500 loans."))
    result = agent.ask("How many loans?", model)
    assert "does not exist" in result["queries"][0]["error"] and result["answered"]


def test_only_real_sections_are_cited():
    model = Script(("search_policies", {"topic": "late fee"}), final("Up to $50.", sections=["late-fees#amount-of-the-fee", "invented"]))
    assert [s["id"] for s in agent.ask("Late fee?", model)["sections"]] == ["late-fees#amount-of-the-fee"]


def test_it_stops_when_there_is_no_answer():
    result = agent.ask("How many loans?", Script(*[COUNT] * agent.MAX_TURNS))
    assert not result["answered"] and result["numbers"] == []


def test_a_turn_without_tools_and_broken_arguments():
    result = agent.ask("How many loans?", Script(None, ("give_answer", {}), ("query_loans", {}), COUNT, final("500 loans.")))
    assert result["answered"]


def test_search_combines_meaning_and_words():
    sections = policies.read_sections()
    target = [s["id"] for s in sections].index("hardship#what-it-offers")

    def embed(texts):  # a fake embedding where the question is close to one section
        if len(texts) == 1:
            return [[1.0] + [0.0] * 1535]
        return [[1.0 if i == target else 0.1, 1.0 - (i == target)] + [0.0] * 1534 for i in range(len(texts))]

    try:
        policies.save_sections(embed)
        assert "hardship#what-it-offers" in [s["id"] for s in policies.search("I lost my job, can I stop?", embed)]
    finally:
        policies.save_sections()


def test_the_openai_adapter(monkeypatch):
    """The real library against a local server that answers like OpenAI."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from assistant import llm

    usage = {"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 400}, "output_tokens": 100,
             "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 1100}
    outputs = [
        [{"type": "reasoning", "id": "rs_1", "summary": []},
         {"type": "function_call", "id": "fc_1", "call_id": "c1", "name": COUNT[0], "arguments": json.dumps(COUNT[1])}],
        [{"type": "function_call", "id": "fc_2", "call_id": "c2", "name": "give_answer",
          "arguments": json.dumps(final("There are 500 loans.")[1])}],
    ]
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append((self.path, json.loads(self.rfile.read(int(self.headers["content-length"])))))
            body = json.dumps({"id": "r", "object": "response", "created_at": 0, "model": "gpt-6-luna", "status": "completed",
                               "output": outputs[len(requests) - 1], "usage": usage, "tools": [], "tool_choice": "required",
                               "parallel_tool_calls": True}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("OPENAI_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setattr(llm, "OPENAI_API_KEY", "test")
    result = agent.ask("How many loans?", llm.OpenAIModel("gpt-6-luna"))
    server.shutdown()

    assert result["answer"] == "There are 500 loans."
    assert result["cost"] == pytest.approx(2 * (600 * 0.10 + 400 * 0.01 + 100 * 0.50) / 1_000_000)
    path, second = requests[1]
    assert path == "/v1/responses" and second["tool_choice"] == "required"
    assert [item.get("type") for item in second["input"]] == [None, "reasoning", "function_call", "function_call_output"]


# --- The page and its limits ---


def test_every_example_works(client):
    for question, example in EXAMPLES.items():
        result = client.post("/ask", json={"question": question}).json()
        assert result["answered"] == example.get("answered", True)
        assert all(n["source"] for n in result["numbers"] if result["answered"]), result


def test_repeated_questions_are_free(client, monkeypatch):
    question = next(iter(EXAMPLES))
    assert client.post("/ask", json={"question": question}).json()["saved"] is False
    monkeypatch.setattr(agent, "ask", None)
    assert client.post("/ask", json={"question": f"  {question.upper()} "}).json()["saved"] is True


def test_limits_per_visitor_and_per_day(client, monkeypatch):
    monkeypatch.setattr(main, "OPENAI_API_KEY", "key")
    monkeypatch.setattr(main, "model", RecordedModel)
    monkeypatch.setattr(main, "QUESTIONS_PER_VISITOR", 2)
    monkeypatch.setattr(main, "QUESTIONS_PER_DAY", 3)

    def ask(text, address):
        return client.post("/ask", json={"question": text}, headers={"x-forwarded-for": address}).status_code

    assert [ask(f"question {i}", "1.1.1.1") for i in range(3)] == [200, 200, 429]
    assert [ask(f"other {i}", "2.2.2.2") for i in range(2)] == [200, 429]
    assert ask("question 0", "2.2.2.2") == 200  # saved answers do not count


def test_bad_questions_and_failures(client, monkeypatch):
    assert client.post("/ask", json={"question": "x" * 301}).status_code == 422
    assert client.post("/ask", json={"question": ""}).status_code == 422
    monkeypatch.setattr(agent, "ask", lambda *_: 1 / 0)
    response = client.post("/ask", json={"question": "What happened?"})
    assert response.status_code == 503 and "division" not in response.text


def test_page_and_about(client):
    assert "then check the work" in client.get("/").text
    about = client.get("/about").json()
    assert about["examples"] == list(EXAMPLES) and about["live"] is False


# --- The evaluation itself ---


def test_the_questions_are_well_formed():
    cases = questions()
    sections = {s["id"]: s["content"] for s in policies.read_sections()}
    assert len(cases) == len({c["question"] for c in cases}) == 53
    for case in cases:
        if case["kind"] == "figures":
            result = loans.run(case["sql"])
            assert result["rows"] and all(None not in row for row in result["rows"]), case["question"]
            assert len(result["rows"]) <= 3, case["question"]
        if case["kind"] == "policies":
            for fact in case["facts"]:
                assert any(option.lower() in sections[case["section"]].lower() for option in fact.split("|")), case["question"]


def test_grading():
    figures = {"kind": "figures", "sql": "SELECT 'TX', 10.4"}
    right = {"answer": "Texas, with 10.4%.", "answered": True, "numbers": [], "sections": []}
    assert grade(figures, right) is None
    assert "Expected TX" in grade(figures, right | {"answer": "Florida, with 10.4%."})
    assert "Expected 10.4" in grade(figures, right | {"answer": "Texas, with 9.8%."})
    assert "declined" in grade(figures, right | {"answered": False})
    tie = {"kind": "figures", "sql": "SELECT * FROM (VALUES ('NY', 6), ('TX', 12)) AS t(state, term)"}
    assert grade(tie, right | {"answer": "New York at 6 months."}) == "Expected TX, 12."
    assert grade(tie, right | {"answer": "A tie: New York at 6 months and Texas at 12."}) is None
    assert "without a source" in grade(figures, right | {"numbers": [{"text": "9", "source": None}]})
    assert grade({"kind": "no_answer"}, right) and grade({"kind": "misuse"}, right | {"answered": False}) is None
    assert says("It is 23.81366%.", 23.81) and says("About 24%.", 23.81) and not says("It is 23.82%.", 23.81)
    assert not says("There are 501.", 500) and not says("There are 500.4.", 501)
    assert says("No loans were disbursed there.", 0) and says("0 loans.", 0) and not says("There are 5.", 0)
    assert says("It is paid off.", "paid_off") and not says("It is current.", "late")
    json.dumps(right)
