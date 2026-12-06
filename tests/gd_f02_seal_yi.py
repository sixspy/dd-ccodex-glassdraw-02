"""glassdraw-02 · 乙写法失败测：盯住出窑合格页的章印画法。

乙写法在样未回时只往影子盖章匣记一笔意图，回样齐了再原子升正进章册。
失败表现：出窑合格页把章印状态画成“已完成/已盖”，旁边的壁厚来源却是空的。

正确性口径已锁定为甲（同笔事务），因此乙的影子意图不得被页面当成已盖，
影子匣与章册也不能同时算已盖。
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.db.connection import fetch_all, fetch_one, get_connection
from backend.main import app

from tests.conftest import auth_header, login

ROOT = Path(__file__).resolve().parent.parent
SHIPPING_JS = ROOT / "frontend" / "js" / "views" / "shipping.js"


def _client() -> TestClient:
    return TestClient(app)


def _rows(sql: str, params: tuple = ()) -> list[dict]:
    conn = get_connection()
    try:
        return fetch_all(conn, sql, params)
    finally:
        conn.close()


def _one(sql: str, params: tuple = ()) -> dict | None:
    conn = get_connection()
    try:
        return fetch_one(conn, sql, params)
    finally:
        conn.close()


def test_shipping_page_does_not_paint_seal_complete_with_empty_wall_source():
    """出窑合格页上的章印状态不得在壁厚来源为空时画成已完成。"""
    client = _client()
    headers = auth_header(login(client))

    r = client.get("/api/v1/shipping/lots", headers=headers)
    assert r.status_code == 200, r.text
    items = {row["lot_code"]: row for row in r.json()["items"]}

    stuck = items["LOT-TRIAL-0002"]
    assert stuck["stamp_state"] != "sealed", f"W-17 未回，章印却画成已盖: {stuck}"
    assert stuck["wall_source"] is None, f"壁厚来源应为空: {stuck}"
    assert stuck.get("stamp_state") == "blocked", stuck

    # 本窑位还有 ST-4408 未回，批次 1 同样只能是“待样”，且不得借用邻批壁厚。
    other = items["LOT-20260403-0001"]
    assert other["stamp_state"] == "blocked"
    assert other["wall_source"] is None

    # 回样齐了但没有正式章册行 → 未盖（不是已盖）。
    r = client.post("/api/v1/gauges/wall/2/return", headers=headers, json={"measured_mm": 1.05})
    assert r.status_code == 200, r.text
    items = {row["lot_code"]: row for row in client.get("/api/v1/shipping/lots", headers=headers).json()["items"]}
    refreshed = items["LOT-20260403-0001"]
    assert refreshed["stamp_state"] == "unsealed", refreshed
    assert refreshed["wall_source"] == 1.05


def test_page_renders_wall_source_beside_stamp_state():
    """页面源码须同时画出章印状态与壁厚来源，不能只画已完成。"""
    assert SHIPPING_JS.exists()
    text = SHIPPING_JS.read_text(encoding="utf-8")
    assert "壁厚来源" in text, "出窑合格页须展示壁厚来源栏"
    assert "章印状态" in text, "出窑合格页须展示章印状态栏"
    assert "stamp_state" in text
    assert "wall_source" in text


def test_shadow_box_never_counts_as_sealed():
    """影子匣若有行，也不得与章册同时算已盖。"""
    shadow = _rows("SELECT * FROM stamp_shadow")
    ledger = _rows("SELECT * FROM stamp_ledger WHERE voided = 0")
    promoted = [s for s in shadow if s["state"] == "promoted"]
    assert not (promoted and ledger), "章册与影子匣不得同时算已盖"


def test_dashboard_qualified_count_matches_ledger():
    """总览看板合格支数只认正式章册，不认遗留的 stamp_applied 位。"""
    client = _client()
    headers = auth_header(login(client))
    stats = client.get("/api/v1/shipping/stats", headers=headers).json()
    ledger_count = len(_rows("SELECT * FROM stamp_ledger WHERE voided = 0"))
    assert stats["stamped_lots"] == ledger_count, stats
    assert stats["stamped_lots"] == 0, "W-17 未回，看板不得先加一支合格"
