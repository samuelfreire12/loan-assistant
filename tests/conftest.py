import pytest
from psycopg.conninfo import conninfo_to_dict

from assistant.config import DATABASE_URL

# The tests delete saved answers and embeddings, so they never run on the database of the live demo.
if conninfo_to_dict(DATABASE_URL).get("host") not in ("localhost", "127.0.0.1"):
    pytest.exit("The tests need a local database. Point DATABASE_URL to one, or let GitHub Actions run them.", returncode=2)
