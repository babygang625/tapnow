#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pipeline.py — 跑全量 query 分类 + 输出 PM taxonomy 完备性报告
================================================================

流程:
  1. 从 ADB 拉最近 14 天所有 conversation 的 first_query
  2. Gemini embedding → 跟 11 个 intent centroid 算余弦
  3. 输出报告，重点回答:
     - PM 10 类能覆盖多少真实 query？
     - 多少 query "找不到家"（top_score 偏低）？
     - 没命中的 query 长什么样？是不是 PM 漏的类别？

跑法:
  python reference_intent/pipeline.py
  python reference_intent/pipeline.py --cutoff-days 7
  python reference_intent/pipeline.py --limit 5000
"""
from __future__ import annotations

import argparse
import json
import sys
import warnings
from collections import Counter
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

from taxonomy import INTENT_BY_CODE, ANCHOR_QUERIES, NON_REFERENCE_ANCHOR_QUERIES
from method_embedding import (
    build_centroids, save_centroids, load_centroids,
    embed_texts, cosine_sim,
)

OUT_DIR = REPO_ROOT / "docs" / "scenarios"
OUT_DIR.mkdir(parents=True, exist_ok=True)


# ============================================================
# 1. 拉 14 天真实 query
# ============================================================

def load_queries_from_adb(cutoff_days: int = 14, limit: int = 50000) -> list[dict]:
    """每个 conversation 取 first_query 作为代表（用户最初意图最纯）。"""
    from prepare_pending import fetch_conversations, aggregate_conversations

    print(f">>> 从 ADB 拉最近 {cutoff_days} 天 runs (limit={limit})...")
    rows = fetch_conversations(days=cutoff_days, limit=limit)
    print(f"    {len(rows)} 条 raw runs，按 conversation 聚合...")
    convs = aggregate_conversations(rows)
    print(f"    {len(convs)} 条 conversation")

    out = []
    for c in convs:
        queries = c.get("queries") or []
        if not queries:
            continue
        first_q = queries[0]
        if not first_q or len(first_q) < 5:
            continue  # 太短的 query 跳过
        out.append({
            "conversation_id":  c["conversation_id"],
            "first_query":      first_q[:1000],   # 截断避免 embed token 过多
            "n_runs":           len(c.get("statuses") or []),
            "scenario_hint":    c.get("scenario_hint"),
            "primary_model":    c.get("primary_model"),
            "has_abandoned":    c.get("has_abandoned"),
            "has_failed":       c.get("has_failed"),
            "first_query_full": first_q,
            "all_tools":        c.get("all_tools") or [],
        })
    return out


# ============================================================
# 2. Classify + 报告
# ============================================================

# 阈值（基于 anchor self-validation 经验，real query 跑出来再调）
HIGH_CONF_THRESHOLD = 0.55   # >= 这个值，归类置信
LOW_CONF_THRESHOLD  = 0.45   # < 这个值，"找不到家"
BORDERLINE_MARGIN   = 0.03   # top1 - top2 < 这个值，borderline


def classify_queries(queries_meta: list[dict], centroids: dict) -> list[dict]:
    """批量打标 (带 disk cache)。"""
    texts = [q["first_query"] for q in queries_meta]
    print(f">>> Embed {len(texts)} 条真实 query...")
    embs = embed_texts(texts)

    out = []
    for meta, q_emb in zip(queries_meta, embs):
        scores = {code: cosine_sim(q_emb, c) for code, c in centroids.items()}
        sorted_intents = sorted(scores.items(), key=lambda x: -x[1])
        top1, top1_score = sorted_intents[0]
        top2, top2_score = sorted_intents[1]

        is_reference = (top1 != "non_reference")
        is_borderline = (top1_score - top2_score) < BORDERLINE_MARGIN
        # 置信度等级
        if top1_score >= HIGH_CONF_THRESHOLD:
            conf_level = "high"
        elif top1_score >= LOW_CONF_THRESHOLD:
            conf_level = "medium"
        else:
            conf_level = "low"  # 找不到家

        out.append({
            **meta,
            "top_intent":    top1,
            "top_score":     float(top1_score),
            "second_intent": top2,
            "second_score":  float(top2_score),
            "is_reference":  is_reference,
            "is_borderline": is_borderline,
            "conf_level":    conf_level,
            "all_scores":    {k: float(v) for k, v in scores.items()},
        })
    return out


# ============================================================
# 3. 报告生成
# ============================================================

def percentile(values, p):
    if not values: return 0
    s = sorted(values)
    return s[min(int(len(s) * p / 100), len(s) - 1)]


def render_report(results: list[dict], cutoff_days: int) -> str:
    n = len(results)
    L = []
    L.append(f"# Reference-Dependent Image Generation 意图打标 + PM Taxonomy 完备性检验")
    L.append("")
    L.append(f"> 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}  ·  "
             f"扫描范围: 最近 {cutoff_days} 天 / **{n}** 条 conversation 的 first_query  ·  "
             f"分类法: PM 11 类 + non_reference + ambiguous (距离阈值)  ·  "
             f"模型: gemini-embedding-001 (3072 dim)")
    L.append("")

    # ====================== TL;DR =====================
    L.append("## TL;DR — PM Taxonomy 完备性")
    L.append("")

    is_ref = sum(1 for r in results if r["is_reference"])
    n_high = sum(1 for r in results if r["is_reference"] and r["conf_level"] == "high")
    n_med  = sum(1 for r in results if r["is_reference"] and r["conf_level"] == "medium")
    n_low  = sum(1 for r in results if r["is_reference"] and r["conf_level"] == "low")
    n_non  = n - is_ref

    L.append(f"1. **{is_ref}/{n} ({is_ref/n*100:.1f}%) query 落入 reference-dependent 伞类**，"
             f"剩下 {n_non} 条是 non_reference（纯讨论 / 查询 / 无参考新建）")
    L.append("")
    L.append(f"2. **PM 10 类覆盖**:")
    L.append(f"   - 🟢 高置信归类（top_score ≥ {HIGH_CONF_THRESHOLD}）: **{n_high}** "
             f"({n_high/max(is_ref,1)*100:.0f}% of reference queries)")
    L.append(f"   - 🟡 中置信归类（{LOW_CONF_THRESHOLD} ≤ top_score < {HIGH_CONF_THRESHOLD}）: **{n_med}** "
             f"({n_med/max(is_ref,1)*100:.0f}%)")
    L.append(f"   - 🔴 低置信「找不到家」（top_score < {LOW_CONF_THRESHOLD}）: **{n_low}** "
             f"({n_low/max(is_ref,1)*100:.0f}%) ← PM 类别可能漏了的方向")
    L.append("")
    n_border = sum(1 for r in results if r["is_borderline"])
    L.append(f"3. **{n_border}/{n} ({n_border/n*100:.1f}%) borderline**（top1 跟 top2 距离差 < {BORDERLINE_MARGIN}），"
             f"建议 LLM 二审")
    L.append("")

    # ===== top_score 分布（让数据告诉我们阈值合不合理） ====
    scores_ref = [r["top_score"] for r in results if r["is_reference"]]
    L.append(f"4. **置信度分数分布（is_reference 子集，n={len(scores_ref)}）**：")
    if scores_ref:
        L.append(f"   - p10 = {percentile(scores_ref, 10):.3f}")
        L.append(f"   - p50 = {percentile(scores_ref, 50):.3f}")
        L.append(f"   - p90 = {percentile(scores_ref, 90):.3f}")
        L.append(f"   - max = {max(scores_ref):.3f}")
    L.append("")

    # ====================== 各 intent 分布 =====================
    L.append("## 各 intent 命中分布")
    L.append("")
    intent_dist = Counter(r["top_intent"] for r in results if r["is_reference"])
    L.append("| Intent | 中文标签 | 命中数 | 占比 |")
    L.append("|---|---|---|---|")
    for code, k in intent_dist.most_common():
        intent = INTENT_BY_CODE.get(code)
        zh = intent.label_zh if intent else "?"
        L.append(f"| `{code}` | {zh} | {k} | {k/max(is_ref,1)*100:.1f}% |")
    L.append(f"| `non_reference` | 不属于 reference 任务 | {n_non} | {n_non/n*100:.1f}% |")
    L.append("")

    # ===================== PM Taxonomy 完备性检查 =====================
    L.append("## ⭐ PM Taxonomy 完备性检验")
    L.append("")
    L.append(f"如果某条 query 的 top_score 很低，意味着它**不像 PM 列出的任何 anchor**——")
    L.append(f"要么它是真的不属于 reference 任务（应该被分到 non_reference 但 anchor 不够），")
    L.append(f"要么 PM 的 10 个类别**漏了一个真实存在的意图方向**。")
    L.append("")
    L.append(f"### 🔴 「找不到家」query 列表（top_score < {LOW_CONF_THRESHOLD}, n={n_low}）")
    L.append("")
    L.append("这是给 PM 看的——逐条评估「这条 query 真的不是 reference 任务，"
             "还是说我的 10 类漏了？」")
    L.append("")
    low_results = [r for r in results if r["conf_level"] == "low" and r["is_reference"]]
    low_results.sort(key=lambda x: x["top_score"])  # 最低分排在最前
    for i, r in enumerate(low_results[:30], 1):
        L.append(f"**{i}.** [conv `{r['conversation_id'][:8]}`, "
                 f"OSM={r['scenario_hint']}, model={r['primary_model']}, "
                 f"top_score={r['top_score']:.3f}]")
        L.append(f"")
        L.append(f"  Query: {r['first_query'][:300]}")
        L.append(f"")
        L.append(f"  最像但不太像 → `{r['top_intent']}` ({r['top_score']:.3f}) "
                 f"vs `{r['second_intent']}` ({r['second_score']:.3f})")
        L.append("")
    if len(low_results) > 30:
        L.append(f"…还有 {len(low_results) - 30} 条")
    L.append("")

    # ===================== Borderline =====================
    L.append("## 🟡 Borderline 候选（top1-top2 距离差小）")
    L.append("")
    border = [r for r in results if r["is_borderline"]]
    border.sort(key=lambda x: x["top_score"] - x["second_score"])
    L.append(f"共 **{len(border)}** 条，建议 LLM 精判。前 20 条:")
    L.append("")
    for i, r in enumerate(border[:20], 1):
        margin = r["top_score"] - r["second_score"]
        L.append(f"**{i}.** [{r['conversation_id'][:8]}, margin={margin:.3f}] "
                 f"`{r['top_intent']}` ({r['top_score']:.3f}) vs "
                 f"`{r['second_intent']}` ({r['second_score']:.3f})")
        L.append(f"")
        L.append(f"  Query: {r['first_query'][:200]}")
        L.append("")

    # ===================== 后续动作 =====================
    L.append("## 后续动作")
    L.append("")
    L.append("1. **PM review 上面 30 条「找不到家」query**：")
    L.append("   - 如果 ≥ 50% 真的是 reference 任务但不属于 10 类 → 加新 intent")
    L.append("   - 如果 ≥ 50% 不是 reference 任务 → 给 non_reference 多加 anchor")
    L.append("")
    L.append("2. **跑 LLM 精判 borderline**：")
    L.append("   ```bash")
    L.append("   python reference_intent/method_llm.py --input borderline.jsonl")
    L.append("   ```")
    L.append("")
    L.append("3. **校准阈值**：")
    L.append("   现 HIGH=0.55 / LOW=0.45 是初值。看上面分数分布 p10 / p50 决定调整。")
    L.append("")

    return "\n".join(L)


# ============================================================
# 4. 主流程
# ============================================================

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cutoff-days", type=int, default=14)
    ap.add_argument("--limit", type=int, default=50000, help="ADB 拉取上限")
    ap.add_argument("--rebuild-centroids", action="store_true",
                    help="强制重新 embed anchor 重建 centroid")
    args = ap.parse_args()

    provider = "gemini"  # 默认走 Gemini

    # —— Step 1: build / load centroids ——
    if not args.rebuild_centroids:
        centroids = load_centroids(provider)
        if centroids:
            print(f">>> 加载已有 centroid: {list(centroids.keys())}")
    if args.rebuild_centroids or not centroids:
        centroids = build_centroids(provider=provider)
        save_centroids(centroids, provider)

    # —— Step 2: 拉真实 query ——
    queries_meta = load_queries_from_adb(args.cutoff_days, args.limit)
    if not queries_meta:
        print("⚠️  没拉到 query")
        return
    print(f"    pulled {len(queries_meta)} 条 conversation 的 first_query\n")

    # —— Step 3: classify ——
    results = classify_queries(queries_meta, centroids)

    # —— Step 4: 写报告 ——
    report = render_report(results, args.cutoff_days)
    out_path = OUT_DIR / "reference-intent-classification.md"
    out_path.write_text(report, encoding="utf-8")

    # 同时保存 jsonl 便于后续 LLM 处理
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
