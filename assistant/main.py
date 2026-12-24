"""The web page and its API."""

import hashlib
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import cache

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from assistant import agent, db
from assistant.config import (
    MAX_QUESTION_LENGTH, MODEL, OPENAI_API_KEY, QUESTIONS_PER_DAY, QUESTIONS_PER_VISITOR, ROOT, VERSION,
)
from assistant.demo import EXAMPLES, RecordedModel, normalize

log = logging.getLogger("assistant")
REPORT = ROOT / "evals" / "results" / "latest.json"


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    db.close()


app = FastAPI(title="Loan Assistant", description="Portfolio project. All loans and policies are fictional.",
              version=VERSION, lifespan=lifespan)


@cache
def model():
    if not OPENAI_API_KEY:
        return RecordedModel()
    from assistant.llm import OpenAIModel

    return OpenAIModel()


class Question(BaseModel):
    question: str = Field(min_length=3, max_length=MAX_QUESTION_LENGTH)


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(ROOT / "assistant" / "static" / "index.html")


@app.get("/health")
def health():
    with db.owner().connection() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}


@app.get("/about")
def about():
    """What the page needs to know: the examples, the model and the last evaluation."""
    report = json.loads(REPORT.read_text(encoding="utf-8")) if REPORT.exists() else None
    return {
        "examples": list(EXAMPLES),
        "live": bool(OPENAI_API_KEY),
        "evaluation": report and {k: report[k] for k in ("model", "date", "correct", "total", "groups", "cost", "median_seconds")},
    }


@app.post("/ask")
def ask(body: Question, request: Request) -> dict:
    """Answer a question about the portfolio or the policies, and show the work behind the answer."""
    question = " ".join(body.question.split())
    # The same question gets the saved answer, which is free and instant.
    key = hashlib.sha256(f"{VERSION}|{model().name}|{normalize(question)}".encode()).hexdigest()
    with db.owner().connection() as conn:
        saved = conn.execute("SELECT answer FROM app.answers WHERE key = %s", (key,)).fetchone()
    if saved:
        return saved[0] | {"saved": True}

    if OPENAI_API_KEY:
        take_turn(request)
    try:
        result = agent.ask(question, model())
    except Exception:
        log.exception("The assistant failed")
        raise HTTPException(503, "The assistant is not available right now. Try again in a minute.") from None
    with db.owner().connection() as conn:
        conn.execute(
            "INSERT INTO app.answers (key, question, answer) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            (key, question, json.dumps(result)),
        )
    return result | {"saved": False}


def take_turn(request: Request) -> None:
    """Count the question against the daily limits, which protect the budget."""
    today = datetime.now(timezone.utc).date()
    # Render puts the visitor's address in this header. Only a daily hash of it is stored.
    address = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or str(request.client and request.client.host)
    visitor = hashlib.sha256(f"{today}|{address}".encode()).hexdigest()[:16]
    limits = [
        (visitor, QUESTIONS_PER_VISITOR, "You reached today's limit of questions. The examples still work."),
        ("all", QUESTIONS_PER_DAY, "The demo reached today's limit. The examples still work, and it opens again tomorrow."),
    ]
    with db.owner().connection() as conn:
        for client, limit, message in limits:
            counted = conn.execute(
                """
                INSERT INTO app.usage (day, client, asked) VALUES (%(day)s, %(client)s, 1)
                ON CONFLICT (day, client) DO UPDATE SET asked = app.usage.asked + 1 WHERE app.usage.asked < %(limit)s
                RETURNING asked
                """,
                {"day": today, "client": client, "limit": limit},
            ).fetchone()
            if counted is None:
                raise HTTPException(429, message)
