"""SQLite 核算批次存储。

关键语义
--------
* ``batches`` 保存每一次成功整批上报的完整归一化 JSON（批次不可变）。
* ``active_pointer`` 是单行表，指向当前唯一生效批次；查询永远只读它。
* 新批次的插入与生效指针切换在**同一个事务**里完成：
  校验/求解在事务外完成；一旦保存或提交失败，事务回滚，
  原生效批次指针保持不变（“新数据有矛盾或保存失败，沿用原批次”）。
* WAL + busy_timeout 保证换报写入期间，查数请求照常并发读取。
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("CARBON_DATA_DIR", str(BASE_DIR / "data")))
DB_PATH = DATA_DIR / "carbon.db"
SAMPLE_PATH = BASE_DIR / "sample" / "sample.json"
ARCHIVE_SAMPLE_PATH = BASE_DIR / "sample" / "archive-sample.json"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS batches (
    id            TEXT PRIMARY KEY,
    batch_no      TEXT NOT NULL UNIQUE,
    name          TEXT NOT NULL,
    source        TEXT NOT NULL DEFAULT 'upload',
    payload_json  TEXT NOT NULL,
    raw_json      TEXT,
    n_materials   INTEGER NOT NULL,
    n_recipes     INTEGER NOT NULL,
    n_references  INTEGER NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS active_pointer (
    id       INTEGER PRIMARY KEY CHECK (id = 1),
    batch_id TEXT NOT NULL REFERENCES batches(id)
);

CREATE TABLE IF NOT EXISTS upload_attempts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'upload',
    ok          INTEGER NOT NULL,
    code        TEXT,
    reason      TEXT,
    batch_id    TEXT
);

CREATE INDEX IF NOT EXISTS idx_batches_created ON batches(created_at DESC);
"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def local_stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def connect(db_path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=20, isolation_level="")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=20000")
    return conn


def init_schema(db_path: Path | str | None = None) -> None:
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    finally:
        conn.close()


def generate_batch_no(conn: sqlite3.Connection) -> str:
    """生成形如 B20261207-0001 的顺序批号（按当天序号递增）。"""
    day = datetime.now().strftime("%Y%m%d")
    prefix = f"B{day}-"
    row = conn.execute(
        "SELECT batch_no FROM batches WHERE batch_no LIKE ? ORDER BY batch_no DESC LIMIT 1",
        (prefix + "%",),
    ).fetchone()
    seq = 1
    if row is not None:
        try:
            seq = int(str(row["batch_no"]).rsplit("-", 1)[1]) + 1
        except (ValueError, IndexError):
            seq = 1
    return f"{prefix}{seq:04d}"


def batch_summary(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "batch_id": row["id"],
        "batch_no": row["batch_no"],
        "name": row["name"],
        "source": row["source"],
        "n_materials": row["n_materials"],
        "n_recipes": row["n_recipes"],
        "n_references": row["n_references"],
        "created_at": row["created_at"],
    }


def save_new_batch(data: dict, *, raw_text: str | None = None,
                  source: str = "upload", batch_no: str | None = None,
                  db_path: Path | str | None = None) -> dict[str, Any]:
    """插入新批次并原子切换生效指针。成功返回批次摘要；失败抛 sqlite3 异常。"""
    conn = connect(db_path)
    try:
        # 显式立即事务，保证“插入 + 切指针”原子。
        conn.execute("BEGIN IMMEDIATE")
        bid = uuid.uuid4().hex
        bno = batch_no or generate_batch_no(conn)
        created = utc_now_iso()
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        conn.execute(
            """INSERT INTO batches
               (id, batch_no, name, source, payload_json, raw_json,
                n_materials, n_recipes, n_references, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (bid, bno, data.get("name", "未命名核算批次"), source, payload,
             raw_text, len(data["materials"]), len(data["recipes"]),
             len(data.get("references", [])), created),
        )
        conn.execute(
            """INSERT INTO active_pointer (id, batch_id) VALUES (1, ?)
               ON CONFLICT(id) DO UPDATE SET batch_id = excluded.batch_id""",
            (bid,),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM batches WHERE id=?", (bid,)).fetchone()
        return batch_summary(row)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_active_batch(db_path: Path | str | None = None) -> dict[str, Any] | None:
    """返回当前唯一生效批次（含解析后的 data）；无批次时返回 None。"""
    conn = connect(db_path)
    try:
        row = conn.execute(
            """SELECT b.* FROM active_pointer p
               JOIN batches b ON b.id = p.batch_id
               WHERE p.id = 1"""
        ).fetchone()
        if row is None:
            return None
        summary = batch_summary(row)
        summary["data"] = json.loads(row["payload_json"])
        return summary
    finally:
        conn.close()


def list_batches(db_path: Path | str | None = None) -> list[dict[str, Any]]:
    conn = connect(db_path)
    try:
        rows = conn.execute(
            """SELECT b.*, CASE WHEN p.batch_id = b.id THEN 1 ELSE 0 END AS is_active
               FROM batches b
               LEFT JOIN active_pointer p ON p.id = 1
               ORDER BY b.created_at DESC, b.rowid DESC"""
        ).fetchall()
        out = []
        for r in rows:
            s = batch_summary(r)
            s["is_active"] = bool(r["is_active"])
            out.append(s)
        return out
    finally:
        conn.close()


def get_batch(batch_id: str, db_path: Path | str | None = None) -> dict[str, Any] | None:
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
        if row is None:
            return None
        s = batch_summary(row)
        s["data"] = json.loads(row["payload_json"])
        return s
    finally:
        conn.close()


def record_attempt(*, ok: bool, source: str = "upload", code: str | None = None,
                   reason: str | None = None, batch_id: str | None = None,
                   db_path: Path | str | None = None) -> None:
    """记录一次上传尝试（成功或失败），便于审计；记录本身失败不影响主流程。"""
    try:
        conn = connect(db_path)
        try:
            conn.execute(
                """INSERT INTO upload_attempts
                   (received_at, source, ok, code, reason, batch_id)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (utc_now_iso(), source, 1 if ok else 0, code,
                 (reason or "")[:2000], batch_id),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass
