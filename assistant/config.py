import os
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).parent.parent
DATABASE_URL = os.environ.get("DATABASE_URL", "")
READER_DATABASE_URL = os.environ.get("READER_DATABASE_URL", "")

OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
MODEL = os.environ.get("MODEL", "gpt-6-luna")
REASONING = os.environ.get("REASONING", "low")
EMBEDDING_MODEL = "text-embedding-3-small"

# Dollars per million tokens: input, cached input and output.
PRICES = {
    "gpt-6-luna": (0.10, 0.01, 0.50),
    "gpt-6.1-terra": (1.00, 0.05, 5.00),
}
EMBEDDING_PRICE = 0.02
MONTHLY_BUDGET = float(os.environ.get("MONTHLY_BUDGET", "2"))

# The data ends on this day, and every rule uses it as today.
TODAY = date(2026, 12, 1)

# Change it when the prompt, the tools or the data change: saved answers stop being used.
VERSION = "5"

MAX_QUESTION_LENGTH = 300
QUESTIONS_PER_DAY = 100
QUESTIONS_PER_VISITOR = 15
MCP_CALLS_PER_DAY = 500
PUBLIC_URL = os.environ.get("RENDER_EXTERNAL_URL", "http://127.0.0.1:8000")
