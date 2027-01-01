import json
import logging
import threading
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone

from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.trace import Status, StatusCode

from assistant.db import owner

log = logging.getLogger("assistant.tracing")
MAX_TEXT = 4000
KEEP = "30 days"


class SaveInDatabase(SpanProcessor):
    """Collects the spans of a trace and saves them together when the first one ends."""

    def __init__(self):
        self.open = defaultdict(list)
        self.lock = threading.Lock()

    def on_end(self, span: ReadableSpan) -> None:
        with self.lock:
            self.open[span.context.trace_id].append(span)
            if span.parent is not None:
                return
            spans = self.open.pop(span.context.trace_id)
        try:
            self._save(spans)
        except Exception:
            log.exception("The trace was not saved")

    @staticmethod
    def _save(spans: list[ReadableSpan]) -> None:
        rows = [(
            f"{s.context.trace_id:032x}", f"{s.context.span_id:016x}", s.parent and f"{s.parent.span_id:016x}", s.name,
            datetime.fromtimestamp(s.start_time / 1e9, timezone.utc), (s.end_time - s.start_time) / 1e6,
            s.status.description if s.status.status_code is StatusCode.ERROR else None, json.dumps(dict(s.attributes)),
        ) for s in spans]
        with owner().connection() as conn, conn.cursor() as cur:
            cur.executemany("INSERT INTO app.spans VALUES (%s, %s, %s, %s, %s, %s, %s, %s)", rows)


provider = TracerProvider()
provider.add_span_processor(SaveInDatabase())
tracer = provider.get_tracer("loan-assistant")


def shorten(value) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= MAX_TEXT else f"{text[:MAX_TEXT]}..."


@contextmanager
def span(name: str, **attributes):
    with tracer.start_as_current_span(name, attributes=attributes, record_exception=False, set_status_on_exception=False) as current:
        try:
            yield current
        except Exception as error:
            fail(current, f"{type(error).__name__}: {error}")
            raise


def fail(current, problem: str) -> None:
    current.set_status(Status(StatusCode.ERROR, problem[:500]))


def trace_id(current) -> str:
    return f"{current.get_span_context().trace_id:032x}"


def read(id_: str) -> list[dict]:
    with owner().connection() as conn:
        rows = conn.execute(
            """SELECT span_id, parent_id, name, extract(epoch FROM started_at - min(started_at) OVER ()) * 1000, ms, error, attributes
               FROM app.spans WHERE trace_id = %s ORDER BY started_at, ms DESC""", (id_,)).fetchall()
    names = ("id", "parent", "name", "start_ms", "ms", "error", "attributes")
    return [dict(zip(names, row)) | {"start_ms": round(float(row[3]), 1), "ms": round(row[4], 1)} for row in rows]


def clean() -> None:
    """Deletes old traces, except those of the answers that are still served."""
    with owner().connection() as conn:
        conn.execute(
            f"""DELETE FROM app.spans WHERE started_at < now() - INTERVAL '{KEEP}'
                AND trace_id NOT IN (SELECT answer->>'trace_id' FROM app.answers WHERE answer ? 'trace_id')""")
