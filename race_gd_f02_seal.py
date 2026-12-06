"""glassdraw-02 · 并发双请求对打盖章（race 夹具）。

用法：
    python3 race_gd_f02_seal.py            # 用临时库跑本地夹具
    GLASSDRAW_DB=/tmp/x.db python3 race_gd_f02_seal.py

两个请求同一时刻打同一批次、同一支样管：只准一笔落正式章册，另一笔被拒；
章册与影子匣不得同时算已盖。
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def main() -> int:
    db_path = os.environ.get("GLASSDRAW_DB") or tempfile.mktemp(suffix="-race-gd-f02.db")
    os.environ["GLASSDRAW_DB"] = db_path

    from backend.db.connection import fetch_all, get_connection, init_database

    init_database(force_seed=True)

    from fastapi.testclient import TestClient

    from backend.main import app

    client = TestClient(app)
    token = client.post(
        "/api/v1/auth/login", json={"username": "op01", "password": "op01"}
    ).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    payload = {"stress_mpa": 68.5, "sample_gauge_id": 3, "wall_mm": 1.31}

    barrier = threading.Barrier(2)
    codes: list[int] = []

    def fire() -> None:
        barrier.wait(timeout=5)
        response = client.post("/api/v1/shipping/lots/2/stamp", headers=headers, json=payload)
        codes.append(response.status_code)

    threads = [threading.Thread(target=fire) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    ledger = fetch_all(
        get_connection(), "SELECT * FROM stamp_ledger WHERE lot_id = 2 AND voided = 0"
    )
    shadow = fetch_all(get_connection(), "SELECT * FROM stamp_shadow WHERE lot_id = 2")

    ok = codes.count(200) == 1 and len(ledger) == 1 and not shadow
    print(f"status_codes={codes}")
    print(f"active_ledger_rows={len(ledger)} shadow_rows={len(shadow)}")
    if ok:
        print("PASS：并发双请求只有一笔盖章生效")
        return 0
    print("FAIL：两笔都变成已盖，或章册/影子匣同时算已盖")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
