"""Runs the SQL written by the model, with four independent protections:

1. the SQL is parsed, and anything that is not a single SELECT over two tables is refused
2. the database user can only read those two tables
3. the transaction is read-only and stops after 5 seconds
4. at most 50 rows are returned
"""

from datetime import date
from decimal import Decimal
from functools import cache

import psycopg
import sqlglot
from sqlglot import exp

from assistant.db import reader

TABLES = {"loans", "installments"}
MAX_ROWS = 50
FORBIDDEN = (exp.DML, exp.DDL, exp.Command, exp.Into, exp.Lock)


class RefusedQuery(Exception):
    """The SQL does something the assistant is not allowed to do."""


def check(sql: str) -> str:
    """Return clean SQL, or raise RefusedQuery with a reason the model can act on."""
    try:
        statements = [s for s in sqlglot.parse(sql, dialect="postgres") if s is not None]
    except sqlglot.errors.SqlglotError as error:
        raise RefusedQuery(f"The SQL could not be read: {str(error)[:200]}") from None
    if len(statements) != 1 or not isinstance(statements[0], exp.Query):
        raise RefusedQuery("Send exactly one SELECT statement.")
    query = statements[0]

    for node in query.walk():
        # Select and Union are DML classes in sqlglot, but they only read.
        if isinstance(node, FORBIDDEN) and not isinstance(node, exp.Query):
            raise RefusedQuery("Only reading is allowed.")
        # sqlglot knows the standard functions. Unknown ones include pg_sleep or pg_read_file.
        if isinstance(node, exp.Anonymous):
            raise RefusedQuery(f"The function {node.name} is not allowed.")

    names = {cte.alias_or_name for cte in query.find_all(exp.CTE)}
    for table in query.find_all(exp.Table):
        known = table.name in TABLES and table.db in ("", "lending")
        if not known and not (table.name in names and not table.db):
            raise RefusedQuery(f"The table {table.sql()} is not available. Use loans or installments.")
    return query.sql(dialect="postgres")


def plain(value):
    """Turn database values into what JSON can hold, without losing decimals."""
    if isinstance(value, Decimal):
        # 56100.00 becomes 56100, so the model does not write "$56,100.0".
        return int(value) if value == value.to_integral_value() else float(value)
    return value.isoformat() if isinstance(value, date) else value


def run(sql: str) -> dict:
    """Run a query and return its columns and rows, or an error the model can fix."""
    try:
        clean = check(sql)
        with reader().connection() as conn, conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET LOCAL statement_timeout = '5s'")
            conn.execute("SET LOCAL search_path = lending")
            # A server-side cursor brings only the rows that will be used.
            with conn.cursor(name="question") as cur:
                cur.execute(clean)
                rows = cur.fetchmany(MAX_ROWS + 1)
                columns = [column.name for column in cur.description]
    except RefusedQuery as problem:
        return {"sql": sql, "error": str(problem)}
    except psycopg.Error as problem:
        return {"sql": sql, "error": str(problem).split("\n")[0][:300]}
    return {
        "sql": sqlglot.transpile(clean, read="postgres", write="postgres", pretty=True)[0],
        "columns": columns,
        "rows": [[plain(value) for value in row] for row in rows[:MAX_ROWS]],
        "more_rows": len(rows) > MAX_ROWS,
    }


@cache
def describe_tables() -> str:
    """Describe the tables for the model, from the comments saved in the database."""
    sql = """
        SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod),
               coalesce(col_description(c.oid, a.attnum), ''), coalesce(obj_description(c.oid), '')
        FROM pg_class c
        JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
        WHERE c.relnamespace = 'lending'::regnamespace AND c.relkind = 'r'
        ORDER BY c.relname DESC, a.attnum
    """
    with reader().connection() as conn:
        found = conn.execute(sql).fetchall()
    lines, current = [], None
    for table, column, kind, note, about in found:
        if table != current:
            lines.append(f"\n{table}: {about}")
            current = table
        lines.append(f"  {column} {kind}" + (f" -- {note}" if note else ""))
    return "\n".join(lines).strip()
