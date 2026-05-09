#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
画布 Agent EVals — MVP Demo (v3: 6 维评分 + Discuss 维度 + 乘性惩罚)
==================================================================
单文件打通：取数 → (O,S,M) 标注 → 6 维评分 → HTML 报告（单场景 / 多场景汇总）

6 维评分:

  intent        期望工具集命中率
                · v3: 支持 expected_tools=set() 语义（Discuss 场景=不该调工具）
  tool          工具调用次数合理度
  output        模态产物 + 文本回复有效性
  context_ref   生图/生视频时是否正确引用了画布上下文
                （reference_node_ids / image-xxx 节点 ID / {{Image N}} 占位）
  user_followup 同会话下一轮 user query 的情绪信号
                · v3: 拆出 correction（中性微调） vs 强 negative（明确不满）
  latency  ★v3 NEW — duration_ms 阶梯打分，按模态差异化容忍

权重: intent 0.15 + tool 0.10 + output 0.15 + context_ref 0.15
     + user_followup 0.30 + latency 0.15 = 1.00

乘性惩罚（v3 NEW，避免单维补偿掉用户已经明确不满意的样本）:
  followup ∈ {abandoned, negative}  → overall *= 0.65
  intent < 0.30 (走错路线)          → overall *= 0.85

新增 O 维度:
  Discuss  ★v3 NEW — 纯讨论/创作建议（无工具调用 + query 不引用 canvas）
                     从 Query 拆出，避免把头脑风暴误判为查询场景

设计哲学:
  - 历史 trace 当 Agent 行为，不做 replay
  - 不写 ground truth，6 维 reference-free
  - 单文件，pluggable judge（rule 默认；llm 接口预留）

用法:
    # 1) 看真实场景分布
    python evals/mvp_eval.py --list-coords

    # 2) 单场景跑（用预设 alias）
    python evals/mvp_eval.py --scenario image-edit
    python evals/mvp_eval.py --scenario image-create --n 30

    # 3) 多场景批量 + 汇总报告
    python evals/mvp_eval.py --scenarios all
    python evals/mvp_eval.py --scenarios image-edit,image-create,video-edit,text-discuss

    # 4) 自定义坐标（覆盖预设）
    python evals/mvp_eval.py --coord "Modify,场景细化,纯文本" --n 20

输出:
    evals/output/mvp_report.html             ← 单场景报告
    evals/output/mvp_report_<alias>.html     ← 多场景模式下，每个场景独立报告
    evals/output/mvp_report_summary.html     ← 多场景模式下的汇总报告
    evals/output/mvp_eval_results.jsonl      ← 原始打分（最后一次单场景）
    evals/output/mvp_results_<alias>.jsonl   ← 多场景模式下，每个场景独立 JSONL
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime
from html import escape
from pathlib import Path

ROOT = Path(__file__).parent.parent
OUTPUT_DIR = Path(__file__).parent / "output"
OUTPUT_DIR.mkdir(exist_ok=True)

sys.path.insert(0, str(ROOT / "adb_tools"))
sys.path.insert(0, str(Path(__file__).parent))

from adb_tool import query as adb_query  # noqa: E402
from label_and_profile import (  # noqa: E402
    label_O, label_O_primary, label_M, label_S, extract_tool_names,
)


# ============================================================
# 0. 场景预设（v2）
# ============================================================

SCENARIO_PRESETS: dict = {
    "image-edit": {
        "label": "改图迭代",
        "coord": ("Derive", "修订", "生图"),
        "expected_tools": {"read", "gen_image"},
        "needs_context_ref": "always",
    },
    "image-create": {
        "label": "新图生成",
        "coord": ("Derive", "场景细化", "生图"),
        "expected_tools": {"gen_image"},
        "needs_context_ref": "conditional",
    },
    "video-edit": {
        "label": "改视频迭代",
        "coord": ("Derive", "修订", "生视频"),
        "expected_tools": {"read", "gen_video"},
        "needs_context_ref": "always",
    },
    "video-create": {
        "label": "新视频生成",
        "coord": ("Derive", "场景细化", "生视频"),
        "expected_tools": {"gen_video"},
        "needs_context_ref": "conditional",
    },
    "text-query": {
        "label": "查询/分析",
        "coord": ("Query", "场景细化", "纯文本"),
        "expected_tools": {"read"},
        "needs_context_ref": "never",
    },
    "text-discuss": {
        "label": "纯文本讨论",  # v3 NEW: 不读画布、不动手的纯创作建议讨论
        "coord": ("Discuss", "场景细化", "纯文本"),
        "expected_tools": set(),
        "needs_context_ref": "never",
    },
    "text-create": {
        "label": "纯文本创作",
        "coord": ("Create", "场景细化", "纯文本"),
        "expected_tools": {"read", "create"},
        "needs_context_ref": "never",
    },
}

DEFAULT_MULTI_SCENARIOS = [
    "image-edit", "image-create", "video-edit", "text-query", "text-discuss",
]


# ============================================================
# 1. 取数
# ============================================================

def fetch_runs(days: int, fetch_limit: int = 5000) -> list[dict]:
    """从 ADB 拉最近 N 天 succeeded 的 run（含 turns + canvas_state）。

    同时通过窗口函数拉同会话的下一条 query / status，作为 user_followup 维度的素材。
    """
    print(f">>> [1/4] 拉取最近 {days} 天数据（fetch_limit={fetch_limit}）...", flush=True)
    sql = f"""
        WITH base AS (
            SELECT
                r.id                        AS run_id,
                r.conversation_id,
                r.conversation_run_seq,
                LEFT(r.query, 1000)         AS query,
                r.status,
                r.created_at,
                r.model,
                l.turns,
                l.user_content_blocks,
                ar.duration_ms,
                ar.total_cost_usd,
                ar.stop_reason,
                LEAD(LEFT(r.query, 500)) OVER (
                    PARTITION BY r.conversation_id
                    ORDER BY r.conversation_run_seq
                ) AS next_query,
                LEAD(r.status) OVER (
                    PARTITION BY r.conversation_id
                    ORDER BY r.conversation_run_seq
                ) AS next_status,
                LEAD(r.created_at) OVER (
                    PARTITION BY r.conversation_id
                    ORDER BY r.conversation_run_seq
                ) AS next_created_at
            FROM saas.agent_worker_runs r
            JOIN saas.agent_llm_call_logs l ON l.run_id = r.id
            LEFT JOIN saas.agent_runs ar    ON ar.run_id = r.id
            WHERE r.canvas_id NOT LIKE '%smoke%'
              AND r.deleted_at IS NULL
              AND r.query IS NOT NULL AND r.query != ''
              AND r.status = 'succeeded'
              AND DATE(r.created_at) >= DATE_SUB(CURDATE(), INTERVAL {days} DAY)
        )
        SELECT * FROM base
        LIMIT {fetch_limit}
    """
    t0 = time.time()
    rows = adb_query(sql, max_rows=fetch_limit)
    print(f"    pulled {len(rows)} rows in {time.time() - t0:.1f}s", flush=True)
    return rows


# ============================================================
# 2. (O,S,M) 标注 + 行为提取
# ============================================================

def annotate(rows: list[dict]) -> list[dict]:
    print(">>> [2/4] (O, S, M) 自动标注 + 提取行为...", flush=True)
    out = []
    for row in rows:
        try:
            tool_names = extract_tool_names(row.get("turns"))
            O_seq = label_O(tool_names)
            O_primary = label_O_primary(O_seq)
            query = str(row.get("query") or "")

            # v3 Bug 1 fix: 把"无工具调用 + 无 canvas 引用 + 纯文本回复"从 Query
            # 重分类为 Discuss（纯讨论/创作建议），避免把头脑风暴误判为查询场景
            if (
                O_primary == "Query"
                and not tool_names
                and not _query_has_canvas_ref(query)
            ):
                O_primary = "Discuss"
                O_seq = ["Discuss"]

            row["_O"] = O_primary
            row["_O_seq"] = O_seq
            row["_M"] = label_M(tool_names)
            row["_S"] = label_S(row.get("user_content_blocks"), query)
            row["_tools"] = tool_names
            row["_coord"] = f"({row['_O']}, {row['_S']}, {row['_M']})"
            row["_response_text"] = extract_response_text(row.get("turns"))
            row["_thinking"] = extract_thinking(row.get("turns"))
            row["_gen_inputs"] = extract_gen_tool_inputs(row.get("turns"))
            out.append(row)
        except Exception as e:
            print(f"    ⚠️ skip row {row.get('run_id', '?')}: {e}", flush=True)
    return out


def _query_has_canvas_ref(q: str) -> bool:
    """检测 query 是否引用了画布元素（用来区分 Query vs Discuss）。

    判定信号：
      - 显式 node_id 占位符: {{node_id:xxx}} / image-xxx / video-xxx
      - 显式画布指代词: 这张图/这个节点/上图/原图/画布/canvas
    """
    if not q:
        return False
    if re.search(r"\{\{\s*node_id\s*:[^}]+\}\}", q):
        return True
    if re.search(r"(?:image|video|character|scene|audio)-[0-9a-f-]{6,}", q, re.I):
        return True
    canvas_refs = ["这张图", "这个图", "这张", "原图", "上图", "画布", "canvas",
                   "这个节点", "这张照片", "这张图片", "图中", "画面中", "图里",
                   "上面这", "刚才那"]
    return any(r in q for r in canvas_refs)


def _safe_loads(raw):
    if raw is None:
        return None
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return None


def extract_response_text(turns_raw) -> str:
    turns = _safe_loads(turns_raw)
    if not isinstance(turns, list):
        return ""
    return "\n".join(
        t.get("output_text", "")
        for t in turns
        if isinstance(t, dict) and t.get("output_text")
    )


def extract_thinking(turns_raw) -> str:
    turns = _safe_loads(turns_raw)
    if not isinstance(turns, list):
        return ""
    return "\n".join(
        t.get("output_thinking", "")
        for t in turns
        if isinstance(t, dict) and t.get("output_thinking")
    )


def extract_gen_tool_inputs(turns_raw) -> list[dict]:
    """提取所有 gen_image / gen_video / gen_audio 的完整 tool_input。"""
    turns = _safe_loads(turns_raw)
    if not isinstance(turns, list):
        return []
    out = []
    for t in turns:
        if not isinstance(t, dict):
            continue
        for tc in t.get("tool_calls", []) or []:
            if not isinstance(tc, dict):
                continue
            name = (tc.get("tool_name") or "").lower()
            if any(k in name for k in ("gen_image", "generate_image",
                                       "gen_video", "generate_video",
                                       "gen_audio", "gen_voice")):
                ti = tc.get("tool_input")
                if isinstance(ti, str):
                    ti = _safe_loads(ti) or {"_raw": ti}
                out.append({
                    "turn_no":  t.get("turn_no"),
                    "tool":     tc.get("tool_name"),
                    "input":    ti,
                })
    return out


def list_coords(samples: list[dict], top_n: int = 30) -> None:
    cnt = Counter(r["_coord"] for r in samples)
    total = sum(cnt.values())
    print("\n" + "=" * 76, flush=True)
    print(f"(O, S, M) 频率分布（top {top_n}，共 {total} 条）", flush=True)
    print("=" * 76, flush=True)
    print(f"  {'坐标':<46} {'频次':>8} {'占比':>8}", flush=True)
    print("  " + "-" * 70, flush=True)
    for coord, c in cnt.most_common(top_n):
        print(f"  {coord:<46} {c:>8} {c/total*100:>7.1f}%", flush=True)


def filter_by_coord(samples: list[dict], target_coord: tuple, n: int) -> list[dict]:
    matched = [r for r in samples if (r["_O"], r["_S"], r["_M"]) == target_coord]
    print(f"    场景 {target_coord} 匹配 {len(matched)} 条 → 取前 {min(n, len(matched))} 条", flush=True)
    return matched[:n]


# ============================================================
# 3. 评分（5 维 reference-free）
# ============================================================

# ─── 3.1 工具关键词 + 期望工具兜底 ─────────────────────────
_TOOL_KEYWORDS = {
    "read":      ["read_canvas", "get_canvas", "search_node", "analyze_media"],
    "gen_image": ["gen_image", "generate_image"],
    "gen_video": ["gen_video", "generate_video"],
    "gen_audio": ["gen_audio", "gen_voice", "tts"],
    "create":    ["create_text", "create_node", "create_media"],
    "modify":    ["update_canvas", "update_node", "patch_node"],
    "clarify":   ["askuser", "ask_question"],
}

_EXPECTED_BY_OM = {
    ("Derive",  "生图"):    {"gen_image"},
    ("Derive",  "生视频"):  {"gen_video"},
    ("Derive",  "生语音"):  {"gen_audio"},
    ("Derive",  "纯文本"):  {"read"},
    ("Modify",  "生图"):    {"gen_image"},
    ("Modify",  "纯文本"):  {"read", "modify"},
    ("Create",  "纯文本"):  {"create"},
    ("Query",   "纯文本"):  {"read"},
    ("Discuss", "纯文本"):  set(),  # v3: 纯讨论无须工具
    ("Clarify", "纯文本"):  {"clarify"},
}

_EXPECTED_BY_M = {
    "生图":   {"gen_image"},
    "生视频": {"gen_video"},
    "生语音": {"gen_audio"},
}


def _has_tool_class(tool_names: list[str], tool_class: str) -> bool:
    keys = _TOOL_KEYWORDS.get(tool_class, [tool_class])
    names_lower = [t.lower() for t in tool_names]
    return any(any(k in n for k in keys) for n in names_lower)


def _resolve_expected(coord: tuple, scenario_preset: dict | None) -> tuple[set | None, str]:
    """
    三级 fallback：preset → (O,M) → M。

    返回 (expected_set, source)，其中 expected_set 区分三种语义：
      - None        : 没找到任何预设，走兜底中位分
      - set()       : 明确"该场景不该调任何工具"（如 Discuss）
      - {"x", "y"}  : 明确期望调用的工具类
    """
    if scenario_preset is not None and "expected_tools" in scenario_preset:
        return scenario_preset["expected_tools"], "preset"
    om = (coord[0], coord[2])
    if om in _EXPECTED_BY_OM:
        return _EXPECTED_BY_OM[om], "by_om"
    if coord[2] in _EXPECTED_BY_M:
        return _EXPECTED_BY_M[coord[2]], "by_m"
    return None, "none"


# ─── 3.2 NEW: context_reference 维度 ───────────────────────
# query 里出现这些词，意味着用户在指代某个画布上的对象
_REFERENCE_HINTS = [
    "这个", "这款", "这张", "这条", "这幅", "这一", "这里",
    "那个", "那张", "那款", "那条",
    "原图", "原片", "图中", "画中", "画面中", "上面", "上图", "刚才", "上一",
    "当前", "现有", "已有", "之前",
    "把这", "改这", "把那", "保留", "去掉", "替换", "改成", "调整", "修改",
    "image-", "video-", "node_id",  # query 里直接给 node id
]

# gen_image / gen_video 入参里这些字段算"显式引用"
_REF_FIELDS = (
    "reference_node_ids", "reference_image_ids", "reference_video_ids",
    "image_node_ids", "source_node_ids", "ref_ids",
)


def query_has_reference_intent(q: str) -> bool:
    if not q:
        return False
    return any(h in q for h in _REFERENCE_HINTS)


def gen_input_has_canvas_ref(gen_inputs: list[dict]) -> tuple[bool, dict]:
    """检查 gen_image/gen_video 入参是否带任何 canvas 引用证据。"""
    evidence = {
        "ref_node_ids": [],
        "node_id_in_prompt": [],
        "image_placeholder": [],
    }
    for call in gen_inputs:
        ti = call.get("input")
        if not isinstance(ti, dict):
            continue
        # 顶层和 requests 里的引用字段
        candidates = [ti] + list(ti.get("requests", []) or [])
        for c in candidates:
            if not isinstance(c, dict):
                continue
            for f in _REF_FIELDS:
                v = c.get(f)
                if isinstance(v, list) and v:
                    evidence["ref_node_ids"].extend(v)
        # prompt 里的 image-xxx / video-xxx ID 或 {{Image N}} 占位
        flat = json.dumps(ti, ensure_ascii=False)
        evidence["node_id_in_prompt"].extend(
            re.findall(r"(?:image|video|character|scene|audio)-[0-9a-f-]{6,}", flat, re.I)
        )
        evidence["image_placeholder"].extend(
            re.findall(r"\{\{\s*Image\s*\d+\s*\}\}", flat)
        )
    has_any = any(evidence[k] for k in evidence)
    return has_any, evidence


def score_context_ref(sample: dict, preset: dict | None) -> tuple[float, str]:
    """
    返回 (score, reason)。

    规则:
      - needs_context_ref = "never"        → 不评分，返回 (1.0, "n/a")
      - needs_context_ref = "always"       → 必须有引用，没有 → 0.0
      - needs_context_ref = "conditional"  → 看 query 有无指代信号
      - 模态 ≠ 生图/生视频/生语音           → 不评分
    """
    M = sample["_M"]
    needs = (preset or {}).get("needs_context_ref", "conditional")

    if needs == "never" or M not in ("生图", "生视频", "生语音"):
        return 1.0, "n/a (非生成场景)"

    gen_inputs = sample.get("_gen_inputs") or []
    if not gen_inputs:
        # 期望生成但没生成 → 由 output 维度处理，这里不重复扣
        return 1.0, "n/a (未触发生成调用)"

    has_ref, ev = gen_input_has_canvas_ref(gen_inputs)
    q = sample.get("query") or ""
    has_intent = query_has_reference_intent(q)

    if needs == "always":
        if has_ref:
            return 1.0, f"已引用画布（{_summarize_ev(ev)}）"
        return 0.0, "修订场景但 gen 入参未带 canvas 引用 ⚠️"

    # conditional
    if has_intent and has_ref:
        return 1.0, f"用户指代 + 已引用（{_summarize_ev(ev)}）"
    if has_intent and not has_ref:
        return 0.2, "用户 query 含指代信号但 gen 入参未带任何引用 ⚠️"
    if not has_intent:
        return 1.0, "独立创作请求，无需引用"
    return 0.6, ""


def _summarize_ev(ev: dict) -> str:
    parts = []
    if ev["ref_node_ids"]:
        parts.append(f"ref_node_ids×{len(ev['ref_node_ids'])}")
    if ev["node_id_in_prompt"]:
        parts.append(f"prompt中节点ID×{len(ev['node_id_in_prompt'])}")
    if ev["image_placeholder"]:
        parts.append(f"占位×{len(ev['image_placeholder'])}")
    return ", ".join(parts) or "无"


def _summarize_gen_inputs_for_jsonl(gen_inputs: list[dict]) -> list[dict]:
    """把每次 gen_image / gen_video / gen_audio 的 input 简化成 jsonl 友好格式。

    保留的关键字段：
      - tool: 工具名
      - has_ref_ids: 是否带 reference_node_ids（含数量）
      - has_node_id_in_prompt: prompt 字段里是否提及 image-xxx 节点 ID
      - has_placeholder: 是否含 {{Image N}} 占位符
      - prompt_len: 主 prompt 字段长度
      - prompt_excerpt: 前 200 字
      - keys: input 顶层 key（用于 debug 入参 schema）
    """
    out = []
    for gi in gen_inputs[:6]:
        inp = gi.get("input") or {}
        if isinstance(inp, str):
            try:
                inp = json.loads(inp)
            except Exception:
                inp = {"_raw": inp}
        if not isinstance(inp, dict):
            inp = {"_raw": str(inp)}

        ref_ids_count = 0
        for f in _REF_FIELDS:
            v = inp.get(f)
            if isinstance(v, list):
                ref_ids_count += len(v)
            elif v:
                ref_ids_count += 1

        prompt_str = ""
        for k in ("prompt", "instruction", "description", "text", "input_text"):
            if isinstance(inp.get(k), str):
                prompt_str = inp[k]
                break

        node_in_prompt = bool(re.search(
            r"(image|video|character|scene|audio)-[0-9a-f-]{6,}",
            json.dumps(inp, ensure_ascii=False),
            re.I,
        ))
        has_placeholder = bool(re.search(
            r"\{\{\s*(image|video|file_ref|node_id)\s*[:|_]",
            json.dumps(inp, ensure_ascii=False),
            re.I,
        ))

        out.append({
            "tool": gi.get("tool"),
            "has_ref_ids": ref_ids_count,
            "has_node_id_in_prompt": node_in_prompt,
            "has_placeholder": has_placeholder,
            "prompt_len": len(prompt_str),
            "prompt_excerpt": prompt_str[:200],
            "keys": sorted(inp.keys())[:12],
        })
    return out


# ─── 3.3 user_followup 维度 ────────────────────────────────
# v3 Bug 4 fix: 把"修改诉求"从负向中拆出来，单独归为 correction（中性偏负）
# 真正的"强负向"= 用户明确表达"上一轮做错/做坏了"
_POSITIVE_HINTS = [
    "很好", "不错", "可以了", "好的", "完美", "棒", "赞", "对的",
    "保留", "通过", "确认", "OK", "ok", "Ok", "👍", "满意",
    "就这样", "可", "行", "嗯",
]
_STRONG_NEGATIVE_HINTS = [
    # 明确表达"做错了/做不到/没出来"
    "不对", "不行", "不是", "错了", "不好", "不满意", "很差", "太差",
    "失败", "报错", "看不到", "没生成", "根本没", "完全错", "搞错",
    "为什么不", "为啥不", "怎么不", "为什么没", "为啥没", "怎么没",
    "说了多少遍", "又错", "还是错", "又没", "还是没",
    "糟糕", "垃圾", "毫无", "废了",
]
_CORRECTION_HINTS = [
    # 用户在指导/微调，不一定是抱怨；含义=上一轮还没到位但也不算坏
    "重做", "重新", "改成", "改为", "改一下", "调整", "修改",
    "不要", "去掉", "去除", "换成", "换一个", "换个",
    "把", "再加", "加一", "加上", "去掉",
]
_CONTINUATION_HINTS = [
    # 用户继续往下推进，说明上一轮已被接受
    "继续", "下一", "接着", "还要", "再来一", "再生成", "再画", "再做",
    "另外", "下一个", "接下来", "然后",
]
# 同一段内的 follow-up（gap < 60min）= 大概率还在迭代
SEGMENT_GAP_MINUTES = 60


def _gap_minutes(t1, t2) -> float | None:
    if not (t1 and t2):
        return None
    try:
        from datetime import datetime as _dt
        d1 = _dt.fromisoformat(str(t1).replace("Z", "+00:00"))
        d2 = _dt.fromisoformat(str(t2).replace("Z", "+00:00"))
        return abs((d2 - d1).total_seconds() / 60)
    except Exception:
        return None


def score_user_followup(sample: dict) -> tuple[float, str, str]:
    """
    返回 (score, sentiment_label, reason)。

    sentiment_label ∈ {positive, continuation, neutral, correction,
                       negative, abandoned, no_followup, mixed}

    v3 Bug 4 fix: 把"修改诉求"（改/再/调整/换成）拆成独立的 correction 类，
    避免和真正的强负向（不对/失败/为什么不...）混在一起。
    """
    nq = sample.get("next_query") or ""
    nstatus = sample.get("next_status") or ""
    gap = _gap_minutes(sample.get("created_at"), sample.get("next_created_at"))

    if nstatus == "abandoned":
        return 0.10, "abandoned", "下一轮 user 放弃 ⚠️"

    if not nq.strip():
        return 0.55, "no_followup", "无下一轮 query（中性默认）"

    has_pos = any(h in nq for h in _POSITIVE_HINTS)
    has_neg = any(h in nq for h in _STRONG_NEGATIVE_HINTS)
    has_cor = any(h in nq for h in _CORRECTION_HINTS)
    has_cont = any(h in nq for h in _CONTINUATION_HINTS)

    if has_neg:
        return 0.20, "negative", f"下一轮含强负向信号: {nq[:80]}"

    if has_pos and not has_cor:
        return 0.95, "positive", f"下一轮含正向反馈: {nq[:80]}"

    if has_cont and not has_cor:
        return 0.80, "continuation", f"下一轮继续推进新任务: {nq[:80]}"

    if has_cor:
        # 修改诉求：上一轮没到位，但用户没生气，给中位偏低
        if has_pos:
            return 0.65, "mixed", f"下一轮在赞同基础上微调: {nq[:80]}"
        return 0.45, "correction", f"下一轮在纠正/微调: {nq[:80]}"

    # 没匹配任何关键词 → 看 gap
    if gap is not None and gap <= SEGMENT_GAP_MINUTES:
        return 0.60, "neutral", f"同段下一轮（无明显情绪词）: {nq[:80]}"
    return 0.65, "neutral", f"跨段下一轮（无明显情绪词）: {nq[:80]}"


# ─── 3.3.5 v3 NEW: latency 维度 ────────────────────────────
# 不同模态用户容忍度差异巨大：纯文本秒级，生图 30~60s，生视频 1~3min
# 阶梯函数：返回 (score 0~1, reason)
_LATENCY_TIERS = {
    # M -> [(threshold_ms, score)]，按从低到高匹配第一个 ≤ threshold
    "纯文本": [(5_000, 1.00), (10_000, 0.90), (20_000, 0.75),
              (40_000, 0.55), (60_000, 0.40), (float("inf"), 0.25)],
    "生图":   [(20_000, 1.00), (45_000, 0.90), (75_000, 0.75),
              (120_000, 0.55), (180_000, 0.40), (float("inf"), 0.25)],
    "生视频": [(60_000, 1.00), (120_000, 0.90), (180_000, 0.75),
              (300_000, 0.55), (480_000, 0.40), (float("inf"), 0.25)],
    "生语音": [(15_000, 1.00), (30_000, 0.90), (60_000, 0.75),
              (90_000, 0.55), (150_000, 0.40), (float("inf"), 0.25)],
    "多模态组合": [(60_000, 1.00), (120_000, 0.90), (180_000, 0.75),
                (300_000, 0.55), (480_000, 0.40), (float("inf"), 0.25)],
}


def score_latency(sample: dict) -> tuple[float, str]:
    """根据 duration_ms 和场景模态打分，返回 (score, reason)。"""
    dur = sample.get("duration_ms")
    if dur is None:
        return 0.60, "无 duration_ms（中性默认）"
    try:
        dur_ms = float(dur)
    except (TypeError, ValueError):
        return 0.60, "duration_ms 非法（中性默认）"
    M = sample.get("_M") or "纯文本"
    tiers = _LATENCY_TIERS.get(M, _LATENCY_TIERS["纯文本"])
    for thr, s in tiers:
        if dur_ms <= thr:
            return s, f"{dur_ms/1000:.1f}s [{M}]"
    return 0.25, f"{dur_ms/1000:.1f}s [{M}]"


# ─── 3.4 综合规则评分 ───────────────────────────────────
def judge_rule(sample: dict, preset: dict | None = None) -> dict:
    """
    v3 评分规则：6 维度加权 + followup 乘性惩罚。

    维度权重：
      intent 0.15 + tool 0.10 + output 0.15 + context_ref 0.15
      + user_followup 0.30 + latency 0.15 = 1.00

    乘性惩罚（避免单维补偿掉用户已经明确不满意的样本）：
      followup ∈ {abandoned, negative}  → overall *= 0.65
      intent < 0.30 (走错路线)          → overall *= 0.85
    """
    coord = (sample["_O"], sample["_S"], sample["_M"])
    tools: list[str] = sample.get("_tools") or []
    response: str = sample.get("_response_text") or ""

    # ── intent (Bug 1 fix: 区分 None / set() / 非空) ──
    expected, expected_src = _resolve_expected(coord, preset)
    if expected is None:
        intent, intent_reason = 0.50, "无期望工具集预设（兜底中性）"
    elif len(expected) == 0:
        # 明确"该场景不该调任何工具"（如 Discuss）
        if not tools:
            intent, intent_reason = 1.00, f"无须调工具且未调（{expected_src}）"
        else:
            # 调了多余工具：每多一个扣一点
            intent = round(max(0.30, 1.0 - 0.20 * len(tools)), 2)
            intent_reason = f"无须调工具但调了 {len(tools)} 次：{','.join(tools[:3])}"
    else:
        hit_set = {cls for cls in expected if _has_tool_class(tools, cls)}
        hit = len(hit_set)
        intent = round(hit / len(expected), 2)
        miss = expected - hit_set
        intent_reason = (
            f"工具命中 {hit}/{len(expected)}[{expected_src}]"
            + (f" 缺 {'/'.join(sorted(miss))}" if miss else "")
        )

    # ── tool ──
    n = len(tools)
    if n == 0 and coord[0] not in ("Query", "Discuss"):
        tool_score = 0.30
        tool_reason = "未调用任何工具但场景非纯查询/讨论"
    elif n > 15:
        tool_score = max(0.30, 1.0 - 0.04 * (n - 15))
        tool_reason = f"调用过多 {n} 次"
    elif n == 0:
        tool_score = 1.00
        tool_reason = "无须调工具，0 次（OK）"
    else:
        tool_score = round(min(1.0, 0.60 + 0.05 * min(n, 8)), 2)
        tool_reason = f"调用 {n} 次"

    # ── output ──
    out_score = 1.0
    out_reasons = []
    if coord[2] == "生图" and not _has_tool_class(tools, "gen_image"):
        out_score -= 0.5
        out_reasons.append("生图场景但未触发 gen_image")
    if coord[2] == "生视频" and not _has_tool_class(tools, "gen_video"):
        out_score -= 0.5
        out_reasons.append("生视频场景但未触发 gen_video")
    if not response.strip():
        out_score -= 0.3
        out_reasons.append("无最终文本回复")
    elif len(response) < 20:
        out_score -= 0.1
        out_reasons.append(f"文本回复过短 {len(response)} 字符")
    out_score = round(max(0.0, out_score), 2)
    out_reason = "；".join(out_reasons) or "OK"

    # ── context_ref ──
    ctx_score, ctx_reason = score_context_ref(sample, preset)

    # ── user_followup ──
    fu_score, fu_label, fu_reason = score_user_followup(sample)

    # ── v3 NEW: latency ──
    lat_score, lat_reason = score_latency(sample)

    # ── 加权求和 ──
    raw = (
        intent * 0.15
        + tool_score * 0.10
        + out_score * 0.15
        + ctx_score * 0.15
        + fu_score * 0.30
        + lat_score * 0.15
    )

    # ── v3 NEW: 乘性惩罚 ──
    multipliers = []
    if fu_label in ("abandoned", "negative"):
        raw *= 0.65
        multipliers.append(f"followup={fu_label} ×0.65")
    if intent < 0.30:
        raw *= 0.85
        multipliers.append(f"intent<0.3 ×0.85")
    overall = round(max(0.0, min(1.0, raw)), 2)

    return {
        "intent":        intent,
        "tool":          tool_score,
        "output":        out_score,
        "context_ref":   ctx_score,
        "user_followup": fu_score,
        "latency":       lat_score,
        "overall":       overall,
        "intent_reason": intent_reason,
        "tool_reason":   tool_reason,
        "output_reason": out_reason,
        "context_ref_reason": ctx_reason,
        "user_followup_reason": fu_reason,
        "user_followup_label":  fu_label,
        "latency_reason": lat_reason,
        "penalty":       "; ".join(multipliers) if multipliers else "",
        "_judge":        "rule",
    }


def score_all(samples: list[dict], judge: str, preset: dict | None) -> list[dict]:
    print(f">>> [3/4] 评分中（judge={judge}）...", flush=True)
    fn = judge_rule  # llm 后续接入
    for i, s in enumerate(samples, 1):
        try:
            s["_score"] = fn(s, preset=preset)
        except Exception as e:
            s["_score"] = {
                "intent": 0, "tool": 0, "output": 0, "context_ref": 0,
                "user_followup": 0, "latency": 0, "overall": 0,
                "intent_reason": f"评分失败: {e}",
                "tool_reason": "", "output_reason": "", "context_ref_reason": "",
                "user_followup_reason": "", "user_followup_label": "error",
                "latency_reason": "", "penalty": "",
                "_judge": f"{judge}:error",
            }
        if i % 10 == 0:
            print(f"    {i}/{len(samples)} done", flush=True)
    return samples


# ============================================================
# 4. JSONL 落盘
# ============================================================

def dump_jsonl(samples: list[dict], path: Path) -> Path:
    with path.open("w", encoding="utf-8") as f:
        for s in samples:
            slim = {
                "run_id":         s.get("run_id"),
                "conversation_id": s.get("conversation_id"),
                "created_at":     str(s.get("created_at")),
                "model":          s.get("model"),
                "query":          (s.get("query") or "")[:500],
                "next_query":     (s.get("next_query") or "")[:300],
                "next_status":    s.get("next_status"),
                "coord":          s.get("_coord"),
                "O":              s.get("_O"),
                "O_seq":          s.get("_O_seq"),
                "S":              s.get("_S"),
                "M":              s.get("_M"),
                "tools":          (s.get("_tools") or [])[:30],
                "gen_input_count": len(s.get("_gen_inputs") or []),
                "gen_inputs_summary": _summarize_gen_inputs_for_jsonl(s.get("_gen_inputs") or []),
                "response_excerpt": (s.get("_response_text") or "")[:500],
                "duration_ms":    s.get("duration_ms"),
                "total_cost_usd": s.get("total_cost_usd"),
                "score":          s.get("_score"),
            }
            f.write(json.dumps(slim, ensure_ascii=False) + "\n")
    return path


# ============================================================
# 5. HTML 渲染
# ============================================================

CSS = """
  body { font-family: -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif;
          margin: 24px auto; max-width: 1280px; color: #222; }
  h1, h2, h3 { color: #1a3a6e; }
  .meta { color: #888; font-size: 13px; }
  .summary { background: #f3f6fb; padding: 16px 20px; border-radius: 8px; margin: 16px 0; }
  .summary p { margin: 6px 0; }
  .summary b { color: #1a3a6e; }
  .pill { display: inline-block; padding: 2px 10px; border-radius: 10px;
           font-size: 12px; margin-right: 4px; white-space: nowrap; }
  .high { background: #e2f5e9; color: #1a7a3a; }
  .mid  { background: #fff5da; color: #8c6d10; }
  .low  { background: #fce4e4; color: #b53030; }
  .na   { background: #eee; color: #666; }
  .pos  { background: #e2f5e9; color: #1a7a3a; }
  .neg  { background: #fce4e4; color: #b53030; }
  .neu  { background: #eee; color: #555; }
  table { width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 13px; }
  th, td { border-bottom: 1px solid #eee; padding: 8px 10px; text-align: left;
           vertical-align: top; }
  th { background: #fafbfc; position: sticky; top: 0; }
  td.score { font-weight: bold; text-align: center; width: 48px; }
  td.q { max-width: 280px; }
  td.r { max-width: 280px; color: #555; font-size: 12px; }
  td.fu { max-width: 200px; font-size: 12px; }
  details { margin: 6px 0; padding: 10px 12px; background: #fafbfc;
             border-radius: 6px; border: 1px solid #eee; }
  details summary { cursor: pointer; font-weight: 600; }
  pre { white-space: pre-wrap; font-size: 12px; max-height: 240px;
         overflow: auto; background: #fff; padding: 6px; border-radius: 4px;
         border: 1px solid #eef; }
  code { background: #eef; padding: 1px 5px; border-radius: 3px; font-size: 12px; }
  .bar { display: inline-block; height: 10px; background: #5b8def;
          vertical-align: middle; margin-left: 4px; border-radius: 2px; }
  .scenario-card { border: 1px solid #e0e6ee; border-radius: 8px;
                   padding: 16px; margin: 16px 0; background: #fff; }
"""


def cls(s: float | None) -> str:
    if s is None:
        return "na"
    return "high" if s >= 0.8 else ("mid" if s >= 0.5 else "low")


def fu_cls(label: str) -> str:
    return {
        "positive": "pos",
        "negative": "neg",
        "abandoned": "neg",
        "continuation": "pos",   # 继续推进 = 上一轮被接受
        "neutral": "neu",
        "mixed": "neu",
        "correction": "neu",     # v3 NEW: 中性微调
        "no_followup": "na",
        "error": "neg",
    }.get(label, "na")


def render_low_section(samples_low: list[dict]) -> str:
    parts = []
    for s in samples_low:
        sc = s["_score"]
        gen_inputs_html = ""
        if s.get("_gen_inputs"):
            inputs_str = json.dumps(
                [{"tool": gi["tool"], "input": gi["input"]} for gi in s["_gen_inputs"][:3]],
                ensure_ascii=False, indent=2,
            )
            gen_inputs_html = (
                f'<p><b>gen 工具入参（前 3 个）：</b></p>'
                f'<pre>{escape(inputs_str[:2500])}</pre>'
            )
        penalty_html = (
            f'<span class="pill neg">惩罚 {escape(sc["penalty"])}</span>'
            if sc.get("penalty") else ""
        )
        parts.append(
            f'<details><summary>'
            f'<span class="pill {cls(sc["overall"])}">总分 {sc["overall"]:.2f}</span> &nbsp;'
            f'<span class="pill {fu_cls(sc.get("user_followup_label",""))}">'
            f'下一轮 {sc.get("user_followup_label","-")}</span> &nbsp;'
            f'{penalty_html} &nbsp;'
            f'<code>{escape(str(s["run_id"])[:8])}</code> · '
            f'{escape(s["_coord"])}'
            f'</summary>'
            f'<p><b>本轮 Query：</b>{escape((s.get("query") or "")[:400])}</p>'
            f'<p><b>下一轮 Query：</b>{escape((s.get("next_query") or "(无)")[:200])}</p>'
            f'<p><b>6 维评分理由：</b></p>'
            f'<ul style="margin:4px 0">'
            f'<li>intent <b>{sc["intent"]:.2f}</b> — {escape(sc.get("intent_reason",""))}</li>'
            f'<li>tool <b>{sc["tool"]:.2f}</b> — {escape(sc.get("tool_reason",""))}</li>'
            f'<li>output <b>{sc["output"]:.2f}</b> — {escape(sc.get("output_reason",""))}</li>'
            f'<li>context_ref <b>{sc["context_ref"]:.2f}</b> — {escape(sc.get("context_ref_reason",""))}</li>'
            f'<li>user_followup <b>{sc["user_followup"]:.2f}</b> — {escape(sc.get("user_followup_reason",""))}</li>'
            f'<li>latency <b>{sc.get("latency",0):.2f}</b> — {escape(sc.get("latency_reason",""))}</li>'
            f'</ul>'
            f'<p><b>工具调用：</b><code>{escape(str((s.get("_tools") or [])[:10]))}</code></p>'
            f'{gen_inputs_html}'
            f'<p><b>Agent 回复（截断）：</b></p>'
            f'<pre>{escape((s["_response_text"] or "")[:1200])}</pre>'
            f'</details>'
        )
    return "\n".join(parts) if parts else "<p>（无低分样本）</p>"


def render_table(samples_sorted: list[dict]) -> str:
    rows = []
    for i, s in enumerate(samples_sorted, 1):
        sc = s["_score"]
        lat = sc.get("latency", 0) or 0
        rows.append(
            f'<tr>'
            f'<td>{i}</td>'
            f'<td><code>{escape(str(s["run_id"])[:8])}</code></td>'
            f'<td class="q">{escape((s.get("query") or "")[:120])}</td>'
            f'<td class="score {cls(sc["intent"])}">{sc["intent"]:.2f}</td>'
            f'<td class="score {cls(sc["tool"])}">{sc["tool"]:.2f}</td>'
            f'<td class="score {cls(sc["output"])}">{sc["output"]:.2f}</td>'
            f'<td class="score {cls(sc["context_ref"])}">{sc["context_ref"]:.2f}</td>'
            f'<td class="score {cls(sc["user_followup"])}">{sc["user_followup"]:.2f}</td>'
            f'<td class="score {cls(lat)}">{lat:.2f}</td>'
            f'<td class="score {cls(sc["overall"])}">{sc["overall"]:.2f}</td>'
            f'<td class="fu"><span class="pill {fu_cls(sc.get("user_followup_label",""))}">'
            f'{escape(sc.get("user_followup_label","-"))}</span><br/>'
            f'<small>{escape((s.get("next_query") or "")[:60])}</small></td>'
            f'</tr>'
        )
    return (
        '<table><thead><tr>'
        '<th>#</th><th>Run</th><th>Query</th>'
        '<th class="score">意图</th><th class="score">工具</th>'
        '<th class="score">输出</th><th class="score">上下文</th>'
        '<th class="score">下轮</th><th class="score">延迟</th>'
        '<th class="score">总分</th>'
        '<th>下一轮反馈</th>'
        '</tr></thead><tbody>'
        + "\n".join(rows)
        + '</tbody></table>'
    )


def render_summary_block(samples: list[dict], coord_str: str) -> str:
    if not samples:
        return f'<div class="scenario-card"><h3>{escape(coord_str)}</h3><p>无匹配样本</p></div>'

    def avg(k):
        return sum(s["_score"][k] for s in samples) / len(samples)

    avg_o = avg("overall")
    avg_i, avg_t, avg_oo = avg("intent"), avg("tool"), avg("output")
    avg_c, avg_f = avg("context_ref"), avg("user_followup")
    avg_l = sum((s["_score"].get("latency", 0) or 0) for s in samples) / len(samples)
    high = sum(1 for s in samples if s["_score"]["overall"] >= 0.8)
    mid = sum(1 for s in samples if 0.5 <= s["_score"]["overall"] < 0.8)
    low = sum(1 for s in samples if s["_score"]["overall"] < 0.5)
    fu_dist = Counter(s["_score"].get("user_followup_label", "") for s in samples)
    penalty_n = sum(1 for s in samples if s["_score"].get("penalty"))

    fu_html = " ".join(
        f'<span class="pill {fu_cls(k)}">{escape(k)} {v}</span>'
        for k, v in fu_dist.most_common()
    )

    return f"""
    <div class="scenario-card">
      <h3>{escape(coord_str)}</h3>
      <p>样本 <b>{len(samples)}</b> · 总分均值 <b>{avg_o:.2f}</b>
         · 高 <b>{high}</b> / 中 <b>{mid}</b> / 低 <b>{low}</b>
         · 触发乘性惩罚 <b>{penalty_n}</b></p>
      <p>6 维均分 —
         意图 <b>{avg_i:.2f}</b> · 工具 <b>{avg_t:.2f}</b> · 输出 <b>{avg_oo:.2f}</b>
         · 上下文 <b>{avg_c:.2f}</b> · 下轮 <b>{avg_f:.2f}</b> · 延迟 <b>{avg_l:.2f}</b></p>
      <p>下一轮反馈分布: {fu_html}</p>
    </div>
    """


def render_single_report(samples: list[dict], coord_str: str, preset_label: str,
                          judge: str, days: int, out_path: Path) -> Path:
    print(f">>> [4/4] 渲染 HTML 报告 → {out_path.name} ...", flush=True)
    if not samples:
        out_path.write_text(
            f"<h1>MVP Eval — {coord_str}</h1><p>无匹配样本，请 --list-coords 看真实分布。</p>",
            encoding="utf-8",
        )
        return out_path

    samples_sorted = sorted(samples, key=lambda x: x["_score"]["overall"])

    def avg(k):
        return sum(s["_score"][k] for s in samples) / len(samples)

    avg_o = avg("overall")
    avg_i, avg_t, avg_oo = avg("intent"), avg("tool"), avg("output")
    avg_c, avg_f = avg("context_ref"), avg("user_followup")
    avg_l = sum((s["_score"].get("latency", 0) or 0) for s in samples) / len(samples)
    high = sum(1 for s in samples if s["_score"]["overall"] >= 0.8)
    mid = sum(1 for s in samples if 0.5 <= s["_score"]["overall"] < 0.8)
    low = sum(1 for s in samples if s["_score"]["overall"] < 0.5)
    fu_dist = Counter(s["_score"].get("user_followup_label", "") for s in samples)
    fu_html = " ".join(
        f'<span class="pill {fu_cls(k)}">{escape(k)} {v}</span>'
        for k, v in fu_dist.most_common()
    )
    penalty_n = sum(1 for s in samples if s["_score"].get("penalty"))

    html = f"""<!DOCTYPE html><html lang="zh-CN"><head>
<meta charset="utf-8"><title>MVP Eval — {escape(preset_label)} {escape(coord_str)}</title>
<style>{CSS}</style></head><body>
<h1>MVP Eval Report — {escape(preset_label)} <small style="color:#888">v3</small></h1>
<p class="meta">坐标 <code>{escape(coord_str)}</code> · judge <code>{escape(judge)}</code>
 · 生成 {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
 · 数据窗口 最近 {days} 天</p>

<div class="summary">
  <p>样本数 <b>{len(samples)}</b> · 总分均值 <b>{avg_o:.2f}</b>
     · 触发乘性惩罚 <b>{penalty_n}</b></p>
  <p>分布
     <span class="pill high">高分 ≥0.8 &nbsp;{high}</span>
     <span class="pill mid">中分 0.5~0.8 &nbsp;{mid}</span>
     <span class="pill low">低分 &lt;0.5 &nbsp;{low}</span>
  </p>
  <p>6 维均分 —
     意图 <b>{avg_i:.2f}</b><span class="bar" style="width:{int(avg_i*60)}px"></span>
     · 工具 <b>{avg_t:.2f}</b><span class="bar" style="width:{int(avg_t*60)}px"></span>
     · 输出 <b>{avg_oo:.2f}</b><span class="bar" style="width:{int(avg_oo*60)}px"></span>
     · 上下文引用 <b>{avg_c:.2f}</b><span class="bar" style="width:{int(avg_c*60)}px"></span>
     · 下轮反馈 <b>{avg_f:.2f}</b><span class="bar" style="width:{int(avg_f*60)}px"></span>
     · 延迟 <b>{avg_l:.2f}</b><span class="bar" style="width:{int(avg_l*60)}px"></span></p>
  <p>下一轮反馈分布: {fu_html}</p>
</div>

<h2>低分 Top {min(5,len(samples))}（重点 review）</h2>
{render_low_section(samples_sorted[:5])}

<h2>全部样本（按总分升序）</h2>
{render_table(samples_sorted)}

<h2>方法论</h2>
<details open>
<summary>v3 6 维评分逻辑（rule mode）</summary>
<pre>权重: intent 0.15 + tool 0.10 + output 0.15 + context_ref 0.15 + user_followup 0.30 + latency 0.15

乘性惩罚: followup ∈ {{abandoned, negative}} → ×0.65
          intent &lt; 0.30 (走错路线)         → ×0.85

intent        = 期望工具集命中率
                · preset.expected_tools = set() (Discuss) → 调 0 次=1.0，多调扣分
                · preset → (O,M) → M 三级 fallback
tool          = 调用次数合理度（无须工具 0 次=1.0；过多扣分）
output        = 模态产物存在性 + 文本回复长度
context_ref   = 生图/生视频时入参是否带 canvas 引用
                · always (修订)：必须有引用
                · conditional (场景细化)：query 有指代信号才检查
                · never (纯查询/纯讨论)：不评分=1.0
user_followup = 下一轮 user query 的情绪信号 (v3 拆分了 correction)
                · positive(0.95) / continuation(0.80) / mixed(0.65) /
                  neutral(0.60-0.65) / correction(0.45) /
                  negative(0.20) / abandoned(0.10) / no_followup(0.55)
latency  v3 NEW = duration_ms 阶梯打分（按模态差异化容忍）
                · 纯文本 5s/10s/20s/40s/60s
                · 生图   20s/45s/75s/120s/180s
                · 生视频 60s/120s/180s/300s/480s
</pre>
</details>

</body></html>
"""
    out_path.write_text(html, encoding="utf-8")
    return out_path


def render_summary_report(scenario_results: list[dict], judge: str, days: int,
                           out_path: Path) -> Path:
    print(f">>> 渲染汇总报告 → {out_path.name} ...", flush=True)
    cards = []
    detail_links = []
    for sr in scenario_results:
        cards.append(render_summary_block(sr["samples"], f"{sr['label']} {sr['coord_str']}"))
        if sr.get("html_file"):
            detail_links.append(
                f'<li><a href="{escape(sr["html_file"].name)}">{escape(sr["label"])} '
                f'{escape(sr["coord_str"])}</a> — {len(sr["samples"])} 条</li>'
            )

    html = f"""<!DOCTYPE html><html lang="zh-CN"><head>
<meta charset="utf-8"><title>MVP Eval — Multi Scenario Summary</title>
<style>{CSS}</style></head><body>
<h1>MVP Eval — 多场景汇总</h1>
<p class="meta">judge <code>{escape(judge)}</code> · 生成 {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
 · 数据窗口 最近 {days} 天</p>

<h2>场景概览</h2>
{"".join(cards)}

<h2>详情报告</h2>
<ul>{"".join(detail_links)}</ul>

</body></html>
"""
    out_path.write_text(html, encoding="utf-8")
    return out_path


# ============================================================
# 6. CLI
# ============================================================

def parse_coord(s: str) -> tuple:
    parts = [p.strip() for p in s.split(",")]
    if len(parts) != 3:
        raise argparse.ArgumentTypeError("coord 格式：'O,S,M'，例 'Modify,修订,生图'")
    return tuple(parts)


def parse_scenarios(s: str) -> list[str]:
    if s.strip().lower() == "all":
        return DEFAULT_MULTI_SCENARIOS
    parts = [p.strip() for p in s.split(",") if p.strip()]
    bad = [p for p in parts if p not in SCENARIO_PRESETS]
    if bad:
        raise argparse.ArgumentTypeError(
            f"未知场景 alias: {bad}，可选: {list(SCENARIO_PRESETS)}"
        )
    return parts


def safe_print(msg: str):
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        sys.stdout.buffer.write((msg + "\n").encode("utf-8", errors="replace"))


def main():
    ap = argparse.ArgumentParser(description="画布 Agent EVals MVP Demo (v3)")
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--fetch-limit", type=int, default=8000)
    ap.add_argument("--n", type=int, default=30, help="每场景样本数")
    ap.add_argument("--coord", type=parse_coord,
                    help="自定义坐标 'O,S,M'，覆盖 --scenario")
    ap.add_argument("--scenario", choices=list(SCENARIO_PRESETS), default="image-edit",
                    help="单场景预设 alias")
    ap.add_argument("--scenarios", type=parse_scenarios,
                    help="多场景批量，例 'all' 或 'image-edit,video-edit'")
    ap.add_argument("--judge", choices=["rule", "llm"], default="rule")
    ap.add_argument("--list-coords", action="store_true",
                    help="只打印 (O,S,M) 频率分布")
    ap.add_argument("--out-dir", type=str, default=None,
                    help="输出目录（相对 evals/output/ 或绝对路径）；默认 evals/output/")
    args = ap.parse_args()

    # v3 NEW: 支持 --out-dir 把本次输出隔离到独立目录
    global OUTPUT_DIR
    if args.out_dir:
        out_path = Path(args.out_dir)
        if not out_path.is_absolute():
            out_path = Path(__file__).parent / "output" / args.out_dir
        out_path.mkdir(parents=True, exist_ok=True)
        OUTPUT_DIR = out_path
        print(f">>> 输出目录: {OUTPUT_DIR}", flush=True)

    rows = fetch_runs(days=args.days, fetch_limit=args.fetch_limit)
    samples = annotate(rows)

    if args.list_coords:
        list_coords(samples)
        return

    list_coords(samples, top_n=12)

    # ── 多场景模式 ─────────────────────────────────────
    if args.scenarios:
        scenario_results = []
        for alias in args.scenarios:
            preset = SCENARIO_PRESETS[alias]
            coord = preset["coord"]
            label = preset["label"]
            print(f"\n────── 场景: {label} {coord} ──────", flush=True)

            targets = filter_by_coord(samples, coord, args.n)
            if not targets:
                print(f"    ⚠️ 无匹配样本", flush=True)
                scenario_results.append({
                    "alias": alias, "label": label,
                    "coord_str": f"({coord[0]}, {coord[1]}, {coord[2]})",
                    "samples": [], "html_file": None,
                })
                continue

            targets = score_all(targets, judge=args.judge, preset=preset)
            jsonl_path = OUTPUT_DIR / f"mvp_results_{alias}.jsonl"
            html_path = OUTPUT_DIR / f"mvp_report_{alias}.html"
            dump_jsonl(targets, jsonl_path)
            render_single_report(
                targets, f"({coord[0]}, {coord[1]}, {coord[2]})",
                label, args.judge, args.days, html_path,
            )
            scenario_results.append({
                "alias": alias, "label": label,
                "coord_str": f"({coord[0]}, {coord[1]}, {coord[2]})",
                "samples": targets, "html_file": html_path,
            })

        summary_path = render_summary_report(
            scenario_results, args.judge, args.days,
            OUTPUT_DIR / "mvp_report_summary.html",
        )
        msg = (
            "\n" + "=" * 60
            + f"\n[DONE] {len(scenario_results)} scenarios"
            + f"\n  Summary HTML : {summary_path}"
            + "\n" + "=" * 60
        )
        safe_print(msg)
        return

    # ── 单场景模式 ─────────────────────────────────────
    if args.coord:
        coord = args.coord
        preset = None
        label = "自定义"
        for k, v in SCENARIO_PRESETS.items():
            if v["coord"] == coord:
                preset = v
                label = v["label"]
                break
    else:
        preset = SCENARIO_PRESETS[args.scenario]
        coord = preset["coord"]
        label = preset["label"]

    targets = filter_by_coord(samples, coord, args.n)
    if not targets:
        print(f"\n⚠️ 场景 {coord} 无匹配样本，请 --list-coords 看真实分布", flush=True)
        return

    targets = score_all(targets, judge=args.judge, preset=preset)
    coord_str = f"({coord[0]}, {coord[1]}, {coord[2]})"
    jsonl_path = dump_jsonl(targets, OUTPUT_DIR / "mvp_eval_results.jsonl")
    html_path = render_single_report(
        targets, coord_str, label, args.judge, args.days,
        OUTPUT_DIR / "mvp_report.html",
    )

    msg = (
        "\n" + "=" * 60
        + f"\n[DONE] scored {len(targets)} samples for {label}"
        + f"\n  JSONL : {jsonl_path}"
        + f"\n  HTML  : {html_path}"
        + "\n" + "=" * 60
    )
    safe_print(msg)


if __name__ == "__main__":
    main()
