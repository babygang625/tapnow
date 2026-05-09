"""
对比 rule-based vs LLM-based 意图分类。

输入:
  - evals/output/ref_intent_v1/ref_intent_samples.jsonl (rule-based 标签)
  - evals/output/ref_intent_v1/llm_labels.jsonl (LLM 标签)

输出:
  - evals/output/ref_intent_v1/llm_vs_rule.md (主报告)
  - evals/output/ref_intent_v1/llm_intent_profile.md (按 LLM 标签的画像)
  - evals/output/ref_intent_v1/llm_samples_merged.jsonl (合并后的明细)

关键问题:
  1. rule-based 1606 条 AMB 在 LLM 眼里是什么意图？
  2. 各类 PM 意图的 rule vs LLM 覆盖差异？
  3. I11 叙事驱动（PM 没列的，我加的）占多少？
  4. session_role L2 维度的分布？
  5. 按 LLM 标签重做 §2.2 PM 期望对比
"""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path("evals/output/ref_intent_v1")

INTENT_NAMES = {
    "I01": "局部改图", "I02": "多图合成", "I03": "主体一致性生成",
    "I04": "风格/颜色/光影迁移", "I05": "背景/场景替换",
    "I06": "构图/尺寸/版式重排", "I07": "变体扩展",
    "I08": "系列图/分镜延展", "I09": "修复增强",
    "I10": "纯理解/提示词反推", "I11": "叙事/创作驱动 (新增)",
    "AMB": "ambiguous（模糊/无法判断）",
}
PM_INTENTS = ["I01", "I02", "I03", "I04", "I05",
              "I06", "I07", "I08", "I09", "I10"]
ALL_INTENTS = PM_INTENTS + ["I11", "AMB"]

PM_EXPECT = {
    "I01": {"read": "强需要", "analyze": "复杂图可需要"},
    "I02": {"read": "强需要", "analyze": "强建议"},
    "I03": {"read": "强需要", "analyze": "建议"},
    "I04": {"read": "需要", "analyze": "风格参考复杂时需要"},
    "I05": {"read": "强需要", "analyze": "建议"},
    "I06": {"read": "需要", "analyze": "可选"},
    "I07": {"read": "需要", "analyze": "可选"},
    "I08": {"read": "强需要", "analyze": "建议"},
    "I09": {"read": "强需要", "analyze": "问题不明确时需要"},
    "I10": {"read": "强需要", "analyze": "强建议"},
    "I11": {"read": "强需要 (推测)", "analyze": "建议 (推测)"},
}

READ_TOOLS = {"read_canvas_nodes", "inspect_canvas"}
GEN_KEY = ("gen_image", "generate_image")


def has_tool(tools, names):
    return any(t in names for t in tools)


def count_calls(tools, kws):
    return sum(1 for t in tools if any(k in t.lower() for k in kws))


def followup_label(next_query):
    if not next_query:
        return "no_followup"
    nq = next_query.strip()
    if any(s in nq for s in ["不对", "不行", "还是不", "完全不", "重新",
                              "重做", "都不", "不是", "没有", "搞错",
                              "理解不了"]):
        return "negative"
    if any(c in nq for c in ["改", "换成", "调整", "修改", "重新生成",
                              "去掉", "再生成", "再来", "稍微", "希望",
                              "请把", "需要"]):
        return "correction"
    if any(p in nq for p in ["好的", "可以", "不错", "perfect", "完美",
                              "ok", "OK", "棒", "确认"]):
        return "positive"
    return "neutral"


def main():
    # ── 加载 rule-based 数据 ──
    samples = {}
    for line in (ROOT / "ref_intent_samples.jsonl").open(encoding="utf-8"):
        r = json.loads(line)
        if r.get("is_ref_dep"):
            samples[r["run_id"]] = {
                "run_id": r["run_id"],
                "query": r.get("query"),
                "next_query": r.get("next_query"),
                "tools": r.get("tools") or [],
                "model": r.get("model"),
                "duration_ms": r.get("duration_ms"),
                "rule_intent": r.get("intent_primary") or "AMB",
                "rule_intent_hits": r.get("intent_hits") or [],
                "ref_evidence": r.get("ref_evidence"),
            }

    # ── 加载 LLM 标签（同 run_id 多次记录取最后的成功）──
    llm_labels = {}
    n_bad_lines = 0
    with (ROOT / "llm_labels.jsonl").open("rb") as f:
        for raw in f:
            try:
                line = raw.decode("utf-8")
                rec = json.loads(line)
            except (UnicodeDecodeError, json.JSONDecodeError):
                n_bad_lines += 1
                continue
            if rec.get("ok"):
                llm_labels[rec["run_id"]] = rec["label"]
    if n_bad_lines:
        print(f"  ⚠️ 跳过 {n_bad_lines} 条损坏行（并发写入冲突）")

    # 合并
    merged = []
    for rid, s in samples.items():
        ll = llm_labels.get(rid)
        if ll:
            s["llm_intent"] = ll.get("primary_intent", "AMB")
            s["llm_secondary"] = ll.get("secondary_intents", [])
            s["llm_session_role"] = ll.get("session_role", "")
            s["llm_narrative"] = ll.get("is_narrative_style", False)
            s["llm_confidence"] = ll.get("confidence", 0.0)
            s["llm_reasoning"] = ll.get("reasoning", "")
            merged.append(s)

    print(f"\n样本: rule={len(samples)}, llm-labeled={len(llm_labels)}, "
          f"merged={len(merged)}")

    # ── 写合并 JSONL ──
    out_jsonl = ROOT / "llm_samples_merged.jsonl"
    with out_jsonl.open("w", encoding="utf-8") as f:
        for s in merged:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")
    print(f"  ✓ 合并明细: {out_jsonl}")

    # ── 1. Rule vs LLM 主分布对比 ──
    rule_dist = Counter(s["rule_intent"] for s in merged)
    llm_dist = Counter(s["llm_intent"] for s in merged)
    print("\n[1] 主意图分布对比 (top 类)")
    print(f"  {'意图':<10} {'rule':>8} {'llm':>8}  {'差异':>8}")
    for iid in ALL_INTENTS:
        r = rule_dist.get(iid, 0)
        l = llm_dist.get(iid, 0)
        diff = l - r
        sym = "↑" if diff > 0 else ("↓" if diff < 0 else " ")
        print(f"  {iid} {INTENT_NAMES[iid][:6]:<6} "
              f"{r:>8} {l:>8}  {sym} {abs(diff):>5}")

    # ── 2. AMB 流向：rule=AMB 在 LLM 眼里是什么？──
    amb_flow = Counter()
    for s in merged:
        if s["rule_intent"] == "AMB":
            amb_flow[s["llm_intent"]] += 1
    print("\n[2] rule=AMB 的样本 → LLM 重新分类:")
    print(f"  原 AMB 总数: {sum(amb_flow.values())}")
    for iid, n in amb_flow.most_common():
        pct = n / max(1, sum(amb_flow.values())) * 100
        print(f"    → {iid} {INTENT_NAMES[iid]:<25} {n:>5} ({pct:>4.1f}%)")

    # ── 3. session_role 分布 ──
    role_dist = Counter(s["llm_session_role"] for s in merged)
    print("\n[3] session_role 分布:")
    for k, v in role_dist.most_common():
        print(f"  {k:<22} {v:>5} ({v/len(merged)*100:.1f}%)")

    # ── 4. 叙事 vs 产品语言 ──
    narr = sum(1 for s in merged if s["llm_narrative"])
    print(f"\n[4] is_narrative_style: 叙事 {narr} ({narr/len(merged)*100:.1f}%) "
          f"/ 产品规格 {len(merged)-narr}")

    # ── 5. 多意图共存（用 secondary_intents）──
    multi = [s for s in merged if len(s["llm_secondary"]) >= 1]
    print(f"\n[5] 多意图样本 (含 secondary): {len(multi)} "
          f"({len(multi)/len(merged)*100:.1f}%)")

    # ── 写 markdown ──
    write_markdown(merged, rule_dist, llm_dist, amb_flow, role_dist,
                   narr, multi)


def write_markdown(merged, rule_dist, llm_dist, amb_flow, role_dist,
                   narr, multi):
    md = ["# Rule-based vs LLM-based 意图分类对比\n",
          f"> 样本: {len(merged)} 条 reference-dependent (近 7 日 + 调过 gen_image)",
          f"> Rule: 自定义正则 (PM 10 类 + AMB)",
          f"> LLM: gemini-3.1-flash-lite (PM 10 类 + I11 叙事驱动 + AMB)\n"]

    # 1. 主分布对比
    md.append("## 1. 主意图分布：Rule vs LLM\n")
    md.append("| 意图 | 名称 | Rule | LLM | 变化 |")
    md.append("|------|------|-----:|----:|-----:|")
    for iid in ALL_INTENTS:
        r = rule_dist.get(iid, 0)
        l = llm_dist.get(iid, 0)
        diff = l - r
        if diff > 0:
            mark = f"**+{diff}** ↑"
        elif diff < 0:
            mark = f"**{diff}** ↓"
        else:
            mark = "0"
        md.append(f"| {iid} | {INTENT_NAMES[iid]} | {r} | {l} | {mark} |")

    # 2. AMB 流向
    total_amb = sum(amb_flow.values())
    md.append(f"\n## 2. ★ Rule=AMB 在 LLM 眼里的真实归属（n={total_amb}）\n")
    md.append("> 这是质疑 PM taxonomy 覆盖率最关键的证据。\n")
    md.append("| 重新分到 | 名称 | n | 占 AMB |")
    md.append("|---------|------|--:|------:|")
    for iid, n in amb_flow.most_common():
        pct = n / max(1, total_amb) * 100
        md.append(f"| {iid} | {INTENT_NAMES[iid]} | {n} | {pct:.1f}% |")

    rescued = total_amb - amb_flow.get("AMB", 0)
    md.append(f"\n→ **Rule=AMB 中有 {rescued} 条 ({rescued/max(1,total_amb)*100:.0f}%) "
              f"被 LLM 救出，给到了具体意图标签。**")
    md.append(f"→ LLM 仍判断为 AMB 的: {amb_flow.get('AMB', 0)} 条 "
              f"({amb_flow.get('AMB', 0)/max(1,total_amb)*100:.0f}%)")
    md.append(f"→ 其中 **I11 叙事驱动** 占 {amb_flow.get('I11', 0)} 条 "
              f"({amb_flow.get('I11', 0)/max(1,total_amb)*100:.0f}%) — "
              f"这是 PM 原 10 类没列、我建议新增的类")

    # 3. PM 各类的 rule 命中率
    md.append("\n## 3. PM 10 类的 Rule 召回率（Rule 漏报多少）\n")
    md.append("> 假设 LLM 是 ground truth，看 Rule 在每类的召回情况。\n")
    md.append("| 意图 | LLM (基准) | Rule 命中 | 召回率 |")
    md.append("|------|----------:|---------:|------:|")
    for iid in PM_INTENTS:
        l = llm_dist.get(iid, 0)
        # Rule 命中 = rule_intent == iid 且 LLM 也认为是 iid
        recall_hits = sum(1 for s in merged
                          if s["llm_intent"] == iid and s["rule_intent"] == iid)
        recall = recall_hits / max(1, l) * 100
        md.append(f"| {iid} {INTENT_NAMES[iid]} | {l} | {recall_hits} | "
                  f"**{recall:.0f}%** |")

    # 4. session_role 分布
    md.append(f"\n## 4. L2 会话角色分布（LLM 新维度）\n")
    md.append("| session_role | n | 占比 |")
    md.append("|------|--:|----:|")
    for k, v in role_dist.most_common():
        md.append(f"| {k} | {v} | {v/len(merged)*100:.1f}% |")

    # 5. is_narrative_style
    md.append(f"\n## 5. 叙事风格 vs 产品规格风格\n")
    md.append(f"- **叙事/创作风格**: {narr} ({narr/len(merged)*100:.1f}%)")
    md.append(f"- **产品规格风格**: {len(merged)-narr} "
              f"({(len(merged)-narr)/len(merged)*100:.1f}%)")
    md.append("\n→ 这与 docs/09 §3.3 推测的 ~57% 叙事比例可对照。\n")

    # 6. 按 LLM 标签做 PM 期望对比（重做 ref_intent_profile §2.2）
    md.append("\n## 6. ★ 按 LLM 标签：PM tool_expectation 实际差距（最有用！）\n")
    md.append("> 旧表用 rule 标签，覆盖只有 32%，本表用 LLM 全量准确标签 — 数字更可信。\n")
    md.append("| 意图 | n | read_canvas 实际 | PM 期望 | analyze 实际 | "
              "PM 期望 | avg gen_image | avg duration |")
    md.append("|------|--:|--:|------|--:|------|--:|--:|")
    for iid in ALL_INTENTS:
        bucket = [s for s in merged if s["llm_intent"] == iid]
        if not bucket or iid == "AMB":
            continue
        n = len(bucket)
        read_pct = sum(1 for s in bucket if has_tool(s["tools"], READ_TOOLS)) / n * 100
        analyze_pct = sum(1 for s in bucket
                          if count_calls(s["tools"], ("analyze",)) > 0) / n * 100
        avg_gen = sum(count_calls(s["tools"], GEN_KEY) for s in bucket) / n
        avg_dur = sum((s["duration_ms"] or 0) / 1000 for s in bucket) / n
        ex = PM_EXPECT.get(iid, {})
        md.append(f"| {iid} {INTENT_NAMES[iid][:8]} | {n} | "
                  f"{read_pct:.0f}% | {ex.get('read','-')} | "
                  f"{analyze_pct:.0f}% | {ex.get('analyze','-')} | "
                  f"{avg_gen:.2f} | {avg_dur:.0f}s |")

    # 7. 各意图不满率
    md.append("\n## 7. ★ 各意图不满率（按 LLM 标签）\n")
    md.append("| 意图 | n | negative | correction | neutral | positive | "
              "no_followup | 不满率 |")
    md.append("|------|--:|--:|--:|--:|--:|--:|--:|")
    for iid in ALL_INTENTS:
        bucket = [s for s in merged if s["llm_intent"] == iid]
        if not bucket or iid == "AMB":
            continue
        n = len(bucket)
        fu = Counter(followup_label(s.get("next_query")) for s in bucket)
        diss = (fu.get("negative", 0) + fu.get("correction", 0)) / n * 100
        md.append(f"| {iid} {INTENT_NAMES[iid][:8]} | {n} | "
                  f"{fu.get('negative',0)} | {fu.get('correction',0)} | "
                  f"{fu.get('neutral',0)} | {fu.get('positive',0)} | "
                  f"{fu.get('no_followup',0)} | **{diss:.0f}%** |")

    # 8. session_role × intent 联合分布
    md.append(f"\n## 8. session_role × primary_intent 热力（top 组合）\n")
    cross = Counter((s["llm_session_role"], s["llm_intent"]) for s in merged)
    md.append("| session_role | intent | n |")
    md.append("|------|------|--:|")
    for (role, iid), n in cross.most_common(20):
        md.append(f"| {role} | {iid} {INTENT_NAMES[iid][:6]} | {n} |")

    # 9. iterative_revision 详细：是不是用户最常做的事？
    iter_rev = [s for s in merged
                if s["llm_session_role"] == "iterative_revision"]
    md.append(f"\n## 9. iterative_revision 子集详情（n={len(iter_rev)}）\n")
    md.append("> 用户在迭代修订时最常做哪些意图？\n")
    iter_intent = Counter(s["llm_intent"] for s in iter_rev)
    md.append("| 意图 | n | 占该 role |")
    md.append("|------|--:|--------:|")
    for iid, n in iter_intent.most_common():
        md.append(f"| {iid} {INTENT_NAMES[iid]} | {n} | "
                  f"{n/max(1,len(iter_rev))*100:.0f}% |")
    iter_diss = sum(1 for s in iter_rev
                    if followup_label(s.get("next_query")) in
                    ("negative", "correction"))
    md.append(f"\n→ iterative_revision 整体不满率: "
              f"**{iter_diss/max(1,len(iter_rev))*100:.0f}%** "
              f"(预期会比 first_request 高，因为修订往往是问题不彻底解决)")

    # 10. confidence 分布
    md.append(f"\n## 10. LLM 置信度分布\n")
    conf_buckets = Counter()
    for s in merged:
        c = s["llm_confidence"]
        if c >= 0.95:   conf_buckets[">=0.95"] += 1
        elif c >= 0.9:  conf_buckets["0.90-0.95"] += 1
        elif c >= 0.8:  conf_buckets["0.80-0.90"] += 1
        elif c >= 0.7:  conf_buckets["0.70-0.80"] += 1
        else:           conf_buckets["<0.70"] += 1
    for k in [">=0.95", "0.90-0.95", "0.80-0.90", "0.70-0.80", "<0.70"]:
        v = conf_buckets.get(k, 0)
        md.append(f"- {k}: {v} ({v/len(merged)*100:.1f}%)")

    # 11. 各意图采样
    md.append("\n## 11. 各 LLM 意图样例（每类 5 条 + reasoning）\n")
    by_intent = defaultdict(list)
    for s in merged:
        by_intent[s["llm_intent"]].append(s)
    for iid in ALL_INTENTS:
        bucket = by_intent.get(iid, [])[:5]
        if not bucket:
            continue
        md.append(f"\n### {iid} {INTENT_NAMES[iid]} (n={len(by_intent[iid])})\n")
        for s in bucket:
            md.append(f"- `{s['run_id'][:8]}` Q: {(s.get('query') or '')[:160]}")
            md.append(f"  - LLM: primary=`{s['llm_intent']}` "
                      f"secondary=`{s['llm_secondary']}` "
                      f"role=`{s['llm_session_role']}` "
                      f"narr={s['llm_narrative']} conf={s['llm_confidence']}")
            md.append(f"  - reasoning: {s['llm_reasoning']}")
            md.append(f"  - rule 原判: `{s['rule_intent']}`")

    out = ROOT / "llm_vs_rule.md"
    out.write_text("\n".join(md), encoding="utf-8")
    print(f"\n✅ 主报告: {out}")


if __name__ == "__main__":
    main()
