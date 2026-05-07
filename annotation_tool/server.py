#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
annotation_tool/server.py — Conversation 级标注服务
=====================================================
读 / 写 路径全部对齐 Kai 的 labeling/ 体系：

  pending  ←  agent-eval_from_kai/labeling/pending/<scenario>/<conv_id>.json
  trace    ←  annotation_tool/data/traces/<conv_id>.html  (由 pool.py 预渲染)
  label    →  agent-eval_from_kai/labeling/completed/<labeler>/<conv_id>.json

启动:
    python annotation_tool/server.py
打开:
    http://localhost:8765
"""
from __future__ import annotations

import copy
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from flask import Flask, abort, jsonify, render_template, request, send_file

HERE          = Path(__file__).resolve().parent           # <repo>/annotation_tool
REPO_ROOT     = HERE.parent                                # <repo>
PENDING_DIR   = REPO_ROOT / "labeling" / "pending"
COMPLETED_DIR = REPO_ROOT / "labeling" / "completed"

DATA_DIR      = Path(__file__).parent / "data"
TRACES_DIR    = DATA_DIR / "traces"

COMPLETED_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__, template_folder=str(Path(__file__).parent / "templates"))


# ============================================================
# 1. 数据访问
# ============================================================

def safe_id(s: str) -> str:
    return "".join(c for c in s if c.isalnum() or c in "-_") or "anon"


def list_pending_index() -> list[dict]:
    """扫 labeling/pending/*/<conv_id>.json，返回轻量元数据列表。"""
    items = []
    for p in sorted(PENDING_DIR.glob("*/*.json")):
        if p.name == "_index.json":
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        af = doc.get("auto_filled") or {}
        ctx = doc.get("context_for_labeler") or {}
        cw = af.get("conversation_window") or {}
        osm = af.get("_OSM") or {}
        items.append({
            "conversation_id": af.get("conversation_id", p.stem),
            "scenario":        af.get("scenario_hint") or p.parent.name,
            "primary_model":   af.get("primary_model"),
            "model_full":      af.get("primary_model_full"),
            "OSM":             osm,
            "first_query":     ctx.get("first_query", ""),
            "first_query_at":  cw.get("first_query_at"),
            "n_runs":          cw.get("total_runs"),
            "duration_s":      cw.get("total_duration_s"),
            "cost_usd":        cw.get("total_cost_usd"),
            "has_abandoned":   ctx.get("has_abandoned"),
            "has_failed":      ctx.get("has_failed"),
            "difficulty_hint": ctx.get("difficulty_hint"),
            "_pending_path":   str(p),
        })
    return items


def find_pending_path(conversation_id: str) -> Optional[Path]:
    for p in PENDING_DIR.glob(f"*/{conversation_id}.json"):
        return p
    return None


def completed_path(labeler: str, conversation_id: str) -> Path:
    d = COMPLETED_DIR / safe_id(labeler)
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{conversation_id}.json"


def load_completed(labeler: str, conversation_id: str) -> Optional[dict]:
    p = completed_path(labeler, conversation_id)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def labeler_status_map(labeler: str) -> dict[str, str]:
    """返回 {conv_id: 'pass'|'partial'|'fail'|'unsure'|'_done'}"""
    out = {}
    d = COMPLETED_DIR / safe_id(labeler)
    if not d.exists():
        return out
    for p in d.glob("*.json"):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        tc = (doc.get("human_judgment") or {}).get("task_completed")
        out[p.stem] = tc or "_done"
    return out


# ============================================================
# 2. 路由
# ============================================================

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/queue")
def api_queue():
    labeler = request.args.get("labeler", "anon")
    items = list_pending_index()
    status_map = labeler_status_map(labeler)
    for it in items:
        it["_status"] = status_map.get(it["conversation_id"])
    return jsonify({
        "labeler": labeler,
        "total":   len(items),
        "labeled": sum(1 for it in items if it.get("_status")),
        "items":   items,
    })


@app.route("/api/conversation/<conv_id>")
def api_conversation(conv_id: str):
    labeler = request.args.get("labeler", "anon")
    if not re.fullmatch(r"[0-9a-fA-F-]{30,}", conv_id):
        abort(400, "invalid conversation_id")

    pending = find_pending_path(conv_id)
    if not pending:
        abort(404, "pending not found")
    pending_doc = json.loads(pending.read_text(encoding="utf-8"))

    completed = load_completed(labeler, conv_id)
    return jsonify({
        "pending":   pending_doc,
        "completed": completed,
    })


@app.route("/trace_html/<conv_id>")
def serve_trace_html(conv_id: str):
    if not re.fullmatch(r"[0-9a-fA-F-]{30,}", conv_id):
        abort(400)
    p = TRACES_DIR / f"{conv_id}.html"
    if not p.exists():
        return (
            f"<html><body style='padding:40px;font-family:sans-serif'>"
            f"<h2>⚠️ trace 未渲染</h2>"
            f"<p>请先跑: <code>python annotation_tool/pool.py --conv-id {conv_id}</code></p>"
            f"</body></html>", 404
        )
    return send_file(p)


@app.route("/api/label/<conv_id>", methods=["POST"])
def api_label(conv_id: str):
    if not re.fullmatch(r"[0-9a-fA-F-]{30,}", conv_id):
        return jsonify({"error": "invalid conversation_id"}), 400

    body = request.get_json() or {}
    labeler = (body.get("labeler") or "anon").strip()
    if not labeler:
        return jsonify({"error": "labeler is required"}), 400

    pending = find_pending_path(conv_id)
    if not pending:
        return jsonify({"error": "pending not found"}), 404
    doc = json.loads(pending.read_text(encoding="utf-8"))

    # task_taxonomy
    tt = doc.setdefault("task_taxonomy", {})
    for k in ("primary_intent", "difficulty", "intent_clarity"):
        if k in body:
            tt[k] = body.get(k)

    # gold_outcome（可空）
    go = doc.setdefault("gold_outcome", {})
    for k in ("must_call_tools", "must_not_call", "expected_artifacts"):
        if k in body:
            v = body.get(k)
            if isinstance(v, str):
                v = [x.strip() for x in v.split(",") if x.strip()] or None
            go[k] = v

    # human_judgment
    hj = doc.setdefault("human_judgment", {})
    for k in ("task_completed", "quality_score", "user_satisfaction_signal",
              "failure_modes", "most_critical_observation"):
        if k in body:
            hj[k] = body.get(k)

    # 必填校验
    if hj.get("task_completed") not in (
        "true_complete", "partial", "false_failed", "unable_to_judge"
    ):
        return jsonify({"error": "human_judgment.task_completed 必填"}), 400
    if not (hj.get("most_critical_observation") or "").strip():
        return jsonify({"error": "most_critical_observation 必填（一句话观察）"}), 400

    # labeler_meta
    elapsed = body.get("time_spent_seconds")
    doc["labeler_meta"] = {
        "labeler_id":              labeler,
        "labeled_at":              datetime.utcnow().isoformat() + "Z",
        "time_spent_seconds":      int(elapsed) if elapsed else None,
        "is_double_label":         bool(body.get("is_double_label", False)),
        "agreed_with_first_label": body.get("agreed_with_first_label"),
    }

    out_path = completed_path(labeler, conv_id)
    out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return jsonify({
        "ok": True,
        "saved_to": str(out_path.relative_to(REPO_ROOT)),
        "task_completed": hj.get("task_completed"),
    })


@app.route("/api/label/<conv_id>", methods=["DELETE"])
def api_unlabel(conv_id: str):
    labeler = request.args.get("labeler", "anon")
    p = completed_path(labeler, conv_id)
    if p.exists():
        p.unlink()
    return jsonify({"ok": True})


@app.route("/api/export")
def api_export():
    labeler = request.args.get("labeler", "anon")
    d = COMPLETED_DIR / safe_id(labeler)
    items = []
    if d.exists():
        for f in sorted(d.glob("*.json")):
            try:
                items.append(json.loads(f.read_text(encoding="utf-8")))
            except Exception:
                pass
    return jsonify({"labeler": labeler, "count": len(items), "items": items})


# ============================================================
# 3. 启动
# ============================================================

if __name__ == "__main__":
    if not PENDING_DIR.exists() or not list(PENDING_DIR.glob("*/*.json")):
        print("⚠️  没找到 pending 数据。先跑:")
        print(f"   python labeling/tools/prepare_pending.py --per-scenario 20")
        raise SystemExit(1)

    if not TRACES_DIR.exists() or not list(TRACES_DIR.glob("*.html")):
        print("⚠️  trace HTML 还没渲染。建议先跑:")
        print( "   python annotation_tool/pool.py")
        print("   （仍会启动服务，但点开样本会提示未渲染）\n")

    port = int(os.environ.get("PORT", 8765))
    print(f"\n🟢 标注工具就绪")
    print(f"   打开浏览器: http://localhost:{port}")
    print(f"   pending:    {PENDING_DIR}")
    print(f"   completed:  {COMPLETED_DIR}/<labeler>/")
    print(f"   traces:     {TRACES_DIR}\n")
    app.run(host="127.0.0.1", port=port, debug=False)
