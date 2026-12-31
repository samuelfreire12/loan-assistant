import re
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal

NUMBER = re.compile(r"(?<![\w.])\$?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?:\s*(million|thousand|k|m)\b)?", re.IGNORECASE)
KNOWN_DATE = re.compile(r"December 1(?:st)?,? 2026|Dec\.? 1,? 2026|2026-12-01", re.IGNORECASE)
SCALES = {"million": 10**6, "m": 10**6, "thousand": 10**3, "k": 10**3}


def read(match: re.Match) -> tuple[Decimal, int, int]:
    whole, decimals, scale = match.groups()
    decimals = decimals or ""
    return Decimal(whole.replace(",", "") + decimals), max(len(decimals) - 1, 0), SCALES.get((scale or "").lower(), 1)


def same(written: Decimal, decimals: int, scale: int, real: Decimal) -> bool:
    step = Decimal(1).scaleb(-decimals)
    options = [abs(real) / scale]
    if scale == 1 and 0 < abs(real) < 1:
        options.append(abs(real) * 100)
    return any(
        value.quantize(step, rounding=mode) == written
        for value in options for mode in (ROUND_HALF_UP, ROUND_HALF_EVEN)
    )


def values_in(text: str) -> list[Decimal]:
    return [value * scale for value, _, scale in (read(m) for m in NUMBER.finditer(text))]


def trace(answer: str, question: str, queries: list[dict], sections: list[dict]) -> list[dict]:
    traced = []
    text = KNOWN_DATE.sub(lambda m: " " * len(m.group(0)), answer)
    for match in NUMBER.finditer(text):
        written = read(match)
        traced.append({
            "start": match.start(), "end": match.end(), "text": match.group(0),
            "source": _find(written, question, queries, sections),
        })
    return traced


def _find(written, question, queries, sections) -> dict | None:
    for q in reversed(range(len(queries))):
        for r, row in enumerate(queries[q].get("rows", [])):
            for c, cell in enumerate(row):
                if isinstance(cell, bool) or cell is None:
                    continue
                numbers = [Decimal(str(cell))] if isinstance(cell, (int, float)) else values_in(str(cell).replace("-", " "))
                if any(same(*written, number) for number in numbers):
                    return {"query": q, "row": r, "column": c}
    for section in sections:
        if any(same(*written, number) for number in values_in(section["content"])):
            return {"section": section["id"]}
    if any(same(*written, number) for number in values_in(question)):
        return {"question": True}
    return None
