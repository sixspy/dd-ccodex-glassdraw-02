from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from backend.db.connection import UTC_FMT, fetch_all, fetch_one, get_connection
from backend.stubs.registry import run_cut_checks

def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime(UTC_FMT)


def _attach_seal_view(conn, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """出窑合格页所需：章印状态只认正式章册，壁厚来源只认该批窑位已回样的实读。"""
    for row in rows:
        ledger = fetch_one(
            conn,
            "SELECT * FROM stamp_ledger WHERE lot_id = ? AND voided = 0",
            (row["id"],),
        )
        gauges = _slot_gauges(conn, row.get("slot_code"))
        returned = [g for g in gauges if g.get("sample_returned") and g.get("measured_mm") is not None]
        pending = [g for g in gauges if not g.get("sample_returned")]
        if ledger:
            row["stamp_state"] = "sealed"
            row["wall_source"] = ledger["wall_mm"]
            row["seal_sample_tube_no"] = ledger["sample_tube_no"]
        elif pending or not gauges:
            row["stamp_state"] = "blocked"
            row["wall_source"] = None
            row["blocked_sample_tube_no"] = pending[0]["sample_tube_no"] if pending else None
        else:
            row["stamp_state"] = "unsealed"
            row["wall_source"] = returned[0]["measured_mm"] if returned else None
    return rows


def list_lots(status: str | None = None) -> list[dict[str, Any]]:
    conn = get_connection()
    try:
        sql = """
        SELECT l.*, s.slot_code, r.run_code
        FROM ship_lots l
        LEFT JOIN kiln_slots s ON s.id = l.slot_id
        LEFT JOIN furnace_runs r ON r.id = l.run_id
        """
        if status:
            rows = fetch_all(conn, sql + " WHERE l.ship_status = ? ORDER BY l.id DESC", (status,))
        else:
            rows = fetch_all(conn, sql + " ORDER BY l.id DESC LIMIT 200")
        return _attach_seal_view(conn, rows)
    finally:
        conn.close()


def list_slots() -> list[dict[str, Any]]:
    conn = get_connection()
    try:
        return fetch_all(conn, "SELECT * FROM kiln_slots ORDER BY slot_code")
    finally:
        conn.close()


def occupy_slot(slot_id: int, delta: int) -> dict[str, Any]:
    conn = get_connection()
    try:
        row = fetch_one(conn, "SELECT * FROM kiln_slots WHERE id = ?", (slot_id,))
        if not row:
            return {"ok": False, "reason": "窑位不存在"}
        new_count = int(row["occupied_count"]) + delta
        if new_count < 0 or new_count > int(row["capacity_tubes"]):
            return {"ok": False, "reason": "占用超出容量"}
        conn.execute("UPDATE kiln_slots SET occupied_count = ? WHERE id = ?", (new_count, slot_id))
        conn.commit()
        return {"ok": True, "occupied_count": new_count}
    finally:
        conn.close()


def create_ship_lot(payload: dict[str, Any]) -> dict[str, Any]:
    conn = get_connection()
    try:
        code = payload.get("lot_code") or _next_lot_code(conn)
        conn.execute(
            "INSERT INTO ship_lots (lot_code, run_id, slot_id, in_tube_count, out_tube_count,"
            " stress_checked, stamp_applied, trial_batch, retail_tag, ship_status, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                code,
                payload.get("run_id"),
                payload.get("slot_id"),
                int(payload["in_tube_count"]),
                payload.get("out_tube_count"),
                0,
                0,
                int(payload.get("trial_batch", 0)),
                payload.get("retail_tag", "hold"),
                "in_kiln",
                _utc_now(),
            ),
        )
        conn.commit()
        return {"ok": True, "lot": fetch_one(conn, "SELECT * FROM ship_lots WHERE lot_code = ?", (code,))}
    finally:
        conn.close()


def align_out_count(lot_id: int, out_count: int) -> dict[str, Any]:
    lot = _get_lot(lot_id)
    if not lot:
        return {"ok": False, "reason": "批次不存在"}
    ctx = {"count_mismatch": 1 if int(lot["in_tube_count"]) != out_count else 0}
    cuts = run_cut_checks("ship_lot", {**ctx, "wrong_ship_flag": lot.get("wrong_ship_flag", 0)})
    if any(c.get("block") for c in cuts if c.get("cut") == "入窑支数与出窑支数须同笔对齐"):
        return {"ok": False, "reason": "入窑支数与出窑支数须同笔对齐", "cuts": cuts}
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE ship_lots SET out_tube_count = ?, updated_at = ? WHERE id = ?",
            (out_count, _utc_now(), lot_id),
        )
        conn.commit()
        return {"ok": True, "lot": _get_lot(lot_id)}
    finally:
        conn.close()


def _lot_slot_code(conn, lot: dict[str, Any]) -> str | None:
    if not lot.get("slot_id"):
        return None
    row = fetch_one(conn, "SELECT slot_code FROM kiln_slots WHERE id = ?", (lot["slot_id"],))
    return row["slot_code"] if row else None


def _slot_gauges(conn, slot_code: str | None) -> list[dict[str, Any]]:
    if not slot_code:
        return []
    return fetch_all(
        conn,
        "SELECT * FROM wall_gauges WHERE kiln_slot_code = ? ORDER BY id DESC",
        (slot_code,),
    )


def _audit_refusal(
    lot_id: int,
    stamper_id: int,
    reason: str,
    gauge: dict[str, Any] | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    conn = get_connection()
    try:
        conn.execute(
            "INSERT INTO stamp_audit (lot_id, event, sample_gauge_id, sample_tube_no, wall_mm,"
            " stamper_id, reason, detail_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                lot_id,
                "refused",
                (gauge or {}).get("id"),
                (gauge or {}).get("sample_tube_no"),
                (gauge or {}).get("measured_mm"),
                stamper_id,
                reason,
                json.dumps(detail or {}, ensure_ascii=False),
                _utc_now(),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def apply_pass_stamp(
    lot_id: int,
    stress_mpa: float,
    stamper_id: int,
    sample_gauge_id: int | None = None,
    wall_mm: float | None = None,
) -> dict[str, Any]:
    """甲写法：回样、壁厚来源、应力与正式章册行同笔事务。

    样未回（或壁厚来源为空）时整笔撤下，正式章行零改；拒绝只写编年审计。
    邻批壁厚不得借来充数：wall_mm 必须与 sample_gauge_id 同时提交。
    """
    lot = _get_lot(lot_id)
    if not lot:
        return {"ok": False, "reason": "批次不存在"}

    if wall_mm is not None and sample_gauge_id is None:
        reason = "壁厚样未回禁盖出窑合格章：不得借用邻批壁厚顶替"
        _audit_refusal(lot_id, stamper_id, reason, detail={"wall_mm": wall_mm})
        return {"ok": False, "reason": reason}

    conn = get_connection()
    conn.isolation_level = None  # 显式事务，取写锁后再判定，防止双请求各写一笔
    committed = False
    try:
        conn.execute("BEGIN IMMEDIATE")
        lot = fetch_one(conn, "SELECT * FROM ship_lots WHERE id = ?", (lot_id,))
        if not lot:
            conn.rollback()
            return {"ok": False, "reason": "批次不存在"}

        if fetch_one(conn, "SELECT id FROM stamp_ledger WHERE lot_id = ? AND voided = 0", (lot_id,)):
            conn.rollback()
            reason = "该批次已有正式章册行，不得重复盖章"
            _audit_refusal(lot_id, stamper_id, reason)
            return {"ok": False, "reason": reason}

        slot_code = _lot_slot_code(conn, lot)
        gauges = _slot_gauges(conn, slot_code)

        chosen: dict[str, Any] | None = None
        if sample_gauge_id is not None:
            chosen = fetch_one(conn, "SELECT * FROM wall_gauges WHERE id = ?", (sample_gauge_id,))
            if not chosen:
                conn.rollback()
                reason = "壁厚样未回禁盖出窑合格章：所提样管不存在"
                _audit_refusal(lot_id, stamper_id, reason)
                return {"ok": False, "reason": reason}
            if slot_code and chosen["kiln_slot_code"] != slot_code:
                conn.rollback()
                reason = "壁厚样未回禁盖出窑合格章：样管不属于本批窑位，不得借邻批充数"
                _audit_refusal(lot_id, stamper_id, reason, gauge=chosen)
                return {"ok": False, "reason": reason}

        # 同笔事务里把所提样管标回，并写入实测壁厚（只能记在这一支上）。
        if chosen is not None:
            new_mm = chosen["measured_mm"]
            if new_mm is None:
                if wall_mm is None:
                    conn.rollback()
                    reason = "壁厚样未回禁盖出窑合格章：壁厚来源为空"
                    _audit_refusal(lot_id, stamper_id, reason, gauge=chosen)
                    return {"ok": False, "reason": reason}
                new_mm = float(wall_mm)
            conn.execute(
                "UPDATE wall_gauges SET sample_returned = 1, measured_mm = ? WHERE id = ?",
                (new_mm, chosen["id"]),
            )
            chosen = {**chosen, "sample_returned": 1, "measured_mm": new_mm}

        # 本批窑位的样管仍滞留 → 整笔撤下，正式章行零改。
        refreshed = _slot_gauges(conn, slot_code)
        pending = [g for g in refreshed if not g.get("sample_returned")]
        missing_source = [g for g in refreshed if g.get("sample_returned") and g.get("measured_mm") is None]
        if pending:
            conn.rollback()
            stuck = pending[0]
            reason = f"壁厚样未回禁盖出窑合格章：样管 {stuck['sample_tube_no']} 未回实验室"
            _audit_refusal(lot_id, stamper_id, reason, gauge=stuck)
            return {"ok": False, "reason": reason}
        if missing_source:
            conn.rollback()
            gap = missing_source[0]
            reason = f"壁厚样未回禁盖出窑合格章：样管 {gap['sample_tube_no']} 壁厚来源为空"
            _audit_refusal(lot_id, stamper_id, reason, gauge=gap)
            return {"ok": False, "reason": reason}

        if chosen is None:
            eligible = [g for g in refreshed if g.get("sample_returned") and g.get("measured_mm") is not None]
            if not eligible:
                conn.rollback()
                reason = "壁厚样未回禁盖出窑合格章：本批无已回样支"
                _audit_refusal(lot_id, stamper_id, reason)
                return {"ok": False, "reason": reason}
            chosen = eligible[0]

        conn.execute(
            "INSERT INTO stamp_ledger (lot_id, sample_gauge_id, sample_tube_no, wall_mm,"
            " sample_returned, stress_mpa, stamper_id, stamped_at, voided)"
            " VALUES (?,?,?,?,?,?,?,?,0)",
            (
                lot_id,
                chosen["id"],
                chosen["sample_tube_no"],
                float(chosen["measured_mm"]),
                1,
                stress_mpa,
                stamper_id,
                _utc_now(),
            ),
        )
        conn.execute(
            "INSERT INTO stress_stamps (lot_id, stress_mpa, prefill_blocked, stamped_at, stamper_id)"
            " VALUES (?,?,?,?,?)",
            (lot_id, stress_mpa, 0, _utc_now(), stamper_id),
        )
        conn.execute(
            "UPDATE ship_lots SET stamp_applied = 1, stress_checked = 1, ship_status = 'stamped',"
            " updated_at = ? WHERE id = ?",
            (_utc_now(), lot_id),
        )
        conn.execute(
            "INSERT INTO stamp_audit (lot_id, event, sample_gauge_id, sample_tube_no, wall_mm,"
            " stamper_id, reason, detail_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                lot_id,
                "sealed",
                chosen["id"],
                chosen["sample_tube_no"],
                float(chosen["measured_mm"]),
                stamper_id,
                "壁厚样已回，同笔事务盖章",
                json.dumps({"stress_mpa": stress_mpa}, ensure_ascii=False),
                _utc_now(),
            ),
        )
        conn.commit()
        committed = True
        return {
            "ok": True,
            "ledger": fetch_one(
                conn,
                "SELECT * FROM stamp_ledger WHERE lot_id = ? AND voided = 0",
                (lot_id,),
            ),
        }
    except Exception as exc:  # noqa: BLE001 - sqlite 唯一约束等竞争冲突
        if not committed:
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
        if isinstance(exc, sqlite3.IntegrityError):
            reason = "该批次已有正式章册行，不得重复盖章"
            _audit_refusal(lot_id, stamper_id, reason)
            return {"ok": False, "reason": reason}
        raise
    finally:
        conn.close()


def record_stress_check(lot_id: int, stress_mpa: float) -> dict[str, Any]:
    lot = _get_lot(lot_id)
    if not lot:
        return {"ok": False, "reason": "批次不存在"}
    if not lot.get("stamp_applied") and stress_mpa > 0:
        cuts = run_cut_checks("ship_stamp", {"stamp_applied": 0})
        if any(c.get("block") for c in cuts):
            return {"ok": False, "reason": "合格章未盖前应力栏禁预填"}
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE ship_lots SET stress_checked = 1, updated_at = ? WHERE id = ?",
            (_utc_now(), lot_id),
        )
        existing = fetch_one(conn, "SELECT id FROM stress_stamps WHERE lot_id = ?", (lot_id,))
        if existing:
            conn.execute(
                "UPDATE stress_stamps SET stress_mpa = ?, prefill_blocked = ? WHERE lot_id = ?",
                (stress_mpa, 0 if lot.get("stamp_applied") else 1, lot_id),
            )
        else:
            conn.execute(
                "INSERT INTO stress_stamps (lot_id, stress_mpa, prefill_blocked, stamped_at)"
                " VALUES (?,?,?,?)",
                (lot_id, stress_mpa, 0 if lot.get("stamp_applied") else 1, _utc_now()),
            )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def wrong_ship_disposition(lot_id: int, mode: str) -> dict[str, Any]:
    if mode not in ("return_truck", "shadow_hold"):
        return {"ok": False, "reason": "须整车退回或影子扣留择一"}
    lot = _get_lot(lot_id)
    if not lot:
        return {"ok": False, "reason": "批次不存在"}
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE ship_lots SET wrong_ship_flag = 1, disposition = ?, ship_status = ?, updated_at = ?"
            " WHERE id = ?",
            (mode, "returned" if mode == "return_truck" else "shadow", _utc_now(), lot_id),
        )
        if mode == "shadow_hold":
            conn.execute(
                "INSERT INTO shadow_holds (lot_id, hold_reason, qty_tubes, active, created_at)"
                " VALUES (?,?,?,?,?)",
                (lot_id, "错发管影子扣留", lot.get("out_tube_count") or lot["in_tube_count"], 1, _utc_now()),
            )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def set_retail_tag(lot_id: int, tag: str) -> dict[str, Any]:
    lot = _get_lot(lot_id)
    if not lot:
        return {"ok": False, "reason": "批次不存在"}
    trial = int(lot.get("trial_batch", 0))
    if trial and tag == "retail":
        cuts = run_cut_checks("ship_lot", {"trial_retail_mismatch": 1})
        if any(c.get("block") for c in cuts):
            return {"ok": False, "reason": "试拉批次被库页标成量产可售"}
    conn = get_connection()
    try:
        conn.execute("UPDATE ship_lots SET retail_tag = ?, updated_at = ? WHERE id = ?", (tag, _utc_now(), lot_id))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def shipping_dashboard() -> dict[str, Any]:
    conn = get_connection()
    try:
        stamped = fetch_one(conn, "SELECT COUNT(*) AS c FROM stamp_ledger WHERE voided = 0")
        in_kiln = fetch_one(conn, "SELECT COUNT(*) AS c FROM ship_lots WHERE ship_status = 'in_kiln'")
        slots = fetch_all(conn, "SELECT slot_code, occupied_count, capacity_tubes FROM kiln_slots")
        return {
            "stamped_lots": stamped["c"] if stamped else 0,
            "in_kiln_lots": in_kiln["c"] if in_kiln else 0,
            "slots": slots,
        }
    finally:
        conn.close()


def _get_lot(lot_id: int) -> dict[str, Any] | None:
    conn = get_connection()
    try:
        return fetch_one(conn, "SELECT * FROM ship_lots WHERE id = ?", (lot_id,))
    finally:
        conn.close()


def _next_lot_code(conn) -> str:
    cur = conn.execute("SELECT COUNT(*) AS c FROM ship_lots")
    n = int(cur.fetchone()["c"]) + 1
    return f"LOT-{datetime.now().strftime('%Y%m%d')}-{n:04d}"