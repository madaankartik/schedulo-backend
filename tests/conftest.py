import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Tests always run against their own throwaway database, never a real one.
_database = Path(tempfile.mkdtemp(prefix="schedulo-tests-")) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_database}"
os.environ.setdefault("SCHEDULO_POLISH_SECONDS", "2")
