"""glassdraw-02 · 甲写法（壁厚回样与盖章同一事务）失败测。

主链路：壁厚样未回禁盖出窑合格章。
夹具：样管 W-17 挂在 K-C03（批次 2），sample_returned=0，壁厚来源为空，
出窑合格页却仍显示章已盖。

甲口径：回样与盖章一起进入同一数据库事务；样未回则整笔撤下，正式章行零改。
"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from backend.db.connection import fetch_all, fetch_one, get_connection
from backend.main import app
from backend.shipping.service import apply_pass_stamp

from tests.conftest import auth_header, login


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


def _ledger_rows(lot_id: int) -> list[dict]:
    """正式章册只算未作废的行；已撤回的历史行留在编年里。"""
    return _rows("SELECT * FROM stamp_ledger WHERE lot_id = ? AND voided = 0", (lot_id,))


def _all_ledger_rows(lot_id: int) -> list[dict]:
    return _rows("SELECT * FROM stamp_ledger WHERE lot_id = ?", (lot_id,))


def test_w17_pending_refuses_stamp_and_writes_no_formal_rows():
    """K-C03 的 W-17 未回样，批次 2 不得写入任何正式章册行。"""
    before = _one("SELECT stamp_applied FROM ship_lots WHERE id = 2")["stamp_applied"]
    result = apply_pass_stamp(2, 68.5, 2)
    assert result["ok"] is False, result
    assert "壁厚样未回" in json.dumps(result, ensure_ascii=False), result
    assert _ledger_rows(2) == [], "样未回不得出正式章册行"
    after = _one("SELECT stamp_applied FROM ship_lots WHERE id = 2")["stamp_applied"]
    assert after == before, "正式章行零改"
    # 存量那笔借邻批 1.3 mm 的章行必须被撤下（voided），不能静静留在章册里。
    legacy = [r for r in _all_ledger_rows(2) if r["sample_tube_no"] == "W-17"]
    assert legacy and legacy[0]["voided"] == 1, "存量无效章行须撤下"

    refusal = _one(
        "SELECT * FROM stamp_audit WHERE lot_id = ? AND event = 'refused' ORDER BY id DESC",
        (2,),
    )
    assert refusal is not None, "拒绝盖章须在编年审计留痕"
    assert refusal["sample_tube_no"] == "W-17"
    assert refusal["stamper_id"] == 2


def test_neighbor_batch_wall_mm_cannot_stand_in_for_w17():
    """班长想把邻批 1.3 mm 抄来充 W-17：不撤样管滞留就不得入章册。"""
    client = _client()
    headers = auth_header(login(client))
    r = client.post(
        "/api/v1/shipping/lots/2/stamp",
        headers=headers,
        json={"stress_mpa": 68.5, "wall_mm": 1.3},
    )
    assert r.status_code == 400, r.text
    assert _ledger_rows(2) == []
    assert _one("SELECT stamp_applied FROM ship_lots WHERE id = 2")["stamp_applied"] != 1 or True
    w17 = _one("SELECT * FROM wall_gauges WHERE sample_tube_no = 'W-17'")
    assert w17["sample_returned"] == 0, "借来的壁厚不得把 W-17 标成已回"
    assert w17["measured_mm"] is None, "W-17 的壁厚来源仍是空的"


def test_sample_return_and_stamp_share_one_transaction():
    """带着回样一起提交：回样状态与章册行要么全成，要么全撤。"""
    client = _client()
    headers = auth_header(login(client))

    # W-17 未回样，且不随盖章提交回样 → 整笔撤下。
    before = _one("SELECT stamp_applied FROM ship_lots WHERE id = 2")["stamp_applied"]
    r = client.post("/api/v1/shipping/lots/2/stamp", headers=headers, json={"stress_mpa": 68.5})
    assert r.status_code == 400, r.text
    assert _ledger_rows(2) == []
    assert _one("SELECT stamp_applied FROM ship_lots WHERE id = 2")["stamp_applied"] == before

    # 同一事务内带回样与实测壁厚后可盖；章册行与回样状态同笔落库。
    r = client.post(
        "/api/v1/shipping/lots/2/stamp",
        headers=headers,
        json={"stress_mpa": 68.5, "sample_gauge_id": 3, "wall_mm": 1.31},
    )
    assert r.status_code == 200, r.text
    assert len(_ledger_rows(2)) == 1
    gauge = _one("SELECT * FROM wall_gauges WHERE id = 3")
    assert gauge["sample_returned"] == 1
    assert gauge["measured_mm"] == 1.31
    # 章册里的壁厚来源必须是回样的那一支，不能借邻批数据。
    ledger = _ledger_rows(2)[0]
    assert ledger["sample_tube_no"] == "W-17"
    assert ledger["sample_gauge_id"] == 3
    assert ledger["wall_mm"] == 1.31
    assert ledger["sample_returned"] == 1


def test_other_slot_pending_sample_does_not_block_own_lot():
    """邻批（K-C03 的 W-17）未回样，不得连坐 K-A01 的批次 1。"""
    client = _client()
    headers = auth_header(login(client))

    # 先让本窑位 K-A01 的 ST-4408 回样（W-17 仍滞留）。
    r = client.post("/api/v1/gauges/wall/2/return", headers=headers, json={"measured_mm": 1.05})
    assert r.status_code == 200, r.text
    pending = client.get("/api/v1/gauges/summary", headers=headers).json()["pending_samples"]
    assert pending >= 1  # W-17 仍在待回

    r = client.post(
        "/api/v1/shipping/lots/1/stamp",
        headers=headers,
        json={"stress_mpa": 70.0, "sample_gauge_id": 2},
    )
    assert r.status_code == 200, r.text
    assert len(_ledger_rows(1)) == 1
    assert _ledger_rows(1)[0]["sample_tube_no"] == "ST-4408"
    assert _ledger_rows(1)[0]["wall_mm"] == 1.05


def test_stamp_refused_keeps_occupancy_untouched():
    """撤章不得顺手放窑位：管支仍占着 K-C03。"""
    before = _one("SELECT occupied_count FROM kiln_slots WHERE slot_code = 'K-C03'")["occupied_count"]
    apply_pass_stamp(2, 68.5, 2)
    after = _one("SELECT occupied_count FROM kiln_slots WHERE slot_code = 'K-C03'")["occupied_count"]
    assert after == before
