"""Keep tests hermetic: accounts DB and secret key live in a temp dir, never in the real data folder."""
import os, pathlib, tempfile
_t = pathlib.Path(tempfile.mkdtemp(prefix="jobagent-test-"))
os.environ["JOBAGENT_SECRET_FILE"] = str(_t / "secret_key")
os.environ["JOBAGENT_USERS_DB"] = str(_t / "users.db")

import pytest

@pytest.fixture(autouse=True)
def _isolated_accounts(tmp_path, monkeypatch):
    monkeypatch.setenv("JOBAGENT_USERS_DB", str(tmp_path / "acct" / "users.db"))
