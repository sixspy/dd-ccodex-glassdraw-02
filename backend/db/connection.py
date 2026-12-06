from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generator, Iterator

from backend.config import DB_PATH, SEED_PATH
from backend.db.schema import SCHEMA_SQL

UTC_FMT = "%Y-%m-%dT%H:%M:%SZ"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime(UTC_FMT)


def _hash_password(raw: str) -> str:
    return hashlib.sha256(f"glassdraw::{raw}".encode("utf-8")).hexdigest()


def get_connection() -> sqlite3.Connection:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def db_session() -> Generator[sqlite3.Connection, None, None]:
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _migrate_legacy_stamp_ledger(conn: sqlite3.Connection) -> None:
    """旧库可能带着 lot_id UNIQUE 建出来的 stamp_ledger；改成部分唯一索引。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'stamp_ledger'"
    ).fetchone()
    if not row or not row["sql"]:
        return
    if "UNIQUE" not in row["sql"].upper():
        return
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.executescript(
        """
        ALTER TABLE stamp_ledger RENAME TO stamp_ledger_legacy;
        """
    )
    conn.executescript(
        """
        CREATE TABLE stamp_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lot_id INTEGER NOT NULL,
            sample_gauge_id INTEGER NOT NULL,
            sample_tube_no TEXT NOT NULL,
            wall_mm REAL NOT NULL,
            sample_returned INTEGER NOT NULL DEFAULT 1,
            stress_mpa REAL,
            stamper_id INTEGER NOT NULL,
            stamped_at TEXT NOT NULL,
            voided INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (lot_id) REFERENCES ship_lots(id),
            FOREIGN KEY (sample_gauge_id) REFERENCES wall_gauges(id),
            FOREIGN KEY (stamper_id) REFERENCES users(id)
        );
        INSERT INTO stamp_ledger
            SELECT id, lot_id, sample_gauge_id, sample_tube_no, wall_mm, sample_returned,
                   stress_mpa, stamper_id, stamped_at, voided
            FROM stamp_ledger_legacy;
        DROP TABLE stamp_ledger_legacy;
        CREATE UNIQUE INDEX IF NOT EXISTS ux_stamp_ledger_active_lot
            ON stamp_ledger(lot_id) WHERE voided = 0;
        """
    )
    conn.execute("PRAGMA foreign_keys = ON")


def init_database(force_seed: bool = False) -> None:
    with db_session() as conn:
        _migrate_legacy_stamp_ledger(conn)
        conn.executescript(SCHEMA_SQL)
        cur = conn.execute("SELECT COUNT(*) AS c FROM users")
        count = int(cur.fetchone()["c"])
        if count == 0 or force_seed:
            _load_seed(conn)
        _repair_invalid_seals(conn)
        _revoke_stamps_without_ledger(conn)


def _revoke_stamps_without_ledger(conn: sqlite3.Connection) -> None:
    """没有正式章册行的存量“已盖”一律撤下：只改页面红字不算撤章行。"""
    rows = conn.execute(
        """
        SELECT l.*, s.slot_code
        FROM ship_lots l
        LEFT JOIN kiln_slots s ON s.id = l.slot_id
        WHERE l.stamp_applied = 1
          AND NOT EXISTS (
              SELECT 1 FROM stamp_ledger k WHERE k.lot_id = l.id AND k.voided = 0
          )
        """
    ).fetchall()
    for row in rows:
        gauges = conn.execute(
            "SELECT * FROM wall_gauges WHERE kiln_slot_code = ?", (row["slot_code"],)
        ).fetchall()
        invalid = (not gauges) or any(
            (not g["sample_returned"]) or g["measured_mm"] is None for g in gauges
        )
        if not invalid:
            continue
        conn.execute(
            "UPDATE ship_lots SET stamp_applied = 0, ship_status = 'in_kiln', updated_at = ? WHERE id = ?",
            (_utc_now(), row["id"]),
        )
        conn.execute(
            "INSERT INTO stamp_audit (lot_id, event, sample_gauge_id, sample_tube_no, wall_mm,"
            " stamper_id, reason, detail_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                row["id"],
                "revoked",
                None,
                None,
                None,
                None,
                "壁厚样未回，存量“已盖”章位撤下",
                json.dumps({"lot_code": row["lot_code"]}, ensure_ascii=False),
                _utc_now(),
            ),
        )


def _repair_invalid_seals(conn: sqlite3.Connection) -> None:
    """撤下无效章行：壁厚样未回或壁厚来源为空/非该支实测的正式章册行一律作废。

    这里是 glassdraw-02 的存量数据修复：W-17 未回实验室，章印却已按实，
    并借了邻批 1.3 mm 充数。只改页面红字不撤章行，看板合格数仍是错的。
    """
    rows = conn.execute(
        "SELECT * FROM stamp_ledger WHERE voided = 0"
    ).fetchall()
    for row in rows:
        gauge = conn.execute(
            "SELECT * FROM wall_gauges WHERE id = ?", (row["sample_gauge_id"],)
        ).fetchone()
        invalid = (
            gauge is None
            or not gauge["sample_returned"]
            or gauge["measured_mm"] is None
            or abs(float(gauge["measured_mm"]) - float(row["wall_mm"] or 0)) > 1e-6
        )
        if invalid:
            conn.execute(
                "UPDATE stamp_ledger SET voided = 1 WHERE id = ?", (row["id"],)
            )
            conn.execute(
                "INSERT INTO stamp_audit (lot_id, event, sample_gauge_id, sample_tube_no, wall_mm,"
                " stamper_id, reason, detail_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    row["lot_id"],
                    "voided",
                    row["sample_gauge_id"],
                    row["sample_tube_no"],
                    row["wall_mm"],
                    row["stamper_id"],
                    "壁厚样未回，存量章行无效须撤下",
                    json.dumps({"ledger_id": row["id"]}, ensure_ascii=False),
                    _utc_now(),
                ),
            )


def _load_seed(conn: sqlite3.Connection) -> None:
    if not SEED_PATH.exists():
        _minimal_seed(conn)
        return
    payload = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    for table in (
        "users",
        "maint_plates",
        "kiln_slots",
        "furnace_runs",
        "anneal_curves",
        "wall_gauges",
        "ship_lots",
        "stress_stamps",
        "stamp_ledger",
        "stamp_shadow",
        "stamp_audit",
        "shadow_holds",
        "mutex_events",
    ):
        rows = payload.get(table, [])
        if not rows:
            continue
        cols = list(rows[0].keys())
        if table == "users" and "password" in cols:
            cols = [c for c in cols if c != "password"] + ["password_hash"]
        placeholders = ",".join("?" for _ in cols)
        sql = f"INSERT OR REPLACE INTO {table} ({','.join(cols)}) VALUES ({placeholders})"
        for row in rows:
            item = dict(row)
            if table == "users" and "password" in row:
                item["password_hash"] = _hash_password(item.pop("password", ""))
            conn.execute(sql, [item[c] for c in cols])


def _minimal_seed(conn: sqlite3.Connection) -> None:
    now = _utc_now()
    conn.execute(
        "INSERT INTO users (username, password_hash, display_name, role, active, created_at)"
        " VALUES (?,?,?,?,?,?)",
        ("op01", _hash_password("op01"), "一线操作员", "operator", 1, now),
    )
    conn.execute(
        "INSERT INTO kiln_slots (slot_code, zone, capacity_tubes, occupied_count, cooling_lane)"
        " VALUES (?,?,?,?,?)",
        ("K-A01", "退火段", 120, 0, 0),
    )


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


def fetch_all(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    cur = conn.execute(sql, params)
    return [row_to_dict(r) for r in cur.fetchall()]  # type: ignore[misc]


def fetch_one(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    cur = conn.execute(sql, params)
    return row_to_dict(cur.fetchone())