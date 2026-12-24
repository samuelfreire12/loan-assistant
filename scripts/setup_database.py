"""Creates the tables, loads the synthetic data and creates the read-only user.

Usage:  python -m scripts.setup_database

It is safe to repeat: it replaces the data and gives the read-only user a new password,
which it writes in your .env file. Run it only on this project's own database.
"""

import secrets
import sys
from urllib.parse import quote

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from assistant.config import DATABASE_URL, OPENAI_API_KEY, ROOT

READER = "loan_reader"
ENV = ROOT / ".env"


def create_tables(cur):
    cur.execute((ROOT / "db" / "schema.sql").read_text(encoding="utf-8"))
    for table in ("loans", "installments"):
        with cur.copy(f"COPY lending.{table} FROM STDIN (FORMAT csv, HEADER)") as copy:
            copy.write((ROOT / "data" / f"{table}.csv").read_text(encoding="utf-8"))


def create_reader(cur, database: str) -> str:
    """Create or update the user that runs the SQL written by the model."""
    password = secrets.token_urlsafe(24)
    user = sql.Identifier(READER)
    exists = cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (READER,)).fetchone()
    action = "ALTER" if exists else "CREATE"
    cur.execute(sql.SQL(f"{action} ROLE {{}} LOGIN PASSWORD {{}}").format(user, sql.Literal(password)))
    cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(database), user))
    cur.execute(sql.SQL("GRANT USAGE ON SCHEMA lending TO {}").format(user))
    cur.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA lending TO {}").format(user))
    # Nobody but the owner may use the application's schema.
    cur.execute("REVOKE ALL ON SCHEMA app FROM PUBLIC")
    return password


def reader_url(password: str) -> str:
    """The same address as DATABASE_URL, with the read-only user."""
    rest = DATABASE_URL.split("://", 1)[1].split("@", 1)[-1]
    return f"postgresql://{READER}:{quote(password, safe='')}@{rest}"


def save_in_env(name: str, value: str):
    lines = ENV.read_text(encoding="utf-8").splitlines() if ENV.exists() else []
    lines = [line for line in lines if not line.startswith(f"{name}=")] + [f"{name}={value}"]
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    if not DATABASE_URL:
        sys.exit("DATABASE_URL is missing. Copy .env.example to .env and complete it.")
    with psycopg.connect(DATABASE_URL) as conn, conn.cursor() as cur:
        create_tables(cur)
        password = create_reader(cur, conninfo_to_dict(DATABASE_URL)["dbname"])
        loans, installments = cur.execute(
            "SELECT (SELECT count(*) FROM lending.loans), (SELECT count(*) FROM lending.installments)"
        ).fetchone()
    save_in_env("READER_DATABASE_URL", reader_url(password))

    from assistant.policies import save_sections

    embed = None
    if OPENAI_API_KEY:
        from assistant.llm import OpenAIModel
        embed = OpenAIModel().embed
    sections = save_sections(embed)
    print(f"Done: {loans} loans, {installments} installments and {sections} policy sections"
          f" ({'with' if embed else 'without'} search by meaning).")
    print("The read-only user is ready. Its address is in .env as READER_DATABASE_URL.")


if __name__ == "__main__":
    main()
