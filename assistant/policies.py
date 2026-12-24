"""Finds the policy sections that can answer a question.

Two searches are combined: by meaning (pgvector) and by words (PostgreSQL full text).
Meaning finds "can I skip a payment?"; words find exact terms such as "charge-off".
"""

import re

from assistant.config import ROOT
from assistant.db import owner

RESULTS = 4


def read_sections() -> list[dict]:
    """Split each policy file into sections, one per heading."""
    sections = []
    for path in sorted((ROOT / "policies").glob("*.md")):
        head, *parts = re.split(r"^## ", path.read_text(encoding="utf-8"), flags=re.MULTILINE)
        document = head.strip().removeprefix("# ")
        for part in parts:
            heading, content = part.split("\n", 1)
            slug = re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")
            sections.append({
                "id": f"{path.stem}#{slug}", "title": f"{document}: {heading.strip()}", "content": content.strip(),
            })
    return sections


def save_sections(embed=None) -> int:
    """Store the sections, with their embeddings when a model is available."""
    sections = read_sections()
    vectors = embed([f"{s['title']}\n{s['content']}" for s in sections]) if embed else [None] * len(sections)
    with owner().connection() as conn, conn.cursor() as cur:
        cur.execute("TRUNCATE app.policy_sections")
        cur.executemany(
            "INSERT INTO app.policy_sections (id, title, content, embedding) VALUES (%s, %s, %s, %s::vector)",
            [(s["id"], s["title"], s["content"], str(v) if v else None) for s, v in zip(sections, vectors)],
        )
    return len(sections)


SEARCH = """
    WITH by_meaning AS (
        SELECT id, row_number() OVER (ORDER BY embedding <=> %(vector)s::vector) AS place
        FROM app.policy_sections
        WHERE embedding IS NOT NULL AND %(vector)s::vector IS NOT NULL
        ORDER BY place
        LIMIT 10
    ),
    question AS (
        -- Any word can match; the ranking rewards sections that match more of them.
        SELECT replace(plainto_tsquery('english', %(text)s)::text, '&', '|')::tsquery AS words
    ),
    by_words AS (
        SELECT id, row_number() OVER (ORDER BY ts_rank(s.words, question.words) DESC, id) AS place
        FROM app.policy_sections s, question
        WHERE s.words @@ question.words
        ORDER BY place
        LIMIT 10
    )
    -- Reciprocal rank fusion: a section that is near the top of both lists wins.
    SELECT s.id, s.title, s.content
    FROM (SELECT * FROM by_meaning UNION ALL SELECT * FROM by_words) found
    JOIN app.policy_sections s USING (id)
    GROUP BY s.id
    ORDER BY sum(1.0 / (60 + found.place)) DESC, s.id
    LIMIT %(limit)s
"""


def search(text: str, embed=None) -> list[dict]:
    vector = str(embed([text])[0]) if embed else None
    with owner().connection() as conn:
        rows = conn.execute(SEARCH, {"text": text, "vector": vector, "limit": RESULTS}).fetchall()
    return [{"id": id_, "title": title, "content": content} for id_, title, content in rows]
