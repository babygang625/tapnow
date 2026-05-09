#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
recall_track_b.py — 意图理解失败召回（轨道 B）
====================================================

跑在 SQLite 里现有 conversations 上，召回"用户想改图但 Agent 跑偏了"
的高置信样本。

输出:
  docs/scenarios/intent-failure-recall.md  — 候选样本列表 + 证据 + 统计

跑法:
  python intent_recall/recall_track_b.py                # 默认 14 天
  python intent_recall/recall_track_b.py --cutoff-days 0  # 全量
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
sys.path.insert(0, str(REPO_ROOT / "annotation_tool"))
sys.path.insert(0, str(HERE))

from signals import classify_intent_failure

OUT_DIR = REPO_ROOT / "docs" / "scenarios"
OUT_DIR.mkdir(parents=True, exist_ok=True)


# ============================================================
# 数据源 1: SQLite 抽样池（备用）
# ============================================================

def load_recent_from_sqlite(cutoff_days: int = 14) -> list[dict]:
    """从 SQLite conversations 表加载最近 N 天的样本（受抽样池上限影响）"""
    sys.path.insert(0, str(REPO_ROOT / "annotation_tool"))
    import db as annot_db

    convs = annot_db.list_conversations(sample_tag="default")
    if cutoff_days <= 0:
        return convs
    cutoff = datetime.now() - timedelta(days=cutoff_days)
    out = []
    for c in convs:
        ts = (c.get("data") or {}).get("first_query_at")
        if not ts: continue
        try:
            t = datetime.strptime(ts.split(".")[0], "%Y-%m-%d %H:%M:%S")
            if t >= cutoff:
                out.append(c)
        except Exception:
            continue
    return out


# ============================================================
# 数据源 2: ADB 全量（推荐 — recall 任务专用）
# ============================================================

def load_recent_from_adb(cutoff_days: int = 14, limit: int = 50000) -> list[dict]:
    """直接从 ADB 拉最近 N 天全量 runs，按 conversation 聚合。

    不走抽样池，避免 recall 因配额漏掉低频严重案例。
    跑完一次约 5-15 分钟（取决于 ADB 网络）。
    """
    sys.path.insert(0, str(REPO_ROOT / "adb_tools"))
    sys.path.insert(0, str(REPO_ROOT / "evals"))
    sys.path.insert(0, str(REPO_ROOT / "labeling" / "tools"))

    print(f">>> 从 ADB 拉最近 {cutoff_days} 天 runs（limit={limit}）...")
    from prepare_pending import fetch_conversations, aggregate_conversations

    rows = fetch_conversations(days=cutoff_days, limit=limit)
    print(f"    拉到 {len(rows)} 条 raw runs，开始按 conversation 聚合...")
    convs_raw = aggregate_conversations(rows)
    print(f"    聚合后 {len(convs_raw)} 条 conversation")

    # 转成跟 SQLite 一致的 {conversation_id, data: {...}} 格式给下游用
    out = []
    for c in convs_raw:
        cw = c.get("conversation_window") or {}
        out.append({
            "conversation_id": c["conversation_id"],
            "data": {
                "canvas_id":          c.get("canvas_id"),
                "user_id":            c.get("user_id"),
                "org_id":             c.get("org_id"),
                "primary_model":      c.get("primary_model"),
                "primary_model_full": c.get("primary_model_full"),
                "scenario":           c.get("scenario_hint"),
                "OSM": {"O": c.get("_O"), "S": c.get("_S"), "M": c.get("_M")},
                "all_queries":        c.get("queries") or [],
                "all_tools_called":   c.get("all_tools") or [],
                "statuses_per_run":   c.get("statuses") or [],
                "has_abandoned":      c.get("has_abandoned"),
                "has_failed":         c.get("has_failed"),
                "difficulty_hint":    c.get("difficulty_hint"),
                "first_query":        (c.get("queries") or [""])[0] if c.get("queries") else "",
                "first_query_at":     cw.get("first_query_at"),
                "n_runs":             cw.get("total_runs"),
                "duration_s":         cw.get("total_duration_s"),
                "cost_usd":           cw.get("total_cost_usd"),
            },
        })
    return out


def main():
    ap = argparse.ArgumentParser(
        description="意图识别失败召回（轨道 B）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python recall_track_b.py                              # 默认 ADB 全量, 14 天
  python recall_track_b.py --cutoff-days 7              # 最近 7 天
  python recall_track_b.py --source sqlite              # 走抽样池（快但漏召回）
  python recall_track_b.py --limit 100000               # 加大 ADB 拉取上限
""",
    )
    ap.add_argument("--cutoff-days", type=int, default=14)
    ap.add_argument("--source", choices=["adb", "sqlite"], default="adb",
                    help="adb=全量扫（推荐, recall 用）；sqlite=抽样池（受 cap 限制）")
    ap.add_argument("--limit", type=int, default=50000,
                    help="ADB 拉取上限，仅 --source adb 有效")
    args = ap.parse_args()

    if args.source == "adb":
        convs = load_recent_from_adb(args.cutoff_days, args.limit)
    else:
        convs = load_recent_from_sqlite(args.cutoff_days)

    print(f">>> 扫 {len(convs)} 条 conversation (最近 {args.cutoff_days} 天, 数据源={args.source})")

    candidates = []
    by_scenario = Counter()
    multiturn_total = 0

    for c in convs:
        d = c.get("data") or {}
        if len(d.get("all_queries") or []) < 2:
            continue
        multiturn_total += 1

        result = classify_intent_failure(d)
        if result is None:
            continue
        result["conversation_id"] = c["conversation_id"]
        result["scenario_current"] = d.get("scenario")
        result["primary_model"] = d.get("primary_model")
        result["n_runs"] = d.get("n_runs")
        result["has_abandoned"] = d.get("has_abandoned")
        candidates.append(result)
        by_scenario[d.get("scenario")] += 1

    candidates.sort(key=lambda x: -x["confidence"])

    # —— 写报告 ——
    parts = [
        "# 意图理解失败召回（轨道 B）",
        "",
        f"> 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}  ·  "
        f"扫描范围: 最近 {args.cutoff_days} 天 / {len(convs)} 条 conversation"
        f" (源: **{args.source}**" + ("，全量" if args.source == "adb" else "，抽样池") + ")  ·  "
        f"多轮 conversation: {multiturn_total} 条",
        "",
        "## TL;DR",
        "",
        f"在 **{multiturn_total} 条多轮 conversation** 中召回 **{len(candidates)} 条疑似意图识别失败**"
        f"（{len(candidates)/max(multiturn_total,1)*100:.1f}%）。",
        "",
        "信号源："
        + "".join([
            "重说 / 否定 / 放弃。",
            " 详细方法论见 [README.md](../../intent_recall/README.md)。"
        ]),
        "",
        "**当前 OSM 标签分布**（这些样本被现有规则归到了哪些场景）：",
        "",
    ]

    if by_scenario:
        for scn, k in by_scenario.most_common():
            parts.append(f"- `{scn}`: {k} 条")
    else:
        parts.append("（无候选）")
    parts.append("")
    parts.append("> ★ 如果这里看到 `image-create` 或 `text-discuss` 占比高，"
                 "意味着 OSM 当前规则把「用户想改图但 Agent 没识别」的样本"
                 "归到了别的场景——这正是意图识别失败的体现。")
    parts.append("")

    # 信号统计
    sig_count = Counter()
    for c in candidates:
        s = c["signals"]
        if s.get("resaying"):       sig_count["resaying（用户重说）"] += 1
        if s.get("negative_feedback"): sig_count["negative_feedback（负反馈）"] += 1
        if s.get("user_gave_up"):   sig_count["user_gave_up（abandoned）"] += 1

    parts.append("## 信号触发分布")
    parts.append("")
    parts.append("| 信号 | 命中数 |")
    parts.append("|---|---|")
    for sig, k in sig_count.most_common():
        parts.append(f"| {sig} | {k} |")
    parts.append("")

    # 候选列表
    parts.append("## 高置信候选（按置信度排序）")
    parts.append("")
    parts.append(f"共 {len(candidates)} 条。每条结构：current query → 用户下一轮反馈 + 触发的信号。")
    parts.append("")

    for i, c in enumerate(candidates, 1):
        s = c["signals"]
        sig_tags = []
        if s.get("resaying"):       sig_tags.append("🔁 重说")
        if s.get("negative_feedback"): sig_tags.append("❌ 否定")
        if s.get("user_gave_up"):   sig_tags.append("🚪 放弃")

        parts.append(f"### {i}. `{c['conversation_id'][:8]}…` "
                     f"(conf={c['confidence']:.2f}, "
                     f"OSM={c['scenario_current']}, model={c['primary_model']})")
        parts.append("")
        parts.append(f"**触发信号**: {' '.join(sig_tags)}")
        parts.append("")
        parts.append(f"- **轮 {c['turn_idx']+1} 用户 query**: {c['curr_query']}")
        parts.append(f"- **轮 {c['turn_idx']+2} 用户反馈**: {c['next_query'] or '(无 / abandoned)'}")
        parts.append("")

        # 证据细节
        ee = s.get("edit_evidence") or {}
        if ee.get("edit_verbs"):
            parts.append(f"- 改图意图证据: 修订动词 `{ee['edit_verbs']}`，"
                         f"指代词 `{ee.get('refer_words', [])}`")
        if s.get("resay_evidence"):
            parts.append(f"- 重说证据: {s['resay_evidence']}")
        neg_ev = s.get("negative_evidence") or {}
        if neg_ev.get("matched_patterns"):
            parts.append(f"- 负反馈证据: matched `{neg_ev['matched_patterns']}`")
        parts.append("")

    # 后续动作
    parts.append("## 后续动作")
    parts.append("")
    parts.append("1. **dictator 人工 review 这批候选**——确认: 真意图识别失败 / 假阳性？")
    parts.append("   - 真：sk入 axial coding 池，跟 Track A 的失败样本合并分析")
    parts.append("   - 假：调整 signals.py 里的关键词列表 / 模式（让脚本下次更准）")
    parts.append("")
    parts.append("2. **如果发现 OSM 把这些样本归到 image-create / text-discuss 等**：")
    parts.append("   说明 OSM v2 query-ref 规则有盲点（比如「改成」+ 没有指代词的情况）。")
    parts.append("   是 OSM 规则本身需要再细化的信号。")
    parts.append("")
    parts.append("3. **统计 signals 命中率 vs 用户最终结果（abandoned）的相关性**：")
    parts.append("   - 如果 negative_feedback 触发 → abandoned 概率显著高于 baseline，则该信号有效")
    parts.append("   - 用来给 LLM-judge 提供训练数据")
    parts.append("")

    out_path = OUT_DIR / "intent-failure-recall.md"
    out_path.write_text("\n".join(parts), encoding="utf-8")
    print(f"\n✓ 报告已写入: {out_path}")
    print(f"  候选数: {len(candidates)} / 多轮总数 {multiturn_total}")


if __name__ == "__main__":
    main()
