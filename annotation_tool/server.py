#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
annotation_tool/server.py — Flask 标注服务（Stage 1: SQLite 存储）
=====================================================================

存储改动 (Stage 1):
  - 读: SQLite (conversations / labels / rendered_traces)
  - 写: SQLite + 同步保留兼容性的 file 写出（labeling/completed/<id>/*.json
        仅供 git push / 数据团队从 git pull 兜底；DB 是 source of truth）

API 形状不变 → 前端无需改动。
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

from flask import Flask, abort, jsonify, render_template, request, send_file

HERE          = Path(__file__).resolve().parent
REPO_ROOT     = HERE.parent
PENDING_DIR   = REPO_ROOT / "labeling" / "pending"
COMPLETED_DIR = REPO_ROOT / "labeling" / "completed"
TRACES_DIR    = HERE / "data" / "traces"

sys.path.insert(0, str(HERE))
import db as annot_db  # noqa: E402

annot_db.init_schema()

app = Flask(__name__, template_folder=str(HERE / "templates"))


# ============================================================
# 1. 工具：DB 行 ↔ 前端预期的 legacy 嵌套结构
# ============================================================

def safe_id(s: str) -> str:
    return "".join(c for c in s if c.isalnum() or c in "-_") or "anon"


def conv_to_legacy_pending(conv: dict) -> dict:
    """把 conversations 行重组成前端期待的 pending 嵌套结构。"""
    cid = conv["conversation_id"]
    d = conv.get("data") or {}
    return {
        "schema_version": "0.1",
        "auto_filled": {
            "conversation_id":     cid,
            "canvas_id":           d.get("canvas_id"),
            "user_id":             d.get("user_id"),
            "org_id":              d.get("org_id"),
            "run_ids":             d.get("run_ids") or [],
            "primary_model":       d.get("primary_model"),
            "primary_model_full":  d.get("primary_model_full"),
            "scenario_hint":       d.get("scenario"),
            "_OSM":                d.get("OSM") or {},
            "conversation_window": {
                "first_query_at":   d.get("first_query_at"),
                "last_query_at":    d.get("last_query_at"),
                "total_runs":       d.get("n_runs"),
                "total_user_turns": d.get("n_user_turns"),
                "total_tool_calls": d.get("n_tool_calls"),
                "total_duration_s": d.get("duration_s"),
                "total_cost_usd":   d.get("cost_usd"),
            },
        },
        "context_for_labeler": {
            "first_query":      d.get("first_query"),
            "all_queries":      d.get("all_queries") or [],
            "all_tools_called": d.get("all_tools_called") or [],
            "statuses_per_run": d.get("statuses_per_run") or [],
            "has_abandoned":    d.get("has_abandoned"),
            "has_failed":       d.get("has_failed"),
            "difficulty_hint":  d.get("difficulty_hint"),
        },
    }


def label_to_legacy_completed(label: dict, conv_id: str = None) -> dict:
    """把 labels 行重组成前端期待的 completed 嵌套结构。"""
    d = label.get("data") or {}
    return {
        "schema_version": "0.1",
        "auto_filled":    {"conversation_id": conv_id or label.get("conversation_id")},
        "task_taxonomy": {
            "primary_intent": d.get("primary_intent"),
            "difficulty":     d.get("difficulty"),
            "intent_clarity": d.get("intent_clarity"),
        },
        "gold_outcome": {
            "must_call_tools":    d.get("must_call_tools"),
            "must_not_call":      d.get("must_not_call"),
            "expected_artifacts": d.get("expected_artifacts"),
        },
        "human_judgment": {
            "task_completed":            d.get("task_completed"),
            "quality_score":             d.get("quality_score"),
            "user_satisfaction_signal":  d.get("user_satisfaction_signal"),
            "failure_modes":             d.get("failure_modes") or [],
            "most_critical_observation": d.get("most_critical_observation"),
        },
        "labeler_meta": {
            "labeler_id":              label.get("labeler_id"),
            "labeled_at":              label.get("labeled_at"),
            "time_spent_seconds":      d.get("time_spent_seconds"),
            "is_double_label":         d.get("is_double_label", False),
            "agreed_with_first_label": d.get("agreed_with_first_label"),
        },
    }


# ============================================================
# 2. 路由
# ============================================================

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/health")
def health():
    return jsonify({"ok": True})


@app.route("/api/queue")
def api_queue():
    labeler = request.args.get("labeler", "anon")
    sample_tag = request.args.get("tag", "default")

    convs = annot_db.list_conversations(sample_tag=sample_tag)
    status_map = annot_db.status_map_for_labeler(labeler)

    items = []
    for c in convs:
        cid = c["conversation_id"]
        d = c.get("data") or {}
        items.append({
            "conversation_id":  cid,
            "scenario":         d.get("scenario"),
            "primary_model":    d.get("primary_model"),
            "model_full":       d.get("primary_model_full"),
            "OSM":              d.get("OSM") or {},
            "first_query":      d.get("first_query") or "",
            "first_query_at":   d.get("first_query_at"),
            "n_runs":           d.get("n_runs"),
            "duration_s":       d.get("duration_s"),
            "cost_usd":         d.get("cost_usd"),
            "has_abandoned":    d.get("has_abandoned"),
            "has_failed":       d.get("has_failed"),
            "difficulty_hint": d.get("difficulty_hint"),
            "_status":          status_map.get(cid),
        })

    return jsonify({
        "labeler":    labeler,
        "sample_tag": sample_tag,
        "total":      len(items),
        "labeled":    sum(1 for it in items if it.get("_status")),
        "items":      items,
    })


@app.route("/api/conversation/<conv_id>")
def api_conversation(conv_id: str):
    labeler = request.args.get("labeler", "anon")
    if not re.fullmatch(r"[0-9a-fA-F-]{30,}", conv_id):
        abort(400, "invalid conversation_id")

    conv = annot_db.get_conversation(conv_id)
    if not conv:
        abort(404, "conversation not found")

    label = annot_db.get_label(conv_id, labeler)

    return jsonify({
        "pending":   conv_to_legacy_pending(conv),
        "completed": label_to_legacy_completed(label, conv_id) if label else None,
    })


@app.route("/trace_html/<conv_id>")
def serve_trace_html(conv_id: str):
    if not re.fullmatch(r"[0-9a-fA-F-]{30,}", conv_id):
        abort(400)
    rec = annot_db.get_rendered_trace(conv_id)
    if rec and Path(rec["file_path"]).exists():
        return send_file(rec["file_path"])
    # fallback: 老路径直接试一下（兼容迁移前的渲染产物）
    legacy = TRACES_DIR / f"{conv_id}.html"
    if legacy.exists():
        return send_file(legacy)
    return (
        f"<html><body style='padding:40px;font-family:sans-serif'>"
        f"<h2>⚠️ trace 未渲染</h2>"
        f"<p>请先跑: <code>python annotation_tool/pool.py --conv-id {conv_id}</code></p>"
        f"</body></html>", 404
    )


@app.route("/api/label/<conv_id>", methods=["POST"])
def api_label(conv_id: str):
    if not re.fullmatch(r"[0-9a-fA-F-]{30,}", conv_id):
        return jsonify({"error": "invalid conversation_id"}), 400

    body = request.get_json() or {}
    labeler = (body.get("labeler") or "anon").strip()
    if not labeler:
        return jsonify({"error": "labeler is required"}), 400

    # 校验：conversation 必须存在
    if not annot_db.get_conversation(conv_id):
        return jsonify({"error": "conversation not found"}), 404

    # 收集 / 校验入参（task_completed + observation 必填）
    task_completed = body.get("task_completed")
    if task_completed not in ("true_complete", "partial", "false_failed", "unable_to_judge"):
        return jsonify({"error": "task_completed 必填"}), 400
    observation = (body.get("most_critical_observation") or "").strip()
    if not observation:
        return jsonify({"error": "most_critical_observation 必填（一句话观察）"}), 400

    # 规整数组型字段（前端可能传 string 用逗号分隔）
    def to_list(v):
        if v is None:    return None
        if isinstance(v, list): return v
        if isinstance(v, str):
            xs = [x.strip() for x in v.split(",") if x.strip()]
            return xs or None
        return None

    elapsed = body.get("time_spent_seconds")
    data = {
        # task_taxonomy
        "primary_intent":            body.get("primary_intent"),
        "difficulty":                body.get("difficulty"),
        "intent_clarity":            body.get("intent_clarity"),
        # gold_outcome
        "must_call_tools":           to_list(body.get("must_call_tools")),
        "must_not_call":             to_list(body.get("must_not_call")),
        "expected_artifacts":        to_list(body.get("expected_artifacts")),
        # human_judgment
        "task_completed":            task_completed,
        "quality_score":             body.get("quality_score"),
        "user_satisfaction_signal":  body.get("user_satisfaction_signal"),
        "failure_modes":             body.get("failure_modes") or [],
        "most_critical_observation": observation,
        # labeler meta
        "time_spent_seconds":        int(elapsed) if elapsed else None,
        "is_double_label":           bool(body.get("is_double_label", False)),
        "agreed_with_first_label":   body.get("agreed_with_first_label"),
    }

    labeled_at = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    annot_db.upsert_label(conv_id=conv_id, labeler_id=labeler,
                          data=data, labeled_at=labeled_at)

    # 兜底：仍然写一份 JSON 到 labeling/completed/<labeler>/，便于
    # git push 共享 / 数据团队从 git pull 拉取。Stage 3 部署后可关闭此行。
    try:
        out_dir = COMPLETED_DIR / safe_id(labeler)
        out_dir.mkdir(parents=True, exist_ok=True)
        legacy_doc = label_to_legacy_completed(
            {"conversation_id": conv_id, "labeler_id": labeler,
             "labeled_at": labeled_at, "data": data},
            conv_id,
        )
        (out_dir / f"{conv_id}.json").write_text(
            json.dumps(legacy_doc, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception as e:
        # 文件写失败不影响主流程
        app.logger.warning(f"legacy file write failed: {e}")

    return jsonify({
        "ok": True,
        "saved_to": f"sqlite://labels[{conv_id[:8]}…, {labeler}]",
        "task_completed": task_completed,
    })


@app.route("/api/label/<conv_id>", methods=["DELETE"])
def api_unlabel(conv_id: str):
    labeler = request.args.get("labeler", "anon")
    annot_db.delete_label(conv_id, labeler)
    # 同步删兜底文件
    try:
        legacy = COMPLETED_DIR / safe_id(labeler) / f"{conv_id}.json"
        if legacy.exists():
            legacy.unlink()
    except Exception:
        pass
    return jsonify({"ok": True})


@app.route("/api/export")
def api_export():
    labeler = request.args.get("labeler", "anon")
    labels = annot_db.list_labels_for_labeler(labeler)
    items = [label_to_legacy_completed(lab) for lab in labels]
    return jsonify({"labeler": labeler, "count": len(items), "items": items})


@app.route("/api/tags")
def api_tags():
    return jsonify({"tags": annot_db.list_sample_tags()})


# ============================================================
# 3. 启动
# ============================================================

if __name__ == "__main__":
    # 检查 DB 是否有 conversations
    conv_count = len(annot_db.list_conversations())
    if conv_count == 0:
        print("⚠️  conversations 表为空。先跑一次:")
        print( "   python annotation_tool/migrate.py     # 已有文件迁入")
        print( "   或 python annotation_tool/pool.py     # 渲染时会自动写入")
        # 不阻断启动——队列会显示空，PM 试用工具时可以看到提示

    port = int(os.environ.get("PORT", 8765))
    print(f"\n🟢 标注工具就绪 (Stage 1: SQLite)")
    print(f"   打开浏览器: http://localhost:{port}")
    print(f"   DB:        {annot_db.DB_PATH}")
    print(f"   conversations: {conv_count}")
    print(f"   traces dir:  {TRACES_DIR}\n")
    app.run(host="127.0.0.1", port=port, debug=False)
