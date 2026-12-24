"""Recorded steps for the example questions, used while there is no AI key.

The SQL and the searches are real; only the decisions of the model are written by hand.
"""

import json

from assistant.llm import Call, Turn

EXAMPLES = {
    "Which state has the highest delinquency rate?": {
        "steps": [("query_loans", {"sql": """
            SELECT state, count(*) AS loans,
                   count(*) FILTER (WHERE status = 'delinquent') AS delinquent,
                   round(100.0 * count(*) FILTER (WHERE status = 'delinquent') / count(*), 1) AS delinquency_rate
            FROM loans GROUP BY state ORDER BY delinquency_rate DESC"""})],
        "answer": lambda r: "Texas has the highest rate: {3}% of its loans are delinquent, {2} out of {1}.".format(*r[0]["rows"][0]),
    },
    "How much money is overdue right now?": {
        "steps": [("query_loans", {"sql": """
            SELECT sum(amount) AS overdue_amount, count(*) AS installments, count(DISTINCT loan_id) AS loans
            FROM installments WHERE paid_on IS NULL AND due_on < DATE '2026-12-01'"""})],
        "answer": lambda r: "${0:,.2f} is overdue. It comes from {1} unpaid installments on {2} loans.".format(*r[0]["rows"][0]),
    },
    "What is the late fee, and when is it charged?": {
        "steps": [("search_policies", {"topic": "late fee amount and grace period"})],
        "answer": lambda r: "The late fee is 5% of the unpaid installment, from $15 to $50. "
                            "It is charged once per installment, after a grace period of 10 calendar days.",
        "sections": ["late-fees#amount-of-the-fee", "late-fees#grace-period"],
    },
    "Will the delinquency rate go up next year?": {
        "steps": [],
        "answer": lambda r: "I can't answer that. The data ends on December 1, 2026, and it has no forecasts. "
                            "I can tell you the current rate by state.",
        "answered": False,
    },
}


def normalize(question: str) -> str:
    return " ".join(question.lower().split()).rstrip("?.! ")


class RecordedModel:
    name = "recorded steps (no AI key yet)"

    def respond(self, instructions: str, items: list, tools: list) -> Turn:
        question = normalize(items[0]["content"])
        example = next((e for q, e in EXAMPLES.items() if normalize(q) == question), None)
        if example is None:
            return self._answer("The AI is not connected yet, so I can only answer the example questions.", False)
        outputs = [json.loads(i["output"]) for i in items if i.get("type") == "function_call_output"]
        if len(outputs) < len(example["steps"]):
            name, arguments = example["steps"][len(outputs)]
            return Turn([Call(f"call-{len(outputs)}", name, arguments)])
        return self._answer(example["answer"](outputs), example.get("answered", True), example.get("sections", []))

    @staticmethod
    def _answer(text: str, answered: bool, sections=()) -> Turn:
        return Turn([Call("final", "give_answer", {"answer": text, "answered": answered, "sections": list(sections)})])
