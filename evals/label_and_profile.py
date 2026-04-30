#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
画布 Agent EVals — 结构化标注与场景画像
==========================================
在预定义的 (O, S, M) 三维坐标系下，对真实日志自动标注并输出：

  用途一：验证维度划分是否有真实经验支撑
          → 检查每个维度值的出现频率，发现"几乎不存在"或"应该新增"的值

  用途二：生成坐标频率分布，指导试题集配额规划
          → (O, S, M) 各坐标点的出现频次，决定将来写多少试题

  用途三：暴露产品定义缺口
          → 同一坐标下 Agent 行为不一致（如 Clarify 70% vs Modify 30%），
            说明该场景的响应策略未定义

数据来源：
  saas.agent_worker_runs  + saas.agent_llm_call_logs (turns JSON, user_content_blocks)
  + saas.agent_runs (duration, cost)

标注逻辑：
  M = m(tool_calls)        gen_image/video/audio 出现即确认
  O = h(tool_calls)        工具名模式规则推导，支持序列
  S = g(canvas_state)      user_content_blocks 首轮 Canvas Snapshot 中的节点数和类型

用法：
    python evals/label_and_profile.py              # 默认 14 天，5000 条
    python evals/label_and_profile.py --days 7 --limit 2000
"""

import argparse
import json
import re
import sys
import warnings
from collections import Counter, defaultdict
from pathlib import Path
from typing import Optional, List

import pandas as pd

warnings.filterwarnings("ignore")

ROOT = Path(__file__).parent.parent
OUTPUT_DIR = Path(__file__).parent / "output"
OUTPUT_DIR.mkdir(exist_ok=True)

sys.path.insert(0, str(ROOT / "adb_tools"))
from adb_tool import query as adb_query

# ============================================================
# 1. O 维度标注规则
# ============================================================

# 工具名 → O 维度映射（单个工具）
_TOOL_TO_O = {
    # Clarify：反问用户
    "askuserquestion":   "Clarify",
    "ask_question":      "Clarify",

    # Create：新建节点（文本/媒体）
    "create_text_node":  "Create",
    "create_node":       "Create",

    # Derive：基于已有节点衍生（生图/视频挂在节点下）
    "gen_image":         "Derive",
    "gen_video":         "Derive",
    "generate_video":    "Derive",
    "gen_audio":         "Derive",
    "gen_voice":         "Derive",
    "create_media_node": "Derive",
    "fetch_inspiration": "Derive",

    # Modify：修改已有节点
    "update_canvas_node": "Modify",
    "update_node":        "Modify",
    "patch_node":         "Modify",

    # Restructure：删除/移动/重组
    "delete_node":        "Restructure",
    "remove_node":        "Restructure",
    "move_node":          "Restructure",
    "reorder_nodes":      "Restructure",

    # Query：读取不写入
    "read_canvas_nodes":  "Query",
    "get_canvas":         "Query",
    "search_nodes":       "Query",
}


def label_O(tool_names: list[str]) -> list[str]:
    """
    从工具调用序列推导 O 维度（操作类型序列）。

    返回 List[str]，支持操作链，如 ["Clarify", "Create"]。
    同一类型只记录一次（去重但保序）。
    若无任何工具调用，返回 ["Query"]（Agent 纯文本回答）。
    """
    if not tool_names:
        return ["Query"]

    seen = set()
    ops = []
    for t in tool_names:
        key = t.lower().strip()
        # 模糊匹配（工具名可能有前缀）
        o = _TOOL_TO_O.get(key)
        if o is None:
            for k, v in _TOOL_TO_O.items():
                if k in key or key in k:
                    o = v
                    break
        if o and o not in seen:
            ops.append(o)
            seen.add(o)

    # 如果没匹配到任何已知工具，标为 Query（未知工具 = 观察类操作）
    return ops if ops else ["Query"]


# 主操作优先级：取序列中"最重"的操作（Derive > Create > Modify > Clarify > Query）
_O_PRIORITY = {"Derive": 5, "Create": 4, "Modify": 3, "Clarify": 2, "Query": 1}


def label_O_primary(ops: list[str]) -> str:
    """将 O 序列折叠为主操作（优先级最高的那个）。"""
    if not ops:
        return "Query"
    return max(ops, key=lambda o: _O_PRIORITY.get(o, 0))


# ============================================================
# 2. M 维度标注规则
# ============================================================

_GEN_IMAGE_TOOLS = {"gen_image", "generate_image"}
_GEN_VIDEO_TOOLS = {"gen_video", "generate_video", "gen_video_clip"}
_GEN_AUDIO_TOOLS = {"gen_audio", "gen_voice", "generate_audio", "tts"}


def label_M(tool_names: list[str]) -> str:
    """从工具调用推导 M 维度（模态）。"""
    names = {t.lower() for t in tool_names}
    has_image = bool(names & _GEN_IMAGE_TOOLS)
    has_video = bool(names & _GEN_VIDEO_TOOLS)
    has_audio = bool(names & _GEN_AUDIO_TOOLS)

    count = sum([has_image, has_video, has_audio])
    if count > 1:
        return "多模态组合"
    if has_image:
        return "生图"
    if has_video:
        return "生视频"
    if has_audio:
        return "生语音"
    return "纯文本"


# ============================================================
# 3. S 维度标注规则（从 canvas_state 近似推导）
# ============================================================

def label_S(user_content_blocks_raw, first_query: str = "") -> str:
    """
    从 user_content_blocks 推导 S 维度（创作阶段）。

    三层信号（按可用性依次使用）：

    层 1 — Canvas Snapshot（约 18% 的轮次有完整快照）：
      - node_count < 3                          → 立项
      - has scene_group + character nodes       → 剧情结构
      - has character nodes                     → 角色构建
      - has image/video nodes (产物已存在)       → 修订
      - has scene nodes                         → 场景细化

    层 2 — Context Strip 中的 node_id 前缀（约 82% 无 Snapshot 时的主要信号）：
      - 引用了 image-/video- 节点               → 修订（用户在迭代已生成内容）
      - 引用了 character- 节点                  → 角色构建
      - 引用了 scene- 节点                      → 场景细化/剧情结构
      - 无任何引用 且 canvas_changes = 0        → 立项

    层 3 — 用户 query 文字信号（兜底补充）：
      - 修订信号词（重新/推翻/不喜欢...）        → 修订
      - 角色信号词                              → 角色构建
      - 场景/分镜信号词                         → 场景细化
      - 其他                                   → 场景细化（默认）
    """
    if not user_content_blocks_raw:
        return "立项"

    try:
        blocks = (
            json.loads(user_content_blocks_raw)
            if isinstance(user_content_blocks_raw, str)
            else user_content_blocks_raw
        )
    except Exception:
        return "未知"

    if not isinstance(blocks, list):
        blocks = [{"text": str(blocks)}]

    full_text = "".join(b.get("text", "") or "" for b in blocks if isinstance(b, dict))
    full_text_lower = full_text.lower()

    # ── 层 1：Canvas Snapshot 存在时优先使用 ──────────────────────────
    has_snapshot = "Canvas Snapshot" in full_text or "canvas_snapshot" in full_text
    if has_snapshot:
        node_count = _extract_node_count(full_text)
        if node_count is not None and node_count < 3:
            return "立项"

        has_character = any(kw in full_text_lower for kw in [
            "character node", "角色节点", "character_node",
        ])
        has_scene_group = "scene group" in full_text_lower or "scene_group" in full_text_lower
        has_image_video = any(kw in full_text_lower for kw in [
            "image node", "video node", "media node", "image-", "video-",
        ])

        if has_character and has_scene_group:
            return "剧情结构"
        if has_character:
            return "角色构建"
        if has_image_video:
            return "修订"
        return "场景细化"

    # ── 层 2：无 Snapshot，从 Context Strip 的 node_id 前缀推断 ────────
    # 提取 Context Strip 里出现的所有 node_id
    context_strip_node_ids = re.findall(
        r'(image|video|character|scene|text|audio)-[0-9a-f-]{6,}',
        full_text,
        re.IGNORECASE,
    )
    node_type_counts: Counter = Counter(nid.lower() for nid in context_strip_node_ids)

    # Canvas Changes 里提取累计变更数（0 变更 = 对话刚开始）
    accumulated_changes = _extract_accumulated_changes(full_text)

    if context_strip_node_ids:
        has_media_ref     = node_type_counts.get("image", 0) + node_type_counts.get("video", 0) > 0
        has_character_ref = node_type_counts.get("character", 0) > 0
        has_scene_ref     = node_type_counts.get("scene", 0) > 0

        if has_character_ref and has_scene_ref:
            return "剧情结构"
        if has_character_ref:
            return "角色构建"
        if has_media_ref:
            # 用户引用了已生成的图/视频节点 → 一定在修订或场景细化阶段
            # 若 query 有明确修改信号则定为修订，否则为场景细化（继续生成）
            revision_signals = ["重新", "推翻", "不喜欢", "改掉", "去掉", "删除", "换成",
                                 "保持不变", "不变", "修改", "调整", "替换"]
            if any(s in first_query for s in revision_signals):
                return "修订"
            return "场景细化"
        if has_scene_ref:
            return "场景细化"
    else:
        # 无任何节点引用
        if accumulated_changes is not None and accumulated_changes == 0:
            return "立项"

    # ── 层 3：query 文字兜底 ────────────────────────────────────────────
    revision_signals = ["重新", "推翻", "不喜欢", "改掉", "去掉", "删除", "换成",
                        "保持不变", "不变", "修改", "调整", "替换"]
    if any(s in first_query for s in revision_signals):
        return "修订"

    character_signals = ["角色", "人物", "主角", "反派", "配角", "角色设计", "形象"]
    if any(s in first_query for s in character_signals):
        return "角色构建"

    scene_signals = ["场景", "分镜", "幕", "剧情", "故事", "剧本", "情节"]
    if any(s in first_query for s in scene_signals):
        return "场景细化"

    return "场景细化"


def _extract_accumulated_changes(text: str) -> "Optional[int]":
    """从 Canvas Changes 描述中提取累计变更数。"""
    m = re.search(r'(\d+)\s*accumulated changes', text, re.IGNORECASE)
    if m:
        return int(m.group(1))
    # "Canvas has no changes" / "0 changes"
    if "no changes" in text.lower() or "no accumulated" in text.lower():
        return 0
    return None


def _extract_node_count(text: str) -> "Optional[int]":
    """从 canvas snapshot 文本中提取节点数。"""
    # 匹配 "0 nodes" / "3 nodes" / "节点数：5" 等
    patterns = [
        r"(\d+)\s*nodes?",
        r"节点数[：:]\s*(\d+)",
        r"共\s*(\d+)\s*个节点",
    ]
    for p in patterns:
        m = re.search(p, text, re.IGNORECASE)
        if m:
            return int(m.group(1))
    return None


# ============================================================
# 4. 从 turns JSON 提取工具调用列表
# ============================================================

def extract_tool_names(turns_raw) -> list[str]:
    """从 turns JSON 提取所有 tool_call 的工具名。"""
    if not turns_raw:
        return []
    try:
        turns = json.loads(turns_raw) if isinstance(turns_raw, str) else turns_raw
    except Exception:
        return []

    names = []
    if isinstance(turns, list):
        for turn in turns:
            if not isinstance(turn, dict):
                continue
            for tc in turn.get("tool_calls", []) or []:
                if isinstance(tc, dict) and tc.get("tool_name"):
                    names.append(tc["tool_name"])
    return names


# ============================================================
# 5. 从 ADB 拉取数据（带 JOIN）
# ============================================================

def fetch_with_trace(days: int, limit: int) -> pd.DataFrame:
    print(f">>> 从 ADB 拉取最近 {days} 天数据（含 turns + canvas_state），limit={limit:,}...", flush=True)
    sql = f"""
        SELECT
            r.id                        AS run_id,
            r.conversation_id,
            r.conversation_run_seq,
            LEFT(r.query, 500)          AS query,
            r.status,
            r.created_at,
            l.turns,
            l.user_content_blocks,
            ar.duration_ms,
            ar.total_cost_usd,
            ar.stop_reason
        FROM saas.agent_worker_runs r
        JOIN saas.agent_llm_call_logs l
            ON l.run_id = r.id
        LEFT JOIN saas.agent_runs ar
            ON ar.run_id = r.id
        WHERE r.canvas_id NOT LIKE '%smoke%'
          AND r.deleted_at IS NULL
          AND r.query IS NOT NULL
          AND r.query != ''
          AND DATE(r.created_at) >= DATE_SUB(CURDATE(), INTERVAL {days} DAY)
        LIMIT {limit}
    """
    rows = adb_query(sql, max_rows=limit)
    df = pd.DataFrame(rows)
    print(f"  拉取到 {len(df):,} 条", flush=True)
    return df


# ============================================================
# 6. 分段 + 标注
# ============================================================

def segment_and_label(df: pd.DataFrame, gap_minutes: int = 60) -> pd.DataFrame:
    print(f">>> 对话段切割（>{gap_minutes} 分钟断层）+ (O, S, M) 标注...", flush=True)

    df = df.copy()
    df["created_at"] = pd.to_datetime(df["created_at"])
    df["_run_seq"] = pd.to_numeric(df["conversation_run_seq"], errors="coerce").fillna(0)
    df = df.sort_values(["conversation_id", "_run_seq"]).reset_index(drop=True)

    df["_prev_conv"] = df["conversation_id"].shift(1)
    df["_prev_ts"]   = df["created_at"].shift(1)
    df["_gap_min"]   = (
        (df["created_at"] - df["_prev_ts"]).dt.total_seconds() / 60
    ).where(df["conversation_id"] == df["_prev_conv"], other=None)

    df["_new_seg"] = (
        (df["conversation_id"] != df["_prev_conv"]) |
        (df["_gap_min"].notna() & (df["_gap_min"] > gap_minutes))
    )
    df["_seg_global"] = df["_new_seg"].cumsum()

    segments = []
    for seg_id, grp in df.groupby("_seg_global", sort=True):
        grp = grp.sort_values("_run_seq")
        conv_id = grp["conversation_id"].iloc[0]

        # 收集整段的工具调用
        all_tool_names = []
        for _, row in grp.iterrows():
            all_tool_names.extend(extract_tool_names(row["turns"]))

        first_row = grp.iloc[0]
        first_query = str(first_row["query"])

        # 标注三个维度
        O_seq = label_O(all_tool_names)
        O_pri = label_O_primary(O_seq)
        M_val = label_M(all_tool_names)
        S_val = label_S(first_row["user_content_blocks"], first_query)

        # 计算成本和时长
        total_cost = sum(
            float(r) for r in grp["total_cost_usd"].dropna()
        )
        avg_dur = grp["duration_ms"].dropna().mean() if not grp["duration_ms"].dropna().empty else None

        seg = {
            "segment_id":       f"{conv_id}__{seg_id}",
            "conversation_id":  conv_id,
            "first_query":      first_query[:200],
            "query_count":      len(grp),
            "run_ids":          grp["run_id"].tolist(),
            "status_list":      grp["status"].tolist(),
            "tool_names":       list(dict.fromkeys(all_tool_names)),  # 去重保序
            "O":                O_seq,
            "O_str":            "+".join(O_seq),
            "O_primary":        O_pri,
            "S":                S_val,
            "M":                M_val,
            "coord":            f"({O_pri}, {S_val}, {M_val})",
            "total_cost_usd":   round(total_cost, 5),
            "avg_duration_ms":  avg_dur,
        }
        segments.append(seg)

    df_segs = pd.DataFrame(segments)
    print(f"  共 {len(df_segs):,} 个对话段", flush=True)
    return df_segs


# ============================================================
# 7. 三个用途的输出
# ============================================================

def analyze_dimension_coverage(df_segs: pd.DataFrame):
    """用途一：验证维度划分，检查每个维度值的出现频率。"""
    print("\n" + "=" * 60, flush=True)
    print("【用途一】维度划分验证", flush=True)
    print("=" * 60, flush=True)

    total = len(df_segs)

    for dim, col in [("O 主操作（折叠后）", "O_primary"), ("S 创作阶段", "S"), ("M 模态", "M")]:
        print(f"\n--- {dim} ---", flush=True)
        counts = df_segs[col].value_counts()
        for val, cnt in counts.items():
            flag = "⚠️ 极低频" if cnt / total < 0.02 else ""
            print(f"  {val:<30} {cnt:5d}  ({cnt/total*100:.1f}%)  {flag}", flush=True)

    # 检查预定义维度值中有没有几乎不出现的
    expected_O = {"Create", "Modify", "Derive", "Query", "Clarify"}
    expected_S = {"立项", "角色构建", "剧情结构", "场景细化", "修订"}
    expected_M = {"纯文本", "生图", "生视频", "多模态组合"}

    print("\n--- 维度完整性检查 ---", flush=True)
    missing_O = expected_O - set(df_segs["O_primary"].unique())
    missing_S = expected_S - set(df_segs["S"].unique())
    missing_M = expected_M - set(df_segs["M"].unique())

    if missing_O:
        print(f"  ⚠️  O 维度未出现: {missing_O}  → 考虑是否从维度定义中删除", flush=True)
    if missing_S:
        print(f"  ⚠️  S 维度未出现: {missing_S}  → 考虑是否从维度定义中删除", flush=True)
    if missing_M:
        print(f"  ⚠️  M 维度未出现: {missing_M}  → 考虑是否从维度定义中删除", flush=True)
    if not missing_O and not missing_S and not missing_M:
        print("  ✅  所有预定义维度值均有出现", flush=True)


def analyze_coordinate_frequency(df_segs: pd.DataFrame) -> pd.DataFrame:
    """用途二：坐标频率分布，输出试题配额规划表。"""
    print("\n" + "=" * 60, flush=True)
    print("【用途二】坐标频率分布（试题配额规划）", flush=True)
    print("=" * 60, flush=True)

    total = len(df_segs)
    coord_counts = df_segs["coord"].value_counts().reset_index()
    coord_counts.columns = ["coord", "count"]
    coord_counts["pct"] = (coord_counts["count"] / total * 100).round(1)

    # 推荐试题数（按频率加权，最少 3 条，最多 50 条）
    def recommend_n(pct):
        if pct >= 15:
            return 40
        if pct >= 8:
            return 25
        if pct >= 3:
            return 15
        if pct >= 1:
            return 8
        return 3

    coord_counts["recommended_n"] = coord_counts["pct"].apply(recommend_n)

    print(f"\n  {'坐标':<45} {'频次':>6} {'占比':>6} {'推荐试题数':>10}", flush=True)
    print("  " + "-" * 72, flush=True)
    for _, row in coord_counts.iterrows():
        print(
            f"  {row['coord']:<45} {row['count']:>6} {row['pct']:>5.1f}%  {row['recommended_n']:>8}",
            flush=True,
        )

    return coord_counts


def analyze_behavior_consistency(df_segs: pd.DataFrame):
    """用途三：每个 (S, M) 坐标下 Agent 的 O 行为分布，暴露产品定义缺口。"""
    print("\n" + "=" * 60, flush=True)
    print("【用途三】行为一致性分析（产品定义缺口检测）", flush=True)
    print("=" * 60, flush=True)
    print("  同一场景（固定 S + M）下，O 操作分布不集中 → 响应策略未定义\n", flush=True)

    for (s, m), grp in df_segs.groupby(["S", "M"]):
        if len(grp) < 5:
            continue
        o_counts = grp["O_primary"].value_counts()
        total = len(grp)
        top_pct = o_counts.iloc[0] / total * 100

        # 主操作 < 60% → 行为不一致，可能有产品定义缺口
        flag = "⚠️ 行为分散，可能有定义缺口" if top_pct < 60 else ""
        print(f"  (O=?, S={s}, M={m})  n={total}", flush=True)
        for o_val, cnt in o_counts.items():
            pct = cnt / total * 100
            print(f"    O={o_val:<12} {cnt:4d}  ({pct:.0f}%)", flush=True)
        if flag:
            print(f"    {flag}", flush=True)
        print(flush=True)


# ============================================================
# 8. 保存结果
# ============================================================

def save_results(df_segs: pd.DataFrame, coord_counts: pd.DataFrame, days: int):
    seg_path   = OUTPUT_DIR / "df_labeled_segments.pkl"
    coord_path = OUTPUT_DIR / "coord_frequency.csv"
    meta_path  = OUTPUT_DIR / "label_meta.json"

    keep_cols = [
        "segment_id", "conversation_id", "first_query", "query_count",
        "run_ids", "status_list", "tool_names",
        "O", "O_str", "O_primary", "S", "M", "coord",
        "total_cost_usd", "avg_duration_ms",
    ]
    df_segs[[c for c in keep_cols if c in df_segs.columns]].to_pickle(seg_path)
    print(f"\n>>> 已保存: {seg_path}", flush=True)

    coord_counts.to_csv(coord_path, index=False, encoding="utf-8-sig")
    print(f">>> 已保存: {coord_path}", flush=True)

    import datetime
    meta = {
        "run_date":      datetime.date.today().isoformat(),
        "days_window":   days,
        "total_segments": len(df_segs),
        "n_coordinates": len(coord_counts),
        "O_values_found": sorted(df_segs["O_primary"].unique().tolist()),
        "S_values_found": sorted(df_segs["S"].unique().tolist()),
        "M_values_found": sorted(df_segs["M"].unique().tolist()),
    }
    with open(meta_path, "w") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print(f">>> 已保存: {meta_path}", flush=True)


# ============================================================
# 主流程
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="(O,S,M) 结构化标注 + 三用途分析")
    parser.add_argument("--days",        type=int, default=14,
                        help="拉取最近 N 天数据（默认 14）")
    parser.add_argument("--limit",       type=int, default=5000,
                        help="ADB 查询最大行数（默认 5000，JOIN 较重，不宜过大）")
    parser.add_argument("--gap-minutes", type=int, default=60,
                        help="对话段时间断层阈值（分钟，默认 60）")
    args = parser.parse_args()

    print("=" * 60, flush=True)
    print("画布 Agent EVals — (O, S, M) 结构化标注与场景画像", flush=True)
    print(f"时间窗口: 最近 {args.days} 天  |  limit: {args.limit:,}", flush=True)
    print("=" * 60, flush=True)

    df_raw     = fetch_with_trace(args.days, args.limit)
    df_segs    = segment_and_label(df_raw, args.gap_minutes)

    analyze_dimension_coverage(df_segs)
    coord_counts = analyze_coordinate_frequency(df_segs)
    analyze_behavior_consistency(df_segs)

    save_results(df_segs, coord_counts, args.days)

    print(f"\n完成。{len(df_segs):,} 个对话段，{len(coord_counts)} 个坐标点。", flush=True)


if __name__ == "__main__":
    main()
