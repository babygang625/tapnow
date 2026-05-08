#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
analyze_scenario.py — 跑一个场景的分布分析，输出 Markdown 报告
==================================================================

数据源: annotation_tool/data/annot.db (SQLite)
输出: docs/scenarios/<scenario>-distribution.md

跑维度（25+ 维度，分 4 组）:
  A. 样本基础（模型 / 难度 / 时长 / 状态）
  B. Ethan 关注（工具污染 / 多轮 / analyze_media 失败 / 模型对比）
  C. PM 草案规则（必调工具 / 黑名单工具 / 用户参数明示 / clarify 行为）
  D. 新加观察维度（占位符 / query 长度 / 工具调用次数）
  E. 跨维度交叉（模型x多轮 / 工具数x失败率 / 污染x失败率）

  另外还有需要先跑 enrich_conversations.py 才能算的字段（reference 覆盖等），
  在第二份报告里。
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from statistics import mean, median

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import db as annot_db

OUT_DIR = REPO_ROOT / "docs" / "scenarios"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def load_scenario(scenario, cutoff_days=None):
    """加载某场景下的 conversation。

    cutoff_days: 只取 first_query_at 在最近 N 天的样本。None = 全量。
    """
    from datetime import datetime, timedelta
    convs = annot_db.list_conversations(sample_tag="default")
    convs = [c for c in convs if (c.get("data") or {}).get("scenario") == scenario]

    if cutoff_days is None:
        return convs

    cutoff = datetime.now() - timedelta(days=cutoff_days)
    out = []
    for c in convs:
        ts = (c.get("data") or {}).get("first_query_at")
        if not ts:
            continue
        try:
            t = datetime.strptime(ts.split(".")[0], "%Y-%m-%d %H:%M:%S")
            if t >= cutoff:
                out.append(c)
        except Exception:
            continue
    return out


def pct(n, total):
    if total == 0: return "—"
    return f"{n}/{total} ({n/total*100:.1f}%)"


def percentiles(values, pcts=(50, 75, 90, 99)):
    if not values: return {}
    s = sorted(values)
    return {f"p{p}": s[min(int(len(s) * p / 100), len(s) - 1)] for p in pcts}


def get(c, key, default=None):
    return (c.get("data") or {}).get(key, default)


# ============================================================
# A. 样本基础
# ============================================================

def section_a(convs):
    n = len(convs)
    L = [f"### A. 样本基础  (n = {n})\n"]

    models = Counter(get(c, "primary_model") for c in convs)
    L.append("**模型族分布**\n")
    L.append("| 模型 | 数量 | 占比 |")
    L.append("|---|---|---|")
    for m, k in models.most_common():
        L.append(f"| {m or '?'} | {k} | {k/n*100:.1f}% |")
    L.append("")

    diffs = Counter(get(c, "difficulty_hint") for c in convs)
    L.append("**自动难度估计分布**\n")
    L.append("| 难度 | 数量 | 占比 |")
    L.append("|---|---|---|")
    for d, k in diffs.most_common():
        L.append(f"| {d or '?'} | {k} | {k/n*100:.1f}% |")
    L.append("")

    durs = [d for d in [get(c, "duration_s") for c in convs] if d]
    if durs:
        p = percentiles(durs)
        L.append("**总时长分布（秒）**\n")
        L.append(f"- p50 = {p['p50']:.0f}s  ·  p75 = {p['p75']:.0f}s  ·  p90 = {p['p90']:.0f}s  ·  max = {max(durs):.0f}s")
        L.append("")

    runs = [get(c, "n_runs") or 0 for c in convs]
    L.append("**对话轮数分布**\n")
    L.append(f"- 平均 {mean(runs):.1f} 轮，中位数 {median(runs):.0f} 轮")
    L.append(f"- 单轮 {sum(1 for r in runs if r == 1)} 条")
    L.append(f"- 多轮（≥ 5） {sum(1 for r in runs if r >= 5)} 条")
    L.append(f"- 多轮（≥ 10） {sum(1 for r in runs if r >= 10)} 条")
    L.append("")

    L.append("**最终状态分布**\n")
    aban = sum(1 for c in convs if get(c, "has_abandoned"))
    fail = sum(1 for c in convs if get(c, "has_failed"))
    both = sum(1 for c in convs if get(c, "has_abandoned") and get(c, "has_failed"))
    clean = n - aban - fail + both
    L.append(f"- 含 abandoned: {pct(aban, n)} ⚠️")
    L.append(f"- 含 failed:    {pct(fail, n)}")
    L.append(f"- 全部 succeeded: {pct(clean, n)}")
    L.append("")
    return "\n".join(L)


# ============================================================
# A2. Agent 行为画像（参考 Kai 05-image-edit-profile.md 结构）
# ============================================================

# 工具调用次数桶（与 Kai 一致，便于横向对比）
TOOL_COUNT_BUCKETS = [(2, 3, "2-3 次"), (4, 6, "4-6 次"),
                      (7, 10, "7-10 次"), (11, 9999, ">10 次")]

# 工具序列 pattern 分类（用 Kai 风格）
def classify_pattern(tools):
    has_read    = "read_canvas_nodes" in tools
    has_analyze = any(t in tools for t in ("analyze_media", "analyze_image"))
    has_gen     = "gen_image" in tools
    has_clarify = any("ask" in t.lower() for t in tools)

    if not has_gen:
        return "X_未生图"
    if has_clarify:
        return "F_先澄清再生成"
    if has_read and has_analyze:
        return "B_读+分析+生成"
    if has_read and not has_analyze:
        return "A_读+生成"
    if not has_read and not has_analyze:
        return "D_无脑直生"
    return "其他"


def section_agent_profile(convs):
    """A2 — Agent 怎么完成任务（工具次数 / 类型分布 / 序列 / gen_image 次数）"""
    n = len(convs)
    L = ["### A2. Agent 行为画像（任务怎么完成）\n"]
    L.append("> 参考 [Kai 05-image-edit-profile.md](https://github.com/Tamar-Edge-AI/agent-eval/blob/kai/docs/05-image-edit-profile.md) 的分析框架。")
    L.append("")

    # A2.1 工具调用总次数
    counts = [len(get(c, "all_tools_called") or []) for c in convs]
    L.append("**A2.1 工具调用总次数分布**\n")
    L.append("| 次数桶 | n | 占比 |")
    L.append("|---|---|---|")
    for lo, hi, label in TOOL_COUNT_BUCKETS:
        k = sum(1 for c in counts if lo <= c <= hi)
        L.append(f"| {label} | {k} | {k/n*100:.1f}% |")
    one = sum(1 for c in counts if c <= 1)
    if one:
        L.append(f"| ≤ 1 次 | {one} | {one/n*100:.1f}% |")
    L.append(f"\n`mean={mean(counts):.1f}, median={median(counts):.0f}, max={max(counts)}`")
    L.append("")

    # A2.2 工具类型分布
    L.append("**A2.2 工具类型命中率**\n")
    tool_total = Counter()
    tool_hit = Counter()
    for c in convs:
        tools = get(c, "all_tools_called") or []
        for t in tools:
            tool_total[t] += 1
        for t in set(tools):
            tool_hit[t] += 1
    L.append("| 工具 | 总调用次数 | 命中样本 | 命中率 |")
    L.append("|---|---|---|---|")
    for t, total in sorted(tool_total.items(), key=lambda x: -x[1])[:15]:
        hit = tool_hit[t]
        L.append(f"| `{t}` | {total} | {hit}/{n} | {hit/n*100:.1f}% |")
    L.append("")

    # A2.3 工具序列 pattern
    L.append("**A2.3 工具序列模式**\n")
    patterns = Counter(classify_pattern(get(c, "all_tools_called") or []) for c in convs)
    pattern_desc = {
        "D_无脑直生":     "不读 canvas、不分析、直接 gen_image",
        "A_读+生成":      "read_canvas → gen_image，不分析",
        "B_读+分析+生成": "read → analyze → gen_image，完整流程",
        "F_先澄清再生成": "先 ask_question 再 gen_image",
        "X_未生图":       "OSM 标 image 但实际没调 gen_image",
        "其他":           "上述都不是",
    }
    L.append("| Pattern | 描述 | n | 占比 |")
    L.append("|---|---|---|---|")
    for p, k in patterns.most_common():
        L.append(f"| **{p}** | {pattern_desc.get(p, '')} | {k} | {k/n*100:.1f}% |")
    L.append("")

    # A2.4 gen_image 调用次数（成本指标）
    gen_counts = []
    for c in convs:
        tools = get(c, "all_tools_called") or []
        gen_counts.append(sum(1 for t in tools if t == "gen_image"))
    if any(gen_counts):
        L.append("**A2.4 gen_image 调用次数**（直接的成本指标）\n")
        L.append("| 次数 | n | 占比 |")
        L.append("|---|---|---|")
        for label, predicate in [
            ("0 次（未生图）", lambda k: k == 0),
            ("1 次", lambda k: k == 1),
            ("2 次", lambda k: k == 2),
            ("3-4 次", lambda k: 3 <= k <= 4),
            ("≥ 5 次 ⚠️", lambda k: k >= 5),
        ]:
            kk = sum(1 for c in gen_counts if predicate(c))
            if kk:
                L.append(f"| {label} | {kk} | {kk/n*100:.1f}% |")
        non_zero = [k for k in gen_counts if k > 0]
        if non_zero:
            L.append(f"\n`mean={mean(non_zero):.1f} (排除 0 次), max={max(gen_counts)}`")
        L.append("")

    return "\n".join(L)


# ============================================================
# B. PM (Ethan) 关注 + 草案规则（合并）
# ============================================================
#
# 来源合并:
#   - PM 在 standard_case_drafts.md 里写的 must_call/must_not_call/参数断言
#   - PM 实际标注时反馈的痛点（多轮一致性 / analyze_media 报错 / Qwen 表现差）

POLLUTION_TOOLS = {"Read", "Edit", "TodoWrite", "Write", "Bash"}

MODEL_KEYWORDS = [
    r"banana[\s-]*pro", r"banana[\s-]*v?[12]", r"nano[\s-]*banana",
    r"midjourney|mj[\s-]*v?\d", r"gpt[\s-]*image", r"flux", r"sdxl",
    r"stable\s*diffusion|sd-",
]
SIZE_KEYWORDS = [
    r"4k\b", r"8k\b", r"2k\b", r"1080[pP]?", r"\d+\s*[xX]\s*\d+",
    r"21:9", r"16:9", r"9:16", r"4:3", r"1:1",
    r"横屏|竖屏|竖版|方图|宽屏",
]
COUNT_KEYWORDS = [
    r"(\d+)\s*张", r"(\d+)\s*个", r"(\d+)\s*版", r"(\d+)\s*组",
]


def _q_mentions(text, patterns):
    if not text: return False
    return any(re.search(p, text, re.IGNORECASE) for p in patterns)


def section_b(convs):
    """PM (Ethan) 关注的维度 + 草案规则——合并版"""
    n = len(convs)
    L = ["### B. PM 视角：草案规则 + 标注反馈（合并）\n"]
    L.append("> 整合 PM 在 `standard_case_drafts.md` 写的硬规则 + 实际标注时反馈的痛点。")
    L.append("> 重复的维度（如「不该调 Read/TodoWrite」）合并展示，不重复列出。")
    L.append("")

    # B1. 必调工具命中
    L.append("**B1. 必调工具命中率**（PM 草案: must_call_tools）\n")
    L.append("| 必调工具 | 命中率 | 期望 |")
    L.append("|---|---|---|")
    for t in ("read_canvas_nodes", "gen_image"):
        hit = sum(1 for c in convs if t in (get(c, "all_tools_called") or []))
        L.append(f"| `{t}` | {pct(hit, n)} | 100% |")
    L.append("")

    # B2. 黑名单工具（合并 B1 工具污染 + C2 黑名单，去重）
    L.append("**B2. 不该调用的工具命中**（合并: 工具污染 + 模态错配 + 修改类）\n")
    blacklist_with_meaning = [
        # 模态错配
        ("gen_video",          "模态错配（image-edit 不该出视频）"),
        ("create_text_node",   "模态错配（image-edit 不该只出文本节点）"),
        # 修改类（image-edit 应该 Derive 新版本，不应原地改）
        ("update_canvas_node", "image-edit 不应原地改节点"),
        ("delete_node",        "不该删除现有节点"),
        # 工具污染（Ethan 反馈 + PM 草案）
        ("Read",               "工具污染（通用 IDE 工具）"),
        ("Edit",               "工具污染"),
        ("TodoWrite",          "工具污染"),
        ("Write",              "工具污染"),
        ("Bash",               "工具污染"),
    ]
    L.append("| 工具 | 出现率 | 期望 | 类型 |")
    L.append("|---|---|---|---|")
    for t, meaning in blacklist_with_meaning:
        hit = sum(1 for c in convs if t in (get(c, "all_tools_called") or []))
        L.append(f"| `{t}` | {pct(hit, n)} | 0% | {meaning} |")
    L.append("")

    # B3. 多轮迭代（Ethan 痛点：prompt 不一致只在多轮中出现）
    multi = sum(1 for c in convs if (get(c, "n_runs") or 0) >= 2)
    L.append("**B3. 多轮迭代**（n_runs ≥ 2，关联 PM 反馈：多轮才会出现 prompt 不一致问题）\n")
    L.append(f"- 多轮 conversation: {pct(multi, n)}")
    L.append("")

    # B4. analyze_media 使用 + 失败（Ethan 痛点：analyze_media 报错）
    used_am = sum(1 for c in convs
                  if "analyze_media" in (get(c, "all_tools_called") or []))
    am_with_fail = sum(1 for c in convs
                        if "analyze_media" in (get(c, "all_tools_called") or [])
                        and "failed" in (get(c, "statuses_per_run") or []))
    L.append("**B4. analyze_media 工具使用**（关联 PM 反馈：「analyze_media 会报错」）\n")
    L.append(f"- 调用过: {pct(used_am, n)}")
    L.append(f"- 调用过且某轮失败: {pct(am_with_fail, n)}")
    L.append("")

    # B5. 按模型族切分（Ethan 痛点：Qwen 写 prompt 不行）
    L.append("**B5. 按模型族切分失败率**（关联 PM 反馈：「Qwen 写 prompt 不行」）\n")
    L.append("| 模型 | 总数 | 含 failed | 含 abandoned | succeeded only |")
    L.append("|---|---|---|---|---|")
    by_model = {}
    for c in convs:
        m = get(c, "primary_model") or "?"
        by_model.setdefault(m, []).append(c)
    for m, lst in sorted(by_model.items(), key=lambda x: -len(x[1])):
        nm = len(lst)
        f_n = sum(1 for c in lst if get(c, "has_failed"))
        a_n = sum(1 for c in lst if get(c, "has_abandoned"))
        both = sum(1 for c in lst if get(c, "has_failed") and get(c, "has_abandoned"))
        s_n = nm - f_n - a_n + both
        L.append(f"| {m} | {nm} | {pct(f_n, nm)} | {pct(a_n, nm)} | {pct(s_n, nm)} |")
    L.append("")

    # B6. run 内部失败（关联 PM 反馈：计费/工具自身报错）
    has_run_fail = sum(1 for c in convs
                       if "failed" in (get(c, "statuses_per_run") or []))
    L.append("**B6. 至少一个 run 内部 failed**（关联 PM 反馈：「计费失败 / 工具报错」非 Agent 决策错误）\n")
    L.append(f"- {pct(has_run_fail, n)}")
    L.append("> 这部分不是 evals 范畴（基础设施 / 计费），但污染了 task_completed 的判断。")
    L.append("")

    # B7. 用户参数明示性
    L.append("**B7. 用户参数明示性**（PM 草案: 用户给的参数必须映射到结构化字段）\n")
    mm = ms = mc = 0
    for c in convs:
        text = " ".join(get(c, "all_queries") or [])
        if _q_mentions(text, MODEL_KEYWORDS): mm += 1
        if _q_mentions(text, SIZE_KEYWORDS):  ms += 1
        if _q_mentions(text, COUNT_KEYWORDS): mc += 1
    L.append("| 参数 | query 中提到 |")
    L.append("|---|---|")
    L.append(f"| 模型名（banana/midjourney/gpt-image…）| {pct(mm, n)} |")
    L.append(f"| 尺寸/比例（4K / 21:9 / 横屏…）| {pct(ms, n)} |")
    L.append(f"| 张数（X 张）| {pct(mc, n)} |")
    L.append("> 用户**没**指定参数时（大多数情况），Agent 用默认值合理；")
    L.append("> 用户指定了参数时，必须映射到结构化字段——需 enrichment 才能算。")
    L.append("")

    # B8. Clarify 行为
    used_clarify, over = [], 0
    for c in convs:
        tools = get(c, "all_tools_called") or []
        k = sum(1 for t in tools if "ask" in t.lower())
        if k > 0:
            used_clarify.append((c, k))
            if k >= 2: over += 1
    L.append("**B8. Clarify 行为**（PM 草案: 用户参数明确时不该 over_clarify）\n")
    L.append(f"- 反问过（调了 askuserquestion / ask_question）: {pct(len(used_clarify), n)}")
    L.append(f"- 反问 ≥ 2 次（疑似 over_clarify）: {pct(over, n)}")
    L.append("")

    # B9. 综合违反 PM 硬规则
    L.append("**B9. 综合：每条 conv 违反多少条 PM 硬规则**\n")
    must = ("read_canvas_nodes", "gen_image")
    blacklist_set = {t for t, _ in blacklist_with_meaning}
    violations = Counter()
    for c in convs:
        tools = get(c, "all_tools_called") or []
        v = 0
        for t in must:
            if t not in tools: v += 1
        for t in blacklist_set:
            if t in tools: v += 1
        violations[v] += 1
    L.append("| 违反数 | conv 数 |")
    L.append("|---|---|")
    for k in sorted(violations.keys()):
        L.append(f"| {k} | {violations[k]} |")
    L.append("")
    return "\n".join(L)


# ============================================================
# D. 新加观察维度
# ============================================================

def section_d(convs):
    n = len(convs)
    L = ["### C. 新加观察维度（数据驱动）\n"]

    # C1
    has_ph = sum(
        1 for c in convs
        if re.search(r"\{\{\s*node_id\s*:[^}]+\}\}",
                     " ".join(get(c, "all_queries") or []))
    )
    L.append("**C1. query 含 `{{node_id:xxx}}` 占位符**（明确指定改哪张图）\n")
    L.append(f"- {pct(has_ph, n)}")
    L.append("- 没有占位的多是模糊指代——是 image-edit 高难度区")
    L.append("")

    # C2
    lens = [len(get(c, "first_query") or "") for c in convs]
    p = percentiles(lens)
    L.append("**C2. first_query 长度分布**\n")
    L.append(f"- p50 = {p['p50']} 字  ·  p75 = {p['p75']} 字  ·  p90 = {p['p90']} 字  ·  max = {max(lens)}")
    L.append(f"- 短 query（≤ 20 字）: {pct(sum(1 for L_ in lens if L_ <= 20), n)}")
    L.append(f"- 长 query（> 200 字）: {pct(sum(1 for L_ in lens if L_ > 200), n)}")
    L.append("")

    # C3
    counts = [len(get(c, "all_tools_called") or []) for c in convs]
    p = percentiles(counts)
    L.append("**C3. 总工具调用次数分布**\n")
    L.append(f"- p50 = {p['p50']}  ·  p75 = {p['p75']}  ·  p90 = {p['p90']}  ·  max = {max(counts)}")
    L.append(f"- ≤ 3 次（极简）: {pct(sum(1 for k in counts if k <= 3), n)}")
    L.append(f"- 4-10 次（正常）: {pct(sum(1 for k in counts if 4 <= k <= 10), n)}")
    L.append(f"- 11-20 次（偏多）: {pct(sum(1 for k in counts if 11 <= k <= 20), n)}")
    L.append(f"- > 20 次（怀疑死循环）⚠️: {pct(sum(1 for k in counts if k > 20), n)}")
    L.append("")

    # C4
    no_gen = sum(1 for c in convs
                 if "gen_image" not in (get(c, "all_tools_called") or []))
    L.append("**C4. OSM 标 image-edit 但实际没调 gen_image**（OSM 误标信号）\n")
    L.append(f"- {pct(no_gen, n)}")
    if no_gen > 0:
        L.append("  → 这些条目可能 OSM 自动标错，建议人工 review")
    L.append("")
    return "\n".join(L)


# ============================================================
# E. 跨维度交叉
# ============================================================

def section_e_cross(convs):
    n = len(convs)
    L = ["### D. 跨维度交叉洞察\n"]

    L.append("**D1. 模型 × 多轮失败率**\n")
    L.append("| 模型 | 多轮(≥2) 总数 | 含 failed | 含 abandoned |")
    L.append("|---|---|---|---|")
    for m in ("claude", "qwen", "deepseek", "mixed", "other"):
        lst = [c for c in convs
               if get(c, "primary_model") == m and (get(c, "n_runs") or 0) >= 2]
        if not lst: continue
        f_n = sum(1 for c in lst if get(c, "has_failed"))
        a_n = sum(1 for c in lst if get(c, "has_abandoned"))
        L.append(f"| {m} | {len(lst)} | {pct(f_n, len(lst))} | {pct(a_n, len(lst))} |")
    L.append("")

    L.append("**D2. 工具调用次数 × 失败率**\n")
    L.append("| 调用区间 | conv 数 | 含 failed | 含 abandoned |")
    L.append("|---|---|---|---|")
    bins = [(0, 5, "0-5"), (6, 10, "6-10"), (11, 20, "11-20"), (21, 9999, "≥ 21")]
    for lo, hi, label in bins:
        lst = [c for c in convs
               if lo <= len(get(c, "all_tools_called") or []) <= hi]
        if not lst: continue
        f_n = sum(1 for c in lst if get(c, "has_failed"))
        a_n = sum(1 for c in lst if get(c, "has_abandoned"))
        L.append(f"| {label} | {len(lst)} | {pct(f_n, len(lst))} | {pct(a_n, len(lst))} |")
    L.append("")

    L.append("**D3. 工具污染 × 失败率**（验证 PM 假设：调通用工具 = 坏）\n")
    polluted = [c for c in convs
                if any(t in POLLUTION_TOOLS for t in get(c, "all_tools_called") or [])]
    clean = [c for c in convs if c not in polluted]
    L.append("| 组 | 总数 | 含 failed | 含 abandoned |")
    L.append("|---|---|---|---|")
    for label, lst in (("污染组", polluted), ("干净组", clean)):
        if not lst: continue
        f_n = sum(1 for c in lst if get(c, "has_failed"))
        a_n = sum(1 for c in lst if get(c, "has_abandoned"))
        L.append(f"| {label} | {len(lst)} | {pct(f_n, len(lst))} | {pct(a_n, len(lst))} |")
    L.append("")
    return "\n".join(L)


# ============================================================
# F. 动态 takeaways（基于真实数据算 5 个核心发现）
# ============================================================

def compute_takeaways(convs):
    """根据数据动态算出 5-7 条 takeaway，作为 TL;DR 放报告顶部。"""
    n = len(convs)
    out = []

    # 1. C1 必调工具命中（read_canvas / gen_image）
    rcn = sum(1 for c in convs if "read_canvas_nodes" in (get(c, "all_tools_called") or []))
    gen = sum(1 for c in convs if "gen_image" in (get(c, "all_tools_called") or []))
    if rcn < n:
        out.append(
            f"**{n - rcn}/{n} ({(n-rcn)/n*100:.0f}%) 改图请求 Agent 没调 `read_canvas_nodes`** "
            f"——直接生图没看原图。这是 PM 草案最强硬规则，命中率 {rcn/n*100:.0f}%。"
        )

    # 2. 工具死循环（>20 次）
    over_20 = sum(1 for c in convs if len(get(c, "all_tools_called") or []) > 20)
    if over_20 / n > 0.3:
        out.append(
            f"**{over_20}/{n} ({over_20/n*100:.0f}%) conv 工具调用 > 20 次** "
            f"——工具死循环不是 edge case，是常态。Kai 03-results 发现的 Skill 24x bug "
            f"在这批数据里有 {over_20} 个变体。"
        )

    # 3. 模型表现对比
    by_m = {}
    for c in convs:
        m = get(c, "primary_model") or "?"
        by_m.setdefault(m, []).append(c)
    rates = []
    for m, lst in by_m.items():
        if len(lst) < 5:  # 样本太少跳过
            continue
        f_n = sum(1 for c in lst if get(c, "has_failed"))
        a_n = sum(1 for c in lst if get(c, "has_abandoned"))
        s_n = len(lst) - sum(1 for c in lst
                              if get(c, "has_failed") or get(c, "has_abandoned"))
        rates.append((m, len(lst), f_n / len(lst), a_n / len(lst), s_n / len(lst)))
    rates.sort(key=lambda x: -x[4])  # 按 succeeded 排
    if rates:
        best = rates[0]
        worst = rates[-1]
        out.append(
            f"**模型表现：{best[0]} 最稳（{best[4]*100:.0f}% 干净 succeeded），"
            f"{worst[0]} 最差（failed {worst[2]*100:.0f}%）。** "
            "样本数 < 5 的模型不计入。"
        )

    # 4. C2 黑名单命中（工具污染 / 错配）
    blacklist = ["Read", "Edit", "TodoWrite", "update_canvas_node",
                 "create_text_node", "gen_video", "delete_node"]
    bl_hit = {}
    for t in blacklist:
        k = sum(1 for c in convs if t in (get(c, "all_tools_called") or []))
        if k > 0:
            bl_hit[t] = k
    if bl_hit:
        top3 = sorted(bl_hit.items(), key=lambda x: -x[1])[:3]
        s = ", ".join(f"`{t}` {k}/{n}" for t, k in top3)
        out.append(
            f"**黑名单工具仍在调用**：{s}。PM 草案期望全部 0%。"
        )

    # 5. 污染组 vs 干净组（验证 PM 工具污染假设）
    polluted = [
        c for c in convs
        if any(t in POLLUTION_TOOLS for t in (get(c, "all_tools_called") or []))
    ]
    clean = [c for c in convs if c not in polluted]
    if polluted and clean:
        p_fail = sum(1 for c in polluted if get(c, "has_failed")) / len(polluted)
        c_fail = sum(1 for c in clean if get(c, "has_failed")) / len(clean)
        if abs(p_fail - c_fail) < 0.10:
            out.append(
                f"**「工具污染 = 坏」假设不成立**：污染组 failed {p_fail*100:.0f}%，"
                f"干净组 failed {c_fail*100:.0f}%——差距 < 10pp，工具污染不预测失败。"
                f"PM 这条规则该降级为 warning 而不是硬规则。"
            )
        elif p_fail > c_fail + 0.10:
            out.append(
                f"**「工具污染 = 坏」假设成立**：污染组 failed {p_fail*100:.0f}% vs "
                f"干净组 {c_fail*100:.0f}%——污染显著预测失败，PM 这条规则保留。"
            )
        else:
            out.append(
                f"**反直觉：污染组反而更稳**：污染组 failed {p_fail*100:.0f}% < 干净组 "
                f"{c_fail*100:.0f}%。可能是污染组在用 Read 探索文件结构（合理行为），"
                f"或干净组在迷路。这条 PM 规则需要重新讨论。"
            )

    # 6. 用户 query 引用画布占比
    has_ph = sum(
        1 for c in convs
        if re.search(r"\{\{\s*node_id\s*:[^}]+\}\}",
                     " ".join(get(c, "all_queries") or []))
    )
    out.append(
        f"**{has_ph}/{n} ({has_ph/n*100:.0f}%) 用户用 `{{{{node_id:xxx}}}}` 强引用画布**，"
        f"剩下 {(n-has_ph)/n*100:.0f}% 是「这张图改改」类模糊指代——这部分是 image-edit 高难度区。"
    )

    # 7. PM 硬规则覆盖率
    must = ("read_canvas_nodes", "gen_image")
    bl_set = set(blacklist)
    full_pass = 0
    full_pass_failed = 0
    for c in convs:
        tools = get(c, "all_tools_called") or []
        all_must = all(t in tools for t in must)
        no_bl = not any(t in bl_set for t in tools)
        if all_must and no_bl:
            full_pass += 1
            if get(c, "has_failed") or get(c, "has_abandoned"):
                full_pass_failed += 1
    if full_pass > 0:
        rate = full_pass_failed / full_pass
        out.append(
            f"**PM 硬规则覆盖率有限**：{full_pass}/{n} ({full_pass/n*100:.0f}%) conv "
            f"完全合规（必调齐、无黑名单），但其中仍有 {full_pass_failed}/{full_pass} "
            f"({rate*100:.0f}%) failed/abandoned——意味着 ~{int(rate*100)}% 真实失败 "
            f"PM 硬规则识别不到，需要 Track B 人工 observation 补盲点。"
        )

    return out


# ============================================================
# 主流程
# ============================================================

OSM_DEFINITIONS = {
    "image-edit":   "(O=Derive, S=修订,    M=生图)    — 改图：基于已有 image 节点衍生新版本",
    "image-create": "(O=Derive, S=场景细化, M=生图)    — 新图：画布上还没有同类图节点时生成",
    "video-edit":   "(O=Derive, S=修订,    M=生视频)  — 改视频",
    "text-discuss": "(O=Discuss, S=任意,   M=纯文本)  — 纯讨论 / 头脑风暴",
    "text-query":   "(O=Query,   S=任意,   M=纯文本)  — 查询画布信息",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", default="image-edit",
                    choices=list(OSM_DEFINITIONS.keys()))
    ap.add_argument("--cutoff-days", type=int, default=14,
                    help="只取最近 N 天的样本（默认 14；--cutoff-days 0 = 全量）")
    args = ap.parse_args()

    cutoff = args.cutoff_days if args.cutoff_days > 0 else None
    convs = load_scenario(args.scenario, cutoff_days=cutoff)
    if not convs:
        print(f"⚠️  没找到 {args.scenario} 场景的 conversation")
        return

    print(f">>> 分析 {args.scenario}: {len(convs)} 条 conversation")
    osm_def = OSM_DEFINITIONS[args.scenario]

    takeaways = compute_takeaways(convs)

    parts = [
        f"# {args.scenario} 场景分布分析",
        "",
        f"> 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}  ·  "
        f"数据源: `annotation_tool/data/annot.db`  ·  "
        f"样本数: **{len(convs)}**"
        + (f"  ·  时间窗: 最近 {cutoff} 天" if cutoff else "  ·  时间窗: 全量"),
        "",
        "## TL;DR — 数据告诉我们的事",
        "",
    ]
    for i, t in enumerate(takeaways, 1):
        parts.append(f"{i}. {t}")
        parts.append("")
    parts.extend([
        "> 方法论说明：v2 OSM 规则用「用户 query 是否引用画布」区分 edit/create，",
        "> 不再用 canvas state（之前用 S 维度判断误标率 26-65%，已修复）。",
        "> 详见 commit `65ee49c`。",
        "",
        "## 0. OSM 定义",
        "",
        f"**{args.scenario} = {osm_def}**",
        "",
        "判定规则来自 `labeling/tools/prepare_pending.py:_classify_scenario`：",
        "",
        "```python",
        "if (O, M) == ('Derive', '生图'):",
        "    return 'image-edit' if S == '修订' else 'image-create'",
        "```",
        "",
        "**信号源**:",
        "- O 来自 tool_calls（调了 gen_image 类工具 = Derive）",
        "- S 来自 canvas_state（已有 image 节点 = 修订；空画布 = 立项；其他 = 场景细化等）",
        "- M 来自 tool_calls（调了 gen_image = 生图）",
        "",
        "## 1. 各维度分布",
        "",
        section_a(convs),
        section_agent_profile(convs),
        section_b(convs),
        section_d(convs),
        section_e_cross(convs),
        "## 2. 待补充维度（需 enrichment）",
        "",
        "以下维度需要从 ADB 拉 raw turns，把 tool_input 字段存进 conversations.data 后才能算。",
        "跑 `python annotation_tool/enrich_conversations.py` 之后会有第二份报告：",
        "",
        "- **`gen_image` 入参里 `reference_node_ids` 是否覆盖 query 中所有 image-xxx 引用**（PM 草案核心断言）",
        "- **用户说了模型/尺寸/张数 → 是否真映射到 `model_name`/`aspect_ratio`/`times`**",
        "- **`read_canvas_nodes.include` 是否包含 `media`**",
        "- **多轮迭代时 prompt 一致性**（需 LLM-judge）",
        "- **prompt 是否包含「保持主体/构图不变」类语义约束**（需 LLM-judge）",
        "",
        "## 3. 后续动作建议",
        "",
        "1. **Track A（PM 规则）哪些立刻上线** — 看 TL;DR 里命中率明显低的硬规则（如 C1 read_canvas）",
        "2. **Track A 哪些需要降级** — 看 TL;DR 里「假设不成立」的（如可能的工具污染规则）",
        "3. **Track B（人工 observation）重点盯什么** — TL;DR 最后一条说的「PM 硬规则识别不到的失败」，PM 标注时要重点写这部分",
        "4. **死循环 P0 修复** — 触发 > 20 次工具调用的 conv，工程层面排查（不归 evals 但严重影响标注）",
        "5. **跑 enrichment 拉 raw turns** — 上面 §2 列的 5 个 PM 草案核心断言（reference_node_ids 覆盖等）需要 enrichment 后才能验证",
        "",
    ])

    out_path = OUT_DIR / f"{args.scenario}-distribution.md"
    out_path.write_text("\n".join(parts), encoding="utf-8")
    print(f"\n✓ 报告已写入: {out_path}")
    print(f"  cat {out_path.relative_to(REPO_ROOT)} | head -40")


if __name__ == "__main__":
    main()
