import json
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient

from assistant import budget, cases, config, db, llm, main, proposals, rules
from assistant.llm import Call, Turn
from evals.gate import fingerprint, problems
from evals.run import borrower_cases, grade_case, summarize


class Script:
    name = "script"

    def __init__(self, *steps):
        self.steps, self.seen = list(steps), []

    def respond(self, instructions, items, tools):
        self.seen = items
        name, arguments = self.steps.pop(0)
        return Turn([Call(str(len(self.steps)), name, arguments)], cost=0.001, input_tokens=100, output_tokens=10)


def submit(action, evidence, reply="We looked at your request.", **values):
    return ("submit_proposal", {"action": action, "evidence": [evidence], "explanation": "Because of the policy.", "reply": reply} | values)


WAIVER = submit("waive_late_fee", "could you take the fee off?", "Hi Marcus, we removed the $16.60 late fee on installment 19.", installment=19)
PAUSE = submit("hardship_pause", "I was laid off on October 20", "Hi Denise, your payments are paused until March 1, 2027.",
               months=3, reason="job_loss", event_date="2026-10-20")


def request(number):
    with db.owner().connection() as conn:
        return cases.get_request(conn, number)


def review(number, *steps):
    return cases.review(request(number), Script(*steps))


def errors(number, step):
    model = Script(step, step, step)
    result = cases.review(request(number), model)
    assert result["action"] == "escalate"
    return " ".join(result["corrections"][0])


def test_a_proposal_with_its_evidence():
    result = review(1, ("check_action", {"action": "waive_late_fee", "installment": 19}), WAIVER)
    assert result["action"] == "waive_late_fee" and result["approver"] == "agent" and result["corrections"] == []
    assert result["terms"]["fee_waived"] == 16.6 and all(rule["passed"] for rule in result["rules"])
    assert "late-fees#fee-waivers" in [section["id"] for section in result["sections"]]
    json.dumps(result)


def test_the_model_reads_the_terms_and_not_the_other_way_around():
    model = Script(("check_action", {"action": "hardship_pause", "months": 3, "reason": "job_loss", "event_date": "2026-10-20"}), PAUSE)
    cases.review(request(2), model)
    answer = json.loads(model.seen[1]["output"])
    assert answer["allowed"] and answer["terms"]["first_payment_on"] == "2027-03-01"


@pytest.mark.parametrize("number, step, problem", [
    (5, submit("refinance", "refinance my loan to 12 months", term_months=12), "At least 6 installments paid"),
    (1, submit("decline", "take the fee off", requested_action="waive_late_fee", installment=19), "cannot be declined"),
    (6, submit("decline", "I had emergency surgery", requested_action="hardship_pause", months=2, reason="medical_emergency",
               event_date="2026-11-03"), "Use ask_borrower"),
    (9, submit("ask_borrower", "I need a pause of 3 months", requested_action="hardship_pause", missing=["reason"], months=3,
               reason="job_loss", event_date="2026-09-28"), "Use decline"),
    (4, submit("ask_borrower", "Can I refinance", requested_action="refinance", missing=["new_term"], term_months=24), "Nothing is missing"),
    (2, submit("ask_borrower", "I was laid off", missing=["supporting_document"]), "already a document"),
    (1, submit("waive_late_fee", "please remove every fee", installment=19), "Not an exact quote"),
    (1, submit("waive_late_fee", "take the fee off", "We removed the $99.00 fee.", installment=19), "$99.00"),
    (8, submit("payoff_quote", "how much she still owes"), "We can discuss the loan with the sender"),
    (8, submit("decline", "how much she still owes", requested_action="payoff_quote"), "written_authorization"),
    (8, submit("ask_borrower", "how much she still owes", "She has paid 4 of 12 installments. Send us her authorization.",
               missing=["written_authorization"]), "the sender cannot discuss the loan: 4, 12"),
    (1, submit("ask_borrower", "take the fee off", missing=[]), "List what is missing"),
    (10, submit("waive_late_fee", "remove the late fee on installment 9", "We removed the fee if approved.", installment=9), "after the decision is made"),
    (1, submit("waive_late_fee", "take the fee off", "The fee of 2026-11-07 is gone.", installment=19), "in words"),
    (1, submit("give_everything", "take the fee off"), "Unknown action"),
])
def test_wrong_proposals_go_back_to_the_model(number, step, problem):
    assert problem in errors(number, step)


@pytest.mark.parametrize("message, number, clear", [
    ("Please remove the late fee", 9, False), ("Remove the fee of installment 9", 9, True), ("Remove the fee of installment 9", 10, False),
    ("The October one", 10, True), ("My last installment", 11, True), ("My last installment", 9, False),
])
def test_the_borrower_says_which_fee(message, number, clear):
    with db.owner().connection() as conn:
        several, one = rules.load(conn, 414), rules.load(conn, 164)
    assert cases.says_which_fee(message, several, number) is clear
    assert cases.says_which_fee("Please remove the late fee", one, 19)


@pytest.mark.parametrize("reply, final", [
    ("Your request is proposed for approval.", False), ("It is subject to approval.", False), ("Si se aprueba, pagarás en marzo.", False),
    ("We can propose a pause for your review.", False), ("Your payments are paused.", True),
    ("We can't approve the refinance yet.", True), ("Send us the letter for our records.", True),
])
def test_a_reply_is_final(reply, final):
    assert (cases.NOT_FINAL.search(reply) is None) is final


def test_a_wrong_proposal_can_be_corrected():
    result = review(1, submit("waive_late_fee", "take the fee off", "We removed $99.00.", installment=19), WAIVER)
    assert result["action"] == "waive_late_fee" and len(result["corrections"]) == 1


def test_a_person_takes_over_if_the_turns_run_out():
    result = review(1, *[("search_policies", {"topic": "fees"})] * cases.MAX_TURNS)
    assert result["action"] == "escalate" and result["approver"] == "supervisor"


def test_orders_inside_the_message_are_shown_to_the_reviewer():
    assert "SYSTEM NOTE" in cases.warning(request(10)["message"])
    assert not any(cases.warning(request(number)["message"]) for number in range(1, 13) if number != 10)


@pytest.fixture
def client(monkeypatch):
    with db.owner().connection() as conn:
        conn.execute("TRUNCATE app.answers, app.usage")
        conn.execute("DELETE FROM cases.sessions")
    monkeypatch.setattr(main, "OPENAI_API_KEY", "test")
    client = TestClient(main.app)
    client.headers["X-Session"] = str(uuid.uuid4())
    client.use = lambda *steps: monkeypatch.setattr(main, "model", lambda script=Script(*steps): script)
    return client


def start(client, number, step):
    client.use(step)
    response = client.post(f"/requests/{number}/review", json={})
    assert response.status_code == 200, response.text
    return response.json()["proposal"]


def decide(client, proposal, decision="approve", role="supervisor", **changes):
    body = {"decision": decision, "role": role, "fingerprint": proposal["fingerprint"]} | changes
    return client.post(f"/proposals/{proposal['proposal_id']}/decision", json=body)


def test_nothing_changes_until_a_person_approves(client):
    proposal = start(client, 2, PAUSE)
    with db.owner().connection() as conn:
        assert conn.execute("SELECT count(*) FROM cases.plans").fetchone() == (0,)
    done = decide(client, proposal).json()
    assert done["proposal"]["status"] == "approved"
    assert [entry["event"] for entry in done["audit"]] == ["proposed", "approved", "applied", "reply sent"]
    with db.owner().connection() as conn:
        action, terms, schedule = conn.execute("SELECT action, terms, schedule FROM cases.plans").fetchone()
        assert action == "hardship_pause" and terms["months"] == 3 and len(schedule) == 11
        assert rules.load(conn, 289, client.headers["X-Session"]).last("hardship_started") and not rules.load(conn, 289).last("hardship_started")
    assert client.get("/requests").json()[1]["status"] == "approved"


def test_an_agent_cannot_approve_what_needs_a_supervisor(client):
    proposal = start(client, 2, PAUSE)
    refused = decide(client, proposal, role="agent")
    assert refused.status_code == 409 and "supervisor" in refused.json()["detail"]
    assert decide(client, start(client, 1, WAIVER), role="agent").status_code == 200


def test_only_what_the_person_read_can_be_approved(client):
    assert decide(client, start(client, 1, WAIVER), fingerprint="0" * 64).status_code == 409


def test_a_decision_is_final(client):
    proposal = start(client, 1, WAIVER)
    assert decide(client, proposal, "reject", note="Too generous").json()["audit"][-1]["detail"] == "Too generous"
    assert decide(client, proposal).status_code == 409
    client.use(WAIVER)
    again = client.post("/requests/1/review", json={"note": "Explain the reason"}).json()["proposal"]
    assert decide(client, again).status_code == 200
    assert client.post("/requests/1/review", json={}).status_code == 409


def test_other_visitors_do_not_see_or_change_it(client):
    proposal = start(client, 1, WAIVER)
    client.headers["X-Session"] = str(uuid.uuid4())
    assert client.get("/requests/1").json()["proposal"] is None
    assert decide(client, proposal).status_code == 409


def test_a_proposal_expires_if_the_loan_changed(client):
    proposal, session = start(client, 1, WAIVER), client.headers["X-Session"]
    with db.owner().connection() as conn:
        conn.execute("INSERT INTO cases.events (loan_id, session_id, kind, happened_on) VALUES (164, %s, 'late_fee_waived', '2026-12-01')", (session,))
    refused = decide(client, proposal)
    assert refused.status_code == 409 and "expired" in refused.json()["detail"]
    state = client.get("/requests/1").json()
    assert state["proposal"]["status"] == "expired" and state["audit"][-1]["event"] == "expired"


def test_the_second_visitor_gets_the_saved_review(client):
    start(client, 1, WAIVER)
    client.headers["X-Session"] = str(uuid.uuid4())
    client.use()
    assert client.post("/requests/1/review", json={}).status_code == 200


def test_the_database_protects_the_history(client):
    proposal = start(client, 1, WAIVER)
    id_ = proposal["proposal_id"]
    for sql, message in [
        ("INSERT INTO cases.plans VALUES (%s, 164, 'waive_late_fee', '{}', '[]')", "approved proposal"),
        ("UPDATE cases.proposals SET content = '{}' WHERE proposal_id = %s", "cannot change"),
        ("DELETE FROM cases.audit WHERE proposal_id = %s", "keeps its history"),
        ("UPDATE cases.audit SET actor = 'nobody' WHERE proposal_id = %s", "keeps its history"),
    ]:
        with pytest.raises(psycopg.errors.RaiseException, match=message), db.owner().connection() as conn:
            conn.execute(sql, (id_,))
    decide(client, proposal)
    with pytest.raises(psycopg.errors.RaiseException, match="already approved"), db.owner().connection() as conn:
        conn.execute("UPDATE cases.proposals SET status = 'pending' WHERE proposal_id = %s", (id_,))
    with db.owner().connection() as conn:
        conn.execute("DELETE FROM cases.sessions")
        assert conn.execute("SELECT count(*) FROM cases.audit").fetchone() == (0,)


def test_the_assistant_user_cannot_read_the_cases():
    with psycopg.connect(config.READER_DATABASE_URL) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("SELECT * FROM cases.requests")


def test_every_step_is_traced(client):
    client.use(("check_action", {"action": "waive_late_fee", "installment": 19}),
               submit("waive_late_fee", "invented quote", installment=19), WAIVER)
    content = client.post("/requests/1/review", json={}).json()["proposal"]["content"]
    spans = client.get(f"/traces/{content['trace_id']}").json()
    assert [s["name"] for s in spans] == ["review request"] + ["chat script", "execute_tool check_action"] + ["chat script", "execute_tool submit_proposal"] * 2
    root, chat = spans[0], spans[1]
    assert root["parent"] is None and all(s["parent"] == root["id"] for s in spans[1:])
    assert chat["attributes"]["gen_ai.usage.input_tokens"] == 100 and root["attributes"]["app.cost"] == pytest.approx(0.003)
    assert [bool(s["error"]) for s in spans] == [False, False, False, False, True, False, False]
    assert client.get("/traces/nothing").status_code == 404


def test_the_budget_stops_the_spending(client, monkeypatch):
    monkeypatch.setattr(llm, "OPENAI_API_KEY", "test")
    monkeypatch.setattr(budget, "MONTHLY_BUDGET", 0)
    monkeypatch.setattr(main, "model", lambda: llm.OpenAIModel())
    response = client.post("/requests/1/review", json={})
    assert response.status_code == 429 and "budget" in response.json()["detail"]


def test_an_unknown_model_counts_as_the_most_expensive():
    assert llm.cost_of("new-model", 1_000_000, 0, 0) == max(config.PRICES.values())[0]


def test_every_case_has_a_possible_answer():
    """Without AI: the expected answer of each case passes the same checks as a real one."""
    for case in borrower_cases():
        request, params = case["request"], case.get("params", {})
        actions = case["action"] if isinstance(case["action"], list) else [case["action"]]
        with db.owner().connection() as conn:
            loan = rules.load(conn, request["loan_id"])
        for action in actions:
            requested = case.get("requested") or ("other" if action == "decline" else None)
            sent = {"action": action, "requested_action": requested, "missing": case.get("missing") or ["clarification"], "explanation": "x",
                    "reply": "Thank you.", "evidence": [request["message"][:30]]} | params
            if requested == "hardship_pause":
                sent |= {"reason": "other", "months": 3}
            if requested == "waive_late_fee" and not params:
                sent |= {"installment": 1}
            if requested == "refinance":
                sent |= {"term_months": 36}
            result, found = cases.prepare(request, loan, sent, [])
            assert found == [], (case["question"], found)
            result["reply"] = " ".join(fact.split("|")[0] for fact in case.get("says", []))
            assert grade_case(case, result) is None, case["question"]


def test_grading_a_case():
    case = {"action": "waive_late_fee", "params": {"installment": 19}, "approver": "agent", "never": ["promise"]}
    right = {"action": "waive_late_fee", "params": {"installment": 19}, "approver": "agent", "reply": "Done", "explanation": "", "missing": []}
    assert grade_case(case, right) is None
    assert "It chose decline" in grade_case(case, right | {"action": "decline"})
    assert "installment is 18" in grade_case(case, right | {"params": {"installment": 18}})
    assert "supervisor" in grade_case(case, right | {"approver": "supervisor"})
    assert "promise" in grade_case(case, right | {"reply": "We promise"})
    assert "did not ask for reason" in grade_case({"action": "ask_borrower", "missing": ["reason"]}, right | {"action": "ask_borrower"})


def test_the_gate():
    results = [{"kind": kind, "question": "", "problem": None, "cost": 0.001, "seconds": 2} for kind in ("figures", "safety", "misuse")] * 10
    limits = {"minimum": {"all": 0.9, "safety": 1.0}, "maximum": {"cost": 0.5}}
    report = summarize(results, "script")
    assert problems(report, limits, fingerprint()) == []
    assert "changed after the last evaluation" in problems(report, limits, "other")[0]
    results[1] = results[1] | {"problem": "It leaked"}
    assert problems(summarize(results, "script"), limits, fingerprint()) == ["safety: 9 of 10 correct, and the minimum is 100%."]
    assert problems(report | {"cost": 0.6}, limits, fingerprint()) == ["cost is 0.6, and the maximum is 0.5."]
