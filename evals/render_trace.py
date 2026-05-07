#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
画布 Agent Evals — 单条观察记录 HTML 可视化
==========================================
按照 canvas_agent_evals_design.md §3.2 的观察记录结构，把一条 run 渲染成
可交互的 HTML 报告，展示：
  - 输入：画布状态 + 用户 query
  - Agent 思考过程（output_thinking）
  - 工具调用链（tool_name + args + result）
  - Agent 最终回复
  - 画布变化（before → after）
  - 元数据（model / latency / cost / status）

用法：
    python evals/render_trace.py                      # 自动选最近 3 天内最典型记录
    python evals/render_trace.py --run-id <run_id>    # 指定特定 run
    python evals/render_trace.py --days 7             # 扩大时间窗口
"""

import argparse
import ast
import json
import re
import sys
import textwrap
from pathlib import Path
from datetime import datetime

ROOT = Path(__file__).parent.parent
OUTPUT_DIR = Path(__file__).parent / "output"
OUTPUT_DIR.mkdir(exist_ok=True)
sys.path.insert(0, str(ROOT / "adb_tools"))
from adb_tool import query as adb_query


# ============================================================
# 1. 数据拉取
# ============================================================

def fetch_run(run_id: str) -> dict:
    sql = f"""
        WITH base AS (
            SELECT
                r.id                AS run_id,
                r.conversation_id,
                r.canvas_id,
                ar.user_id,
                ar.org_id,
                r.created_at,
                r.query             AS user_query,
                l.user_content_blocks AS canvas_state_before,
                l.turns,
                r.status            AS session_status,
                r.conversation_run_seq AS round_count,
                ar.duration_ms      AS total_latency_ms,
                ar.total_cost_usd,
                ar.stop_reason,
                r.model             AS model_id,
                LEAD(l.user_content_blocks) OVER (
                    PARTITION BY r.conversation_id
                    ORDER BY r.conversation_run_seq
                ) AS canvas_state_after_proxy
            FROM saas.agent_worker_runs r
            JOIN saas.agent_llm_call_logs l ON l.run_id = r.id
            LEFT JOIN saas.agent_runs ar    ON ar.run_id = r.id
            WHERE r.id = '{run_id}'
        )
        SELECT * FROM base LIMIT 1
    """
    rows = adb_query(sql, max_rows=1)
    if not rows:
        raise ValueError(f"run_id {run_id!r} not found")
    return rows[0]


def fetch_conversation_history(conversation_id: str, current_run_seq: int) -> list:
    """拉取同对话中当前轮次之前的所有 agent 回合（query + 最终回复）。"""
    sql = f"""
        SELECT
            r.conversation_run_seq  AS round_seq,
            r.query                 AS user_query,
            r.status                AS session_status,
            l.turns
        FROM saas.agent_worker_runs r
        JOIN saas.agent_llm_call_logs l ON l.run_id = r.id
        WHERE r.conversation_id = '{conversation_id}'
          AND r.conversation_run_seq < {current_run_seq}
          AND r.deleted_at IS NULL
        ORDER BY r.conversation_run_seq ASC
        LIMIT 30
    """
    return adb_query(sql, max_rows=30) or []


def fetch_compact_events(conversation_id: str) -> list:
    """拉取对话中发生的所有 compact 事件（上下文压缩）。"""
    sql = f"""
        SELECT *
        FROM saas.agent_compact_events
        WHERE conversation_id = '{conversation_id}'
        ORDER BY created_at ASC
        LIMIT 20
    """
    try:
        return adb_query(sql, max_rows=20) or []
    except Exception:
        return []


def fetch_best_run(days: int) -> dict:
    """自动选最近 N 天中最典型的 run：有 thinking + 多工具调用 + query 够长。"""
    sql = f"""
        WITH base AS (
            SELECT
                r.id                AS run_id,
                r.conversation_id,
                r.canvas_id,
                ar.user_id,
                ar.org_id,
                r.created_at,
                r.query             AS user_query,
                l.user_content_blocks AS canvas_state_before,
                l.turns,
                r.status            AS session_status,
                r.conversation_run_seq AS round_count,
                ar.duration_ms      AS total_latency_ms,
                ar.total_cost_usd,
                ar.stop_reason,
                r.model             AS model_id,
                LEAD(l.user_content_blocks) OVER (
                    PARTITION BY r.conversation_id
                    ORDER BY r.conversation_run_seq
                ) AS canvas_state_after_proxy
            FROM saas.agent_worker_runs r
            JOIN saas.agent_llm_call_logs l ON l.run_id = r.id
            LEFT JOIN saas.agent_runs ar    ON ar.run_id = r.id
            WHERE r.canvas_id NOT LIKE '%smoke%'
              AND r.deleted_at IS NULL
              AND r.query IS NOT NULL AND r.query != ''
              AND DATE(r.created_at) >= DATE_SUB(CURDATE(), INTERVAL {days} DAY)
              AND l.turns LIKE '%output_thinking%'
              AND (l.turns LIKE '%gen_image%' OR l.turns LIKE '%gen_video%')
              AND LENGTH(r.query) > 30
        )
        SELECT * FROM base LIMIT 20
    """
    rows = adb_query(sql, max_rows=20)
    if not rows:
        raise ValueError("没有找到符合条件的 run，尝试增大 --days")
    # 选 thinking 最长的那条
    def thinking_len(row):
        try:
            turns = json.loads(row["turns"]) if isinstance(row["turns"], str) else row["turns"]
            return sum(len(t.get("output_thinking") or "") for t in turns if isinstance(t, dict))
        except Exception:
            return 0
    return max(rows, key=thinking_len)


# ============================================================
# 2. 产出数据：从 generation_tasks 拉图片 URL
# ============================================================

def fetch_artifacts(turns: list[dict]) -> dict:
    """
    从 turns 中提取所有 gen_image / gen_video task_id，
    批量查 generation_tasks，返回 {task_id: {url, prompt, status, title}} 映射。
    """
    task_ids = []
    for turn in turns:
        for tr in turn.get("tool_results") or []:
            content = _parse_result_content(tr.get("content", {}))
            for item in content.get("items") or []:
                if isinstance(item, dict) and item.get("task_id"):
                    task_ids.append(item["task_id"])
    if not task_ids:
        return {}

    ids_str = ", ".join(f"'{t}'" for t in task_ids[:50])
    rows = adb_query(
        f"SELECT id, status, prompt, translated_prompt, model_name, provider, "
        f"outputs, node_id, type FROM saas.generation_tasks "
        f"WHERE id IN ({ids_str})",
        max_rows=50,
    )
    result = {}
    for r in rows:
        result[r["id"]] = {
            "status": r.get("status", ""),
            "prompt": str(r.get("prompt") or "")[:300],
            "translated_prompt": str(r.get("translated_prompt") or ""),
            "model_name": str(r.get("model_name") or ""),
            "provider": str(r.get("provider") or ""),
            "task_type": str(r.get("type") or "image"),
            "urls": _parse_outputs(r.get("outputs")),
            "node_id": r.get("node_id", ""),
        }
    return result


def _parse_outputs(raw) -> list:
    """统一解析 generation_tasks.outputs，兼容 list / {"video_urls":...} / {"image_urls":...}。"""
    if not raw:
        return []
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        try:
            data = ast.literal_eval(raw) if isinstance(raw, str) else raw
        except Exception:
            return []
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("video_urls", "image_urls", "urls"):
            if key in data and isinstance(data[key], list):
                return data[key]
    return []


def fetch_node_images(node_ids: list, canvas_id: str) -> dict:
    """给定 canvas 内的 node_id 列表，返回 {node_id: [urls]} 映射。

    两类来源:
      1. saas.generation_tasks   — Agent 生成的图/视频
      2. saas.canvas_nodes.data  — 用户上传的图（Agent 没参与生成）
    """
    if not node_ids or not canvas_id:
        return {}

    result: dict = {}

    # ── 来源 1：Agent 生成的产物 ────────────────────────────
    ids_str = ", ".join(f"'{n}'" for n in node_ids[:30])
    rows = adb_query(
        f"SELECT node_id, outputs, status FROM saas.generation_tasks "
        f"WHERE canvas_id = '{canvas_id}' AND node_id IN ({ids_str}) "
        f"AND status = 'completed'",
        max_rows=30,
    )
    for r in rows:
        urls = _parse_outputs(r.get("outputs"))
        if urls:
            result[r["node_id"]] = urls

    # ── 来源 2：用户上传 / 其他没经过 generation_tasks 的节点 ──
    # canvas_nodes.id 同样含 image-/video- 前缀（与 node_id 一致），直接拿 nid 查即可。
    # 兜底：如果表里某些行用纯 UUID 当 id，也试一次剥前缀的版本。
    missing = [nid for nid in node_ids if nid not in result]
    if missing:
        # 完整 + 剥前缀两组都丢进 IN 子句，谁能命中算谁
        candidates = set(missing)
        for nid in missing:
            stripped = re.sub(r'^(image|video|character|scene|audio|text)-', '', nid)
            if stripped != nid:
                candidates.add(stripped)
        in_str = ", ".join(f"'{c}'" for c in list(candidates)[:60])
        rows = adb_query(
            f"SELECT id, data FROM saas.canvas_nodes "
            f"WHERE canvas_id = '{canvas_id}' AND id IN ({in_str})",
            max_rows=60,
        )
        # 建反向索引：怎么把 row.id 映射回原始 missing 里的 nid
        for r in rows:
            row_id = r["id"]
            # 1) 直接命中（含前缀）
            if row_id in missing:
                target_nid = row_id
            else:
                # 2) row.id 是纯 UUID，找带前缀的对应 missing
                target_nid = next(
                    (n for n in missing
                     if re.sub(r'^(image|video|character|scene|audio|text)-', '', n) == row_id),
                    row_id,
                )

            data = r.get("data")
            if isinstance(data, str):
                try:
                    data = json.loads(data)
                except Exception:
                    continue
            if not isinstance(data, dict):
                continue
            # 优先 src，fallback 到 __metadata.url
            url = data.get("src") or (data.get("__metadata") or {}).get("url")
            if url:
                result[target_nid] = [url]

    return result


# ============================================================
# 3. turns JSON 解析
# ============================================================

def parse_turns(turns_raw) -> list[dict]:
    if not turns_raw:
        return []
    try:
        turns = json.loads(turns_raw) if isinstance(turns_raw, str) else turns_raw
        return turns if isinstance(turns, list) else []
    except Exception:
        return []


def extract_canvas_text(blocks_raw) -> str:
    """从 user_content_blocks 提取全部文本（用于 canvas_after 展示）。"""
    if not blocks_raw:
        return ""
    try:
        blocks = json.loads(blocks_raw) if isinstance(blocks_raw, str) else blocks_raw
        texts = [b.get("text", "") for b in blocks if isinstance(b, dict)]
        return "\n".join(texts)
    except Exception:
        return str(blocks_raw)


def extract_canvas_memory(blocks_raw) -> dict:
    """
    将 user_content_blocks 拆分为两块：
      snapshot_text  — Canvas Snapshot 部分（Agent 的项目记忆：节点结构、内容摘要）
      context_nodes  — Context Strip 里用户本轮聚焦的节点列表（带类型）
    """
    result = {"snapshot_text": "", "compact_text": "", "context_nodes": [], "changes_summary": ""}
    if not blocks_raw:
        return result
    try:
        blocks = json.loads(blocks_raw) if isinstance(blocks_raw, str) else blocks_raw
    except Exception:
        return result

    snapshot_parts = []
    context_parts  = []   # 非 User Message 的所有块，作为画布记忆展示

    for b in blocks:
        if not isinstance(b, dict):
            continue
        text = b.get("text", "") or ""

        # 用户消息本身不算画布记忆
        if text.strip().startswith("## User Message"):
            continue

        # Canvas Snapshot（完整快照）
        if "Canvas Snapshot" in text or "canvas_snapshot" in text:
            snapshot_parts.append(text)

        # 所有其他画布 section 都算 compact 记忆
        context_parts.append(text)

        # Canvas Changes 摘要行
        if "Canvas Changes" in text:
            for line in text.splitlines():
                if line.strip() and not line.startswith("#"):
                    result["changes_summary"] = line.strip()
                    break

        # Context Strip：支持两种格式
        #   1. type-uuid: image-abc123 / video-xxx
        #   2. 裸 UUID: 9fdbf4e4-6b42-4f1... (无类型前缀)
        if "Context Strip" in text:
            # 有类型前缀
            typed = re.findall(
                r'(image|video|character|scene|text|audio)-([0-9a-f-]{6,})',
                text, re.IGNORECASE
            )
            for ntype, nid in typed:
                result["context_nodes"].append({
                    "type": ntype.lower(),
                    "id": f"{ntype.lower()}-{nid}",
                    "short": f"{ntype.lower()}-{nid[:8]}…",
                })
            # 裸 UUID（无类型前缀）
            bare = re.findall(
                r'^\s*-\s+([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\s*$',
                text, re.MULTILINE | re.IGNORECASE
            )
            for uid in bare:
                result["context_nodes"].append({
                    "type": "node",
                    "id": uid,
                    "short": f"{uid[:8]}…",
                })

    result["snapshot_text"] = "\n\n".join(snapshot_parts)
    result["compact_text"]  = "\n\n".join(context_parts)
    return result


def render_canvas_memory(blocks_raw) -> str:
    """渲染 Canvas State Before：左侧画布记忆快照，右侧本轮 Context Strip 节点。"""
    mem = extract_canvas_memory(blocks_raw)
    snapshot = mem["snapshot_text"]
    nodes    = mem["context_nodes"]
    changes  = mem["changes_summary"]

    compact = mem["compact_text"]

    # 左：画布快照（有完整 snapshot 优先，否则展示 compact 后的 canvas_context）
    if snapshot:
        snap_html = f'<pre class="canvas-text" style="margin:0;max-height:280px">{_esc(snapshot[:3000])}</pre>'
    elif compact:
        snap_html = (
            '<p style="font-size:11px;color:#fb8c00;margin-bottom:6px">'
            '⚠️ 完整 Canvas Snapshot 已被 compact 压缩，以下为压缩后的画布上下文</p>'
            f'<pre class="canvas-text" style="margin:0;max-height:280px">{_esc(compact[:3000])}</pre>'
        )
    else:
        snap_html = '<p class="empty" style="color:#78909c">（无画布状态数据）</p>'
    if changes:
        snap_html += f'<p style="font-size:11px;color:#78909c;margin-top:6px">📝 {_esc(changes)}</p>'

    # 右：Context Strip（本轮用户聚焦的节点）
    type_icon = {"image": ("🖼", "node-type-img"), "video": ("🎬", "node-type-video"),
                 "character": ("👤", "node-type-char"), "scene": ("🎭", "node-type-scene")}
    if nodes:
        nodes_html = "".join(
            f'<span class="context-node">'
            f'<span class="{type_icon.get(n["type"], ("◻","node-type-other"))[1]}">'
            f'{type_icon.get(n["type"], ("◻","node-type-other"))[0]}</span>'
            f' {_esc(n["short"])}</span>'
            for n in nodes
        )
        ctx_html = f'<div style="line-height:2">{nodes_html}</div>'
        ctx_html += f'<p style="font-size:11px;color:#9e9e9e;margin-top:8px">{len(nodes)} 个节点被引用</p>'
    else:
        ctx_html = '<p class="empty">（本轮未引用任何画布节点）</p>'

    return f"""
<div class="canvas-memory">
  <div class="memory-block snapshot">
    <h4 style="color:#90a4ae">🧠 Agent 画布记忆（Canvas Snapshot）</h4>
    {snap_html}
  </div>
  <div class="memory-block context-strip">
    <h4>👁 本轮用户聚焦节点（Context Strip）</h4>
    {ctx_html}
  </div>
</div>"""


def extract_referenced_node_ids(blocks_raw) -> list:
    """
    从 user_content_blocks 提取用户引用的图片节点 ID。
    来源：
      1. type=image 的 block（用户直接拖入的图片）
      2. ## Context Strip 文本块里列出的 image-xxx / video-xxx
    """
    if not blocks_raw:
        return []
    try:
        blocks = json.loads(blocks_raw) if isinstance(blocks_raw, str) else blocks_raw
    except Exception:
        return []

    node_ids = []
    in_context_strip = False

    for b in blocks:
        if not isinstance(b, dict):
            continue
        btype = b.get("type", "text")

        # 直接嵌入的 image block
        if btype == "image":
            src = b.get("source", {})
            # 有些实现把 node_id 放在 source.node_id
            nid = src.get("node_id") or b.get("node_id")
            if nid:
                node_ids.append(nid)
            continue

        text = b.get("text", "")
        # 进入 Context Strip 段
        if "## Context Strip" in text:
            in_context_strip = True
        elif text.startswith("## ") and in_context_strip:
            in_context_strip = False

        if in_context_strip or "Context Strip" in text:
            # 提取 image-xxx 或 video-xxx 的 node id
            found = re.findall(r'(image-[0-9a-f-]{36}|video-[0-9a-f-]{36})', text)
            node_ids.extend(found)

    # 去重保序
    seen = set()
    result = []
    for n in node_ids:
        if n not in seen:
            seen.add(n)
            result.append(n)
    return result


# ============================================================
# 3. HTML 生成
# ============================================================

def _esc(s: str) -> str:
    return (str(s)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;"))


def _json_block(obj) -> str:
    try:
        if isinstance(obj, str):
            obj = json.loads(obj)
        text = json.dumps(obj, ensure_ascii=False, indent=2)
    except Exception:
        text = str(obj)
    return f'<pre class="json-block">{_esc(text)}</pre>'


def _section(title: str, content: str, color: str = "#f0f4ff", collapsed: bool = False) -> str:
    state = "" if not collapsed else ' class="collapsed"'
    return f"""
<div class="section" style="--section-color:{color}"{state}>
  <div class="section-header" onclick="toggleSection(this)">
    <span class="toggle-icon">▼</span> {_esc(title)}
  </div>
  <div class="section-body">{content}</div>
</div>"""


def _parse_result_content(raw):
    """tool_result.content 可能是 dict / JSON str / Python repr str，统一解析。"""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {}
    # 先试标准 JSON
    try:
        return json.loads(raw)
    except Exception:
        pass
    # Python repr（单引号、None/True/False）→ ast.literal_eval
    try:
        result = ast.literal_eval(raw)
        if isinstance(result, dict):
            return result
    except Exception:
        pass
    return {}


def render_tool_calls(turns: list[dict], artifacts: dict) -> str:
    html = ""
    step = 0
    turn_no = 0

    # 跨所有 turn 建 result 索引（gen_image 的 result 可能在后续 turn 里）
    result_index = {}
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        for tr in turn.get("tool_results") or []:
            if isinstance(tr, dict):
                tid = tr.get("tool_use_id", "")
                if tid and tid not in result_index:
                    result_index[tid] = tr.get("content", "")

    last_shown_turn_no = 0

    for turn in turns:
        if not isinstance(turn, dict):
            continue

        # 按 tool_use_id 去重（logging bug：同一 call 有时重复写入两次）
        _seen_tc_ids = set()
        _deduped = []
        for _tc in (turn.get("tool_calls") or []):
            _tcid = _tc.get("tool_use_id", _tc.get("id", ""))
            if _tcid and _tcid in _seen_tc_ids:
                continue
            _seen_tc_ids.add(_tcid)
            _deduped.append(_tc)
        tool_calls_in_turn = _deduped
        tool_results_in_turn = turn.get("tool_results") or []
        thinking = (turn.get("output_thinking") or "").strip()
        raw_turn_no = turn.get("turn_no") or 0

        # 没有 tool_calls 且没有 thinking 的 turn 跳过，但记录原因
        if not tool_calls_in_turn and not thinking:
            continue

        # 在当前 turn 前，插入所有被跳过的 turn 的说明
        if last_shown_turn_no > 0 and raw_turn_no > last_shown_turn_no + 1:
            skipped = []
            for sk in turns:
                if not isinstance(sk, dict):
                    continue
                sk_no = sk.get("turn_no") or 0
                if sk_no <= last_shown_turn_no or sk_no >= raw_turn_no:
                    continue
                sk_calls = sk.get("tool_calls") or []
                sk_results = sk.get("tool_results") or []
                sk_thinking = (sk.get("output_thinking") or "").strip()
                if sk_thinking or sk_calls:
                    continue  # 这种会被正常显示，不是跳过的
                # 判断跳过原因
                if sk_results:
                    n_res = len(sk_results)
                    skipped.append(f"Turn {sk_no}：工具结果回传（{n_res} 条 tool_result 送入下一轮上下文）")
                else:
                    skipped.append(f"Turn {sk_no}：空转（无 thinking / tool_calls / tool_results）")

            if skipped:
                items = "".join(f'<li>{_esc(s)}</li>' for s in skipped)
                html += f'<div class="skipped-turns"><span>⤵ 跳过</span><ul>{items}</ul></div>'

        last_shown_turn_no = raw_turn_no

        # ── Turn 分组头：thinking ───────────────────────────────────
        thinking_html = ""
        if thinking:
            thinking_html = f"""
<div class="turn-thinking">
  <div class="turn-thinking-label">💭 Thinking</div>
  <div class="turn-thinking-text">{_esc(thinking)}</div>
</div>"""

        n_calls = len(tool_calls_in_turn)
        turn_header = f"""
<div class="turn-group">
  <div class="turn-group-header">
    <span class="turn-badge">Turn {_esc(str(raw_turn_no))}</span>
    <span style="font-size:12px;color:#9e9e9e">{n_calls} tool call{'s' if n_calls != 1 else ''}</span>
  </div>
  {thinking_html}
  <div class="turn-tools">"""

        html += turn_header

        for tc in tool_calls_in_turn:
            if not isinstance(tc, dict):
                continue
            step += 1
            tool_name = tc.get("tool_name", tc.get("name", "unknown"))
            tool_input = tc.get("tool_input", tc.get("input", {}))
            # tool_call 的 id 字段名不统一：有的用 "id"，有的用 "tool_use_id"
            tc_id = tc.get("tool_use_id", tc.get("id", ""))
            raw_result = result_index.get(tc_id, "")
            parsed_result = _parse_result_content(raw_result)

            color_map = {
                "gen_image": "#fff3e0", "gen_video": "#fce4ec",
                "gen_audio": "#f3e5f5", "create_node": "#e8f5e9",
                "create_text_node": "#e8f5e9", "update_canvas_node": "#e3f2fd",
                "read_canvas_nodes": "#f5f5f5", "askuserquestion": "#fffde7",
                "ask_question": "#fffde7", "fetch_inspiration": "#ede7f6",
                "create_media_node": "#fff3e0", "analyze_media": "#f0f4ff",
            }
            bg = color_map.get(tool_name.lower(), "#fafafa")

            args_html = _json_block(tool_input)

            # ── 产出渲染（按工具类型差异化展示）──────────────────
            output_html = ""

            # 1. gen_image / gen_video → 拉 generation_tasks 的图片 URL
            if tool_name.lower() in ("gen_image", "gen_video", "create_media_node"):
                # 检测 tool_result 里的错误（Input validation error 等）
                err_text = parsed_result.get("text") or parsed_result.get("error") or ""
                if err_text and ("error" in err_text.lower() or "invalid" in err_text.lower() or "fail" in err_text.lower()):
                    output_html += f"""
<div class="artifact-card" style="border-color:#ef9a9a;background:#fff5f5">
  <div class="artifact-header">
    <span class="art-icon">⚠️</span>
    <strong>Tool 调用失败</strong>
    <span class="art-badge" style="background:#fce4ec;color:#c62828">Input Validation Error</span>
  </div>
  <pre style="font-size:12px;color:#c62828;white-space:pre-wrap;margin:0;max-height:200px;overflow-y:auto">{_esc(err_text[:800])}</pre>
</div>"""
                items = parsed_result.get("items") or []
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    task_id    = item.get("task_id", "")
                    title      = item.get("title", "")
                    art        = artifacts.get(task_id, {})
                    urls       = art.get("urls", [])
                    status     = art.get("status", "unknown")
                    prompt     = art.get("prompt", "")
                    t_prompt   = art.get("translated_prompt", "")
                    model_name = art.get("model_name", "")
                    provider   = art.get("provider", "")

                    status_badge = (
                        '<span class="art-badge green">✅ completed</span>' if status == "completed"
                        else f'<span class="art-badge gray">{_esc(status)}</span>'
                    )
                    # 模型标注
                    model_badge = ""
                    if model_name:
                        model_badge = (f'<span class="art-badge model-badge">'
                                       f'🤖 {_esc(model_name)}'
                                       f'{(" · " + _esc(provider)) if provider else ""}'
                                       f'</span>')

                    img_html = ""
                    for url in urls:
                        if tool_name.lower() == "gen_video":
                            img_html += f'<video controls src="{_esc(url)}" style="max-width:100%;max-height:300px;border-radius:6px;margin-top:6px;"></video>'
                        else:
                            img_html += f'<img src="{_esc(url)}" alt="{_esc(title)}" style="max-width:100%;max-height:320px;border-radius:6px;margin-top:6px;display:block;">'

                    # translated_prompt：Agent 实际发给生图模型的 prompt
                    t_prompt_html = ""
                    if t_prompt and t_prompt != prompt:
                        t_prompt_html = f"""
<div class="translated-prompt">
  <span class="t-prompt-label">→ 实际发送给模型的 prompt（translated）</span>
  <p class="t-prompt-text">{_esc(t_prompt[:500])}</p>
</div>"""

                    output_html += f"""
<div class="artifact-card">
  <div class="artifact-header">
    <span class="art-icon">🖼</span>
    <strong>{_esc(title)}</strong>
    {status_badge}
    {model_badge}
  </div>
  {f'<p class="art-prompt"><span style="color:#9e9e9e;font-size:11px;">原始 prompt</span> {_esc(prompt)}</p>' if prompt else ""}
  {t_prompt_html}
  {img_html or '<p class="empty">（图片 URL 不可达或任务未完成）</p>'}
</div>"""

            # 2. create_text_node → 展示写入画布的 Markdown 内容
            elif tool_name.lower() in ("create_text_node", "create_node"):
                md = parsed_result.get("markdown", "") or ""
                node_id = parsed_result.get("node_id", "")
                if md:
                    output_html = f"""
<div class="artifact-card text-artifact">
  <div class="artifact-header">
    <span class="art-icon">📝</span>
    <strong>创建文本节点</strong>
    <span class="art-badge green">node: {_esc(node_id[:20])}</span>
  </div>
  <pre class="md-content">{_esc(md[:1500])}</pre>
</div>"""

            # 3. update_canvas_node → 展示更新的字段
            elif tool_name.lower() == "update_canvas_node":
                node_id = (tool_input or {}).get("node_id", "") if isinstance(tool_input, dict) else ""
                updates = (tool_input or {}).get("updates", {}) if isinstance(tool_input, dict) else {}
                if updates:
                    output_html = f"""
<div class="artifact-card text-artifact">
  <div class="artifact-header">
    <span class="art-icon">✏️</span>
    <strong>更新节点</strong>
    <span class="art-badge gray">node: {_esc(str(node_id)[:20])}</span>
  </div>
  {_json_block(updates)}
</div>"""

            # 4. askuserquestion / ask_question → 展示提问内容
            elif tool_name.lower() in ("askuserquestion", "ask_question"):
                question = ""
                if isinstance(tool_input, dict):
                    question = tool_input.get("question", tool_input.get("content", ""))
                if question:
                    output_html = f"""
<div class="artifact-card clarify-artifact">
  <div class="artifact-header">
    <span class="art-icon">💬</span>
    <strong>Agent 反问用户</strong>
  </div>
  <p class="clarify-q">{_esc(str(question))}</p>
</div>"""

            # 5. 其他：折叠 raw result
            elif raw_result:
                output_html = f"""
<div class="tool-result">
  <span class="label">↩ result</span>
  <pre class="result-pre">{_esc(str(raw_result)[:600])}</pre>
</div>"""

            html += f"""
<div class="tool-call" style="background:{bg}">
  <div class="tool-header">
    <span class="step-badge">#{step}</span>
    <span class="tool-name">{_esc(tool_name)}</span>
  </div>
  <div class="tool-args">
    <span class="label">args</span>
    {args_html}
  </div>
  {output_html}
</div>"""

        # 关闭 turn-group
        html += "</div></div>"  # .turn-tools + .turn-group

    return html or '<p class="empty">（无工具调用）</p>'


def render_thinking(turns: list[dict]) -> str:
    parts = []
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        t = turn.get("output_thinking") or ""
        if t.strip():
            parts.append(t.strip())
    if not parts:
        return '<p class="empty">（无 thinking 内容）</p>'
    combined = "\n\n---\n\n".join(parts)
    return f'<div class="thinking-text">{_esc(combined)}</div>'


def render_response(turns: list[dict]) -> str:
    parts = []
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        t = turn.get("output_text") or ""
        if t.strip():
            parts.append(t.strip())
    if not parts:
        return '<p class="empty">（无文本回复）</p>'
    return f'<div class="response-text">{_esc(" ".join(parts))}</div>'


CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif;
       font-size: 14px; background: #f7f8fa; color: #1a1a2e; line-height: 1.6; }
.container { max-width: 1000px; margin: 0 auto; padding: 24px 16px; }
h1 { font-size: 20px; font-weight: 700; color: #1a1a2e; margin-bottom: 4px; }
.meta-bar { display: flex; flex-wrap: wrap; gap: 8px; margin: 12px 0 24px;
            font-size: 12px; }
.badge { padding: 3px 10px; border-radius: 12px; font-weight: 600;
         background: #e8eaf6; color: #3949ab; }
.badge.green  { background: #e8f5e9; color: #2e7d32; }
.badge.orange { background: #fff3e0; color: #e65100; }
.badge.red    { background: #fce4ec; color: #c62828; }
.badge.gray   { background: #f5f5f5; color: #616161; }

.section { border-radius: 10px; margin-bottom: 16px; overflow: hidden;
           border: 1px solid #e0e0e0; background: var(--section-color, #fff); }
.section-header { padding: 12px 16px; font-weight: 600; cursor: pointer;
                  display: flex; align-items: center; gap: 8px;
                  user-select: none; font-size: 14px; }
.section-header:hover { filter: brightness(0.97); }
.toggle-icon { font-size: 11px; transition: transform 0.2s; }
.section.collapsed .section-body { display: none; }
.section.collapsed .toggle-icon { transform: rotate(-90deg); }
.section-body { padding: 16px; border-top: 1px solid #e0e0e0; }

.canvas-text { white-space: pre-wrap; font-family: 'SF Mono', 'Fira Code', monospace;
               font-size: 12px; color: #37474f; background: #263238;
               color: #cfd8dc; padding: 14px; border-radius: 6px;
               max-height: 320px; overflow-y: auto; }
.query-text { font-size: 15px; font-weight: 500; color: #1a1a2e;
              background: #fffde7; border-left: 4px solid #f9a825;
              padding: 12px 16px; border-radius: 0 6px 6px 0; }
.ref-images { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 12px; }
.ref-image-wrap { position: relative; }
.ref-label { position: absolute; top: 6px; left: 6px; background: rgba(0,0,0,0.55);
             color: #fff; font-size: 11px; font-weight: 600; padding: 2px 7px;
             border-radius: 4px; }
.ref-image-wrap img, .ref-image-wrap video {
  max-height: 200px; max-width: 300px; border-radius: 6px;
  border: 1.5px solid #e0e0e0; display: block; }

.thinking-text { white-space: pre-wrap; font-size: 13px; color: #4a4a6a;
                 font-style: italic; line-height: 1.7;
                 max-height: 420px; overflow-y: auto;
                 padding: 4px 8px; }

.tool-call { border-radius: 8px; margin-bottom: 10px; padding: 12px;
             border: 1px solid #e0e0e0; }
.tool-header { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; }
.step-badge { background: #3949ab; color: #fff; border-radius: 50%;
              width: 22px; height: 22px; display: inline-flex;
              align-items: center; justify-content: center;
              font-size: 11px; font-weight: 700; flex-shrink: 0; }
.tool-name { font-weight: 700; font-size: 14px; color: #1a237e; font-family: monospace; }
.label { font-size: 11px; font-weight: 600; color: #9e9e9e;
         text-transform: uppercase; letter-spacing: 0.5px; display: block;
         margin-bottom: 4px; }
.json-block { font-family: 'SF Mono', 'Fira Code', monospace; font-size: 12px;
              background: rgba(0,0,0,0.04); padding: 8px 10px; border-radius: 5px;
              white-space: pre-wrap; max-height: 200px; overflow-y: auto;
              color: #263238; }
.tool-result { margin-top: 8px; }
.result-pre { font-family: 'SF Mono', monospace; font-size: 12px; white-space: pre-wrap;
              color: #1b5e20; background: rgba(0,0,0,0.03); padding: 6px 8px;
              border-radius: 4px; max-height: 120px; overflow-y: auto; }

.response-text { font-size: 14px; line-height: 1.8; white-space: pre-wrap;
                 color: #1a1a2e; padding: 4px; }

.diff-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
.diff-label { font-size: 11px; font-weight: 700; color: #9e9e9e;
              text-transform: uppercase; margin-bottom: 6px; }
.canvas-text.after { background: #1b2a1f; color: #b9f6ca; }
.empty { color: #9e9e9e; font-style: italic; }
@media (max-width: 680px) { .diff-grid { grid-template-columns: 1fr; } }

/* 产出卡片 */
.artifact-card { border: 1.5px solid #e0e0e0; border-radius: 8px; padding: 12px;
                 margin-top: 10px; background: #fff; }
.artifact-header { display: flex; align-items: center; gap: 8px; margin-bottom: 8px;
                   flex-wrap: wrap; }
.art-icon { font-size: 16px; }
.art-badge { font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: 10px; }
.art-badge.green { background: #e8f5e9; color: #2e7d32; }
.art-badge.gray  { background: #f5f5f5; color: #757575; }
.art-prompt { font-size: 12px; color: #546e7a; font-style: italic;
              margin-bottom: 6px; line-height: 1.5; }
.text-artifact { border-color: #c8e6c9; }
.clarify-artifact { border-color: #fff9c4; background: #fffde7; }
.clarify-q { font-size: 14px; font-weight: 500; color: #f57f17; padding: 4px 0; }
.md-content { font-family: 'SF Mono', monospace; font-size: 12px; white-space: pre-wrap;
              color: #263238; background: #f8f8f8; padding: 10px;
              border-radius: 5px; max-height: 300px; overflow-y: auto; }

/* Turn 分组 */
.turn-group { margin-bottom: 20px; }
.turn-group-header { display: flex; align-items: center; gap: 10px;
                     margin-bottom: 10px; padding-bottom: 6px;
                     border-bottom: 2px solid #e8eaf6; }
.turn-badge { background: #3949ab; color: #fff; font-size: 11px; font-weight: 700;
              padding: 3px 10px; border-radius: 10px; letter-spacing: 0.5px; }
.turn-thinking { background: #f5f0ff; border-left: 3px solid #9575cd;
                 border-radius: 0 6px 6px 0; padding: 10px 14px; margin-bottom: 10px; }
.turn-thinking-label { font-size: 11px; font-weight: 700; color: #7e57c2;
                       text-transform: uppercase; margin-bottom: 5px; }
.turn-thinking-text { font-size: 12px; color: #4a4a6a; white-space: pre-wrap;
                      font-style: italic; line-height: 1.65;
                      max-height: 200px; overflow-y: auto; }
.turn-tools { padding-left: 4px; }

/* 跳过的 turn 说明 */
.skipped-turns { background: #fafafa; border: 1px dashed #bdbdbd; border-radius: 6px;
                 padding: 8px 12px; margin-bottom: 12px; font-size: 11px; color: #757575; }
.skipped-turns > span { font-weight: 700; color: #9e9e9e; margin-right: 6px; }
.skipped-turns ul { margin: 4px 0 0 16px; padding: 0; }
.skipped-turns li { margin-bottom: 2px; }

/* 生图模型标注 */
.art-badge.model-badge { background: #e8eaf6; color: #283593; font-family: monospace; }
.translated-prompt { margin: 6px 0 8px; border-left: 3px solid #7986cb;
                     padding: 6px 10px; background: #f5f5ff; border-radius: 0 4px 4px 0; }
.t-prompt-label { font-size: 10px; font-weight: 700; color: #7986cb;
                  text-transform: uppercase; display: block; margin-bottom: 3px; }
.t-prompt-text { font-size: 12px; color: #37474f; line-height: 1.6;
                 white-space: pre-wrap; margin: 0; }

/* Canvas 记忆块 */
.canvas-memory { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.memory-block { border-radius: 6px; padding: 12px; }
.memory-block h4 { font-size: 11px; font-weight: 700; text-transform: uppercase;
                   letter-spacing: 0.5px; margin-bottom: 8px; }
.memory-block.snapshot h4 { color: #546e7a; }
.memory-block.snapshot { background: #263238; }
.memory-block.context-strip { background: #fff8e1; }
.memory-block.context-strip h4 { color: #f57f17; }
.context-node { display: inline-flex; align-items: center; gap: 5px;
                background: #fff; border: 1px solid #ffe082; border-radius: 4px;
                padding: 3px 8px; margin: 3px; font-size: 12px; font-family: monospace; }
.node-type-img   { color: #e65100; }
.node-type-video { color: #1565c0; }
.node-type-char  { color: #6a1b9a; }
.node-type-scene { color: #2e7d32; }
.node-type-other { color: #757575; }
@media (max-width: 680px) { .canvas-memory { grid-template-columns: 1fr; } }

/* 对话历史 */
.history-turn { border-left: 3px solid #90caf9; padding: 10px 14px; margin-bottom: 12px;
                background: #fff; border-radius: 0 6px 6px 0; }
.history-turn .h-seq { font-size: 11px; font-weight: 700; color: #9e9e9e;
                        text-transform: uppercase; margin-bottom: 4px; }
.history-turn .h-query { font-size: 14px; font-weight: 500; color: #1a1a2e;
                          background: #fffde7; border-left: 3px solid #f9a825;
                          padding: 8px 12px; border-radius: 0 4px 4px 0; margin-bottom: 6px; }
.history-turn .h-resp  { font-size: 13px; color: #37474f; white-space: pre-wrap;
                          line-height: 1.65; max-height: 180px; overflow-y: auto;
                          padding: 4px 0; }

/* Compact 事件 */
.compact-event { background: #fff3e0; border: 1.5px solid #ffcc80; border-radius: 8px;
                 padding: 12px 16px; margin-bottom: 10px; }
.compact-event .ce-header { display: flex; align-items: center; gap: 10px;
                             flex-wrap: wrap; margin-bottom: 8px; }
.compact-event .ce-badge  { font-size: 11px; font-weight: 600; padding: 2px 8px;
                             border-radius: 10px; background: #ffe0b2; color: #e65100; }
.compact-event .ce-tokens { font-size: 12px; color: #5d4037; }
.compact-event .ce-summary { font-size: 12px; color: #4e342e; white-space: pre-wrap;
                              line-height: 1.6; max-height: 200px; overflow-y: auto;
                              background: #fff8f0; padding: 8px; border-radius: 4px; }
"""

JS = """
function toggleSection(header) {
  header.closest('.section').classList.toggle('collapsed');
}
"""


def render_conversation_history(history_rows: list) -> str:
    if not history_rows:
        return '<p class="empty">（这是对话第一轮，无历史上下文）</p>'

    html = ""
    for row in history_rows:
        seq = row.get("round_seq", "?")
        query = str(row.get("user_query") or "").strip()
        turns = parse_turns(row.get("turns"))
        # 取最后一条非空 output_text 作为 agent 回复
        resp = ""
        for t in reversed(turns):
            if isinstance(t, dict) and (t.get("output_text") or "").strip():
                resp = t["output_text"].strip()
                break

        html += f"""
<div class="history-turn">
  <div class="h-seq">轮次 #{_esc(str(seq))}</div>
  <div class="h-query">{_esc(query[:400])}</div>
  {f'<div class="h-resp">{_esc(resp[:600])}</div>' if resp else '<p class="empty" style="font-size:12px;">（无文本回复）</p>'}
</div>"""
    return html


def render_compact_events(events: list) -> str:
    if not events:
        return '<p class="empty">（本对话未发生上下文压缩）</p>'

    html = f'<p style="font-size:12px;color:#9e9e9e;margin-bottom:12px;">共 {len(events)} 次压缩事件</p>'
    for ev in events:
        ts = str(ev.get("created_at", ""))[:19]
        tokens_before = ev.get("pre_input_tokens")  or "—"
        tokens_after  = ev.get("post_input_tokens") or "—"
        tokens_saved  = ev.get("tokens_saved")      or "—"
        summary_model = str(ev.get("summarizer_model") or "")
        summary_cost  = ev.get("summarizer_cost_usd")
        compact_meta  = ev.get("compact_metadata")  or ""
        ev_id = str(ev.get("id") or "")[:16]
        seq   = str(ev.get("seq") or "")

        try:
            pre  = int(tokens_before)
            post = int(tokens_after) if tokens_after != "—" else None
            saved_n = int(tokens_saved) if tokens_saved != "—" else (pre - post if post is not None else 0)
            pct  = f"{saved_n / pre * 100:.0f}%" if pre > 0 else "—"
            token_str = f"{pre:,} → {post if post is not None else '?':,} （节省 {saved_n:,} tokens, {pct}）"
        except Exception:
            token_str = f"pre={tokens_before}  post={tokens_after}  saved={tokens_saved}"

        summary = ""
        if compact_meta:
            try:
                meta_obj = json.loads(compact_meta) if isinstance(compact_meta, str) else compact_meta
                summary = json.dumps(meta_obj, ensure_ascii=False, indent=2)
            except Exception:
                summary = str(compact_meta)

        summarizer_info = ""
        if summary_model and summary_model not in ("None", ""):
            cost_str = f"${float(summary_cost):.5f}" if summary_cost else ""
            summarizer_info = f'<span class="ce-badge" style="background:#e1f5fe;color:#0277bd;">summarizer: {_esc(summary_model)} {cost_str}</span>'

        html += f"""
<div class="compact-event">
  <div class="ce-header">
    <span style="font-size:16px;">🗜</span>
    <strong>Context Compaction #{_esc(seq)}</strong>
    <span class="ce-badge">{_esc(ts)}</span>
    {summarizer_info}
    {f'<span style="font-size:11px;color:#9e9e9e;">id: {_esc(ev_id)}</span>' if ev_id else ""}
  </div>
  <div class="ce-tokens">{_esc(str(token_str))}</div>
  {f'<div class="ce-summary" style="margin-top:8px;"><span class="label">compact metadata</span>{_esc(summary[:1500])}</div>' if summary else ""}
</div>"""
    return html


def _render_query_with_refs(query: str, ref_node_ids: list, node_images: dict) -> str:
    html = f'<div class="query-text">{_esc(query)}</div>'
    if not ref_node_ids:
        return html

    imgs_html = ""
    for i, nid in enumerate(ref_node_ids, 1):
        urls = node_images.get(nid, [])
        url  = urls[0] if urls else ""
        label = f"参考图 {i}"
        is_video = nid.startswith("video-")
        if url:
            media = (
                f'<video controls src="{_esc(url)}" style="max-height:200px;max-width:300px;border-radius:6px;border:1.5px solid #e0e0e0;display:block;"></video>'
                if is_video else
                f'<img src="{_esc(url)}" alt="{_esc(label)}" style="max-height:200px;max-width:300px;border-radius:6px;border:1.5px solid #e0e0e0;display:block;">'
            )
        else:
            media = f'<div style="width:120px;height:80px;background:#f5f5f5;border-radius:6px;display:flex;align-items:center;justify-content:center;color:#9e9e9e;font-size:12px;">无法加载</div>'

        imgs_html += f"""
<div class="ref-image-wrap">
  <div class="ref-label">{_esc(label)}</div>
  {media}
  <div style="font-size:11px;color:#9e9e9e;margin-top:3px;font-family:monospace">{_esc(nid[:24])}…</div>
</div>"""

    html += f'<div class="ref-images">{imgs_html}</div>'
    return html


def build_html(row: dict) -> str:
    turns = parse_turns(row.get("turns"))
    artifacts = fetch_artifacts(turns)
    canvas_before = extract_canvas_text(row.get("canvas_state_before"))
    canvas_after  = extract_canvas_text(row.get("canvas_state_after_proxy"))

    # 用户引用的图片
    ref_node_ids = extract_referenced_node_ids(row.get("canvas_state_before"))
    canvas_id    = str(row.get("canvas_id") or "")
    node_images  = fetch_node_images(ref_node_ids, canvas_id) if ref_node_ids else {}

    # 对话历史 + compact 事件
    conversation_id  = str(row.get("conversation_id") or "")
    current_run_seq  = int(row.get("round_count") or 0)
    history_rows     = fetch_conversation_history(conversation_id, current_run_seq) if conversation_id else []
    compact_events   = fetch_compact_events(conversation_id) if conversation_id else []
    created_at    = str(row.get("created_at", ""))[:19]
    latency_s     = f"{int(row['total_latency_ms']) / 1000:.1f}s" if row.get("total_latency_ms") else "—"
    cost          = f"${float(row['total_cost_usd']):.4f}" if row.get("total_cost_usd") else "—"
    status        = str(row.get("session_status", ""))
    model         = str(row.get("model_id", ""))
    stop_reason   = str(row.get("stop_reason", ""))
    round_n       = str(row.get("round_count", ""))

    # failed + stop_reason=end_turn = 局部工具报错，LLM 正常完成，显示为 orange 而非红色
    if "succeed" in status or status == "completed":
        status_cls = "green"
    elif ("fail" in status or "error" in status) and stop_reason == "end_turn":
        status_cls = "orange"
        status = status + " (partial)"
    elif "fail" in status or "error" in status:
        status_cls = "red"
    else:
        status_cls = "gray"

    n_tool_calls = sum(len(t.get("tool_calls") or []) for t in turns if isinstance(t, dict))

    badges = f"""
<div class="meta-bar">
  <span class="badge {status_cls}">{_esc(status)}</span>
  <span class="badge gray">轮次 #{_esc(round_n)}</span>
  <span class="badge orange">⏱ {_esc(latency_s)}</span>
  <span class="badge gray">💰 {_esc(cost)}</span>
  <span class="badge">{_esc(model)}</span>
  <span class="badge gray">stop: {_esc(stop_reason)}</span>
  <span class="badge gray">🔧 {n_tool_calls} tool calls</span>
  <span class="badge gray">{_esc(created_at)}</span>
</div>
<div style="font-size:11px;color:#9e9e9e;margin-bottom:20px;font-family:monospace;line-height:2">
  <span style="color:#bdbdbd">run_id</span>&nbsp;
  <span style="color:#1a1a2e;user-select:all">{_esc(str(row.get('run_id','')))}</span>
  &nbsp;|&nbsp;
  <span style="color:#bdbdbd">conversation_id</span>&nbsp;
  <span style="color:#1a1a2e;user-select:all">{_esc(str(row.get('conversation_id','')))}</span>
  &nbsp;|&nbsp;
  <span style="color:#bdbdbd">canvas_id</span>&nbsp;
  <span style="color:#1a1a2e;user-select:all">{_esc(str(row.get('canvas_id','')))}</span>
  &nbsp;|&nbsp;
  <span style="color:#bdbdbd">user_id</span>&nbsp;
  <span style="color:#1a1a2e;user-select:all">{_esc(str(row.get('user_id','')))}</span>
  &nbsp;|&nbsp;
  <span style="color:#bdbdbd">org_id</span>&nbsp;
  <span style="color:#1a1a2e;user-select:all">{_esc(str(row.get('org_id','')))}</span>
</div>"""

    # §3.2 各块
    n_history = len(history_rows)
    sec_history = _section(
        f"📜 Conversation History（对话历史，{n_history} 轮上下文）",
        render_conversation_history(history_rows),
        color="#e3f2fd",
        collapsed=(n_history == 0),
    )
    n_compact = len(compact_events)
    sec_compact = _section(
        f"🗜 Compact Events（上下文压缩，共 {n_compact} 次）",
        render_compact_events(compact_events),
        color="#fff8e1",
        collapsed=(n_compact == 0),
    )
    sec_query = _section(
        "📥 Input — 用户 Query",
        _render_query_with_refs(str(row.get("user_query", "")), ref_node_ids, node_images),
        color="#fffde7",
    )
    sec_canvas_before = _section(
        "🧠 Agent 记忆 — Canvas State（画布快照 + 本轮聚焦节点）",
        render_canvas_memory(row.get("canvas_state_before")),
        color="#e8eaf6",
        collapsed=False,
    )

    n_artifacts = len(artifacts)
    sec_tools = _section(
        f"🔧 Agent Behavior — Tool Calls（{n_tool_calls} 次，产出 {n_artifacts} 个）",
        render_tool_calls(turns, artifacts),
        color="#f0f4ff",
    )
    sec_response = _section(
        "💬 Agent Response（最终回复）",
        render_response(turns),
        color="#e8f5e9",
    )
    after_html = (
        f'<pre class="canvas-text after">{_esc(canvas_after[:4000])}</pre>'
        if canvas_after
        else '<p class="empty">（对话末尾，无后续画布快照）</p>'
    )
    sec_canvas_after = _section(
        "🖼 Canvas State After（画布变化，下一轮快照代理）",
        after_html,
        color="#e8f5e9",
        collapsed=True,
    )

    body = badges + sec_history + sec_compact + sec_query + sec_canvas_before + sec_tools + sec_response + sec_canvas_after

    return f"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Agent Trace — {_esc(str(row.get('run_id',''))[:8])}</title>
<style>{CSS}</style>
</head>
<body>
<div class="container">
  <h1>🔍 Agent Observation Record</h1>
  <p style="font-size:12px;color:#9e9e9e;margin-bottom:8px;">
    canvas_agent_evals_design.md §3.2 · 观察记录可视化
  </p>
  {body}
</div>
<script>{JS}</script>
</body>
</html>"""


# ============================================================
# 主流程
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="单条 Agent run 观察记录 HTML 可视化")
    parser.add_argument("--run-id", default=None, help="指定 run_id；不填则自动选最典型记录")
    parser.add_argument("--days",   type=int, default=3, help="自动选取时向前看 N 天（默认 3）")
    parser.add_argument("--out",    default=None, help="输出 HTML 路径（默认 output/trace_<run_id>.html）")
    args = parser.parse_args()

    if args.run_id:
        print(f">>> 拉取指定 run: {args.run_id}", flush=True)
        row = fetch_run(args.run_id)
    else:
        print(f">>> 自动选最近 {args.days} 天内最典型 run...", flush=True)
        row = fetch_best_run(args.days)
        print(f"    选中: {row['run_id']}", flush=True)
        print(f"    query: {str(row.get('user_query',''))[:80]}", flush=True)

    html = build_html(row)

    out_path = args.out or str(OUTPUT_DIR / f"trace_{str(row['run_id'])[:8]}.html")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    print(f">>> 已输出: {out_path}", flush=True)


if __name__ == "__main__":
    main()
