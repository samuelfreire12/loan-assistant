import hashlib
from datetime import datetime, timezone

from assistant.config import MCP_CALLS_PER_DAY, QUESTIONS_PER_DAY, QUESTIONS_PER_VISITOR
from assistant.db import owner


class LimitReached(Exception):
    pass


def take(client: str, limit: int, message: str) -> None:
    with owner().connection() as conn:
        counted = conn.execute(
            """
            INSERT INTO app.usage (day, client, asked) VALUES (%(day)s, %(client)s, 1)
            ON CONFLICT (day, client) DO UPDATE SET asked = app.usage.asked + 1 WHERE app.usage.asked < %(limit)s
            RETURNING asked
            """,
            {"day": datetime.now(timezone.utc).date(), "client": client, "limit": limit},
        ).fetchone()
    if counted is None:
        raise LimitReached(message)


def take_ai_turn(address: str) -> None:
    today = datetime.now(timezone.utc).date()
    visitor = hashlib.sha256(f"{today}|{address}".encode()).hexdigest()[:16]
    take(visitor, QUESTIONS_PER_VISITOR, "You reached today's limit for new answers. The saved ones still work.")
    take("all", QUESTIONS_PER_DAY, "The demo reached today's limit. The saved answers still work, and it opens again tomorrow.")


def take_mcp_turn() -> None:
    take("mcp", MCP_CALLS_PER_DAY, "The demo reached today's limit of MCP calls. It opens again tomorrow.")
