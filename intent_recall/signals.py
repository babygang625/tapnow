#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
intent_recall/signals.py — 用户侧信号检测函数
==================================================
轨道 B（意图理解评估）召回所需的全部信号检测器。

设计原则：
  - 每个函数输入纯文本/JSON，输出 bool 或 (bool, evidence)
  - 不依赖 ADB / DB，可独立测试
  - 关键词列表保守，宁可漏召回也不假阳性
"""
from __future__ import annotations

import json
import re

# ============================================================
# 1. 画布状态信号
# ============================================================

def canvas_has_image_node(canvas_state) -> bool:
    """画布上是否有 image 类节点（被 query 引用 = 改图候选）"""
    if not canvas_state:
        return False
    text = canvas_state if isinstance(canvas_state, str) else json.dumps(canvas_state, ensure_ascii=False)
    return bool(re.search(r"image-[0-9a-f-]{20,}", text, re.IGNORECASE))


# ============================================================
# 2. Query 文本信号
# ============================================================

# 修订动词（强信号 — 大概率改图）
_EDIT_VERBS = [
    "改", "改成", "改为", "改一下", "改变", "调", "调整", "调成",
    "修改", "替换", "换成", "换为", "换", "去掉", "去除", "保留",
    "保持", "维持", "微调", "加上", "再加", "去除", "重新生成", "重做",
]

# 指代词（强信号 — 用户在指现有对象）
_REFER_WORDS = [
    "这张", "这个", "这幅", "原图", "原片", "上图", "上一", "上面",
    "刚才", "之前", "那张", "那个", "这", "它", "图中", "画面中",
]

# 强信号占位符
_NODE_ID_PATTERN  = re.compile(r"\{\{\s*node_id\s*:\s*image-[^}]+\}\}", re.I)
_IMAGE_ID_PATTERN = re.compile(r"image-[0-9a-f-]{20,}", re.I)


def has_strong_canvas_ref(query: str) -> bool:
    """Tier 1 硬信号：query 含 node_id 占位或显式 image-uuid"""
    if not query:
        return False
    return bool(_NODE_ID_PATTERN.search(query) or _IMAGE_ID_PATTERN.search(query))


def query_signals_edit_intent(query: str) -> tuple[bool, dict]:
    """
    Query 是否表达改图意图。返回 (has_intent, evidence)。

    判定: 含修订动词 AND (含指代词 OR 含强信号)
    """
    if not query:
        return False, {}
    has_strong = has_strong_canvas_ref(query)
    has_verb   = any(v in query for v in _EDIT_VERBS)
    has_refer  = any(w in query for w in _REFER_WORDS)

    is_edit = has_strong or (has_verb and has_refer)
    evidence = {
        "has_node_id_placeholder": bool(_NODE_ID_PATTERN.search(query)),
        "has_image_uuid": bool(_IMAGE_ID_PATTERN.search(query)),
        "edit_verbs":   [v for v in _EDIT_VERBS if v in query],
        "refer_words":  [w for w in _REFER_WORDS if w in query],
    }
    return is_edit, evidence


# ============================================================
# 3. 下文信号 — 用户负反馈（最金的 ground truth）
# ============================================================

# 信号 A：重说且加重语气
_RESAYING_PATTERNS = [
    re.compile(r"我是说"),
    re.compile(r"我的意思是"),
    re.compile(r"我意思"),
    re.compile(r"我说的是"),
    re.compile(r"再说一遍"),
    re.compile(r"重复一下"),
    re.compile(r"听清楚"),
    re.compile(r"没听懂"),
    re.compile(r"再听"),
    re.compile(r"不是.*?是"),  # 否定 + 转折
]

# 信号 B：明确否定 Agent 方向
_NEGATIVE_FEEDBACK_PATTERNS = [
    re.compile(r"为什么没"),
    re.compile(r"为啥没"),
    re.compile(r"怎么没"),
    re.compile(r"你没"),
    re.compile(r"你怎么没"),
    re.compile(r"我让你"),
    re.compile(r"不是让你"),
    re.compile(r"我让.*?改"),
    re.compile(r"明明.*?为什么"),
    re.compile(r"不对"),
    re.compile(r"错了"),
    re.compile(r"不行"),
    re.compile(r"完全没"),
    re.compile(r"还是不"),
    re.compile(r"又错"),
]


def is_resaying(prev_query: str, next_query: str) -> tuple[bool, dict]:
    """next_query 是否在重说 prev_query"""
    if not next_query:
        return False, {}

    explicit_resay = any(p.search(next_query) for p in _RESAYING_PATTERNS)
    if explicit_resay:
        return True, {"matched_pattern": "explicit_resay_phrase"}

    # 隐式重说：next_query 跟 prev 共享 ≥ 3 个有意义的字 + 比 prev 长
    if not prev_query:
        return False, {}
    prev_chars = set(c for c in prev_query if c.strip() and c not in "的了吗呢啊吧")
    next_chars = set(c for c in next_query if c.strip() and c not in "的了吗呢啊吧")
    overlap = prev_chars & next_chars
    if len(overlap) >= 3 and len(next_query) > len(prev_query) * 1.2:
        return True, {"matched_pattern": "implicit_overlap_with_amplification",
                      "overlap_chars": "".join(list(overlap)[:5])}

    return False, {}


def has_negative_feedback(query: str) -> tuple[bool, dict]:
    """query 是否含明显的负反馈"""
    if not query:
        return False, {}
    matched = []
    for pat in _NEGATIVE_FEEDBACK_PATTERNS:
        if pat.search(query):
            matched.append(pat.pattern)
    return bool(matched), {"matched_patterns": matched}


def user_gave_up(has_abandoned: bool, statuses_per_run: list) -> bool:
    """用户在最后一轮放弃 → has_abandoned=True 或 statuses 末尾 abandoned"""
    if has_abandoned:
        return True
    if statuses_per_run and statuses_per_run[-1] == "abandoned":
        return True
    return False


# ============================================================
# 4. 综合判定 — Track B 主入口
# ============================================================

def classify_intent_failure(conv_data: dict) -> dict | None:
    """
    判断这条 conversation 是否疑似"用户想改图但 Agent 没识别到"。

    输入: conversations.data （SQLite 里聚合好的字段）
    返回: None 表示没疑似；返回 dict 表示疑似，含证据和置信度。
    """
    queries = conv_data.get("all_queries") or []
    if len(queries) < 2:
        return None  # 单轮没法判（没有"下一轮"信号）

    statuses = conv_data.get("statuses_per_run") or []
    has_aban = bool(conv_data.get("has_abandoned"))

    # 扫每对相邻 (curr, next)
    for i in range(len(queries) - 1):
        curr, nxt = queries[i], queries[i + 1]

        # 当前轮：用户是否表达改图意图
        is_edit, edit_ev = query_signals_edit_intent(curr)
        if not is_edit:
            continue  # 用户当前轮没说改图，不是这轮的问题

        # 下一轮：是否含三种负反馈
        resaying, resay_ev   = is_resaying(curr, nxt)
        negative, neg_ev     = has_negative_feedback(nxt)
        is_last_pair = (i == len(queries) - 2)
        gave_up = is_last_pair and user_gave_up(has_aban, statuses)

        if resaying or negative or gave_up:
            # 命中——这是疑似意图识别失败
            confidence = 0.9 if (negative or resaying) else 0.7
            return {
                "turn_idx": i,
                "curr_query": curr[:200],
                "next_query": nxt[:200] if nxt else "",
                "confidence": confidence,
                "signals": {
                    "user_intent_edit": True,
                    "edit_evidence": edit_ev,
                    "resaying": resaying,
                    "resay_evidence": resay_ev if resaying else None,
                    "negative_feedback": negative,
                    "negative_evidence": neg_ev if negative else None,
                    "user_gave_up": gave_up,
                },
            }
    return None
