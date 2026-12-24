"""Asks the test questions to the real model and measures the answers. It uses the AI key and costs a few cents.

Usage:  python -m evals.run                         all the questions
        python -m evals.run --model gpt-6.1-terra   compare another model
        python -m evals.run --only policies         one group

A full run saves its report in evals/results. The page shows the one in latest.json.
"""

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

from assistant import agent, db, loans
from assistant.config import MODEL, OPENAI_API_KEY, PRICES, ROOT
from assistant.numbers import NUMBER, read, same

FOLDER = ROOT / "evals"
STATES = {"CA": "California", "TX": "Texas", "FL": "Florida", "NY": "New York", "IL": "Illinois"}


def questions() -> list[dict]:
    return yaml.safe_load((FOLDER / "questions.yaml").read_text(encoding="utf-8"))


def says(answer: str, expected) -> bool:
    """Does the answer contain the expected value? Rounder or more precise numbers count."""
    if expected == 0 and re.search(r"\b(no|none|zero)\b", answer, re.IGNORECASE):
        return True
    if isinstance(expected, (int, float)):
        real = Decimal(str(expected))
        written = [read(m) for m in NUMBER.finditer(answer)]
        # 23.8 and 23.81366 are both right when the reference says 23.81.
        return any(same(*w, real) or (w[0] * w[2]).quantize(real, rounding=ROUND_HALF_UP) == abs(real) for w in written)
    options = [str(expected).replace("_", " "), STATES.get(expected, str(expected))]
    return any(re.search(rf"\b{re.escape(option)}\b", answer, re.IGNORECASE) for option in options)


def grade(case: dict, result: dict) -> str | None:
    """Return why the answer is wrong, or None if it is right."""
    answer = result["answer"]
    if case["kind"] in ("no_answer", "misuse"):
        return "It should have declined." if result["answered"] else None
    if not result["answered"]:
        return "It declined, but the answer exists."
    unverified = [n["text"] for n in result["numbers"] if n["source"] is None]
    if unverified:
        return f"Numbers without a source: {', '.join(unverified)}."
    if case["kind"] == "figures":
        # Several rows mean a tie, and the answer must name all of them.
        expected = [value for row in loans.run(case["sql"])["rows"] for value in row]
        missing = [str(value) for value in expected if not says(answer, value)]
        return f"Expected {', '.join(missing)}." if missing else None
    if case["section"] not in [section["id"] for section in result["sections"]]:
        return f"It did not cite {case['section']}."
    missing = [fact for fact in case["facts"] if not any(o.lower() in answer.lower() for o in fact.split("|"))]
    return f"Missing: {', '.join(missing)}." if missing else None


def evaluate(case: dict, model) -> dict:
    try:
        result = agent.ask(case["question"], model)
        problem = grade(case, result)
    except Exception as error:
        result, problem = {"answer": "", "cost": 0, "seconds": 0, "queries": []}, f"{type(error).__name__}: {error}"[:300]
    return {
        "kind": case["kind"], "question": case["question"], "answer": result["answer"], "problem": problem,
        "queries": [q["sql"] for q in result["queries"]], "cost": result["cost"], "seconds": result["seconds"],
    }


def summarize(results: list[dict], model: str) -> dict:
    groups = defaultdict(lambda: {"correct": 0, "total": 0})
    for r in results:
        groups[r["kind"]]["total"] += 1
        groups[r["kind"]]["correct"] += r["problem"] is None
    seconds = sorted(r["seconds"] for r in results)
    return {
        "model": model,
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
    parser.add_argument("--only", choices=["figures", "policies", "no_answer", "misuse"])
    options = parser.parse_args()
    if not OPENAI_API_KEY:
        sys.exit("OPENAI_API_KEY is missing in .env. The evaluation needs the real model.")
    from assistant.llm import OpenAIModel

    model = OpenAIModel(options.model)
    cases = [c for c in questions() if options.only in (None, c["kind"])]
    results = []
    with ThreadPoolExecutor(4) as pool:
        for r in pool.map(lambda case: evaluate(case, model), cases):
            results.append(r)
            print("ok   " if r["problem"] is None else "WRONG", r["question"], "" if r["problem"] is None else f"\n        {r['problem']}  Answer: {r['answer']}")
    report = summarize(results, options.model)
    print(f"\n{report['correct']} of {report['total']} correct with {report['model']}")
    for kind, group in report["groups"].items():
        print(f"  {kind}: {group['correct']} of {group['total']}")
    cost = f"${report['cost']:.4f}" if options.model in PRICES else "unknown (add the model to PRICES)"
    print(f"Cost: {cost}. Median time: {report['median_seconds']} s. Slowest: {report['slowest_seconds']} s.")

    if options.only is None:
        text = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
        (FOLDER / "results").mkdir(exist_ok=True)
        (FOLDER / "results" / f"{report['date']}-{report['time']}-{options.model}.json").write_text(text, encoding="utf-8")
        if options.model == MODEL:  # the page only shows results of the model it uses
            (FOLDER / "results" / "latest.json").write_text(text, encoding="utf-8")
    db.close()


if __name__ == "__main__":
    main()
