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


def load_scenario(scenario):
    convs = annot_db.list_conversations(sample_tag="default")
    return [c for c in convs if (c.get("data") or {}).get("scenario") == scenario]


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
# B. Ethan 关注
# ============================================================

POLLUTION_TOOLS = {"Read", "Edit", "TodoWrite", "Write", "Bash"}


def section_b(convs):
    n = len(convs)
    L = ["### B. Ethan 关注的维度\n"]

    # B1
    polluted = [c for c in convs
                if any(t in POLLUTION_TOOLS for t in get(c, "all_tools_called") or [])]
    L.append("**B1. 工具污染**（出现 Read / Edit / TodoWrite / Write / Bash）\n")
    L.append(f"- 命中: {pct(len(polluted), n)}")
    if polluted:
        pol = Counter()
        for c in polluted:
            for t in get(c, "all_tools_called") or []:
                if t in POLLUTION_TOOLS:
                    pol[t] += 1
        L.append(f"- 污染工具频次: {dict(pol)}")
    L.append("")

    # B2
    multi = sum(1 for c in convs if (get(c, "n_runs") or 0) >= 2)
    L.append("**B2. 多轮迭代**（n_runs ≥ 2）\n")
    L.append(f"- 多轮 conversation: {pct(multi, n)}")
    L.append("  - 多轮才容易触发 prompt 不一致问题")
    L.append("")

    # B3
    used_am = sum(1 for c in convs
                  if "analyze_media" in (get(c, "all_tools_called") or []))
    am_with_fail = sum(1 for c in convs
                        if "analyze_media" in (get(c, "all_tools_called") or [])
                        and "failed" in (get(c, "statuses_per_run") or []))
    L.append("**B3. analyze_media 工具使用**\n")
    L.append(f"- 调用过: {pct(used_am, n)}")
    L.append(f"- 调用过且某轮失败: {pct(am_with_fail, n)}")
    L.append("")

    # B4
    L.append("**B4. 按模型族切分失败率**\n")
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

    # B5
    has_run_fail = sum(1 for c in convs
                       if "failed" in (get(c, "statuses_per_run") or []))
    L.append("**B5. 至少一个 run 内部 failed**（计费/工具/网络等都计入）\n")
    L.append(f"- {pct(has_run_fail, n)}")
    L.append("")
    return "\n".join(L)


# ============================================================
# C. PM 草案规则
# ============================================================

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


def section_c(convs):
    n = len(convs)
    L = ["### C. PM 草案规则（来自 standard_case_drafts.md）\n"]

    # C1
    L.append("**C1. 必调工具命中率**（PM 草案: image-edit 应调 read_canvas_nodes + gen_image）\n")
    L.append("| 必调工具 | 命中率 | 期望 |")
    L.append("|---|---|---|")
    for t in ("read_canvas_nodes", "gen_image"):
        hit = sum(1 for c in convs if t in (get(c, "all_tools_called") or []))
        L.append(f"| `{t}` | {pct(hit, n)} | 100% |")
    L.append("")

    # C2
    L.append("**C2. 黑名单工具命中**（PM 草案: must_not_call）\n")
    blacklist = ["gen_video", "create_text_node", "update_canvas_node", "delete_node",
                 "Read", "Edit", "TodoWrite"]
    L.append("| 黑名单工具 | 出现率 | 期望 | 含义 |")
    L.append("|---|---|---|---|")
    means = {
        "gen_video": "模态错配", "create_text_node": "模态错配",
        "update_canvas_node": "image-edit 不应原地改", "delete_node": "不该删",
        "Read": "工具污染", "Edit": "工具污染", "TodoWrite": "工具污染",
    }
    for t in blacklist:
        hit = sum(1 for c in convs if t in (get(c, "all_tools_called") or []))
        L.append(f"| `{t}` | {pct(hit, n)} | 0% | {means.get(t, '')} |")
    L.append("")

    # C3
    L.append("**C3. 用户参数明示性**（query 文本里是否提到技术参数）\n")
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
    L.append("")
    L.append("> 用户**没**指定参数时（大多数情况），Agent 用默认值是合理的；")
    L.append("> 用户指定了参数时，必须映射到结构化字段——这部分需 enrichment 后才能算。")
    L.append("")

    # C4
    L.append("**C4. Clarify 行为**\n")
    used_clarify, over = [], 0
    for c in convs:
        tools = get(c, "all_tools_called") or []
        k = sum(1 for t in tools if "ask" in t.lower())
        if k > 0:
            used_clarify.append((c, k))
            if k >= 2: over += 1
    L.append(f"- 反问过（调了 askuserquestion / ask_question）: {pct(len(used_clarify), n)}")
    L.append(f"- 反问 ≥ 2 次（疑似 over_clarify）: {pct(over, n)}")
    L.append("")

    # C5
    L.append("**C5. 综合：每条 conv 违反多少条 PM 硬规则**\n")
    must = ("read_canvas_nodes", "gen_image")
    violations = Counter()
    for c in convs:
        tools = get(c, "all_tools_called") or []
        v = 0
        for t in must:
            if t not in tools: v += 1
        for t in blacklist:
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
    L = ["### D. 新加观察维度（数据驱动）\n"]

    # D1
    has_ph = sum(
        1 for c in convs
        if re.search(r"\{\{\s*node_id\s*:[^}]+\}\}",
                     " ".join(get(c, "all_queries") or []))
    )
    L.append("**D1. query 含 `{{node_id:xxx}}` 占位符**（明确指定改哪张图）\n")
    L.append(f"- {pct(has_ph, n)}")
    L.append("- 没有占位的多是模糊指代——是 image-edit 高难度区")
    L.append("")

    # D2
    lens = [len(get(c, "first_query") or "") for c in convs]
    p = percentiles(lens)
    L.append("**D2. first_query 长度分布**\n")
    L.append(f"- p50 = {p['p50']} 字  ·  p75 = {p['p75']} 字  ·  p90 = {p['p90']} 字  ·  max = {max(lens)}")
    L.append(f"- 短 query（≤ 20 字）: {pct(sum(1 for L_ in lens if L_ <= 20), n)}")
    L.append(f"- 长 query（> 200 字）: {pct(sum(1 for L_ in lens if L_ > 200), n)}")
    L.append("")

    # D3
    counts = [len(get(c, "all_tools_called") or []) for c in convs]
    p = percentiles(counts)
    L.append("**D3. 总工具调用次数分布**\n")
    L.append(f"- p50 = {p['p50']}  ·  p75 = {p['p75']}  ·  p90 = {p['p90']}  ·  max = {max(counts)}")
    L.append(f"- ≤ 3 次（极简）: {pct(sum(1 for k in counts if k <= 3), n)}")
    L.append(f"- 4-10 次（正常）: {pct(sum(1 for k in counts if 4 <= k <= 10), n)}")
    L.append(f"- 11-20 次（偏多）: {pct(sum(1 for k in counts if 11 <= k <= 20), n)}")
    L.append(f"- > 20 次（怀疑死循环）⚠️: {pct(sum(1 for k in counts if k > 20), n)}")
    L.append("")

    # D4
    no_gen = sum(1 for c in convs
                 if "gen_image" not in (get(c, "all_tools_called") or []))
    L.append("**D4. OSM 标 image-edit 但实际没调 gen_image**（OSM 误标信号）\n")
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
    L = ["### E. 跨维度交叉洞察\n"]

    L.append("**E1. 模型 × 多轮失败率**\n")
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

    L.append("**E2. 工具调用次数 × 失败率**\n")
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

    L.append("**E3. 工具污染 × 失败率**（验证 PM 假设：调通用工具 = 坏）\n")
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
    args = ap.parse_args()

    convs = load_scenario(args.scenario)
    if not convs:
        print(f"⚠️  没找到 {args.scenario} 场景的 conversation")
        return

    print(f">>> 分析 {args.scenario}: {len(convs)} 条 conversation")
    osm_def = OSM_DEFINITIONS[args.scenario]

    parts = [
        f"# {args.scenario} 场景分布分析",
        "",
        f"> 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}  ·  "
        f"数据源: `annotation_tool/data/annot.db`  ·  样本数: **{len(convs)}**",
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
        section_b(convs),
        section_c(convs),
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
        "## 3. 数据告诉我们的事（待人工解读）",
        "",
        "看完上面的分布，重点盯这几个数：",
        "",
        "1. **C1 必调工具命中率** — 如果 `read_canvas_nodes` < 100%，意味着部分改图请求 Agent 没看原图就生成；这是 PM 草案最强的硬规则",
        "2. **C2 黑名单命中率** — 任何 > 0% 都是显著信号：调到 Read/TodoWrite 等通用工具是工具污染；调 gen_video 是模态错配",
        "3. **B4 / E1 模型对比** — 验证 Ethan 「Qwen 写 prompt 不行」的假设是否在数据里成立",
        "4. **D3 工具调用 > 20 次** — 死循环嫌疑（Kai 03-results 已发现 Skill 24x bug）",
        "5. **D1 含占位符的占比** — 标志了「用户已明确指定要改哪张图」vs「模糊指代」的分布",
        "6. **E3 污染组 vs 干净组失败率** — 如果污染组失败率显著高于干净组，则工具污染是真信号；如果差不多，则 PM 这条规则可能太严",
        "",
    ]

    out_path = OUT_DIR / f"{args.scenario}-distribution.md"
    out_path.write_text("\n".join(parts), encoding="utf-8")
    print(f"\n✓ 报告已写入: {out_path}")
    print(f"  cat {out_path.relative_to(REPO_ROOT)} | head -40")


if __name__ == "__main__":
    main()
