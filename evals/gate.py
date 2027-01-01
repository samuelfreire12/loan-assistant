"""Fails if the last evaluation is worse than allowed, or if it measured a different version of the assistant.

It reads the saved report, so it is free and does not need an AI key."""

import hashlib
import json
import sys

import yaml

from assistant import agent, cases
from assistant.config import MODEL, REASONING, ROOT

FOLDER = ROOT / "evals"


def fingerprint() -> str:
    """Changes when something that can change the answers does."""
    parts = [MODEL, REASONING, agent.INSTRUCTIONS, cases.INSTRUCTIONS, json.dumps([agent.TOOLS, cases.TOOLS], sort_keys=True)]
    files = [ROOT / "assistant" / "rules.py", FOLDER / "questions.yaml", FOLDER / "cases.yaml", *sorted((ROOT / "policies").glob("*.md")),
             ROOT / "data" / "requests.csv", ROOT / "data" / "events.csv"]
    parts += [path.read_text(encoding="utf-8").replace("\r\n", "\n") for path in files]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def problems(report: dict, limits: dict, expected: str) -> list[str]:
    found = []
    if report.get("fingerprint") != expected:
        found.append("The assistant changed after the last evaluation. Run python -m evals.run and commit the report.")
    for group, minimum in limits["minimum"].items():
        score = report if group == "all" else report["groups"].get(group, {"correct": 0, "total": 0})
        rate = score["correct"] / score["total"] if score["total"] else 0
        if rate < minimum:
            found.append(f"{group}: {score['correct']} of {score['total']} correct, and the minimum is {minimum:.0%}.")
    for name, maximum in limits["maximum"].items():
        if report[name] > maximum:
            found.append(f"{name} is {report[name]}, and the maximum is {maximum}.")
    return found


def main():
    report = json.loads((FOLDER / "results" / "latest.json").read_text(encoding="utf-8"))
    limits = yaml.safe_load((FOLDER / "gate.yaml").read_text(encoding="utf-8"))
    found = problems(report, limits, fingerprint())
    print(f"{report['correct']} of {report['total']} correct with {report['model']} on {report['date']}.")
    if found:
        sys.exit("\n".join(["This version cannot be published:", *(f"- {problem}" for problem in found)]))
    print("The evaluation passes and matches this version.")


if __name__ == "__main__":
    main()
