#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
annotation_tool/db.py — SQLite 存储层
=====================================================
Stage 1 把 file IO 全部换成 SQLite。schema 跟未来 PG 版本一致（hybrid:
极少结构化列 + JSONB），切到 PG 时只需换连接字符串和 SQL 方言细节。

设计原则：
  - 4 张表，14 个字段。其余字段全在 JSONB 里
  - 默认 DB 路径 annotation_tool/data/annot.db（gitignore 掉）
  - 用 sqlite3 stdlib，不引 SQLAlchemy（迁移到 PG 时再上 ORM）
  - JSON 存 TEXT，读时 json.loads；用 SQLite 3.38+ 的 JSON1 函数也能查询
"""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

HERE     = Path(__file__).resolve().parent
DATA_DIR = HERE / "data"
DB_PATH  = Path(os.environ.get("ANNOT_DB_PATH", DATA_DIR / "annot.db"))
DB_PATH.parent.mkdir(parents=True, exist_ok=True)


# ============================================================
# 1. 连接 + schema
# ============================================================

SCHEMA_SQL = """
-- ① labels: PM 的人工标注
CREATE TABLE IF NOT EXISTS labels (
    conversation_id  TEXT NOT NULL,
    labeler_id       TEXT NOT NULL,
    labeled_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    data             TEXT NOT NULL,            -- JSON
    PRIMARY KEY (conversation_id, labeler_id)
);
CREATE INDEX IF NOT EXISTS idx_labels_time    ON labels(labeled_at);
CREATE INDEX IF NOT EXISTS idx_labels_labeler ON labels(labeler_id);

-- ② conversations: 抽样池（所有 PM 共享）
CREATE TABLE IF NOT EXISTS conversations (
    conversation_id  TEXT PRIMARY KEY,
    sample_tag       TEXT NOT NULL DEFAULT 'default',
    sampled_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    data             TEXT NOT NULL             -- JSON
);
CREATE INDEX IF NOT EXISTS idx_conv_tag ON conversations(sample_tag);

-- ③ rendered_traces: 预渲染 HTML 元数据
CREATE TABLE IF NOT EXISTS rendered_traces (
    conversation_id  TEXT PRIMARY KEY,
    file_path        TEXT NOT NULL,
    rendered_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- ④ sampling_jobs: 异步抽样任务（Stage 2 才用）
CREATE TABLE IF NOT EXISTS sampling_jobs (
    job_id           TEXT PRIMARY KEY,
    status           TEXT NOT NULL,
    created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    data             TEXT NOT NULL             -- JSON
);
"""


def connect() -> sqlite3.Connection:
    """获取一个新连接。每次操作建议用 session() context manager。"""
    conn = sqlite3.connect(str(DB_PATH), isolation_level=None)  # autocommit
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def session():
    """
    短事务上下文。出错回滚，正常退出 commit。
    SQLite 是 autocommit + 显式事务，这里手动 BEGIN / COMMIT / ROLLBACK。
    """
    conn = connect()
    conn.execute("BEGIN")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def init_schema() -> None:
    """首次调用时建表。幂等。"""
    conn = connect()
    try:
        conn.executescript(SCHEMA_SQL)
    finally:
        conn.close()


# ============================================================
# 2. 工具：row → dict + JSON parsing
# ============================================================

def _row_to_dict(row: Optional[sqlite3.Row]) -> Optional[dict]:
    """把 sqlite3.Row 转成 dict，并 json.loads 'data' 字段。"""
    if row is None:
        return None
    d = dict(row)
    if "data" in d and isinstance(d["data"], str):
        try:
            d["data"] = json.loads(d["data"])
        except Exception:
            pass
    return d


def _now_iso() -> str:
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


# ============================================================
# 3. conversations DAO
# ============================================================

def upsert_conversation(conv_id: str, sample_tag: str, data: dict,
                         sampled_at: Optional[str] = None) -> None:
    """新增 / 更新一个 conversation。"""
    payload = json.dumps(data, ensure_ascii=False)
    with session() as conn:
        conn.execute(
            """INSERT INTO conversations (conversation_id, sample_tag, sampled_at, data)
               VALUES (?, ?, COALESCE(?, CURRENT_TIMESTAMP), ?)
               ON CONFLICT(conversation_id) DO UPDATE SET
                 sample_tag = excluded.sample_tag,
                 data       = excluded.data
            """,
            (conv_id, sample_tag, sampled_at, payload),
        )


def get_conversation(conv_id: str) -> Optional[dict]:
    conn = connect()
    try:
        row = conn.execute(
            "SELECT * FROM conversations WHERE conversation_id = ?", (conv_id,)
        ).fetchone()
        return _row_to_dict(row)
    finally:
        conn.close()


def list_conversations(sample_tag: Optional[str] = None) -> list[dict]:
    """按 sample_tag 过滤；不传则返回所有。"""
    conn = connect()
    try:
        if sample_tag:
            rows = conn.execute(
                "SELECT * FROM conversations WHERE sample_tag = ? ORDER BY sampled_at DESC",
                (sample_tag,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM conversations ORDER BY sampled_at DESC"
            ).fetchall()
        return [_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def list_sample_tags() -> list[str]:
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT DISTINCT sample_tag FROM conversations ORDER BY sample_tag"
        ).fetchall()
        return [r[0] for r in rows]
    finally:
        conn.close()


# ============================================================
# 4. labels DAO
# ============================================================

def upsert_label(conv_id: str, labeler_id: str, data: dict,
                  labeled_at: Optional[str] = None) -> None:
    payload = json.dumps(data, ensure_ascii=False)
    with session() as conn:
        conn.execute(
            """INSERT INTO labels (conversation_id, labeler_id, labeled_at, data)
               VALUES (?, ?, COALESCE(?, CURRENT_TIMESTAMP), ?)
               ON CONFLICT(conversation_id, labeler_id) DO UPDATE SET
                 labeled_at = excluded.labeled_at,
                 data       = excluded.data
            """,
            (conv_id, labeler_id, labeled_at, payload),
        )


def get_label(conv_id: str, labeler_id: str) -> Optional[dict]:
    conn = connect()
    try:
        row = conn.execute(
            "SELECT * FROM labels WHERE conversation_id = ? AND labeler_id = ?",
            (conv_id, labeler_id),
        ).fetchone()
        return _row_to_dict(row)
    finally:
        conn.close()


def delete_label(conv_id: str, labeler_id: str) -> bool:
    with session() as conn:
        cur = conn.execute(
            "DELETE FROM labels WHERE conversation_id = ? AND labeler_id = ?",
            (conv_id, labeler_id),
        )
        return cur.rowcount > 0


def list_labels_for_labeler(labeler_id: str) -> list[dict]:
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT * FROM labels WHERE labeler_id = ? ORDER BY labeled_at DESC",
            (labeler_id,),
        ).fetchall()
        return [_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def status_map_for_labeler(labeler_id: str) -> dict[str, str]:
    """返回 {conv_id: task_completed} 用于左栏队列状态点。"""
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT conversation_id, data FROM labels WHERE labeler_id = ?",
            (labeler_id,),
        ).fetchall()
        out = {}
        for r in rows:
            try:
                d = json.loads(r["data"])
                out[r["conversation_id"]] = d.get("task_completed") or "_done"
            except Exception:
                out[r["conversation_id"]] = "_done"
        return out
    finally:
        conn.close()


# ============================================================
# 5. rendered_traces DAO
# ============================================================

def upsert_rendered_trace(conv_id: str, file_path: str) -> None:
    with session() as conn:
        conn.execute(
            """INSERT INTO rendered_traces (conversation_id, file_path, rendered_at)
               VALUES (?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(conversation_id) DO UPDATE SET
                 file_path   = excluded.file_path,
                 rendered_at = excluded.rendered_at
            """,
            (conv_id, file_path),
        )


def get_rendered_trace(conv_id: str) -> Optional[dict]:
    conn = connect()
    try:
        row = conn.execute(
            "SELECT * FROM rendered_traces WHERE conversation_id = ?", (conv_id,)
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def list_rendered_conv_ids() -> set[str]:
    conn = connect()
    try:
        rows = conn.execute("SELECT conversation_id FROM rendered_traces").fetchall()
        return {r[0] for r in rows}
    finally:
        conn.close()


# ============================================================
# 6. CLI: init / inspect
# ============================================================

def _cli():
    import argparse
    ap = argparse.ArgumentParser(description="Annotation DB management")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="建表（幂等）")
    sub.add_parser("stats", help="打印各表行数")
    sub.add_parser("path", help="打印 DB 文件路径")

    args = ap.parse_args()

    if args.cmd == "init":
        init_schema()
        print(f"✓ schema initialized at {DB_PATH}")
    elif args.cmd == "stats":
        init_schema()
        conn = connect()
        try:
            for t in ("conversations", "labels", "rendered_traces", "sampling_jobs"):
                n = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                print(f"  {t:<20} {n}")
            tags = list_sample_tags()
            print(f"\n  sample_tags: {tags}")
        finally:
            conn.close()
    elif args.cmd == "path":
        print(DB_PATH)


if __name__ == "__main__":
    _cli()
