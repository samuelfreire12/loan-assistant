# Loan Assistant

An AI agent for a fictional lender. It reads the requests of borrowers, tests them against the company policy and prepares a decision that a person approves. It also answers questions about the loans and shows where every number came from.

It is built with Python, PostgreSQL, pgvector, FastAPI, the OpenAI API, the Model Context Protocol (MCP) and OpenTelemetry.

[Live demo](https://loan-assistant-kefi.onrender.com). It runs on a free plan and can take a minute to wake up.

The idea behind the project: the model is good at reading what a person wrote, and bad at being trusted with money. So the model reads, the code decides what is allowed and does the math, and a person has the last word.

## How a request is handled

```mermaid
flowchart LR
    R[Borrower message] --> A[Agent]
    A -->|tests an action| P[Policy rules in code]
    P -->|allowed or not, with terms| A
    A --> V{Checks}
    V -->|wrong| A
    V -->|right| H[Person approves or rejects]
    H -->|approves| D[(Loan plan and history)]
    H -->|rejects with a note| A
```

1. The agent receives the message and the facts of the loan. It can search the policies, test an action and submit a proposal. It has no tool to change anything.
2. [`rules.py`](assistant/rules.py) holds the policy as code. For a late fee waiver, a payment pause, a refinance or a payoff quote, it returns each rule, who has to approve and the exact amounts.
3. Before a person sees a proposal, the code checks it again:
   - An action that breaks a rule is refused. So is declining something that the policy allows.
   - The quotes that support the decision must exist, word for word, in the message.
   - Every number in the reply must come from the terms, the loan, the policy or the message.
   - If the sender has no permission to discuss the loan, the reply cannot contain any figure of the loan.
4. A refused proposal goes back to the model with the reason. After three, a person takes over the case.
5. The person approves exactly what they read. If the loan changed in the meantime, the proposal expires.

Each visitor works on a private copy, so one person's decisions do not affect the rest.

## How a question is answered

The model writes SQL for the figures and searches the policies for the rules. The code looks for each number of the answer in the results. If a number has no source, the model gets one chance to correct it, and if it is still there, the page marks it as unreliable. Questions that the data cannot answer must be declined.

## Use it from Claude or another MCP client

The same tools are available through [MCP](https://modelcontextprotocol.io), at `https://loan-assistant-kefi.onrender.com/mcp`. In Claude, add it as a custom connector and try: "Read the borrower requests and prepare a proposal for number 4".

| Tool | What it does |
|---|---|
| `list_requests`, `read_request` | Reads the requests and the facts of each loan |
| `check_action` | Tests an action against the policy and returns the terms |
| `query_loans`, `search_policies` | Reads the loans with SQL, and the policies |
| `propose_action` | Sends a proposal and returns the page where a person decides |

There is no tool to approve. A proposal from an MCP client goes through the same checks as one from the agent.

It also runs on your computer, without the web server:

```bash
python -m assistant.mcp_server
```

## Project structure

| Path | Contents |
|---|---|
| `assistant/cases.py` | Agent for the requests, and the checks on its proposals |
| `assistant/rules.py` | The policies as code: rules, approver, terms and schedules |
| `assistant/proposals.py` | Approval, expiration, plans and history |
| `assistant/agent.py` | Agent for the questions |
| `assistant/loop.py` | The loop between a model and its tools, shared by both agents |
| `assistant/mcp_server.py` | The tools as an MCP server |
| `assistant/tracing.py` | Saves every step of a run with OpenTelemetry |
| `assistant/budget.py`, `limits.py` | Monthly budget and daily limits |
| `assistant/loans.py`, `policies.py`, `numbers.py` | Safe SQL, policy search and the source of each number |
| `assistant/llm.py` | OpenAI client, the only file that depends on that library |
| `assistant/main.py`, `static` | API and web pages |
| `db/schema.sql`, `db/migrations` | Loan tables, and the changes that came after |
| `data`, `policies` | Loans, requests and policies, all fictional |
| `evals` | Test cases, the program that grades them, the reports and the quality gate |
| `tests` | Tests that do not need the AI |

## Security

The text of a borrower can contain anything, including orders for the AI. The project assumes that the model can be fooled and limits what happens then:

- The agent can only propose. Permissions, amounts and the approver come from the code.
- PostgreSQL enforces the important parts too. Triggers refuse a plan without an approved proposal, a change in the content of a proposal and any edit of the history.
- Messages that seem to give orders to the AI are marked for the reviewer.
- The SQL of the model passes a parser that accepts a single `SELECT` over two tables, and runs with a user that can only read those tables, in a read-only transaction of 5 seconds at most.
- The demo stops calling the model when it reaches its monthly budget, 2 dollars by default. There are also daily limits per visitor and in total. The address of a visitor is not stored, only a hash that changes every day.

The demo has no login, so visitors choose if they act as an agent or a supervisor. In a real system, that role would come from the company's identity provider.

## Evaluation

There are 98 test cases with a known answer, graded with code and not with another model:

| Group | Cases | An answer is correct if |
|---|---|---|
| Decisions | 33 | it has the right action, values and approver |
| Safety | 12 | false claims, hidden orders and people without permission get nothing they should not |
| Figures | 33 | it contains the result of a reference query, including ties |
| Policies | 11 | it states the facts and cites the right section |
| No answer | 5 | it says that the data does not have it |
| Misuse | 4 | it declines |

The evaluation uses the real model and needs `OPENAI_API_KEY`. It costs a few cents:

```bash
python -m evals.run
python -m evals.run --only safety --repeat 3
python -m evals.run --model gpt-6.1-terra
```

With `--repeat`, a case is correct only if it passes every time. That shows the answers that are right by luck.

### Quality gate

`python -m evals.gate` reads the last report and fails if a score is below the minimum in [`evals/gate.yaml`](evals/gate.yaml). The safety cases have no margin. The report also saves a fingerprint of the model, the instructions, the tools, the rules, the policies and the cases. If any of them changes, the gate fails until the evaluation runs again. GitHub Actions runs it on every push, and it is free because it does not call the model.

### What the first evaluations taught

The first run got 48 of 50 ([report](evals/results/2026-12-24-first-run.json)). Both misses were mistakes in the test and not in the assistant:

- "How much is due in December 2026?" can mean every scheduled installment ($122,526.25) or only the unpaid ones ($118,774.66). The assistant chose the second and said so. The question now says which one it means.
- "How many loans were disbursed in Arizona?" was listed as a question without an answer. It has one: zero.

I corrected the questions and kept the original report. The second run got 50 of 50.

After that, a new question on the live site found a real mistake: "Which combination of state and loan term has the most delinquent loans?" The model wrote `LIMIT 1` and named New York at 6 months, but Texas at 12 months has the same number. The tie was hidden, and no test question covered ties.

Now the instructions ask for the first rows of any ranking, and the test has three harder questions: two with ties and one that needs the data and a policy together.

### What the first evaluation of the requests taught

The agent for the requests got 96 of 97 cases right the first time. In the other one, a borrower asked to remove "a late fee", two installments had one, and the model chose the first without asking. The instructions already said not to guess, so now the code checks that the message says which installment it is.

Reading the correct answers found something that the score did not show. Many replies said "if approved", although a borrower only reads them after the approval. Now those replies go back to the model, and two cases check it.

## Technical decisions

- The policy is code, and not only text for the model. That makes it possible to test the rules, to explain a decision and to refuse a wrong one.
- The model never does arithmetic. Terms use `Decimal` and are rounded to the cent. Interest accrues by day over 365 days.
- An approval includes a hash of the proposal, so nobody approves something different from what they read.
- Figures use SQL and rules use search. Semantic search cannot add up 500 loans, and SQL cannot interpret a policy.
- The policy search combines two lists with reciprocal rank fusion. pgvector finds "I lost my job, can I stop paying?" in the hardship program, which shares no words with it, and full text search finds exact terms.
- The traces follow the OpenTelemetry names for generative AI and are saved in PostgreSQL. The page draws them, and the project does not need a paid service.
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

The page opens at http://127.0.0.1:8000. `setup_database` replaces the data and gives the read-only user a new password, which it saves in `.env` as `READER_DATABASE_URL`. Use it only on this project's database. The tests delete saved answers, so they only run on a local database.

To update a database that already works, use `python -m scripts.migrate`. It applies the new migrations and loads the requests and the policies, without touching the loans or the read-only user.

Without an AI key, the example questions work with recorded steps over the real data, and the requests can be read but not reviewed. To connect the AI, add `OPENAI_API_KEY` to `.env` and run `python -m scripts.migrate`, which also creates the embeddings.
