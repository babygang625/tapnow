#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sync_to_lark.py — 把 completed/<labeler>/<conv_id>.json 同步到飞书多维表格
=============================================================================

本地是 source of truth，飞书是 mirror。upsert 主键 = (conversation_id, labeler_id)。

依赖:
  pip install requests
  + lark-cli 已 login (用户身份)：lark-cli auth login

用法:
    # 一键全量同步（所有 labeler）
    python sync_to_lark.py

    # 只同步某个 labeler
    python sync_to_lark.py --labeler elaine

    # 只看会推哪些行（不真改 Lark）
    python sync_to_lark.py --dry-run

    # 用 bot 身份（默认用户身份）
    python sync_to_lark.py --as bot

环境变量（也可写在 annotation_tool/.lark_config.json）:
    LARK_BASE_TOKEN   # 多维表格的 app_token（wiki 链接需先用 lark-cli wiki spaces get_node 解析）
    LARK_TABLE_ID     # 表 ID，形如 tblxxxx
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

HERE          = Path(__file__).resolve().parent
REPO_ROOT     = HERE.parent
COMPLETED_DIR = REPO_ROOT / "labeling" / "completed"

CONFIG_FILE = HERE / ".lark_config.json"


# ============================================================
# 1. 配置
# ============================================================

def load_config() -> dict:
    cfg = {}
    if CONFIG_FILE.exists():
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    base_token = os.environ.get("LARK_BASE_TOKEN") or cfg.get("base_token")
    table_id   = os.environ.get("LARK_TABLE_ID")   or cfg.get("table_id")
    if not base_token or not table_id:
        sys.exit(
            "❌ 缺少 LARK_BASE_TOKEN 或 LARK_TABLE_ID。\n"
            f"   方式 1: export LARK_BASE_TOKEN=xxx LARK_TABLE_ID=tblxxx\n"
            f"   方式 2: 写到 {CONFIG_FILE}\n"
            f"           {{\"base_token\": \"...\", \"table_id\": \"tbl...\"}}"
        )
    return {"base_token": base_token, "table_id": table_id}


# ============================================================
# 2. lark-cli 包装
# ============================================================

def lark_cli(*args, identity: str = "user") -> dict:
    """调一次 lark-cli base ...，统一解析 JSON。"""
    cmd = ["lark-cli", "--as", identity, "base", *args]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        sys.exit("❌ 找不到 lark-cli。请先安装 lark CLI 并 lark-cli auth login。")
    if out.returncode != 0:
        sys.stderr.write(f"\n[lark-cli stderr]\n{out.stderr}\n")
    try:
        return json.loads(out.stdout) if out.stdout.strip() else {}
    except json.JSONDecodeError:
        sys.stderr.write(f"\n[lark-cli stdout]\n{out.stdout}\n")
        raise


# ============================================================
# 3. 拉表内现有记录（建立 (conv_id, labeler) → record_id 索引）
# ============================================================

def fetch_existing_index(base_token: str, table_id: str, identity: str) -> dict:
    """返回 {(conversation_id, labeler_id): record_id}"""
    index = {}
    page_token = None
    while True:
        args = ["+record-list", "--base-token", base_token, "--table-id", table_id,
                "--limit", "200"]
        if page_token:
            args.extend(["--page-token", page_token])
        resp = lark_cli(*args, identity=identity)
        data = resp.get("data") or resp
        for rec in (data.get("items") or []):
            f = rec.get("fields") or {}
            cid = _flatten(f.get("conversation_id"))
            lab = _flatten(f.get("labeler_id"))
            if cid and lab:
                index[(cid, lab)] = rec.get("record_id")
        page_token = data.get("page_token")
        if not page_token:
            break
    return index


def _flatten(v):
    """Lark 的文本字段返回 [{"text":"..","type":"text"}]，统一拆出字符串。"""
    if v is None:
        return None
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        parts = []
        for item in v:
            if isinstance(item, dict) and "text" in item:
                parts.append(item["text"])
            else:
                parts.append(str(item))
        return "".join(parts)
    return str(v)


# ============================================================
# 4. 把本地 completed JSON 转成 Lark 行
# ============================================================

def to_lark_fields(doc: dict) -> dict:
    af  = doc.get("auto_filled") or {}
    cw  = af.get("conversation_window") or {}
    osm = af.get("_OSM") or {}
    ctx = doc.get("context_for_labeler") or {}
    tt  = doc.get("task_taxonomy") or {}
    hj  = doc.get("human_judgment") or {}
    go  = doc.get("gold_outcome") or {}
    lm  = doc.get("labeler_meta") or {}

    def csv(v):
        if not v: return ""
        if isinstance(v, list): return ", ".join(str(x) for x in v)
        return str(v)

    fields = {
        # 主键
        "conversation_id":          af.get("conversation_id") or "",
        "labeler_id":               lm.get("labeler_id") or "",
        # 自动元数据
        "scenario":                 af.get("scenario_hint") or "",
        "primary_model":            af.get("primary_model") or "",
        "primary_model_full":       af.get("primary_model_full") or "",
        "O":                        osm.get("O") or "",
        "S":                        osm.get("S") or "",
        "M":                        osm.get("M") or "",
        "n_runs":                   cw.get("total_runs"),
        "duration_s":               cw.get("total_duration_s"),
        "cost_usd":                 cw.get("total_cost_usd"),
        "has_abandoned":            "yes" if ctx.get("has_abandoned") else "no",
        "has_failed":               "yes" if ctx.get("has_failed") else "no",
        "difficulty_hint":          ctx.get("difficulty_hint") or "",
        "first_query":              (ctx.get("first_query") or "")[:500],
        # 任务画像
        "primary_intent":           tt.get("primary_intent") or "",
        "difficulty":               tt.get("difficulty") or "",
        "intent_clarity":           tt.get("intent_clarity") or "",
        # 人评结论
        "task_completed":           hj.get("task_completed") or "",
        "quality_score":            hj.get("quality_score"),
        "user_satisfaction_signal": hj.get("user_satisfaction_signal") or "",
        "failure_modes":            csv(hj.get("failure_modes")),
        "observation":              hj.get("most_critical_observation") or "",
        # gold（可选）
        "must_call_tools":          csv(go.get("must_call_tools")),
        "must_not_call":            csv(go.get("must_not_call")),
        "expected_artifacts":       csv(go.get("expected_artifacts")),
        # labeler meta
        "labeled_at":               lm.get("labeled_at") or "",
        "time_spent_seconds":       lm.get("time_spent_seconds"),
    }
    # 去掉 None（保留 0 和 ""）
    return {k: v for k, v in fields.items() if v is not None}


# ============================================================
# 5. 同步主流程
# ============================================================

def gather_completed(labeler_filter: Optional[str] = None) -> list:
    items = []
    if not COMPLETED_DIR.exists():
        return items
    labeler_dirs = sorted(COMPLETED_DIR.glob("*"))
    for d in labeler_dirs:
        if not d.is_dir():
            continue
        if labeler_filter and d.name != labeler_filter:
            continue
        for f in sorted(d.glob("*.json")):
            try:
                items.append(json.loads(f.read_text(encoding="utf-8")))
            except Exception as e:
                print(f"  ⚠️  跳过损坏文件 {f}: {e}")
    return items


def sync(labeler_filter: Optional[str], dry_run: bool, identity: str):
    cfg = load_config()
    docs = gather_completed(labeler_filter)
    if not docs:
        print("⚠️  没找到任何 completed 标注。")
        return
    print(f">>> 待同步: {len(docs)} 条标注 (labeler={labeler_filter or 'all'})")

    if dry_run:
        for d in docs[:5]:
            row = to_lark_fields(d)
            print(f"  - {row['conversation_id'][:8]}… | {row['labeler_id']} | "
                  f"{row['task_completed']} | {row['observation'][:40]}")
        if len(docs) > 5:
            print(f"  ... 还有 {len(docs)-5} 条")
        print("\n[DRY-RUN] 不会真写 Lark。去掉 --dry-run 后执行真同步。")
        return

    print(">>> 拉取 Lark 现有记录索引...")
    try:
        index = fetch_existing_index(cfg["base_token"], cfg["table_id"], identity)
        print(f"    Lark 当前有 {len(index)} 条记录")
    except Exception as e:
        sys.exit(f"❌ 拉取 Lark 索引失败: {e}\n   检查 base_token / table_id / 权限")

    inserted = updated = failed = 0
    for i, d in enumerate(docs, 1):
        row = to_lark_fields(d)
        cid = row.get("conversation_id")
        lab = row.get("labeler_id")
        if not cid or not lab:
            failed += 1
            print(f"  [{i}/{len(docs)}] ✗ 缺主键，跳过")
            continue
        existing = index.get((cid, lab))
        try:
            args = ["+record-upsert", "--base-token", cfg["base_token"],
                    "--table-id", cfg["table_id"], "--json", json.dumps(row)]
            if existing:
                args.extend(["--record-id", existing])
            resp = lark_cli(*args, identity=identity)
            err = resp.get("error") or (resp.get("code") and resp.get("code") != 0)
            if err:
                failed += 1
                print(f"  [{i}/{len(docs)}] ✗ {cid[:8]} {lab}: {resp.get('msg') or resp.get('error')}")
            else:
                if existing:
                    updated += 1
                    mark = "↻"
                else:
                    inserted += 1
                    mark = "+"
                print(f"  [{i}/{len(docs)}] {mark} {cid[:8]} {lab} → {row['task_completed']}")
        except Exception as e:
            failed += 1
            print(f"  [{i}/{len(docs)}] ✗ {cid[:8]} {lab}: {e}")

    print(f"\n[DONE] inserted={inserted}  updated={updated}  failed={failed}")
    print(f"  飞书表格已同步。")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--labeler", help="只同步某个 labeler（默认全部）")
    ap.add_argument("--dry-run", action="store_true", help="不真写 Lark，只打印")
    ap.add_argument("--as", dest="identity", choices=["user", "bot"], default="user",
                    help="lark-cli 身份（默认 user）")
    args = ap.parse_args()
    sync(args.labeler, args.dry_run, args.identity)


if __name__ == "__main__":
    main()
