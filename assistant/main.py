import hashlib
import json
import logging
from contextlib import asynccontextmanager
from functools import cache
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from assistant import agent, budget, cases, db, limits, mcp_server, proposals, tracing
from assistant.config import MAX_QUESTION_LENGTH, MONTHLY_BUDGET, OPENAI_API_KEY, ROOT, VERSION
from assistant.demo import EXAMPLES, RecordedModel, normalize

log = logging.getLogger("assistant")
REPORT = ROOT / "evals" / "results" / "latest.json"
STATIC = ROOT / "assistant" / "static"
mcp_app = mcp_server.http_app()


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with mcp_server.server.session_manager.run():
        yield
    db.close()


app = FastAPI(title="Loan Assistant", description="Portfolio project. All loans, borrowers and policies are fictional.",
              version=VERSION, lifespan=lifespan)
app.router.routes.extend(mcp_app.routes)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

Session = Annotated[UUID, Header(alias="X-Session")]


@cache
def model():
    if not OPENAI_API_KEY:
        return RecordedModel()
    from assistant.llm import OpenAIModel

    return OpenAIModel()


@app.exception_handler(proposals.Refused)
def refused(_: Request, error: proposals.Refused):
    return JSONResponse({"detail": str(error)}, status_code=409)


@app.exception_handler(limits.LimitReached)
def limit_reached(_: Request, error: limits.LimitReached):
    return JSONResponse({"detail": str(error)}, status_code=429)


@app.exception_handler(budget.BudgetReached)
def budget_reached(_: Request, error: budget.BudgetReached):
    return JSONResponse({"detail": f"{error} The saved answers still work."}, status_code=429)


class Question(BaseModel):
    question: str = Field(min_length=3, max_length=MAX_QUESTION_LENGTH)


class Review(BaseModel):
    note: str = Field("", max_length=300, description="What the reviewer asks the assistant to change")


class Decision(BaseModel):
    decision: Literal["approve", "reject"]
    role: Literal["agent", "supervisor"]
    fingerprint: str = Field(description="Identifies the exact proposal that the person read")
    note: str = Field("", max_length=300)


@app.get("/", include_in_schema=False)
def requests_page():
    return FileResponse(STATIC / "requests.html")


@app.get("/ask", include_in_schema=False)
def questions_page():
    return FileResponse(STATIC / "ask.html")


@app.get("/health")
def health():
    with db.owner().connection() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}


@app.get("/about")
def about():
    """What the pages need to know: the examples, the model, the budget and the last evaluation."""
    report = json.loads(REPORT.read_text(encoding="utf-8")) if REPORT.exists() else None
    return {
        "examples": list(EXAMPLES),
        "live": bool(OPENAI_API_KEY),
        "budget": {"month": MONTHLY_BUDGET, "spent": round(budget.spent(), 4)},
        "evaluation": report and {k: report[k] for k in ("model", "date", "correct", "total", "groups", "cost", "median_seconds")},
    }


def saved_or_new(parts: list[str], question: str, request: Request, work, keep=lambda result: True) -> dict:
    """Returns the saved result for the same input, or pays for a new one."""
    key = hashlib.sha256("|".join([VERSION, model().name, *parts]).encode()).hexdigest()
    with db.owner().connection() as conn:
        saved = conn.execute("SELECT answer FROM app.answers WHERE key = %s", (key,)).fetchone()
    if saved:
        return saved[0] | {"saved": True}
    if OPENAI_API_KEY:
        address = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or str(request.client and request.client.host)
        limits.take_ai_turn(address)
    try:
        result = work()
    except budget.BudgetReached:
        raise
    except Exception:
        log.exception("The assistant failed")
        raise HTTPException(503, "The assistant is not available right now. Try again in a minute.") from None
    if keep(result):
        with db.owner().connection() as conn:
            conn.execute("INSERT INTO app.answers (key, question, answer) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                         (key, question, json.dumps(result)))
    tracing.clean()
    return result | {"saved": False}


@app.post("/ask")
def ask(body: Question, request: Request) -> dict:
    """Answer a question about the portfolio or the policies, and show the work behind the answer."""
    question = " ".join(body.question.split())
    return saved_or_new(["question", normalize(question)], question, request, lambda: agent.ask(question, model()))


def find_request(request_id: int) -> dict:
    with db.owner().connection() as conn:
        found = cases.get_request(conn, request_id)
    if found is None:
        raise HTTPException(404, "That request does not exist.")
    return found


@app.get("/requests")
def list_requests(session: Session) -> list[dict]:
    """The borrower requests, with the state that each one has for this visitor."""
    status = proposals.statuses(str(session))
    with db.owner().connection() as conn:
        rows = conn.execute("SELECT request_id, sender, received_on::text, message FROM cases.requests ORDER BY request_id").fetchall()
    return [{"request_id": id_, "sender": sender, "received_on": day, "message": message, "status": status.get(id_, "new")}
            for id_, sender, day, message in rows]


@app.get("/requests/{request_id}")
def read_request(request_id: int, session: Session) -> dict:
    """A request, its last proposal and everything that happened with it."""
    return {"request": find_request(request_id)} | proposals.current(str(session), request_id)


@app.post("/requests/{request_id}/review")
def review_request(request_id: int, body: Review, request: Request, session: Session) -> dict:
    """The assistant reads the request and prepares a proposal. Nothing is applied."""
    if not OPENAI_API_KEY and model().name == RecordedModel.name:
        raise HTTPException(503, "The AI is not connected here, so it can't review requests. Add OPENAI_API_KEY to try it.")
    found, note = find_request(request_id), " ".join(body.note.split())
    with db.owner().connection() as conn:
        changes = conn.execute("SELECT kind, detail FROM cases.events WHERE session_id = %s AND loan_id = %s ORDER BY event_id",
                               (str(session), found["loan_id"])).fetchall()
    if (proposals.current(str(session), request_id)["proposal"] or {}).get("status") == "approved":
        raise proposals.Refused("This request already has an approved decision.")
    content = saved_or_new(
        ["request", json.dumps(found, sort_keys=True), json.dumps(changes), note], f"Request {request_id}", request,
        lambda: cases.review(found, model(), str(session), note), keep=lambda result: result["action"] != "escalate")
    proposals.create(str(session), request_id, content)
    return read_request(request_id, session)


@app.post("/proposals/{proposal_id}/decision")
def decide(proposal_id: UUID, body: Decision, session: Session) -> dict:
    """A person approves or rejects. Only an approval changes something."""
    request_id = proposals.decide(str(proposal_id), str(session), body.role, body.decision, body.fingerprint, body.note)
    return read_request(request_id, session)


@app.get("/traces/{trace_id}")
def read_trace(trace_id: str) -> list[dict]:
    """Every step of a run: calls to the model and tools, with time, tokens and cost."""
    spans = tracing.read(trace_id)
    if not spans:
        raise HTTPException(404, "That trace does not exist or was deleted.")
    return spans
