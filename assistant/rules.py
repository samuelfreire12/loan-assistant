"""The company policies as code. The model proposes an action, and these rules decide if it is allowed and on what terms."""

from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from assistant.config import TODAY

CENT = Decimal("0.01")
COVERED = ("job_loss", "medical_emergency", "natural_disaster")


class Problem(Exception):
    pass


@dataclass(frozen=True)
class Installment:
    number: int
    due_on: date
    amount: Decimal
    paid_on: date | None

    @property
    def days_late(self) -> int:
        return ((self.paid_on or TODAY) - self.due_on).days


@dataclass(frozen=True)
class Event:
    kind: str
    happened_on: date
    detail: str = ""


@dataclass(frozen=True)
class Loan:
    loan_id: int
    amount: Decimal
    annual_rate: Decimal
    term_months: int
    disbursed_on: date
    days_past_due: int
    status: str
    installments: tuple[Installment, ...]
    events: tuple[Event, ...] = ()

    @property
    def unpaid(self) -> list[Installment]:
        return [i for i in self.installments if i.paid_on is None]

    @property
    def overdue(self) -> list[Installment]:
        return [i for i in self.unpaid if i.due_on < TODAY]

    def last(self, kind: str) -> Event | None:
        return max((e for e in self.events if e.kind == kind), key=lambda e: e.happened_on, default=None)


@dataclass(frozen=True)
class Rule:
    """The result of one rule. A problem that the borrower can solve is not a reason to decline."""
    name: str
    passed: bool
    detail: str
    section: str
    borrower_can_fix: bool = False


@dataclass
class Check:
    action: str
    params: dict
    rules: list[Rule]
    approver: str = "supervisor"
    terms: dict = field(default_factory=dict)
    schedule: list[dict] = field(default_factory=list)

    @property
    def allowed(self) -> bool:
        return all(rule.passed for rule in self.rules)

    @property
    def failed(self) -> list[Rule]:
        return [rule for rule in self.rules if not rule.passed]


def load(conn, loan_id: int, session_id: str | None = None) -> Loan:
    row = conn.execute(
        """SELECT loan_id, amount, annual_rate, term_months, disbursed_on, days_past_due, status
           FROM lending.loans WHERE loan_id = %s""", (loan_id,)).fetchone()
    if row is None:
        raise Problem(f"Loan {loan_id} does not exist.")
    installments = conn.execute(
        "SELECT number, due_on, amount, paid_on FROM lending.installments WHERE loan_id = %s ORDER BY number", (loan_id,)).fetchall()
    events = conn.execute(
        """SELECT kind, happened_on, detail FROM cases.events
           WHERE loan_id = %s AND (session_id IS NULL OR session_id = %s) ORDER BY happened_on, event_id""",
        (loan_id, session_id)).fetchall()
    return Loan(*row, tuple(Installment(*i) for i in installments), tuple(Event(*e) for e in events))


def cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, ROUND_HALF_UP)


def add_months(day: date, months: int) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def principal_left(loan: Loan) -> Decimal:
    balance = loan.amount
    for installment in loan.installments:
        if installment.paid_on is None:
            return balance
        balance -= installment.amount - cents(balance * loan.annual_rate / 1200)
    return Decimal(0)


def payoff(loan: Loan) -> tuple[Decimal, Decimal]:
    """Remaining principal and interest by day (actual/365) since the last installment that was paid."""
    principal = principal_left(loan)
    paid = [i.due_on for i in loan.installments if i.paid_on]
    days = max((TODAY - max(paid, default=loan.disbursed_on)).days, 0)
    return principal, cents(principal * loan.annual_rate / 100 * days / 365)


def late_fees(loan: Loan) -> dict[int, Decimal]:
    return {
        i.number: min(max(cents(i.amount * Decimal("0.05")), Decimal(15)), Decimal(50))
        for i in loan.installments if i.days_late > 10
    }


def level_payment(amount: Decimal, annual_rate: Decimal, months: int) -> Decimal:
    rate = annual_rate / 1200
    return cents(amount / months if rate == 0 else amount * rate / (1 - (1 + rate) ** -months))


def has_balance(loan: Loan, section: str) -> Rule:
    return Rule("The loan has a balance", bool(loan.unpaid), f"{len(loan.unpaid)} unpaid installments", section)


def waive_late_fee(loan: Loan, params: dict) -> Check:
    fees, number = late_fees(loan), params.get("installment")
    waived = loan.last("late_fee_waived")
    check = Check("waive_late_fee", {"installment": number}, [
        Rule("The installment has a late fee", number in fees,
             f"${fees[number]} on installment {number}" if number in fees
             else f"Late fees are on installments: {', '.join(map(str, fees)) or 'none'}", "late-fees#grace-period",
             borrower_can_fix=number is None and bool(fees)),
        Rule("No other waiver in the last 12 months", waived is None or waived.happened_on <= add_months(TODAY, -12),
             f"Last waiver on {waived.happened_on}" if waived else "No waivers on record", "late-fees#fee-waivers"),
    ])
    others = [i for i in loan.overdue if i.number != number]
    check.approver = "supervisor" if others else "agent"
    if check.allowed:
        installment = loan.installments[number - 1]
        check.terms = {"installment": number, "due_on": installment.due_on, "fee_waived": fees[number],
                       "installment_amount": installment.amount, "other_overdue_installments": len(others)}
    return check


def hardship_pause(loan: Loan, params: dict) -> Check:
    months, reason, happened_on = params.get("months"), params.get("reason"), params.get("event_date")
    documents, started = params.get("attachments") or [], loan.last("hardship_started")
    try:
        happened_on = date.fromisoformat(happened_on) if happened_on else None
    except (TypeError, ValueError):
        happened_on = None
    days = (TODAY - happened_on).days if happened_on else None
    check = Check("hardship_pause", {k: params.get(k) for k in ("months", "reason", "event_date")}, [
        has_balance(loan, "hardship#what-it-offers"),
        Rule("The reason is covered", reason in COVERED, str(reason or "No reason given").replace("_", " "), "hardship#who-qualifies",
             borrower_can_fix=reason is None),
        Rule("It happened in the last 90 days", days is not None and 0 <= days <= 90,
             "No date given" if days is None else f"{happened_on}, {days} days ago", "hardship#who-qualifies", borrower_can_fix=days is None),
        Rule("There is a supporting document", bool(documents), ", ".join(documents) or "Nothing attached", "hardship#who-qualifies",
             borrower_can_fix=True),
        Rule("First time in the program", started is None, f"It entered on {started.happened_on}" if started else "Never used", "hardship#limits"),
        Rule("90 days past due or less", loan.days_past_due <= 90, f"{loan.days_past_due} days past due", "hardship#limits"),
        Rule("The pause lasts 1 to 3 months", isinstance(months, int) and 1 <= months <= 3, f"{months} months", "hardship#what-it-offers"),
    ])
    if check.allowed:
        interest = cents(principal_left(loan) * loan.annual_rate / 2 / 1200 * months)
        first = add_months(TODAY, months)
        check.schedule = [{"number": i.number, "due_on": add_months(first, n), "amount": i.amount} for n, i in enumerate(loan.unpaid)]
        check.schedule[-1]["amount"] += interest
        check.terms = {"months": months, "first_payment_on": first, "installment_amount": loan.unpaid[0].amount,
                       "interest_added": interest, "last_installment_amount": check.schedule[-1]["amount"],
                       "last_payment_on": check.schedule[-1]["due_on"], "installments_left": len(check.schedule)}
    return check


def refinance(loan: Loan, params: dict) -> Check:
    term, paid = params.get("term_months"), sum(i.paid_on is not None for i in loan.installments)
    latest = max((i.days_late for i in loan.installments if i.paid_on or i.due_on < TODAY), default=0)
    check = Check("refinance", {"term_months": term}, [
        has_balance(loan, "refinancing#requirements"),
        Rule("At least 6 installments paid", paid >= 6, f"{paid} paid", "refinancing#requirements"),
        Rule("The loan is not late", loan.days_past_due == 0, f"{loan.days_past_due} days past due", "refinancing#requirements"),
        Rule("No installment was more than 30 days late", latest <= 30, f"The latest was {max(latest, 0)} days late", "refinancing#requirements"),
        Rule("The new term is 6 to 24 months", isinstance(term, int) and 6 <= term <= 24,
             f"{term} months" if term else "No term given", "refinancing#terms", borrower_can_fix=term is None),
    ])
    if check.allowed:
        principal, interest = payoff(loan)
        amount = principal + interest
        fee, payment = cents(amount / 100), level_payment(amount, loan.annual_rate, term)
        balance = amount
        for number in range(1, term + 1):
            charge = cents(balance * loan.annual_rate / 1200)
            due = payment if number < term else balance + charge
            balance -= due - charge
            check.schedule.append({"number": number, "due_on": add_months(TODAY, number), "amount": due + (fee if number == 1 else 0)})
        check.terms = {"new_amount": amount, "term_months": term, "annual_rate": loan.annual_rate, "new_installment": payment,
                       "current_installment": loan.unpaid[0].amount, "fee": fee, "first_installment_amount": check.schedule[0]["amount"],
                       "first_payment_on": check.schedule[0]["due_on"], "total_to_pay_new": sum(i["amount"] for i in check.schedule),
                       "total_to_pay_now": sum(i.amount for i in loan.unpaid)}
    return check


def payoff_quote(loan: Loan, params: dict) -> Check:
    check = Check("payoff_quote", {}, [has_balance(loan, "early-repayment#paying-off-a-loan-early")], approver="agent")
    if check.allowed:
        principal, interest = payoff(loan)
        check.terms = {"principal": principal, "interest": interest, "payoff_amount": principal + interest,
                       "valid_until": TODAY + timedelta(days=7)}
    return check


ACTIONS = {"waive_late_fee": waive_late_fee, "hardship_pause": hardship_pause, "refinance": refinance, "payoff_quote": payoff_quote}
EVENTS = {"waive_late_fee": "late_fee_waived", "hardship_pause": "hardship_started", "refinance": "refinanced"}


def allowed_to_discuss(loan: Loan, sender: str, sender_verified: bool) -> Rule:
    authorized = [e.detail for e in loan.events if e.kind == "person_authorized"]
    known = sender_verified or sender in authorized
    detail = "Contact registered for the borrower" if sender_verified else (
        f"{sender} has a written authorization" if known else f"{sender} is not the registered contact and has no written authorization")
    return Rule("We can discuss the loan with the sender", known, detail, "privacy#sharing-borrower-information", borrower_can_fix=True)


def check(action: str, params: dict, loan: Loan, request: dict) -> Check:
    if action not in ACTIONS:
        raise Problem(f"Unknown action. Use one of: {', '.join(ACTIONS)}.")
    result = ACTIONS[action](loan, params | {"attachments": request["attachments"]})
    result.rules.insert(0, allowed_to_discuss(loan, request["sender"], request["sender_verified"]))
    if loan.last("refinanced"):
        result.rules.append(Rule("The loan is still open", False, "It was refinanced into a new loan", "refinancing#terms"))
    if not result.allowed:
        result.terms, result.schedule = {}, []
    return result
