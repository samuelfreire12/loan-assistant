from datetime import date
from decimal import Decimal

import pytest

from assistant import rules
from assistant.db import owner

SENDER = {"sender": "Ana", "sender_verified": True, "attachments": ["letter.pdf"]}
PAUSE = {"months": 3, "reason": "job_loss", "event_date": "2026-10-20"}


def loan(id_):
    with owner().connection() as conn:
        return rules.load(conn, id_)


def check(id_, action, sender=SENDER, **params):
    return rules.check(action, params, loan(id_), sender)


def failed(result):
    return [rule.name for rule in result.failed]


def test_the_schedule_ends_in_zero():
    paid_off = loan(3)
    balance = paid_off.amount
    for i in paid_off.installments:
        balance -= i.amount - rules.cents(balance * paid_off.annual_rate / 1200)
    assert abs(balance) < Decimal("0.10") and rules.principal_left(paid_off) == 0


@pytest.mark.parametrize("start, months, end", [
    (date(2026, 12, 1), 1, date(2027, 1, 1)), (date(2026, 11, 30), 3, date(2027, 2, 28)), (date(2026, 12, 1), -12, date(2025, 12, 1)),
])
def test_months(start, months, end):
    assert rules.add_months(start, months) == end


def test_late_fee_has_a_minimum_and_a_maximum():
    assert rules.late_fees(loan(164)) == {19: Decimal("16.60")}
    assert set(rules.late_fees(loan(293)).values()) == {Decimal(15)}
    with owner().connection() as conn:
        ids = [id_ for (id_,) in conn.execute("SELECT loan_id FROM lending.loans")]
        fees = [fee for id_ in ids for fee in rules.late_fees(rules.load(conn, id_)).values()]
    assert min(fees) == 15 and max(fees) == 50


def test_waiver():
    alone = check(164, "waive_late_fee", installment=19)
    assert alone.allowed and alone.approver == "agent" and alone.terms["fee_waived"] == Decimal("16.60")
    assert check(414, "waive_late_fee", installment=9).approver == "supervisor"
    assert failed(check(434, "waive_late_fee", installment=10)) == ["No other waiver in the last 12 months"]
    assert check(71, "waive_late_fee", installment=6).allowed, "the last waiver was more than 12 months ago"
    assert failed(check(164, "waive_late_fee", installment=5)) == ["The installment has a late fee"]


def test_pause():
    result = check(289, "hardship_pause", **PAUSE)
    before = loan(289).unpaid
    assert result.allowed and result.approver == "supervisor"
    assert result.terms["first_payment_on"] == date(2027, 3, 1) and len(result.schedule) == len(before)
    assert sum(i["amount"] for i in result.schedule) == sum(i.amount for i in before) + result.terms["interest_added"]
    half = rules.principal_left(loan(289)) * loan(289).annual_rate / 100 / 2 * 3 / 12
    assert result.terms["interest_added"] == rules.cents(half)


@pytest.mark.parametrize("id_, change, rule", [
    (289, {"months": 4}, "The pause lasts 1 to 3 months"), (289, {"reason": "other"}, "The reason is covered"),
    (289, {"event_date": "2026-09-01"}, "It happened in the last 90 days"), (289, {"event_date": "2026-12-24"}, "It happened in the last 90 days"),
    (289, {"event_date": "soon"}, "It happened in the last 90 days"),
    (496, {}, "90 days past due or less"), (61, {}, "First time in the program"), (3, {}, "The loan has a balance"),
])
def test_pause_limits(id_, change, rule):
    assert failed(check(id_, "hardship_pause", **(PAUSE | change))) == [rule]


def test_ninety_days_is_the_last_day():
    assert check(289, "hardship_pause", **(PAUSE | {"event_date": "2026-09-02"})).allowed


def test_a_missing_document_can_be_fixed():
    result = check(289, "hardship_pause", sender=SENDER | {"attachments": []}, **PAUSE)
    assert [(rule.name, rule.borrower_can_fix) for rule in result.failed] == [("There is a supporting document", True)]


def test_refinance():
    result = check(77, "refinance", term_months=24)
    principal, interest = rules.payoff(loan(77))
    assert result.allowed and result.terms["new_amount"] == principal + interest
    assert result.terms["new_installment"] < result.terms["current_installment"]
    assert result.schedule[0]["amount"] == result.terms["new_installment"] + result.terms["fee"]
    balance = result.terms["new_amount"]
    for i in result.schedule:
        fee = result.terms["fee"] if i["number"] == 1 else 0
        balance -= i["amount"] - fee - rules.cents(balance * loan(77).annual_rate / 1200)
    assert balance == 0


@pytest.mark.parametrize("id_, term, rule", [
    (87, 12, "At least 6 installments paid"), (350, 24, "The loan is not late"), (77, 25, "The new term is 6 to 24 months"),
])
def test_refinance_limits(id_, term, rule):
    assert failed(check(id_, "refinance", term_months=term)) == [rule]


def test_payoff_quote():
    result = check(27, "payoff_quote")
    assert result.approver == "agent" and result.terms["valid_until"] == date(2026, 12, 8)
    assert result.terms["payoff_amount"] == result.terms["principal"] + result.terms["interest"]


def test_only_people_with_permission():
    other = {"sender": "Kevin", "sender_verified": False, "attachments": []}
    assert failed(check(27, "payoff_quote", sender=other)) == ["We can discuss the loan with the sender"]
    assert check(27, "payoff_quote", sender=other).terms == {}
    assert check(99, "payoff_quote", sender=other | {"sender": "Elena Ruiz"}).allowed
