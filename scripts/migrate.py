import csv

from assistant import db
from assistant.config import OPENAI_API_KEY, ROOT
from assistant.policies import save_sections


def apply_migrations() -> list[str]:
    applied = []
    with db.owner().connection() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS app.migrations (name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
        done = {name for (name,) in conn.execute("SELECT name FROM app.migrations")}
        for path in sorted((ROOT / "db" / "migrations").glob("*.sql")):
            if path.stem not in done:
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO app.migrations (name) VALUES (%s)", (path.stem,))
                applied.append(path.stem)
    return applied


def load_requests() -> int:
    with (ROOT / "data" / "requests.csv").open(encoding="utf-8", newline="") as file:
        requests = list(csv.DictReader(file))
    with (ROOT / "data" / "events.csv").open(encoding="utf-8", newline="") as file:
        events = list(csv.DictReader(file))
    with db.owner().connection() as conn, conn.cursor() as cur:
        cur.execute("TRUNCATE cases.requests")
        cur.execute("DELETE FROM cases.events WHERE session_id IS NULL")
        cur.executemany(
            """INSERT INTO cases.requests (request_id, loan_id, received_on, sender, sender_verified, message, attachments)
               VALUES (%(request_id)s, %(loan_id)s, %(received_on)s, %(sender)s, %(sender_verified)s, %(message)s,
                       coalesce(string_to_array(nullif(%(attachments)s, ''), ';'), '{}'))""", requests)
        cur.executemany(
            "INSERT INTO cases.events (loan_id, kind, happened_on, detail) VALUES (%(loan_id)s, %(kind)s, %(happened_on)s, %(detail)s)",
            events)
    return len(requests)


def main():
    applied = apply_migrations()
    requests = load_requests()
    embed = None
    if OPENAI_API_KEY:
        from assistant.llm import OpenAIModel
        embed = OpenAIModel().embed
    sections = save_sections(embed)
    print(f"Migrations applied: {', '.join(applied) or 'none, it was up to date'}.")
    print(f"{requests} borrower requests and {sections} policy sections ({'with' if embed else 'without'} search by meaning).")
    print("The loans and the read-only user did not change.")
    db.close()


if __name__ == "__main__":
    main()
