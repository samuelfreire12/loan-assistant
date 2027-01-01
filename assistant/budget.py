from assistant.config import MONTHLY_BUDGET
from assistant.db import owner

MONTH = "date_trunc('month', now() AT TIME ZONE 'utc')::date"


class BudgetReached(Exception):
    pass


def spent() -> float:
    with owner().connection() as conn:
        row = conn.execute(f"SELECT cost FROM app.spending WHERE month = {MONTH}").fetchone()
    return float(row[0]) if row else 0.0


def check() -> None:
    if spent() >= MONTHLY_BUDGET:
        raise BudgetReached(f"The monthly budget of ${MONTHLY_BUDGET:.2f} is used up.")


def add(cost: float) -> None:
    with owner().connection() as conn:
        conn.execute(
            f"""INSERT INTO app.spending VALUES ({MONTH}, %s)
                ON CONFLICT (month) DO UPDATE SET cost = app.spending.cost + excluded.cost""", (cost,))
