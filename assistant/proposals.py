"""Saves proposals and applies them only after a person approves exactly what they saw."""

import hashlib
import json

from psycopg.types.json import Jsonb

from assistant import cases, rules
from assistant.config import TODAY
from assistant.db import owner

KEEP_SESSIONS = "7 days"


class Refused(Exception):
    pass


def fingerprint(content: dict) -> str:
    seen = {k: content[k] for k in ("action", "requested_action", "params", "missing", "terms", "schedule", "reply")}
    return hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()


def start_session(session_id: str) -> None:
    with owner().connection() as conn:
        new = conn.execute("INSERT INTO cases.sessions (session_id) VALUES (%s) ON CONFLICT DO NOTHING RETURNING 1", (session_id,)).fetchone()
        if new:
            conn.execute(f"DELETE FROM cases.sessions WHERE created_at < now() - INTERVAL '{KEEP_SESSIONS}'")


def write_audit(conn, session_id, request_id, proposal_id, actor, event, detail="") -> None:
    conn.execute(
        "INSERT INTO cases.audit (session_id, request_id, proposal_id, actor, event, detail) VALUES (%s, %s, %s, %s, %s, %s)",
        (session_id, request_id, proposal_id, actor, event, detail))


def create(session_id: str, request_id: int, content: dict, source: str = "assistant") -> str:
    start_session(session_id)
    with owner().connection() as conn:
        conn.execute("SELECT 1 FROM cases.sessions WHERE session_id = %s FOR UPDATE", (session_id,))
        if conn.execute("SELECT 1 FROM cases.proposals WHERE session_id = %s AND request_id = %s AND status = 'approved'",
                        (session_id, request_id)).fetchone():
            raise Refused("This request already has an approved decision.")
        conn.execute("UPDATE cases.proposals SET status = 'expired' WHERE session_id = %s AND request_id = %s AND status = 'pending'",
                     (session_id, request_id))
        proposal_id = conn.execute(
            """INSERT INTO cases.proposals (session_id, request_id, source, content, approver, fingerprint)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING proposal_id""",
            (session_id, request_id, source, Jsonb(content), content["approver"], fingerprint(content))).fetchone()[0]
        write_audit(conn, session_id, request_id, proposal_id, source, "proposed", content["action"])
    return str(proposal_id)


def still_valid(content: dict, loan: rules.Loan, request: dict) -> bool:
    about = content["requested_action"] or content["action"]
    if about not in rules.ACTIONS:
        return True
    check = rules.check(about, content["params"], loan, request)
    if content["action"] not in rules.ACTIONS:
        return not check.allowed
    return check.allowed and cases.to_json(check.terms) == content["terms"] and cases.to_json(check.schedule) == content["schedule"]


def decide(proposal_id: str, session_id: str, role: str, decision: str, seen: str, note: str = "") -> int:
    with owner().connection() as conn:
        # The session is the lock: two decisions of the same visitor never run at the same time.
        conn.execute("SELECT 1 FROM cases.sessions WHERE session_id = %s FOR UPDATE", (session_id,))
        row = conn.execute(
            "SELECT request_id, content, approver, fingerprint, status FROM cases.proposals WHERE proposal_id = %s AND session_id = %s",
            (proposal_id, session_id)).fetchone()
        if row is None:
            raise Refused("That proposal does not exist.")
        request_id, content, approver, saved, status = row
        if status != "pending":
            raise Refused(f"This proposal is already {status}.")
        if seen != saved:
            raise Refused("The proposal is not the one you were reading. Reload the page.")
        if decision == "reject":
            conn.execute("UPDATE cases.proposals SET status = 'rejected' WHERE proposal_id = %s", (proposal_id,))
            write_audit(conn, session_id, request_id, proposal_id, role, "rejected", note)
            return request_id
        if approver == "supervisor" and role != "supervisor":
            raise Refused("This one needs a supervisor.")

        request = cases.get_request(conn, request_id)
        loan = rules.load(conn, request["loan_id"], session_id)
        expired = not still_valid(content, loan, request)
        conn.execute("UPDATE cases.proposals SET status = %s WHERE proposal_id = %s", ("expired" if expired else "approved", proposal_id))
        if expired:
            write_audit(conn, session_id, request_id, proposal_id, "system", "expired", "The loan changed after the review")
        else:
            apply(conn, session_id, request, proposal_id, content, role)
    if expired:
        raise Refused("The loan changed after this review, so the proposal expired. Review the request again.")
    return request_id


def apply(conn, session_id: str, request: dict, proposal_id: str, content: dict, role: str) -> None:
    action, request_id = content["action"], request["request_id"]
    write_audit(conn, session_id, request_id, proposal_id, role, "approved")
    if action in rules.ACTIONS:
        conn.execute("INSERT INTO cases.plans (proposal_id, loan_id, action, terms, schedule) VALUES (%s, %s, %s, %s, %s)",
                     (proposal_id, request["loan_id"], action, Jsonb(content["terms"]), Jsonb(content["schedule"])))
        if action in rules.EVENTS:
            conn.execute("INSERT INTO cases.events (loan_id, session_id, kind, happened_on, detail) VALUES (%s, %s, %s, %s, %s)",
                         (request["loan_id"], session_id, rules.EVENTS[action], TODAY, f"Request {request_id}"))
        write_audit(conn, session_id, request_id, proposal_id, "system", "applied", action)
    if action == "escalate":
        write_audit(conn, session_id, request_id, proposal_id, role, "took over", "A person will answer this request")
    else:
        write_audit(conn, session_id, request_id, proposal_id, "system", "reply sent", "simulated, because the demo does not send emails")


def current(session_id: str, request_id: int) -> dict:
    with owner().connection() as conn:
        row = conn.execute(
            """SELECT proposal_id, source, content, approver, fingerprint, status FROM cases.proposals
               WHERE session_id = %s AND request_id = %s ORDER BY created_at DESC LIMIT 1""", (session_id, request_id)).fetchone()
        audit = conn.execute(
            "SELECT actor, event, detail, created_at FROM cases.audit WHERE session_id = %s AND request_id = %s ORDER BY audit_id",
            (session_id, request_id)).fetchall()
    names = ("proposal_id", "source", "content", "approver", "fingerprint", "status")
    return {
        "proposal": dict(zip(names, row)) | {"proposal_id": str(row[0])} if row else None,
        "audit": [{"actor": a, "event": e, "detail": d, "at": at.isoformat()} for a, e, d, at in audit],
    }


def statuses(session_id: str) -> dict[int, str]:
    with owner().connection() as conn:
        return dict(conn.execute(
            "SELECT DISTINCT ON (request_id) request_id, status FROM cases.proposals WHERE session_id = %s ORDER BY request_id, created_at DESC",
            (session_id,)).fetchall())
