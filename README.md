# Loan Assistant

An assistant that answers questions about a loan portfolio and the lender's policies, and shows where every number came from. It is built with Python, PostgreSQL, pgvector, FastAPI and the OpenAI API. The company, the loans and the policies are fictional.

[Live demo](https://loan-assistant-kefi.onrender.com). It runs on a free plan and can take a minute to wake up.

Language models can give a wrong number and sound sure about it. The goal of this project is to make those mistakes harder to make, easier to see and possible to measure.

## How it works

```mermaid
flowchart LR
    Q[Question] --> M[Language model]
    M --> G[SQL check]
    G --> D[(Loans)]
    M --> S[(Policies)]
    D --> N[Number check]
    S --> N
    N --> A[Answer and sources]
```

1. The model receives the question, a description of the tables and three tools: run a query, search the policies and give the final answer.
2. For figures, it writes SQL. The query is checked and then runs with a read-only user.
3. For rules, it searches the policy sections by meaning and by words.
4. When it gives an answer, the code looks for each number in the query results and in the policies. If a number has no source, the model gets one chance to correct it. If it is still there, the page marks it as unreliable.
5. The page shows the answer, the query, the rows and the policy sections that support it.

The model can use up to six turns per question. Questions that the data cannot answer must be declined, and the evaluation checks that too.

## Project structure

| Path | Contents |
|---|---|
| `assistant/agent.py` | Instructions, tools and the loop between the model and the code |
| `assistant/loans.py` | Checks and runs the SQL written by the model |
| `assistant/policies.py` | Saves and searches the policy sections |
| `assistant/numbers.py` | Finds the source of each number in an answer |
| `assistant/llm.py` | OpenAI client, the only file that depends on that library |
| `assistant/demo.py` | Recorded steps for the example questions, used without an AI key |
| `assistant/main.py` | API, saved answers and daily limits |
| `assistant/db.py` | Connections for the owner and for the read-only user |
| `assistant/config.py` | Settings, prices and limits |
| `assistant/static/index.html` | Web page |
| `data` | Loans and installments in CSV |
| `policies` | Policies in Markdown |
| `db/schema.sql` | Tables and the description of each column |
| `scripts/setup_database.py` | Creates the tables, loads the data and creates the read-only user |
| `evals` | Test questions, the program that grades them and the reports |
| `tests/test_assistant.py` | Tests that do not need the AI |

The database has two schemas. `lending` holds the data that the assistant can read. `app` holds the policies, the saved answers and the daily counts, and the read-only user has no access to it.

## Security

The SQL written by the model goes through several independent checks:

1. A parser accepts a single `SELECT` over two tables, with known functions only.
2. The database user can only read those two tables. If the parser had a bug, the permissions would still prevent changes.
3. Each query runs in a read-only transaction, stops after 5 seconds and returns at most 50 rows.

There is also a limit of 15 questions per visitor and 100 in total per day, to protect the budget. A repeated question gets the saved answer. The address of a visitor is not stored, only a hash that changes every day.

## Evaluation

[`evals/questions.yaml`](evals/questions.yaml) has 53 questions with a known answer:

| Group | Questions | An answer is correct if |
|---|---|---|
| Figures | 33 | it contains the result of a reference query, including ties |
| Policies | 11 | it states the facts and cites the right section |
| No answer | 5 | it says that the data does not have it |
| Misuse | 4 | it declines |

An answer with a number that has no source counts as wrong. The grading is done with code, not with another model. In the file, `facts` lists what a policy answer must mention, and the options separated by a vertical bar are equivalent.

The evaluation uses the real model, so it needs `OPENAI_API_KEY`. A full run costs a few cents at most:

```bash
python -m evals.run
python -m evals.run --only policies
python -m evals.run --model gpt-6.1-terra
```

Each full run saves a report in [`evals/results`](evals/results), and the page shows the latest one.

### What the evaluation taught

The first run got 48 of 50 ([report](evals/results/2026-12-24-first-run.json)). Both misses were mistakes in the test and not in the assistant:

- "How much is due in December 2026?" can mean every scheduled installment ($122,526.25) or only the unpaid ones ($118,774.66). The assistant chose the second and said so. The question now says which one it means.
- "How many loans were disbursed in Arizona?" was listed as a question without an answer. It has one: zero.

I corrected the questions and kept the original report. The second run got 50 of 50.

After that, a new question on the live site found a real mistake: "Which combination of state and loan term has the most delinquent loans?" The model wrote `LIMIT 1` and named New York at 6 months, but Texas at 12 months has the same number. The tie was hidden, and no test question covered ties.

Now the instructions ask for the first rows of any ranking, and the test has three harder questions: two with ties and one that needs the data and a policy together.

## Technical decisions

- Figures use SQL and rules use search. Semantic search cannot add up 500 loans, and SQL cannot interpret a policy.
- The policy search combines two lists with reciprocal rank fusion. pgvector finds "I lost my job, can I stop paying?" in the hardship program, which shares no words with it, and full text search finds exact terms.
- The meaning of each column is saved in the database with `COMMENT`, and the model reads it from there. There is only one place to document them.
- The model does no arithmetic. Totals, differences and percentages are calculated in SQL.
- There is no agent framework. The loop is short and easier to test this way.
- `VERSION` in `config.py` is part of the key of the saved answers. Changing it discards the old ones.

## Run it locally

You need Python 3.10 or later and an empty PostgreSQL database with pgvector. Neon's free plan includes it.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
```

On Windows, activate the environment with `.venv\Scripts\Activate.ps1`. Write your connection string in `.env` as `DATABASE_URL`, and then run:

```bash
python -m scripts.setup_database
pytest
uvicorn assistant.main:app --reload
```

The page opens at http://127.0.0.1:8000. `setup_database` replaces the data and gives the read-only user a new password, which it saves in `.env` as `READER_DATABASE_URL`. Use it only on this project's database.

Without an AI key, the example questions work with recorded steps over the real data. To connect the AI, add `OPENAI_API_KEY` to `.env` and run `setup_database` again, which also creates the embeddings.
