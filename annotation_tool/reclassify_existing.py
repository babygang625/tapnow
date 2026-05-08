#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
reclassify_existing.py — 用 v2 规则重新分类 SQLite 里现有的 conversations
=========================================================================

背景：v1 的 OSM 规则用 S（canvas 是否已有产物）区分 edit vs create，
误标率 26%。v2 改成用"用户 query 是否引用画布"区分。

这个脚本：
  1. 读 SQLite 里所有 conversations
  2. 用 v2 规则重新算 scenario
  3. 更新 conversations.data.scenario 字段
  4. 输出迁移报告（多少条改变、改成什么）

跑完后：
  - 后续抽样自动按 v2 规则
  - 现有数据 scenario 标签已纠正
  - 前端队列、analyze_scenario 报告全部跟着更新

幂等：重复跑只会更新有变化的条目。
"""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO_ROOT / "labeling" / "tools"))

import db as annot_db

# 复用 prepare_pending 的判定逻辑
from prepare_pending import (
    _classify_scenario,
    _queries_have_canvas_ref,
)


def main(dry_run: bool = False):
    convs = annot_db.list_conversations(sample_tag="default")
    print(f">>> 加载 {len(convs)} 条 conversation")

    transitions = Counter()  # (old_scenario, new_scenario) → count
    changed_examples = []    # for diagnostic

    for c in convs:
        cid = c["conversation_id"]
        d = c.get("data") or {}
        old_scn = d.get("scenario")

        # 复算需要的字段
        osm = d.get("OSM") or {}
        O, S, M = osm.get("O"), osm.get("S"), osm.get("M")
        queries = d.get("all_queries") or []
        has_ref = _queries_have_canvas_ref(queries)

        new_scn = _classify_scenario(O, M, S, has_canvas_ref=has_ref)
        transitions[(old_scn, new_scn)] += 1

        if old_scn != new_scn:
            if len(changed_examples) < 20:
                changed_examples.append({
                    "cid": cid[:8],
                    "old": old_scn,
                    "new": new_scn,
                    "first_query": (d.get("first_query") or "")[:90],
                    "has_ref": has_ref,
                })
            if not dry_run:
                d["scenario"] = new_scn
                annot_db.upsert_conversation(
                    conv_id=cid,
                    sample_tag=c.get("sample_tag") or "default",
                    data=d,
                    sampled_at=c.get("sampled_at"),
                )

    # 报告
    print()
    print("=" * 60)
    print("迁移结果（旧 → 新）")
    print("=" * 60)
    same = changed = 0
    for (old, new), n in sorted(transitions.items(), key=lambda x: -x[1]):
        if old == new:
            print(f"  {old:<14} → {new:<14}  {n:>4}  (不变)")
            same += n
        else:
            print(f"  {old:<14} → {new:<14}  {n:>4}  ★ 改变")
            changed += n

    print(f"\n  总计: {same} 不变, {changed} 改变 ({changed/(same+changed)*100:.1f}%)")

    if changed_examples:
        print()
        print("=" * 60)
        print("改变的样例（前 20）")
        print("=" * 60)
        for ex in changed_examples:
            ref = "✓ 引用画布" if ex["has_ref"] else "✗ 没引用画布"
            print(f"  [{ex['cid']}] {ex['old']} → {ex['new']}  ({ref})")
            print(f"     query: {ex['first_query']}")

    if dry_run:
        print(f"\n[DRY-RUN] 不真改 DB。跑实际迁移: python annotation_tool/reclassify_existing.py")
    else:
        print(f"\n[DONE] 已写入 SQLite。下一步:")
        print(f"  python annotation_tool/analyze_scenario.py --scenario image-edit")
        print(f"  python annotation_tool/analyze_scenario.py --scenario image-create")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    main(dry_run=args.dry_run)
