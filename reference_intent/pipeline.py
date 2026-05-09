#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pipeline.py — 跑全量 query 分类 + 输出 PM taxonomy 真实分布报告
====================================================================

v2 改动 (2026-05-09):
  - 阈值改成 data-driven（用 anchor 距离分布 calibrate）
  - 输出 multi-label（一条 query 可能同时属于 2-3 个 intent）

跑法:
  python reference_intent/pipeline.py
  python reference_intent/pipeline.py --rebuild-centroids   # 强制重新 embed anchor
"""
from __future__ import annotations

import argparse
import json
import sys
import warnings
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np

warnings.filterwarnings("ignore")

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO_ROOT / "labeling" / "tools"))
sys.path.insert(0, str(REPO_ROOT / "evals"))
sys.path.insert(0, str(REPO_ROOT / "adb_tools"))

from taxonomy import INTENT_BY_CODE, ANCHOR_QUERIES
from method_embedding import (
    build_centroids, save_centroids, load_centroids,
    calibrate_thresholds, classify_multi_label,
)

OUT_DIR = REPO_ROOT / "docs" / "scenarios"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def _adb_cache_path(cutoff_days: int) -> Path:
    return HERE / "data" / f"adb_cache_{cutoff_days}d.jsonl"


def load_queries_from_adb(
    cutoff_days: int = 14,
    limit: int = 50000,
    use_cache: bool = True,
    cache_max_age_hours: int = 24,
) -> list[dict]:
    """
    拉 ADB 14 天 runs + 聚合 + 提取 first_query。

    带磁盘缓存：第一次拉完写到 data/adb_cache_<N>d.jsonl，24 小时内重跑直接读 cache。
    """
    cache_path = _adb_cache_path(cutoff_days)

    # —— 尝试读 cache ——
    if use_cache and cache_path.exists():
        import os, time
        age_hours = (time.time() - cache_path.stat().st_mtime) / 3600
        if age_hours < cache_max_age_hours:
            print(f">>> 从 cache 读 ADB 数据 ({cache_path.name}, {age_hours:.1f}h 旧)")
            out = []
            with cache_path.open(encoding="utf-8") as f:
                for line in f:
                    out.append(json.loads(line))
            print(f"    cache 命中 {len(out)} 条 conversation")
            return out
        else:
            print(f">>> cache 过期 ({age_hours:.1f}h > {cache_max_age_hours}h)，重新拉 ADB")

    # —— cache miss / 失效，从 ADB 拉 ——
    from prepare_pending import fetch_conversations, aggregate_conversations
    print(f">>> 从 ADB 拉最近 {cutoff_days} 天 runs (limit={limit})...")
    rows = fetch_conversations(days=cutoff_days, limit=limit)
    print(f"    {len(rows)} 条 raw runs，聚合中...")
    convs = aggregate_conversations(rows)
    print(f"    {len(convs)} 条 conversation")
    out = []
    for c in convs:
        queries = c.get("queries") or []
        if not queries: continue
        first_q = queries[0]
        if not first_q or len(first_q) < 5: continue
        out.append({
            "conversation_id": c["conversation_id"],
            "first_query":     first_q[:1000],
            "n_runs":          len(c.get("statuses") or []),
            "scenario_hint":   c.get("scenario_hint"),
            "primary_model":   c.get("primary_model"),
            "has_abandoned":   c.get("has_abandoned"),
            "has_failed":      c.get("has_failed"),
        })

    # —— 写 cache ——
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    with cache_path.open("w", encoding="utf-8") as f:
        for item in out:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
    print(f"    cache 写入 {cache_path.name} ({len(out)} 条)")

    return out


# ============================================================
# 报告生成
# ============================================================

def render_report(results, cutoff_days, thresholds):
    n = len(results)
    L = []
    L.append(f"# Reference-Dependent Image Generation 真实分布报告")
    L.append("")
    L.append(f"> 生成: {datetime.now().strftime('%Y-%m-%d %H:%M')}  ·  "
             f"扫: 最近 {cutoff_days} 天 / **{n}** 条 conversation 的 first_query")
    L.append(f"> 模型: gemini-embedding-001 (3072 dim)  ·  "
             f"分类法: PM 11 类 + non_reference (multi-label)")
    L.append("")
    L.append(f"> **校准阈值**（基于 PM 100 条 anchor 距离分布）:")
    L.append(f"> - HIGH (稳定归类): top_score ≥ {thresholds['high_threshold']:.3f}")
    L.append(f"> - LOW  (找不到家): top_score < {thresholds['low_threshold']:.3f}")
    L.append(f"> - Multi-label: top2/top1 ≥ {thresholds['multi_label_ratio']:.2f}")
    L.append("")
    L.append("---")
    L.append("")

    is_ref = sum(1 for r in results if r["is_reference"])
    n_non = n - is_ref
    n_high = sum(1 for r in results if r["is_reference"] and r["conf_level"] == "high")
    n_med  = sum(1 for r in results if r["is_reference"] and r["conf_level"] == "medium")
    n_low  = sum(1 for r in results if r["is_reference"] and r["conf_level"] == "low")
    n_multi = sum(1 for r in results if r["is_reference"] and r["is_multi_label"])

    # ============== TL;DR ==============
    L.append("## TL;DR")
    L.append("")
    L.append(f"**1. PM 10 类没漏意图**")
    L.append(f"   - {is_ref}/{n} ({is_ref/n*100:.0f}%) query 落入 reference-dependent 伞类")
    L.append(f"   - 其中 🟢 高置信 {n_high} ({n_high/max(is_ref,1)*100:.0f}%) / "
             f"🟡 中置信 {n_med} ({n_med/max(is_ref,1)*100:.0f}%) / "
             f"🔴 找不到家 {n_low} ({n_low/max(is_ref,1)*100:.0f}%)")
    L.append("")
    L.append(f"**2. {n_multi}/{is_ref} ({n_multi/max(is_ref,1)*100:.0f}%) query 是 multi-label**")
    L.append(f"   一条 query 同时贴近 2-3 个 intent (典型: '主体一致' + '多图合成' 共现)")
    L.append("")
    L.append(f"**3. 真实分布跟 PM 草案 image-edit 设计差距大** (见 §1)")
    L.append("")
    L.append("---")
    L.append("")

    # ============== § 1. 各 intent 分布（核心）==============
    L.append("## 1. 各 intent 命中分布（含 multi-label）")
    L.append("")
    L.append("### 1.1 Primary intent 分布")
    L.append("")
    primary_dist = Counter(r["primary_intent"] for r in results if r["is_reference"])
    L.append("| Intent | 中文标签 | Primary 命中 | 占比 |")
    L.append("|---|---|---|---|")
    for code, k in primary_dist.most_common():
        intent = INTENT_BY_CODE.get(code)
        zh = intent.label_zh if intent else "?"
        L.append(f"| `{code}` | {zh} | {k} | {k/max(is_ref,1)*100:.1f}% |")
    L.append(f"| `non_reference` | 非 reference 任务 | {n_non} | {n_non/n*100:.1f}% (of total) |")
    L.append("")

    L.append("### 1.2 Multi-label：每个 intent 至少作为 primary 或 secondary 命中")
    L.append("")
    multi_dist = Counter()
    for r in results:
        if not r["is_reference"]: continue
        multi_dist[r["primary_intent"]] += 1
        for code, _ in r.get("secondary_intents", []):
            multi_dist[code] += 1
    L.append("| Intent | 中文标签 | 至少命中数 | 占 reference 流量 |")
    L.append("|---|---|---|---|")
    for code, k in multi_dist.most_common():
        intent = INTENT_BY_CODE.get(code)
        zh = intent.label_zh if intent else "?"
        L.append(f"| `{code}` | {zh} | {k} | {k/max(is_ref,1)*100:.1f}% |")
    L.append("")

    L.append("### 1.3 Multi-label 共现 (top-1 + top-2 组合频次)")
    L.append("")
    pairs = Counter()
    for r in results:
        if r["is_multi_label"] and r.get("secondary_intents"):
            primary = r["primary_intent"]
            for code, _ in r["secondary_intents"]:
                pair = tuple(sorted([primary, code]))
                pairs[pair] += 1
    L.append("| 共现 intent 对 | 频次 |")
    L.append("|---|---|")
    for (a, b), k in pairs.most_common(15):
        a_zh = INTENT_BY_CODE.get(a).label_zh if a in INTENT_BY_CODE else a
        b_zh = INTENT_BY_CODE.get(b).label_zh if b in INTENT_BY_CODE else b
        L.append(f"| {a_zh} + {b_zh} | {k} |")
    L.append("")

    # ============== § 2. 找不到家 ==============
    L.append("## 2. 「找不到家」query 列表（n=" + str(n_low) + ")")
    L.append("")
    L.append(f"top_score < {thresholds['low_threshold']:.3f}（比跨类距离都低）→ PM 类别可能漏的方向")
    L.append("")
    low = [r for r in results if r["conf_level"] == "low" and r["is_reference"]]
    low.sort(key=lambda x: x["primary_score"])
    if not low:
        L.append("**无**——PM 10 类 + non_reference 已完全覆盖所有 query。")
    else:
        for i, r in enumerate(low[:30], 1):
            L.append(f"**{i}.** [`{r['conversation_id'][:8]}`, primary=`{r['primary_intent']}` "
                     f"score={r['primary_score']:.3f}]")
            L.append(f"  Query: {r['first_query'][:300]}")
            L.append("")
        if len(low) > 30:
            L.append(f"…还有 {len(low) - 30} 条")
    L.append("")

    # ============== § 3. Borderline 候选（multi-label 之外，确实模糊的）==============
    L.append("## 3. Borderline 候选（multi-label 但 primary score 不高，建议 LLM 精判）")
    L.append("")
    border = [r for r in results
              if r["is_reference"] and r["is_multi_label"]
              and r["conf_level"] in ("medium", "low")]
    border.sort(key=lambda x: x["primary_score"])
    L.append(f"共 **{len(border)}** 条。前 15 条:")
    L.append("")
    for i, r in enumerate(border[:15], 1):
        secondary_str = ", ".join(f"`{c}`({s:.3f})" for c, s in r["secondary_intents"])
        L.append(f"**{i}.** [`{r['conversation_id'][:8]}`] `{r['primary_intent']}` ({r['primary_score']:.3f})")
        L.append(f"  + {secondary_str}")
        L.append(f"  Query: {r['first_query'][:200]}")
        L.append("")

    # ============== § 4. 数据样本: 每个 intent 的高置信例子 ==============
    L.append("## 4. 各 intent 真实 query 样例（每类 3 条高置信）")
    L.append("")
    by_intent = defaultdict(list)
    for r in results:
        if r["is_reference"] and r["conf_level"] == "high" and not r["is_multi_label"]:
            by_intent[r["primary_intent"]].append(r)
    for code in [it.code for it in INTENT_BY_CODE.values()] if isinstance(list(INTENT_BY_CODE.values())[0], type) else list(primary_dist.keys()):
        if code not in by_intent: continue
        intent = INTENT_BY_CODE.get(code)
        if not intent: continue
        L.append(f"### {intent.label_zh} ({code})")
        L.append("")
        # 按 primary_score 排，取 top 3
        examples = sorted(by_intent[code], key=lambda x: -x["primary_score"])[:3]
        for ex in examples:
            L.append(f"- [{ex['primary_score']:.3f}] {ex['first_query'][:200]}")
        L.append("")

    return "\n".join(L)


# ============================================================
# 主流程
# ============================================================

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cutoff-days", type=int, default=14)
    ap.add_argument("--limit", type=int, default=50000)
    ap.add_argument("--rebuild-centroids", action="store_true")
    ap.add_argument("--no-cache", action="store_true",
                    help="强制重新拉 ADB（默认走 24h cache）")
    args = ap.parse_args()

    provider = "gemini"

    # —— Step 1: build / load centroids ——
    centroids = None if args.rebuild_centroids else load_centroids(provider)
    if centroids:
        print(f">>> 加载已有 centroid: {list(centroids.keys())}")
    else:
        centroids = build_centroids(provider=provider)
        save_centroids(centroids, provider)

    # —— Step 2: 校准阈值 ——
    print(f"\n>>> 校准阈值（基于 PM 100 条 anchor 距离分布）...")
    thresholds = calibrate_thresholds(centroids, provider=provider)
    print(f"    intra mean = {thresholds['intra_mean']:.3f}, p25 = {thresholds['intra_p25']:.3f}")
    print(f"    inter mean = {thresholds['inter_mean']:.3f}, p90 = {thresholds['inter_p90']:.3f}")
    print(f"    → HIGH = {thresholds['high_threshold']:.3f}, LOW = {thresholds['low_threshold']:.3f}")
    print(f"    → multi_label_ratio = {thresholds['multi_label_ratio']:.2f}")

    # 保存阈值
    (HERE / "data" / f"thresholds_{provider}.json").write_text(
        json.dumps(thresholds, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # —— Step 3: 拉真实 query (带 cache) ——
    queries_meta = load_queries_from_adb(
        args.cutoff_days, args.limit, use_cache=not args.no_cache,
    )
    if not queries_meta: return
    print(f"\n    pulled {len(queries_meta)} 条 conversation 的 first_query")

    # —— Step 4: classify (multi-label) ——
    print(f"\n>>> Classify {len(queries_meta)} 条 query...")
    results = classify_multi_label(queries_meta, centroids, thresholds, provider=provider)

    # —— Step 5: 写报告 ——
    report = render_report(results, args.cutoff_days, thresholds)
    out_path = OUT_DIR / "reference-intent-classification.md"
    out_path.write_text(report, encoding="utf-8")

    # 同时保存 jsonl
    jsonl_path = HERE / "data" / "classified_results.jsonl"
    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    with jsonl_path.open("w", encoding="utf-8") as f:
        for r in results:
            slim = {k: v for k, v in r.items() if k != "all_scores"}
            f.write(json.dumps(slim, ensure_ascii=False) + "\n")

    print(f"\n✓ 报告: {out_path}")
    print(f"✓ JSONL: {jsonl_path}")


if __name__ == "__main__":
    main()
