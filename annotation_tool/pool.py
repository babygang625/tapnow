#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
annotation_tool/pool.py — Conversation-level 预渲染
=====================================================
不再自己抽样。直接读 Kai 的 labeling/pending/<scenario>/<conv_id>.json，
对每个 conversation 拉所有 run，用 render_trace 渲染成一个 timeline HTML。

抽样逻辑用 Kai 的:
    python agent-eval_from_kai/labeling/tools/prepare_pending.py --per-scenario 20

之后跑这里:
    python annotation_tool/pool.py
    python annotation_tool/pool.py --skip-existing   # 增量
    python annotation_tool/pool.py --conv-id <id>    # 只渲染一个
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional, Tuple

HERE          = Path(__file__).resolve().parent           # <repo>/annotation_tool
REPO_ROOT     = HERE.parent                                # <repo>
ADB_TOOLS_DIR = REPO_ROOT / "adb_tools"
EVALS_DIR     = REPO_ROOT / "evals"
PENDING_DIR   = REPO_ROOT / "labeling" / "pending"

for p in (ADB_TOOLS_DIR, EVALS_DIR, HERE):
    sys.path.insert(0, str(p))

from adb_tool import query as adb_query  # noqa: E402
import render_trace as rt                # noqa: E402
import db as annot_db                    # noqa: E402  Stage 1: SQLite 写入

DATA_DIR    = Path(__file__).parent / "data"
TRACES_DIR  = DATA_DIR / "traces"
TRACES_DIR.mkdir(parents=True, exist_ok=True)

annot_db.init_schema()  # 幂等


# ============================================================
# 1. 拉一个 conversation 的所有 run（按 seq 升序）
# ============================================================

def fetch_conversation_runs(conversation_id: str) -> list[dict]:
    sql = f"""
        SELECT
            r.id                                AS run_id,
            r.conversation_id,
            r.canvas_id,
            r.user_id,
            r.org_id,
            r.created_at,
            r.conversation_run_seq              AS round_count,
            r.query                             AS user_query,
            r.status                            AS session_status,
            r.model                             AS model_id,
            l.turns,
            l.user_content_blocks               AS canvas_state_before,
            ar.duration_ms                      AS total_latency_ms,
            ar.total_cost_usd,
            ar.stop_reason
        FROM saas.agent_worker_runs r
        JOIN saas.agent_llm_call_logs l ON l.run_id = r.id
        LEFT JOIN saas.agent_runs ar    ON ar.run_id = r.id
        WHERE r.conversation_id = '{conversation_id}'
          AND r.deleted_at IS NULL
        ORDER BY r.conversation_run_seq ASC
    """
    return adb_query(sql, max_rows=80) or []


# ============================================================
# 2. Conversation timeline HTML（基于 render_trace 内部函数拼装）
# ============================================================

EXTRA_CSS = """
.conv-header { background: #1a1a2e; color: #fff; padding: 18px 22px;
               border-radius: 10px; margin-bottom: 18px; }
.conv-header h1 { color: #fff; font-size: 18px; margin-bottom: 8px; }
.conv-header .meta-line { color: #b0b3c8; font-family: monospace;
                           font-size: 11px; line-height: 1.7;
                           word-break: break-all; }
.conv-header h3 { color: #c5c8e0; font-size: 11px; text-transform: uppercase;
                   letter-spacing: 0.5px; margin-top: 14px; margin-bottom: 6px; }
.conv-header .badge { background: #2a2b40; color: #fff; }
.conv-header .badge.orange { background: #5d4037; }
.conv-header .badge.red    { background: #6d2828; color: #ffcdd2; }
.conv-header .badge.green  { background: #2e4d34; color: #b9f6ca; }
.query-list { background: rgba(255,255,255,0.06); padding: 10px 16px 10px 36px;
              border-radius: 6px; margin: 6px 0 0 0; }
.query-list li { font-size: 13px; line-height: 1.7; color: #e0e2f0;
                 margin-bottom: 6px; }
.query-list li.failed     { color: #ef9a9a; }
.query-list li.abandoned  { color: #fff59d; }
.query-list .seq          { font-family: monospace; color: #8fa1d8; margin-right: 6px; }
.query-list .stat-pill    { display: inline-block; font-size: 10px; padding: 1px 6px;
                             border-radius: 8px; margin-left: 6px; }

.run-section { border-top: 4px solid #3949ab; padding: 18px 4px 8px;
               margin-top: 16px; }
.run-header  { display: flex; gap: 8px; align-items: center; margin-bottom: 12px;
               flex-wrap: wrap; }
.run-badge   { background: #3949ab; color: #fff; padding: 4px 14px;
               border-radius: 14px; font-weight: 700; font-size: 12px; }
"""


def render_conversation_overview(pending_doc: dict) -> str:
    af = pending_doc["auto_filled"]
    cw = af.get("conversation_window") or {}
    ctx = pending_doc.get("context_for_labeler") or {}
    osm = af.get("_OSM") or {}

    statuses = ctx.get("statuses_per_run") or []
    queries  = ctx.get("all_queries") or []

    items = []
    for i, q in enumerate(queries, 1):
        st = statuses[i-1] if i-1 < len(statuses) else "?"
        cls = ""
        if st in ("failed", "errored"):  cls = "failed"
        if st == "abandoned":            cls = "abandoned"
        pill_color = "#2e4d34" if st == "succeeded" else (
                     "#6d2828" if st in ("failed","errored") else
                     "#5d4037" if st == "abandoned" else "#444")
        items.append(
            f'<li class="{cls}"><span class="seq">[{i}/{len(queries)}]</span>'
            f'<span class="stat-pill" style="background:{pill_color};color:#fff">{rt._esc(st)}</span> '
            f'{rt._esc(q[:300])}{"…" if len(q)>300 else ""}</li>'
        )
    queries_html = "<ol class='query-list'>" + "".join(items) + "</ol>" if items else ""

    has_aban = ctx.get("has_abandoned")
    has_fail = ctx.get("has_failed")
    diff     = ctx.get("difficulty_hint") or "?"
    aban_badge = '<span class="badge red">⚠ has abandoned</span>' if has_aban else ""
    fail_badge = '<span class="badge red">⚠ has failed</span>' if has_fail else ""

    return f"""
<div class="conv-header">
  <h1>📋 Conversation Timeline</h1>
  <div class="meta-bar" style="margin: 8px 0 12px;">
    <span class="badge">{rt._esc(af.get("scenario_hint",""))}</span>
    <span class="badge">{rt._esc(str(af.get("primary_model_full","")))}</span>
    <span class="badge">runs={cw.get("total_runs","?")}</span>
    <span class="badge">tools={cw.get("total_tool_calls","?")}</span>
    <span class="badge orange">⏱ {cw.get("total_duration_s","?"):.0f}s</span>
    <span class="badge">💰 ${cw.get("total_cost_usd","?")}</span>
    <span class="badge">难度提示: {rt._esc(diff)}</span>
    {aban_badge} {fail_badge}
    <span class="badge">OSM: {rt._esc(osm.get("O",""))}/{rt._esc(osm.get("S",""))}/{rt._esc(osm.get("M",""))}</span>
  </div>
  <p class="meta-line">conversation_id: <span style="user-select:all">{rt._esc(af.get("conversation_id",""))}</span></p>
  <p class="meta-line">user: {rt._esc(af.get("user_id",""))} · org: {rt._esc(af.get("org_id",""))} · canvas: {rt._esc(af.get("canvas_id",""))}</p>
  <p class="meta-line">时间: {rt._esc(str(cw.get("first_query_at","")))} → {rt._esc(str(cw.get("last_query_at","")))}</p>
  <h3>用户每轮 query</h3>
  {queries_html}
</div>
"""


def render_one_run(row: dict, idx: int, total: int) -> str:
    turns       = rt.parse_turns(row.get("turns"))
    artifacts   = rt.fetch_artifacts(turns)
    ref_ids     = rt.extract_referenced_node_ids(row.get("canvas_state_before"))
    canvas_id   = str(row.get("canvas_id") or "")
    node_images = rt.fetch_node_images(ref_ids, canvas_id) if ref_ids else {}

    status      = str(row.get("session_status",""))
    stop_reason = str(row.get("stop_reason",""))
    if "succeed" in status:
        status_cls = "green"
    elif ("fail" in status or "error" in status) and stop_reason == "end_turn":
        status_cls = "orange"; status = status + " (partial)"
    elif "fail" in status or "error" in status:
        status_cls = "red"
    else:
        status_cls = "gray"

    n_tool = sum(len(t.get("tool_calls") or []) for t in turns if isinstance(t, dict))
    lat    = (int(row.get("total_latency_ms") or 0) / 1000) if row.get("total_latency_ms") else 0

    header = f"""
<div class="run-section">
  <div class="run-header">
    <span class="run-badge">Round {idx}/{total}</span>
    <span class="badge {status_cls}">{rt._esc(status)}</span>
    <span class="badge orange">⏱ {lat:.1f}s</span>
    <span class="badge gray">🔧 {n_tool} tool calls</span>
    <span class="badge">{rt._esc(str(row.get("model_id","")))}</span>
    <span class="badge gray">stop: {rt._esc(stop_reason)}</span>
    <span class="badge gray" style="font-family:monospace">run: {rt._esc(str(row.get("run_id",""))[:8])}…</span>
  </div>
"""

    sec_query = rt._section(
        "📥 User Query",
        rt._render_query_with_refs(str(row.get("user_query","")), ref_ids, node_images),
        color="#fffde7",
    )
    sec_canvas = rt._section(
        "🧠 Canvas State Before",
        rt.render_canvas_memory(row.get("canvas_state_before")),
        color="#e8eaf6",
        collapsed=True,
    )
    sec_tools = rt._section(
        f"🔧 Tool Calls ({n_tool} 次)",
        rt.render_tool_calls(turns, artifacts),
        color="#f0f4ff",
    )
    sec_response = rt._section(
        "💬 Agent Response",
        rt.render_response(turns),
        color="#e8f5e9",
    )

    return header + sec_query + sec_canvas + sec_tools + sec_response + "</div>"


def build_conversation_html(pending_doc: dict, runs: list[dict]) -> str:
    body = render_conversation_overview(pending_doc)
    if not runs:
        body += '<p style="padding:24px;color:#c62828">⚠️ ADB 拉不到这个 conversation 的 run（可能已被删）</p>'
    for i, row in enumerate(runs, 1):
        try:
            body += render_one_run(row, i, len(runs))
        except Exception as e:
            body += (f'<div class="run-section"><h3 style="color:#c62828">Run {i} 渲染失败</h3>'
                     f'<pre>{rt._esc(str(e))}</pre></div>')

    cid = pending_doc["auto_filled"]["conversation_id"]
    return f"""<!DOCTYPE html>
<html lang="zh"><head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Conversation {cid[:8]}</title>
<style>{rt.CSS}{EXTRA_CSS}</style>
</head><body>
<div class="container">{body}</div>
<script>{rt.JS}</script>
</body></html>"""


# ============================================================
# 3. 主流程：扫 pending → 渲染
# ============================================================

def list_pending_paths(scenario: Optional[str] = None) -> list:
    if scenario:
        return sorted((PENDING_DIR / scenario).glob("*.json"))
    return sorted(PENDING_DIR.glob("*/*.json"))


def _pending_to_conv_data(pending_doc: dict) -> dict:
    """与 migrate.py 保持一致：把 pending JSON 拍平成 conversations.data。"""
    af  = pending_doc.get("auto_filled") or {}
    ctx = pending_doc.get("context_for_labeler") or {}
    cw  = af.get("conversation_window") or {}
    osm = af.get("_OSM") or {}
    return {
        "canvas_id":          af.get("canvas_id"),
        "user_id":            af.get("user_id"),
        "org_id":             af.get("org_id"),
        "run_ids":            af.get("run_ids") or [],
        "primary_model":      af.get("primary_model"),
        "primary_model_full": af.get("primary_model_full"),
        "scenario":           af.get("scenario_hint"),
        "OSM":                osm,
        "first_query_at":     cw.get("first_query_at"),
        "last_query_at":      cw.get("last_query_at"),
        "n_runs":             cw.get("total_runs"),
        "n_user_turns":       cw.get("total_user_turns"),
        "n_tool_calls":       cw.get("total_tool_calls"),
        "duration_s":         cw.get("total_duration_s"),
        "cost_usd":           cw.get("total_cost_usd"),
        "first_query":        ctx.get("first_query"),
        "all_queries":        ctx.get("all_queries") or [],
        "all_tools_called":   ctx.get("all_tools_called") or [],
        "statuses_per_run":   ctx.get("statuses_per_run") or [],
        "has_abandoned":      ctx.get("has_abandoned"),
        "has_failed":         ctx.get("has_failed"),
        "difficulty_hint":    ctx.get("difficulty_hint"),
    }


def render_one_conversation(pending_path: Path, skip_existing: bool) -> Tuple[str, str]:
    """返回 (conv_id, status)，status ∈ {rendered, skipped, error:<msg>}"""
    pending_doc = json.loads(pending_path.read_text(encoding="utf-8"))
    conv_id = pending_doc["auto_filled"]["conversation_id"]
    out_path = TRACES_DIR / f"{conv_id}.html"

    # 写 conversations 表（即使 trace 已存在也要更新，避免 schema 演进时滞）
    annot_db.upsert_conversation(
        conv_id=conv_id,
        sample_tag="default",
        data=_pending_to_conv_data(pending_doc),
    )

    if skip_existing and out_path.exists() and out_path.stat().st_size > 1024:
        # 仍然登记一下 rendered_traces（migrate 之外新加的 conv 走这条路径）
        annot_db.upsert_rendered_trace(conv_id=conv_id, file_path=str(out_path))
        return conv_id, "skipped"

    try:
        runs = fetch_conversation_runs(conv_id)
        html = build_conversation_html(pending_doc, runs)
        out_path.write_text(html, encoding="utf-8")
        annot_db.upsert_rendered_trace(conv_id=conv_id, file_path=str(out_path))
        return conv_id, "rendered"
    except Exception as e:
        return conv_id, f"error:{e}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", default=None,
                    help="只渲染某个场景（image-edit / image-create / video-edit / "
                         "text-discuss / text-query）")
    ap.add_argument("--conv-id", default=None,
                    help="只渲染某个 conversation_id")
    ap.add_argument("--skip-existing", action="store_true",
                    help="已有 HTML 文件就跳过")
    args = ap.parse_args()

    if not PENDING_DIR.exists():
        print(f"❌ pending 目录不存在: {PENDING_DIR}")
        print(f"   先跑: python labeling/tools/prepare_pending.py --per-scenario 20")
        sys.exit(1)

    paths = list_pending_paths(args.scenario)
    if args.conv_id:
        paths = [p for p in paths if args.conv_id in p.stem]
    if not paths:
        print(f"⚠️  没找到 pending 条目（scenario={args.scenario}, conv_id={args.conv_id}）")
        sys.exit(1)

    print(f">>> 准备渲染 {len(paths)} 个 conversation")
    counts = {"rendered": 0, "skipped": 0, "error": 0}
    for i, p in enumerate(paths, 1):
        cid, status = render_one_conversation(p, args.skip_existing)
        if status.startswith("error"):
            counts["error"] += 1
            print(f"  [{i}/{len(paths)}] ✗ {cid[:8]}  {status}")
        else:
            counts[status] += 1
            mark = "·" if status == "skipped" else "✓"
            print(f"  [{i}/{len(paths)}] {mark} {cid[:8]}  {status}")

    print(f"\n[DONE] rendered={counts['rendered']}  skipped={counts['skipped']}  errors={counts['error']}")
    print(f"  traces dir: {TRACES_DIR}")
    print(f"\n下一步: python annotation_tool/server.py")


if __name__ == "__main__":
    main()
