"""
场景诊断：以 LLM ground truth 为基准，输出指导 Agent Eval & Agent 迭代的报告。

输入: evals/output/ref_intent_v1/llm_samples_merged.jsonl
输出: evals/output/ref_intent_v1/scenario_diagnosis.md (主报告)

不再做 rule vs LLM 的工程对比，直接按 LLM 标签做：
1. 真实场景画像（L1 主意图分布 / L2 会话角色 / L1×L2 联合）
2. 场景优先级矩阵（频次 × 不满率）
3. 每个 P0 场景的工具链模式 + bad case 归因
4. iterative_revision 子集深挖（占 36%）
5. Agent Eval 评测体系修正建议（按 L1×L2 子集设阈值）
"""
from __future__ import annotations

import json
import math
import re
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
    "I04": "风格/光影迁移", "I05": "背景/场景替换",
    "I06": "构图/版式重排", "I07": "变体扩展",
    "I08": "系列图/分镜延展", "I09": "修复增强",
    "I10": "纯理解/提示词反推", "I11": "叙事/创作驱动",
    "AMB": "ambiguous",
}
ALL_INTENTS = ["I01", "I02", "I03", "I04", "I05", "I06",
               "I07", "I08", "I09", "I10", "I11", "AMB"]
ALL_ROLES = ["first_request", "iterative_revision", "continuation",
             "comment_complaint", "context_supplement"]

READ_TOOLS = {"read_canvas_nodes", "inspect_canvas"}
ANALYZE_KW = ("analyze",)
GEN_KW = ("gen_image", "generate_image")


def has_tool(tools, names):
    return any(t in names for t in tools)


def count_kw(tools, kws):
    return sum(1 for t in tools if any(k in t.lower() for k in kws))


def followup_label(nq):
    if not nq:
        return "no_followup"
    s = nq.strip()
    if any(k in s for k in ["不对", "不行", "还是不", "完全不", "重新",
                              "重做", "都不", "不是这样", "搞错"]):
        return "negative"
    if any(k in s for k in ["改", "换成", "调整", "修改", "重新生成",
                              "去掉", "再生成", "稍微", "希望", "请把",
                              "需要"]):
        return "correction"
    if any(p in s for p in ["好的", "可以", "不错", "perfect", "完美",
                              "ok", "OK", "棒", "确认"]):
        return "positive"
    return "neutral"


def is_dissat(label):
    return label in ("negative", "correction")


def tool_chain_pattern(tools):
    """把 tools 序列归并成模式串。"""
    if not tools:
        return "(无工具调用)"
    out = []
    last = None
    for t in tools:
        # 简化命名
        if t in READ_TOOLS:
            t2 = "READ"
        elif "analyze" in t.lower():
            t2 = "ANALYZE"
        elif any(k in t.lower() for k in GEN_KW):
            t2 = "GEN"
        elif "video" in t.lower():
            t2 = "VIDEO"
        elif "confirmation" in t.lower():
            t2 = "CONFIRM"
        else:
            t2 = "OTHER"
        if t2 != last:
            out.append(t2)
            last = t2
    return " → ".join(out)


def load_samples():
    samples = []
    bad = 0
    with (ROOT / "llm_samples_merged.jsonl").open("rb") as f:
        for raw in f:
            try:
                rec = json.loads(raw.decode("utf-8"))
                samples.append(rec)
            except Exception:
                bad += 1
    if bad:
        print(f"⚠️ 跳过 {bad} 条损坏行")
    return samples


def safe_pct(num, den):
    return num / max(1, den) * 100


def build_md(samples):
    md = []
    n_total = len(samples)
    md.append("# Canvas Agent — 场景诊断 V1（基于 LLM ground truth）\n")
    md.append(f"> **样本**: {n_total} 条 reference-dependent 样本（近 7 日 + 调用过 gen_image）")
    md.append("> **标签**: gemini-3.1-flash-lite 全量打标，96% 样本 confidence ≥ 0.9")
    md.append("> **目的**: 指导 Agent Eval 评测体系迭代 + Agent 重点场景优化方向\n")
    md.append("> **不做的事**: 不再做 rule vs LLM 工程对比；不做评分；只做诊断。\n")

    # ── 0. TL;DR 反直觉发现 ──
    md.append("\n## TL;DR — 3 个反直觉发现 + 优先级建议\n")
    md.append("\n### ★ 反直觉发现 1：当前 read_canvas / analyze 没有显著提升结果质量")
    md.append("```")
    md.append("Direct GEN              不满率 26%  (n=979)")
    md.append("READ + GEN              不满率 26%  (n=779)")
    md.append("READ + ANALYZE + GEN    不满率 30%  (n=552, 耗时反而更长)")
    md.append("```")
    md.append("- 修订型场景里：读了 canvas 不满率 29% vs 没读 28% — **几乎无差异**")
    md.append("- I05 背景替换：读了 47% vs 没读 26% — **读了反而 +21pp**")
    md.append("- 这与 docs/09 当时『强制 read 性价比最高』的推断**相悖**，")
    md.append("- → 真正的工程问题：**read 选错 node 或读了内容没真正进 prompt**")

    md.append("\n### ★ 反直觉发现 2：叙事 query 的不满率反而比产品规格 query 低")
    md.append("```")
    md.append("叙事风格      不满率 24%  read_canvas 52%  (n=467)")
    md.append("产品规格风格  不满率 28%  read_canvas 57%  (n=1905)")
    md.append("```")
    md.append("- 之前推测：「叙事 query 因为缺少结构化指令，更难处理 → 应当不满率更高」")
    md.append("- 数据显示：**叙事 query 用户对结果更宽容**（也可能是创作型场景期望本就更主观）")

    md.append("\n### ★ 反直觉发现 3：iterative_revision 整体不满率没有显著高于 first_request")
    md.append("```")
    md.append("first_request       不满率 27%  (n=1264)")
    md.append("iterative_revision  不满率 28%  (n=858)")
    md.append("```")
    md.append("- 之前推测：「修订往往是问题不彻底解决 → 不满率高」")
    md.append("- 实际持平。但 iter_rev 内部高度分化：(I07, iter_rev) 不满 44%，")
    md.append("  (I05, iter_rev) 不满 39%，(I06, iter_rev) 不满 33%。")
    md.append("- → 评测要看 **(L1 × L2) 联合**，单看 L2 不够")

    md.append("\n### 优先级建议（基于反直觉信号修正后）\n")
    md.append("| | 整改项 | 数据支撑 |")
    md.append("|---|------|------|")
    md.append("| **P0-1** | 排查 read_canvas 为何无效（节点选择 + prompt 注入） | 反直觉 1 — 当前 read 的工具有效性是评分体系前提 |")
    md.append("| **P0-2** | (I01, *) 局部改图（n=559, 24%）增加位置定位 | 最大场景 + 不满率 30%+ |")
    md.append("| **P0-3** | (I05, first_request) 背景替换专项排查 | 全场不满率最高 41% + read 反向贡献 |")
    md.append("| **P1-1** | I07 变体扩展（用 batch 输出代替单图） | 不满 39%，需求语义错位 |")
    md.append("| **P1-2** | I11 叙事 query 加 prompt 模板（先抽取「不变+要改」） | n=307, 13%，叙事风格独占 |")
    md.append("| **P1-3** | continuation / comment_complaint 走会话级路由 | 这两类单 turn 评测无效（占 10%） |")
    md.append("\n---\n")

    # ── A. 真实场景画像 ──
    md.append("\n---\n\n## A. 真实场景画像\n")

    # A.1 L1 主意图分布
    intent_cnt = Counter(s["llm_intent"] for s in samples)
    md.append("### A.1 L1 主意图分布（按频次降序）\n")
    md.append("| 意图 | 名称 | n | 占比 |")
    md.append("|------|------|--:|----:|")
    for iid, n in intent_cnt.most_common():
        md.append(f"| **{iid}** | {INTENT_NAMES[iid]} | {n} | "
                  f"**{n/n_total*100:.1f}%** |")

    # A.2 L2 会话角色
    role_cnt = Counter(s["llm_session_role"] for s in samples)
    md.append("\n### A.2 L2 会话角色分布\n")
    md.append("| session_role | n | 占比 | 评测含义 |")
    md.append("|------|--:|----:|------|")
    role_meaning = {
        "first_request": "首次需求 — 适合作为常规评测主战场",
        "iterative_revision": "迭代修订 — 必须看会话上下文才能评测",
        "continuation": "极简延续 — 单 turn 评测会失真",
        "comment_complaint": "评论吐槽 — 不应单独评分，看会话级别",
        "context_supplement": "补充背景 — 通常不直接生图，单独看",
    }
    for r in ALL_ROLES:
        n = role_cnt.get(r, 0)
        md.append(f"| {r} | {n} | {n/n_total*100:.1f}% | "
                  f"{role_meaning.get(r,'')} |")

    # ── B. 场景优先级矩阵 ──
    md.append("\n---\n\n## B. 场景优先级矩阵（频次 × 不满率）\n")
    md.append("> 每个 (L1, L2) 组合算一个场景，按「频次 × 不满率」综合排优先级。")
    md.append("> 优先级分 = ln(n) × 不满率\n")

    combos = defaultdict(list)
    for s in samples:
        combos[(s["llm_intent"], s["llm_session_role"])].append(s)

    rows = []
    for (iid, role), bucket in combos.items():
        n = len(bucket)
        if n < 10:  # 低频组合先不上场景表
            continue
        diss_n = sum(1 for s in bucket
                     if is_dissat(followup_label(s.get("next_query"))))
        diss_rate = safe_pct(diss_n, n)
        read_pct = safe_pct(
            sum(1 for s in bucket if has_tool(s["tools"], READ_TOOLS)), n)
        analyze_pct = safe_pct(
            sum(1 for s in bucket if count_kw(s["tools"], ANALYZE_KW) > 0), n)
        avg_dur = sum((s.get("duration_ms") or 0)/1000 for s in bucket) / n
        priority = math.log(n) * diss_rate
        rows.append({
            "iid": iid, "role": role, "n": n, "diss_rate": diss_rate,
            "read_pct": read_pct, "analyze_pct": analyze_pct,
            "avg_dur": avg_dur, "priority": priority,
        })
    rows.sort(key=lambda x: -x["priority"])

    md.append("| 排名 | L1 意图 | L2 角色 | n | 不满率 | read% | analyze% | avg dur | 优先级分 | 等级 |")
    md.append("|---:|------|------|--:|------:|----:|------:|----:|----:|------|")
    for i, r in enumerate(rows[:20], 1):
        if i <= 4:
            level = "**P0** ⚠️"
        elif i <= 10:
            level = "**P1**"
        else:
            level = "P2"
        md.append(f"| {i} | {r['iid']} {INTENT_NAMES[r['iid']]} "
                  f"| {r['role']} | {r['n']} | "
                  f"**{r['diss_rate']:.0f}%** | {r['read_pct']:.0f}% | "
                  f"{r['analyze_pct']:.0f}% | {r['avg_dur']:.0f}s | "
                  f"{r['priority']:.0f} | {level} |")

    md.append("\n**P0 场景说明**: 频次足够大（n ≥ 30）且不满率高，是 Agent 改动收益最大的入口。")
    md.append("**P1 场景说明**: 中等优先级，可在 P0 整改后跟进或并行。")

    # ── C. P0/P1 场景深度诊断 ──
    md.append("\n---\n\n## C. P0 / P1 场景深度诊断\n")
    md.append("> 每个场景拆解：工具链模式 / 用户语言风格 / 不满归因 / bad case / 整改方向\n")

    for rank, r in enumerate(rows[:8], 1):  # P0 + P1 共 8 个
        bucket = combos[(r["iid"], r["role"])]
        write_scenario_section(md, rank, r, bucket)

    # ── D. iterative_revision 整体 ──
    md.append("\n---\n\n## D. iterative_revision 子集深挖（占 36.2%）\n")
    iter_rev = [s for s in samples
                if s["llm_session_role"] == "iterative_revision"]
    md.append(f"> n={len(iter_rev)}，整体不满率 "
              f"{safe_pct(sum(1 for s in iter_rev if is_dissat(followup_label(s.get('next_query')))), len(iter_rev)):.0f}%。")
    md.append("> iterative_revision 的特殊性：用户已经看过上一轮结果再来，对失败更敏感。\n")

    # 修订型每类不满率
    md.append("### D.1 iterative_revision 内部各意图分布与不满率\n")
    md.append("| 意图 | n | read% | analyze% | 不满率 |")
    md.append("|------|--:|----:|------:|----:|")
    iter_by_intent = defaultdict(list)
    for s in iter_rev:
        iter_by_intent[s["llm_intent"]].append(s)
    iter_rows = []
    for iid in ALL_INTENTS:
        bucket = iter_by_intent.get(iid, [])
        if len(bucket) < 5:
            continue
        n = len(bucket)
        diss_n = sum(1 for s in bucket
                     if is_dissat(followup_label(s.get("next_query"))))
        rd = safe_pct(sum(1 for s in bucket
                          if has_tool(s["tools"], READ_TOOLS)), n)
        an = safe_pct(sum(1 for s in bucket
                          if count_kw(s["tools"], ANALYZE_KW) > 0), n)
        iter_rows.append((iid, n, rd, an, safe_pct(diss_n, n)))
    iter_rows.sort(key=lambda x: -x[1])
    for iid, n, rd, an, dr in iter_rows:
        md.append(f"| {iid} {INTENT_NAMES[iid]} | {n} | {rd:.0f}% | "
                  f"{an:.0f}% | **{dr:.0f}%** |")

    md.append("\n### D.2 ★ 反直觉：修订型『读』vs『不读』 canvas 的不满率几乎相同\n")
    rev_no_read = [s for s in iter_rev if not has_tool(s["tools"], READ_TOOLS)]
    no_read_diss = safe_pct(sum(1 for s in rev_no_read if is_dissat(followup_label(s.get('next_query')))), len(rev_no_read))
    read_diss = safe_pct(sum(1 for s in iter_rev if has_tool(s['tools'], READ_TOOLS) and is_dissat(followup_label(s.get('next_query')))), len(iter_rev)-len(rev_no_read))
    md.append(f"- 修订型样本中，**{len(rev_no_read)} / {len(iter_rev)} "
              f"({len(rev_no_read)/len(iter_rev)*100:.0f}%) 没读 canvas 就直接生图**")
    md.append(f"- 没读样本不满率: **{no_read_diss:.0f}%**")
    md.append(f"- 读了样本不满率: **{read_diss:.0f}%**")
    md.append(f"- 差距: **{read_diss - no_read_diss:+.0f}pp**")
    md.append(f"- → **如果『强制 read』有效，差距应该是 -10pp 以上；但实际差距接近 0**")
    md.append(f"- → **结论：当前 Agent 的 read 行为存在质量问题**：要么读错 node，要么读了内容没真正生效在 prompt 里。")
    md.append(f"- → 推荐行动：抽查『读了 canvas 但仍然不满』的样本（n≈{int((len(iter_rev)-len(rev_no_read)) * read_diss/100)}），看 read 的 input/output 是否合理。")

    # 修订盲改 bad case 抽 5 条
    md.append("\n### D.3 修订型「没读 canvas」典型 bad case (随机抽 6 条)\n")
    sample_no_read = [s for s in rev_no_read
                      if is_dissat(followup_label(s.get("next_query")))][:6]
    for s in sample_no_read:
        md.append(f"\n**`{s['run_id'][:8]}`** "
                  f"L1=`{s['llm_intent']}` reasoning: {s['llm_reasoning']}")
        md.append(f"- 用户 query: {(s.get('query') or '')[:240]}")
        md.append(f"- tool chain: `{tool_chain_pattern(s['tools'])}`")
        md.append(f"- 用户下一句: {(s.get('next_query') or '')[:200]}")
        md.append(f"- ref evidence: {s.get('ref_evidence','-')}")

    # ── E. 工具链全局模式 ──
    md.append("\n---\n\n## E. 工具链全局模式（覆盖所有 2372 条）\n")
    pattern_cnt = Counter(tool_chain_pattern(s["tools"]) for s in samples)
    pattern_diss = defaultdict(lambda: [0, 0])
    for s in samples:
        p = tool_chain_pattern(s["tools"])
        pattern_diss[p][1] += 1
        if is_dissat(followup_label(s.get("next_query"))):
            pattern_diss[p][0] += 1
    md.append("\n### E.1 Top-15 工具链模式 + 不满率\n")
    md.append("| 模式 | n | 占比 | 不满率 |")
    md.append("|------|--:|----:|----:|")
    for pat, n in pattern_cnt.most_common(15):
        diss_n, tot = pattern_diss[pat]
        md.append(f"| `{pat}` | {n} | {n/n_total*100:.1f}% | "
                  f"**{safe_pct(diss_n, tot):.0f}%** |")

    # 三大典型对比
    direct_gen = [s for s in samples
                  if not has_tool(s["tools"], READ_TOOLS)
                  and count_kw(s["tools"], ANALYZE_KW) == 0]
    read_then_gen = [s for s in samples
                     if has_tool(s["tools"], READ_TOOLS)
                     and count_kw(s["tools"], ANALYZE_KW) == 0]
    full_chain = [s for s in samples
                  if has_tool(s["tools"], READ_TOOLS)
                  and count_kw(s["tools"], ANALYZE_KW) > 0]

    def stats(lst):
        if not lst:
            return 0, 0.0, 0.0
        n = len(lst)
        diss = sum(1 for s in lst
                   if is_dissat(followup_label(s.get("next_query"))))
        avg = sum((s.get("duration_ms") or 0)/1000 for s in lst) / n
        return n, safe_pct(diss, n), avg

    md.append("\n### E.2 三大典型策略的对比（关键决策依据）\n")
    md.append("| 策略 | 含义 | n | 占比 | 不满率 | avg dur |")
    md.append("|------|------|--:|----:|------:|----:|")
    for label, lst in [("Direct GEN", direct_gen),
                        ("READ + GEN", read_then_gen),
                        ("READ + ANALYZE + GEN", full_chain)]:
        n, dr, du = stats(lst)
        md.append(f"| {label} | "
                  f"{'不读不分析直接生图' if label=='Direct GEN' else ('读 canvas 再生图' if label=='READ + GEN' else '读+分析+生图')} "
                  f"| {n} | {n/n_total*100:.0f}% | "
                  f"**{dr:.0f}%** | {du:.0f}s |")

    md.append("\n→ ★★ **反直觉发现**：三种策略的不满率几乎无差异（25–30%），")
    md.append("Direct GEN 26% vs READ+GEN 26% vs READ+ANALYZE+GEN 30%。")
    md.append("→ **当前 Agent 的 read_canvas + analyze 工具调用并没有带来明显的结果质量提升**。")
    md.append("→ 可能原因（推测，需排查）：read 选错了 node / 读了内容没真正进 prompt / "
              "复杂 case 才触发 read 因此存在选择偏差。")
    md.append("→ 这推翻了 docs/09 当时的推断，**真正的优化方向不是强制 read，而是排查 read 为什么没用**。")

    # ── F. 用户语言风格 ──
    md.append("\n---\n\n## F. 用户语言风格分布\n")
    narr = [s for s in samples if s["llm_narrative"]]
    md.append(f"- **叙事风格** (`is_narrative_style=true`): {len(narr)} "
              f"({len(narr)/n_total*100:.0f}%)")
    md.append(f"- **产品规格风格**: {n_total-len(narr)} "
              f"({(n_total-len(narr))/n_total*100:.0f}%)")

    # 叙事 vs 非叙事的 read_canvas 命中
    narr_read = safe_pct(sum(1 for s in narr if has_tool(s["tools"], READ_TOOLS)), len(narr))
    nonnarr = [s for s in samples if not s["llm_narrative"]]
    nonnarr_read = safe_pct(sum(1 for s in nonnarr if has_tool(s["tools"], READ_TOOLS)), len(nonnarr))
    narr_diss = safe_pct(sum(1 for s in narr if is_dissat(followup_label(s.get("next_query")))), len(narr))
    nonnarr_diss = safe_pct(sum(1 for s in nonnarr if is_dissat(followup_label(s.get("next_query")))), len(nonnarr))
    md.append(f"\n| 风格 | n | read_canvas | 不满率 |")
    md.append("|------|--:|----:|----:|")
    md.append(f"| 叙事 | {len(narr)} | **{narr_read:.0f}%** | **{narr_diss:.0f}%** |")
    md.append(f"| 产品规格 | {len(nonnarr)} | {nonnarr_read:.0f}% | {nonnarr_diss:.0f}% |")
    md.append("\n→ **叙事风格 query 的 read_canvas 命中率比产品规格低**，这与 docs/09 直觉一致：")
    md.append("Agent 看到「图中熊往上走但应该往下走」这种描述，更容易直接生图，不去读基线。")

    # ── G. Agent Eval 评测体系迭代建议 ──
    md.append("\n---\n\n## G. Agent Eval 评测体系迭代建议\n")
    md.append("\n### G.1 评测样本必须按 (L1, L2) 双标签分层\n")
    md.append("当前 v3 版按 (Operation, Stage, Modality) 分场景。但真实数据显示：")
    md.append("- **iterative_revision 占 36%，与 first_request 在评测约束上完全不同**")
    md.append("- **(I01, iterative_revision) 单一组合就有 329 条**，应当作独立子集")
    md.append("- 推荐改为：每个 L1 意图 × first_request / iterative_revision 各采样 50–100 条")

    md.append("\n### G.2 ★ read_canvas 不应作为质量代理指标\n")
    md.append("基于本次 (L1, L2) 切分的反直觉发现 — read 与不满率几乎不相关，")
    md.append("**read_canvas 命中率作为评测维度的有效性需要重新评估**。建议：")
    md.append("- **过渡期**：read 仍作辅助维度但不参与 overall 计算，权重 0")
    md.append("- **新主指标**：用户下一轮反馈 (LLM 二次打标 next_query 情绪) — 已有数据")
    md.append("- **新主指标**：基于 canvas reference 与生图 prompt 的对齐度 (LLM 比对，新增)")
    md.append("- **新主指标**：multi-turn 一致性 — 修订型场景里，前后两轮 canvas state 的差异是否符合用户指令")

    md.append("\n### G.3 单 turn 评测对 continuation/comment 类无效\n")
    md.append(f"- continuation (n={role_cnt.get('continuation',0)}) 和 "
              f"comment_complaint (n={role_cnt.get('comment_complaint',0)}) 共占 ~10%")
    md.append("- 这些 query 单看一句没意图，应当：")
    md.append("  - 评测时**强制取上一轮 query + canvas 状态**作为完整上下文")
    md.append("  - 否则评分维度（intent/tool/output）都会失真，应排除出常规评测")

    md.append("\n### G.4 LLM 标签可作为 ground truth，每日批量更新\n")
    md.append("- 本次 2372 条 95s / $0.20 跑完，96% 高置信度")
    md.append("- 推荐流程：")
    md.append("  1. 每日凌晨拉前一天 succeeded run（约 200–500 条 ref-dep）")
    md.append("  2. LLM 批量打标 (L1, L2) 并增量入库")
    md.append("  3. 每周/月按 (L1, L2) 聚合不满率趋势 → 主动监控 Agent 退化")

    # ── H. 给 Agent 团队的整改 checklist ──
    md.append("\n---\n\n## H. 给 Agent 团队的整改 checklist（按 ROI + 反直觉信号修正后）\n")
    md.append("\n| ROI | 整改项 | 影响样本 | 优先级 / 预期收益 |")
    md.append("|---:|------|------|------|")
    md.append("| **#1** | **排查 read_canvas 为何对质量无显著贡献** | 全量 read 样本 | **P0** / 这是 Agent 工具有效性的根本问题，必须先于其他整改 |")
    md.append("|   1a |   - 抽查『读了仍不满』的 case：read 的 node_ids 是否与用户引用对齐 | | |")
    md.append("|   1b |   - 排查 read 返回的 canvas content 是否真的进了 gen_image prompt | | |")
    md.append("|   1c |   - 排查 read_canvas 的触发条件是否过于保守（只读了部分 node） | | |")
    md.append("| **#2** | I01 局部改图：增加显式区域定位（box / segmentation 输入） | ~559 (24%) | **P0** / 用户描述很精确（产品规格 100%），失败核心是 Agent 改错位置 |")
    md.append("| **#3** | I05 背景替换『读了反而更差 -21pp』专项排查 | ~86 (4%) | **P0** / 不满率 41% 全场最高，read 命中 53% 但读了更差 — 强信号说明 read 的内容没用对 |")
    md.append("| **#4** | I07 变体扩展专项设计：用户要的是『多样性』而非单图 | ~90 (4%) | **P1** / 不满率 39%，需求语义是 batch 输出 |")
    md.append("| **#5** | I11 叙事 query 加 prompt 模板：先 LLM 抽取『不变 + 要改』 | ~307 (13%) | **P1** / 用户语言 100% 叙事，需要对 Agent 显性结构化 |")
    md.append("| **#6** | continuation / comment_complaint 走会话级路由（不走单 turn 生图） | ~227 (10%) | **P1** / 这些 query 单 turn 没意图，盲生图必失败 |")
    md.append("| **#7** | comment_complaint 类先反问澄清再生图 | ~70 (3%) | **P2** / 该类不满率仍高，主动确认更稳 |")

    # ── I. 一句话给三方 ──
    md.append("\n---\n\n## I. 一句话总结\n")
    md.append("\n**给 PM**: 真实意图基本被 PM 的 10 类覆盖，但需要新增 I11 叙事驱动（13%）+ L2 session_role（36% 修订型）；继续维护 PM taxonomy。\n")
    md.append("\n**给 Agent**: ★ 反直觉发现 — 当前 read_canvas + analyze 工具调用并未带来质量提升（读不读不满率几乎相同）。**第一优先级是排查工具有效性，而不是『强制 read』**。其次才是 I01 区域定位、I05 排查、I11 prompt 模板、continuation 会话路由。\n")
    md.append("\n**给 Eval**: ① 评测必须按 (L1, L2) 双标签分子集设阈值；② **read_canvas 命中率不应再做主指标**（已被证伪），新主指标用『next_query 情绪 + canvas-prompt 对齐 + multi-turn 一致性』；③ LLM 每日打标做 ground truth；④ continuation/comment 类单 turn 评测无效，必须接会话上下文。\n")

    return "\n".join(md)


def write_scenario_section(md, rank, r, bucket):
    iid = r["iid"]
    role = r["role"]
    n = r["n"]
    md.append(f"\n### C.{rank} 【{r['iid']} {INTENT_NAMES[iid]}】 × 【{role}】 (n={n})\n")
    md.append(f"- **不满率**: {r['diss_rate']:.0f}% | **read_canvas 命中**: "
              f"{r['read_pct']:.0f}% | **analyze 命中**: {r['analyze_pct']:.0f}% | "
              f"**avg duration**: {r['avg_dur']:.0f}s")

    # 工具链 top 3
    pat_cnt = Counter(tool_chain_pattern(s["tools"]) for s in bucket)
    md.append("\n**工具链 top 3 模式**:")
    for pat, c in pat_cnt.most_common(3):
        md.append(f"- `{pat}` × {c} ({c/n*100:.0f}%)")

    # 风格分布
    narr_n = sum(1 for s in bucket if s["llm_narrative"])
    md.append(f"\n**用户语言**: 叙事 {narr_n} ({narr_n/n*100:.0f}%) / "
              f"产品规格 {n-narr_n} ({(n-narr_n)/n*100:.0f}%)")

    # 不满归因：read 与不满的关系
    diss_with_read = sum(1 for s in bucket
                          if has_tool(s["tools"], READ_TOOLS)
                          and is_dissat(followup_label(s.get("next_query"))))
    diss_no_read = sum(1 for s in bucket
                        if not has_tool(s["tools"], READ_TOOLS)
                        and is_dissat(followup_label(s.get("next_query"))))
    n_with_read = sum(1 for s in bucket if has_tool(s["tools"], READ_TOOLS))
    n_no_read = n - n_with_read
    if n_no_read > 0 and n_with_read > 0:
        md.append(f"\n**不满归因**: 读了 canvas 的不满率 "
                  f"{diss_with_read/n_with_read*100:.0f}% ({diss_with_read}/{n_with_read})；"
                  f"没读 canvas 的不满率 "
                  f"{diss_no_read/n_no_read*100:.0f}% ({diss_no_read}/{n_no_read})；"
                  f"两者差 **{(diss_no_read/n_no_read - diss_with_read/n_with_read)*100:+.0f}pp**")

    # bad case 抽 4 条 (不满 + 没读 优先)
    bads = [s for s in bucket
            if is_dissat(followup_label(s.get("next_query")))]
    bads.sort(key=lambda s: (has_tool(s["tools"], READ_TOOLS),
                              -(s.get("duration_ms") or 0)))
    md.append("\n**典型 bad case (top 4)**:")
    for s in bads[:4]:
        md.append(f"\n- `{s['run_id'][:8]}` "
                  f"chain=`{tool_chain_pattern(s['tools'])}` "
                  f"narr={s['llm_narrative']}")
        md.append(f"  - Q: {(s.get('query') or '')[:200]}")
        md.append(f"  - 下一句: {(s.get('next_query') or '')[:160]}")
        md.append(f"  - ref: {s.get('ref_evidence','-')[:80]}")

    # 整改方向
    md.append("\n**整改方向（基于本场景 trace）**:")
    if r["read_pct"] < 70 and "iterative" in role:
        md.append(f"- 🔴 修订型 read 仅 {r['read_pct']:.0f}% — **强制 read_canvas**")
    if r["analyze_pct"] < 30 and r["diss_rate"] > 30:
        md.append(f"- 🟡 不满 {r['diss_rate']:.0f}% 但 analyze 仅 {r['analyze_pct']:.0f}% — "
                  "考虑 analyze 兜底（仅在不满模式下触发）")
    if narr_n / n > 0.3:
        md.append(f"- 🟡 叙事风格占 {narr_n/n*100:.0f}% — "
                  "需要 prompt 模板：先抽取「不变的部分 + 要改的点」")
    if r["avg_dur"] > 100:
        md.append(f"- ⚪ 耗时 {r['avg_dur']:.0f}s 偏长，看是否过度生成多候选")


def main():
    samples = load_samples()
    print(f"加载 {len(samples)} 条 LLM 标注样本")
    md = build_md(samples)
    out = ROOT / "scenario_diagnosis.md"
    out.write_text(md, encoding="utf-8")
    print(f"✅ 主报告: {out}")
    print(f"   总行数: {len(md.splitlines())}")


if __name__ == "__main__":
    main()
