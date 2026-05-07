#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
annotation_tool/migrate.py — 一次性把 file-based 数据导入 SQLite
=================================================================

读取以下文件，写入 SQLite（幂等：重复跑不会重复插入）:

  labeling/pending/<scenario>/<conv_id>.json  → conversations
  labeling/completed/<labeler>/<conv_id>.json → labels
  annotation_tool/data/traces/<conv_id>.html  → rendered_traces

迁移后 server.py / pool.py 都从 DB 读写；原文件保留在磁盘上不动（作为
backup，确认无误后可手动删 pending/，traces/ 仍然在用）。

用法:
    python annotation_tool/migrate.py            # 跑一次迁移
    python annotation_tool/migrate.py --dry-run  # 只看会迁多少
    python annotation_tool/migrate.py --skip-pending  # 不迁 pending（已有想跳过）
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional

HERE        = Path(__file__).resolve().parent
REPO_ROOT   = HERE.parent
PENDING_DIR = REPO_ROOT / "labeling" / "pending"
COMPLETED_DIR = REPO_ROOT / "labeling" / "completed"
TRACES_DIR  = HERE / "data" / "traces"

sys.path.insert(0, str(HERE))
import db  # noqa: E402


# ============================================================
# 1. 形状转换：pending JSON → conversations.data
# ============================================================

def pending_to_conv_data(pending_doc: dict) -> dict:
    """
    pending JSON 是 5 个 section 嵌套的；conversations.data 拍平成单层方便
    SQL 查询（避免 data->'auto_filled'->>'canvas_id' 这种 ugly path）。
    """
    af  = pending_doc.get("auto_filled") or {}
    ctx = pending_doc.get("context_for_labeler") or {}
    cw  = af.get("conversation_window") or {}
    osm = af.get("_OSM") or {}
    return {
        # 基本元数据
        "canvas_id":          af.get("canvas_id"),
        "user_id":            af.get("user_id"),
        "org_id":             af.get("org_id"),
        "run_ids":            af.get("run_ids") or [],
        "primary_model":      af.get("primary_model"),
        "primary_model_full": af.get("primary_model_full"),
        # 自动场景标注
        "scenario":           af.get("scenario_hint"),
        "OSM":                osm,
        # 时间窗 / 规模
        "first_query_at":     cw.get("first_query_at"),
        "last_query_at":      cw.get("last_query_at"),
        "n_runs":             cw.get("total_runs"),
        "n_user_turns":       cw.get("total_user_turns"),
        "n_tool_calls":       cw.get("total_tool_calls"),
        "duration_s":         cw.get("total_duration_s"),
        "cost_usd":           cw.get("total_cost_usd"),
        # 标注上下文
        "first_query":        ctx.get("first_query"),
        "all_queries":        ctx.get("all_queries") or [],
        "all_tools_called":   ctx.get("all_tools_called") or [],
        "statuses_per_run":   ctx.get("statuses_per_run") or [],
        "has_abandoned":      ctx.get("has_abandoned"),
        "has_failed":         ctx.get("has_failed"),
        "difficulty_hint":    ctx.get("difficulty_hint"),
    }


# ============================================================
# 2. 形状转换：completed JSON → labels.data
# ============================================================

def completed_to_label(completed_doc: dict) -> tuple[dict, Optional[str], Optional[str]]:
    """
    返回 (data_dict, labeled_at, labeler_id)
    """
    tt = completed_doc.get("task_taxonomy") or {}
    go = completed_doc.get("gold_outcome") or {}
    hj = completed_doc.get("human_judgment") or {}
    lm = completed_doc.get("labeler_meta") or {}
    data = {
        # task_taxonomy
        "primary_intent":            tt.get("primary_intent"),
        "difficulty":                tt.get("difficulty"),
        "intent_clarity":            tt.get("intent_clarity"),
        # gold_outcome
        "must_call_tools":           go.get("must_call_tools"),
        "must_not_call":             go.get("must_not_call"),
        "expected_artifacts":        go.get("expected_artifacts"),
        # human_judgment（核心）
        "task_completed":            hj.get("task_completed"),
        "quality_score":             hj.get("quality_score"),
        "user_satisfaction_signal":  hj.get("user_satisfaction_signal"),
        "failure_modes":             hj.get("failure_modes") or [],
        "most_critical_observation": hj.get("most_critical_observation"),
        # 元数据
        "time_spent_seconds":        lm.get("time_spent_seconds"),
        "is_double_label":           lm.get("is_double_label", False),
        "agreed_with_first_label":   lm.get("agreed_with_first_label"),
    }
    return data, lm.get("labeled_at"), lm.get("labeler_id")


# ============================================================
# 3. 迁移主逻辑
# ============================================================

def migrate_pending(dry_run: bool) -> tuple[int, int]:
    """returns (planned_n, imported_n)"""
    if not PENDING_DIR.exists():
        print(f"  pending dir 不存在: {PENDING_DIR}")
        return 0, 0
    files = [p for p in PENDING_DIR.glob("*/*.json") if p.name != "_index.json"]
    print(f">>> pending JSON 共 {len(files)} 条")
    n = 0
    for p in files:
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"  ⚠️  跳过损坏: {p.name} ({e})")
            continue
        af = doc.get("auto_filled") or {}
        cid = af.get("conversation_id") or p.stem
        if dry_run:
            n += 1
            continue
        data = pending_to_conv_data(doc)
        db.upsert_conversation(conv_id=cid, sample_tag="default", data=data)
        n += 1
    if not dry_run:
        print(f"    ✓ 导入 {n} 条 conversations")
    return len(files), n


def migrate_completed(dry_run: bool) -> tuple[int, int]:
    if not COMPLETED_DIR.exists():
        print(f"  completed dir 不存在: {COMPLETED_DIR}")
        return 0, 0
    files = [p for p in COMPLETED_DIR.glob("*/*.json") if p.parent.name != "demo"]
    print(f">>> completed JSON 共 {len(files)} 条（已排除 demo/）")
    n = 0
    for p in files:
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"  ⚠️  跳过损坏: {p.name} ({e})")
            continue
        af = doc.get("auto_filled") or {}
        cid = af.get("conversation_id") or p.stem
        data, labeled_at, labeler_id = completed_to_label(doc)
        # 文件路径是 completed/<labeler>/<cid>.json，用文件夹名兜底
        if not labeler_id:
            labeler_id = p.parent.name
        if dry_run:
            n += 1
            continue
        db.upsert_label(
            conv_id=cid,
            labeler_id=labeler_id,
            data=data,
            labeled_at=labeled_at,
        )
        n += 1
    if not dry_run:
        print(f"    ✓ 导入 {n} 条 labels")
    return len(files), n


def migrate_traces(dry_run: bool) -> tuple[int, int]:
    if not TRACES_DIR.exists():
        print(f"  traces dir 不存在: {TRACES_DIR}")
        return 0, 0
    files = list(TRACES_DIR.glob("*.html"))
    print(f">>> rendered HTML 共 {len(files)} 个")
    n = 0
    for p in files:
        cid = p.stem
        if dry_run:
            n += 1
            continue
        db.upsert_rendered_trace(conv_id=cid, file_path=str(p))
        n += 1
    if not dry_run:
        print(f"    ✓ 登记 {n} 条 rendered_traces")
    return len(files), n


# ============================================================
# 4. CLI
# ============================================================

def main():
    ap = argparse.ArgumentParser(description="一次性把文件迁移到 SQLite")
    ap.add_argument("--dry-run",        action="store_true", help="只统计不写库")
    ap.add_argument("--skip-pending",   action="store_true")
    ap.add_argument("--skip-completed", action="store_true")
    ap.add_argument("--skip-traces",    action="store_true")
    args = ap.parse_args()

    print(f"DB: {db.DB_PATH}")
    if not args.dry_run:
        db.init_schema()
        print("✓ schema initialized\n")

    total_planned = total_imported = 0

    if not args.skip_pending:
        a, b = migrate_pending(args.dry_run)
        total_planned += a; total_imported += b
        print()
    if not args.skip_completed:
        a, b = migrate_completed(args.dry_run)
        total_planned += a; total_imported += b
        print()
    if not args.skip_traces:
        a, b = migrate_traces(args.dry_run)
        total_planned += a; total_imported += b
        print()

    if args.dry_run:
        print(f"[DRY-RUN] 待迁移: {total_planned} 条")
    else:
        print(f"[DONE] 迁移 {total_imported} / {total_planned} 条")
        print(f"\n现状（python annotation_tool/db.py stats）:")
        import subprocess
        subprocess.run([sys.executable, str(HERE / "db.py"), "stats"])


if __name__ == "__main__":
    main()
