"""glassdraw-02 · 争用失败测：盖章席与联检席各提交一次，两笔都变成已盖。

同一端口（同一批次、同一支样管）只准一次盖章生效；并发双请求必有一笔
被拒，章册只留一行，章册与影子匣不得同时算已盖。
"""

from __future__ import annotations

import threading

from fastapi.testclient import TestClient

from backend.db.connection import fetch_all, get_connection
from backend.main import app

from tests.conftest import auth_header, login


def _rows(sql: str, params: tuple = ()) -> list[dict]:
    conn = get_connection()
    try:
        return fetch_all(conn, sql, params)
    finally:
        conn.close()


def _stamp_concurrently() -> list[int]:
    client = TestClient(app)
    headers = auth_header(login(client))
    barrier = threading.Barrier(2)
    codes: list[int] = []

    def fire() -> None:
        try:
            barrier.wait(timeout=5)
            r = client.post(
                "/api/v1/shipping/lots/2/stamp",
                headers=headers,
                json={"stress_mpa": 68.5, "sample_gauge_id": 3, "wall_mm": 1.31},
            )
            codes.append(r.status_code)
        except Exception:  # noqa: BLE001
            codes.append(0)

    threads = [threading.Thread(target=fire) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    return codes


def test_concurrent_double_stamp_yields_one_seal():
    codes = _stamp_concurrently()
    assert len(codes) == 2, codes
    assert codes.count(200) == 1, f"只准一笔盖章生效: {codes}"
    assert any(c in (400, 409) for c in codes), f"另一笔须被拒: {codes}"

    ledger = _rows("SELECT * FROM stamp_ledger WHERE lot_id = 2 AND voided = 0")
    assert len(ledger) == 1, "章册只留一行"
    shadow = _rows("SELECT * FROM stamp_shadow WHERE lot_id = 2")
    assert not shadow, "甲口径不走影子匣"
    audit = _rows("SELECT * FROM stamp_audit WHERE lot_id = 2 AND event = 'refused'")
    assert len(audit) >= 1, "被拒的一笔须留痕"
