from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TEST_DB = ROOT / "data" / "test_glassdraw.db"

# Must be set before any backend module is imported: backend.config reads it
# once at import time.
os.environ["GLASSDRAW_DB"] = str(TEST_DB)


def _remove_db() -> None:
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(TEST_DB) + suffix)
        if path.exists():
            path.unlink()


@pytest.fixture(autouse=True)
def fresh_db() -> None:
    """Give every test the known glassdraw-02 fixture state.

    The fixture keeps sample tube W-17 ``sample_returned = 0`` (its wall
    thickness source is empty) while LOT-TRIAL-0002 is already stamped.  That
    is the stuck-sample fixture the seal gate must refuse.
    """
    _remove_db()
    from backend.db.connection import init_database
    from backend.identity import auth

    auth._SESSIONS.clear()
    init_database(force_seed=True)
    yield


def login(client, username: str = "op01", password: str = "op01") -> str:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["token"]


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
