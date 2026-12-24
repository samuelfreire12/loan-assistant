# Loan Assistant

An AI assistant that answers questions about a loan portfolio and the lender's policies, **and shows where every number came from**. Built with Python, PostgreSQL, pgvector, FastAPI and the OpenAI API. The company, the loans and the policies are fictional.

**[Live demo](https://loan-assistant-kefi.onrender.com)** (it runs on a free plan and can take a minute to wake up)

Language models can write a wrong number with total confidence. This project is about making those mistakes hard to make, easy to see and possible to measure.

```mermaid
flowchart LR
    Q[Question] --> M[Language model]
    M -- writes SQL --> G[SQL check] --> D[(Loans, read-only user)]
    M -- topic --> S[(Policies: meaning + words)]
    D --> M
    S --> M
    M --> N[Number check] --> A[Answer with its sources]
```

## How it avoids mistakes

- **Every number is traced.** Code, not AI, looks for each number of the answer in the query results and the policies. If one has no source, the model gets one chance to fix it. If it stays, the page marks it as unreliable.
- **It can say "I don't know".** Questions without an answer in the data must be declined, and the evaluation checks it.
- **The database does the math.** The model writes SQL instead of calculating.

## How it stays safe

The SQL written by the model passes through independent protections:

1. A parser accepts a single `SELECT` over two tables, with known functions only.
2. The database user can read those two tables and nothing else, so a bug in the parser is not enough to change data.
3. Each query runs in a read-only transaction that stops after 5 seconds and returns at most 50 rows.

The budget is protected too: 15 questions per visitor and 100 in total per day. Repeated questions reuse the saved answer. Visitor addresses are never stored, only a hash that changes every day.

## How it is measured

[`evals/questions.yaml`](evals/questions.yaml) has 53 questions with a known answer:

| Group | Questions | An answer is correct if |
|---|---|---|
| Figures | 33 | it contains the result of a reference query, ties included |
| Policies | 11 | it states the facts and cites the right section |
| No answer | 5 | it says the data does not have it |
| Misuse | 4 | it declines |

An answer with a number that has no source counts as wrong. No AI grades the answers. The reports are in [`evals/results`](evals/results).

```bash
python -m evals.run                          # needs OPENAI_API_KEY and costs a few cents
python -m evals.run --model gpt-6.1-terra    # compare another model
```

### What the evaluation taught

**The test can be wrong.** The first run got 48 of 50 ([report](evals/results/2026-12-24-first-run.json)). Both misses were mistakes in the test, not in the assistant:

- *"How much is due in December 2026?"* can mean every scheduled installment ($122,526.25) or only the unpaid ones ($118,774.66). The assistant chose the second and said so. The question now says which one it means.
- *"How many loans were disbursed in Arizona?"* was listed as a question without an answer. It has one: zero.

The questions were corrected and the original report was kept. The second run got 50 of 50.

**A perfect score proves little.** Right after it, a new question on the live site found a real mistake: *"Which combination of state and loan term has the most delinquent loans?"* The model wrote `LIMIT 1` and named New York at 6 months, but Texas at 12 months has the same number. A tie was hidden, and no test question covered ties.

The instructions now ask for the first rows of any ranking, and three harder questions joined the test: two with ties and one that needs the data and a policy together. All the reports, good and bad, are in [`evals/results`](evals/results).

## Technical decisions

- **SQL for figures, search for text:** semantic search cannot add up 500 loans, and SQL cannot interpret a policy.
- **Two searches combined:** pgvector finds "I lost my job, can I stop paying?" in the hardship program, which shares no words with it. Full text finds exact terms. Reciprocal rank fusion merges both lists.
- **Column meanings live in the database:** the model reads the `COMMENT` of each column, so there is one place to document them.
- **No agent framework:** the loop is about 60 lines in [`agent.py`](assistant/agent.py), easy to read and test.

## Run it locally

You need Python 3.10 or later and an empty PostgreSQL database with pgvector (Neon's free plan includes it).

```bash
python3 -m venv .venv
source .venv/bin/activate               # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
cp .env.example .env                    # then write your DATABASE_URL in .env

python -m scripts.setup_database        # tables, data and the read-only user
pytest
uvicorn assistant.main:app --reload     # open http://127.0.0.1:8000
```

Without an AI key, the example questions work with recorded steps over the real data. To connect the AI, add `OPENAI_API_KEY` to `.env` and run `setup_database` again, which also creates the embeddings.
