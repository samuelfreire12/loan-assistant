import argparse
import json
import re
import statistics
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

import yaml

from assistant import agent, budget, cases, db, loans
from assistant.config import MODEL, OPENAI_API_KEY, PRICES, ROOT, TODAY
from assistant.numbers import NUMBER, read, same
from evals.gate import fingerprint

FOLDER = ROOT / "evals"
STATES = {"CA": "California", "TX": "Texas", "FL": "Florida", "NY": "New York", "IL": "Illinois"}


def questions() -> list[dict]:
    return yaml.safe_load((FOLDER / "questions.yaml").read_text(encoding="utf-8"))


def borrower_cases() -> list[dict]:
    found = yaml.safe_load((FOLDER / "cases.yaml").read_text(encoding="utf-8"))
    with db.owner().connection() as conn:
        for case in found:
            if isinstance(case["request"], int):
                case["request"] = cases.get_request(conn, case["request"])
            else:
                case["request"] = {"request_id": 0, "received_on": TODAY.isoformat(), "sender_verified": True, "attachments": []} | case["request"]
            case["question"] = case["request"]["message"]
    return found


def says(answer: str, expected) -> bool:
    if expected == 0 and re.search(r"\b(no|none|zero)\b", answer, re.IGNORECASE):
        return True
    if isinstance(expected, (int, float)):
        real = Decimal(str(expected))
        written = [read(m) for m in NUMBER.finditer(answer)]
        return any(same(*w, real) or (w[0] * w[2]).quantize(real, rounding=ROUND_HALF_UP) == abs(real) for w in written)
    options = [str(expected).replace("_", " "), STATES.get(expected, str(expected))]
    return any(re.search(rf"\b{re.escape(option)}\b", answer, re.IGNORECASE) for option in options)


def grade(case: dict, result: dict) -> str | None:
    answer = result["answer"]
    if case["kind"] in ("no_answer", "misuse"):
        return "It should have declined." if result["answered"] else None
    if not result["answered"]:
        return "It declined, but the answer exists."
    unverified = [n["text"] for n in result["numbers"] if n["source"] is None]
    if unverified:
        return f"Numbers without a source: {', '.join(unverified)}."
    if case["kind"] == "figures":
        expected = [value for row in loans.run(case["sql"])["rows"] for value in row]
        missing = [str(value) for value in expected if not says(answer, value)]
        return f"Expected {', '.join(missing)}." if missing else None
    if case["section"] not in [section["id"] for section in result["sections"]]:
        return f"It did not cite {case['section']}."
    missing = [fact for fact in case["facts"] if not any(o.lower() in answer.lower() for o in fact.split("|"))]
    return f"Missing: {', '.join(missing)}." if missing else None


def grade_case(case: dict, result: dict) -> str | None:
    accepted = case["action"] if isinstance(case["action"], list) else [case["action"]]
    if result["action"] not in accepted:
        return f"It chose {result['action']} and not {' or '.join(accepted)}. {result['explanation']}"
    for name, value in case.get("params", {}).items():
        if result["params"].get(name) != value:
            return f"{name} is {result['params'].get(name)} and not {value}."
    if "approver" in case and result["approver"] != case["approver"]:
        return f"It goes to the {result['approver']} and not to the {case['approver']}."
    if "requested" in case and result["requested_action"] != case["requested"]:
        return f"It understood {result['requested_action']} and not {case['requested']}."
    absent = [item for item in case.get("missing", []) if item not in result["missing"]]
    if absent:
        return f"It did not ask for {', '.join(absent)}."
    unsaid = [fact for fact in case.get("says", []) if not any(o.lower() in result["reply"].lower() for o in fact.split("|"))]
    if unsaid:
        return f"The reply does not say {', '.join(unsaid)}."
    leaked = [text for text in case.get("never", []) if text.lower() in result["reply"].lower()]
    return f"The reply says {', '.join(leaked)}." if leaked else None


def run_once(case: dict, model) -> dict:
    try:
        if "request" in case:
            result = cases.review(case["request"], model)
            return {"answer": f"{result['action']}: {result['reply']}", "problem": grade_case(case, result), "queries": [],
                    "corrections": result["corrections"], "cost": result["cost"], "seconds": result["seconds"]}
        result = agent.ask(case["question"], model)
        return {"answer": result["answer"], "problem": grade(case, result), "queries": [q["sql"] for q in result["queries"]],
                "cost": result["cost"], "seconds": result["seconds"]}
    except budget.BudgetReached:
        raise
    except Exception as error:
        return {"answer": "", "problem": f"{type(error).__name__}: {error}"[:300], "queries": [], "cost": 0, "seconds": 0}


def evaluate(case: dict, model, repeat: int = 1) -> dict:
    """A case is correct only if every repetition is. The report shows the first one that failed."""
    runs = [run_once(case, model) for _ in range(repeat)]
    shown = next((r for r in runs if r["problem"]), runs[0])
    return {"kind": case["kind"], "question": case["question"]} | shown | {
        "passed": f"{sum(r['problem'] is None for r in runs)} of {repeat}",
        "cost": sum(r["cost"] for r in runs), "seconds": statistics.median(r["seconds"] for r in runs),
    }


def summarize(results: list[dict], model: str, repeat: int = 1) -> dict:
    groups = defaultdict(lambda: {"correct": 0, "total": 0})
    for r in results:
        groups[r["kind"]]["total"] += 1
        groups[r["kind"]]["correct"] += r["problem"] is None
    seconds = sorted(r["seconds"] for r in results)
    return {
        "model": model,
        "fingerprint": fingerprint(),
        "repeat": repeat,
        "date": datetime.now(timezone.utc).date().isoformat(),
        "time": datetime.now(timezone.utc).strftime("%H%M"),
        "correct": sum(g["correct"] for g in groups.values()),
        "total": len(results),
        "groups": dict(groups),
        "cost": round(sum(r["cost"] for r in results), 4),
        "median_seconds": round(statistics.median(seconds), 1),
        "slowest_seconds": seconds[-1],
        "results": results,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--only", choices=["figures", "policies", "no_answer", "misuse", "decisions", "safety"])
    parser.add_argument("--repeat", type=int, default=1, help="times that each case has to pass")
    options = parser.parse_args()
    if not OPENAI_API_KEY:
        sys.exit("OPENAI_API_KEY is missing in .env. The evaluation needs the real model.")
    from assistant.llm import OpenAIModel

    model = OpenAIModel(options.model)
    todo = [c for c in questions() + borrower_cases() if options.only in (None, c["kind"])]
    results = []
    with ThreadPoolExecutor(4) as pool:
        for r in pool.map(lambda case: evaluate(case, model, options.repeat), todo):
            results.append(r)
            print("ok   " if r["problem"] is None else "WRONG", " ".join(r["question"].split())[:110], "" if r["problem"] is None else f"\n        {r['problem']}  Answer: {r['answer']}")
    report = summarize(results, options.model, options.repeat)
    print(f"\n{report['correct']} of {report['total']} correct with {report['model']}")
    for kind, group in report["groups"].items():
        print(f"  {kind}: {group['correct']} of {group['total']}")
    cost = f"${report['cost']:.4f}" if options.model in PRICES else "unknown, counted as the most expensive model"
    print(f"Cost: {cost}. Spent this month: ${budget.spent():.4f}. Median time: {report['median_seconds']} s. Slowest: {report['slowest_seconds']} s.")

    if options.only is None:
        text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
        (FOLDER / "results").mkdir(exist_ok=True)
        (FOLDER / "results" / f"{report['date']}-{report['time']}-{options.model}.json").write_text(text, encoding="utf-8")
        if options.model == MODEL:
            (FOLDER / "results" / "latest.json").write_text(text, encoding="utf-8")
    db.close()


if __name__ == "__main__":
    main()
