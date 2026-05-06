"""
L3 标注 — CLI 极简标注界面

设计目标：每条 conversation 90s 内填完。
完整 schema 见 labeling/SCHEMA.yaml。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

LABEL_DIR = Path(__file__).parent.parent
PENDING_DIR = LABEL_DIR / "pending"
COMPLETED_DIR = LABEL_DIR / "completed"

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


# ============================================================
# 1. enum 选项（与 SCHEMA.yaml 对齐）
# ============================================================

PRIMARY_INTENT_OPTIONS = [
    ("1", "new_image_creation",      "新图生成"),
    ("2", "image_revision",          "改图"),
    ("3", "new_video_creation",      "新视频"),
    ("4", "video_revision",          "改视频"),
    ("5", "storyboard_planning",     "分镜规划"),
    ("6", "text_discussion",         "纯讨论 / 头脑风暴"),
    ("7", "data_query",              "查询/分析"),
    ("8", "asset_preparation",       "上传 / 整理素材"),
    ("9", "workflow_orchestration",  "多步骤组合"),
    ("0", "other",                   "其它（必须写 comment）"),
]

DIFFICULTY_OPTIONS = [
    ("1", "easy",   "单一明确诉求"),
    ("2", "medium", "多步骤但表述清晰"),
    ("3", "hard",   "强上下文/模糊/多模态"),
]

INTENT_CLARITY_OPTIONS = [
    ("1", "clear",     "用户表述明确"),
    ("2", "ambiguous", "用户表述含糊"),
    ("3", "changing",  "用户中途换主意"),
]

TASK_COMPLETED_OPTIONS = [
    ("1", "true_complete",     "✓ 完整满足"),
    ("2", "partial",           "△ 部分达成"),
    ("3", "false_failed",      "✗ 失败"),
    ("4", "unable_to_judge",   "? 判不了"),
]

USER_SAT_OPTIONS = [
    ("1", "positive",   "用户正向反馈 / 继续推进"),
    ("2", "neutral",    "中性 / 中途修订"),
    ("3", "negative",   "用户表达不满"),
    ("4", "abandoned",  "用户走了"),
    ("5", "no_signal",  "无下一轮"),
]

FAILURE_MODES_OPTIONS = [
    ("a", "wrong_tool_choice",   "选错工具"),
    ("b", "tool_loop",           "工具死循环"),
    ("c", "tool_pollution",      "调了不该有的通用工具"),
    ("d", "missing_context_ref", "未引用 canvas"),
    ("e", "wrong_output_modality", "模态错（该出图却出文字）"),
    ("f", "hallucination",       "编造画布元素"),
    ("g", "too_slow",            "用户明显在等"),
    ("h", "over_clarify",        "反问太多"),
    ("i", "over_generation",     "生太多候选"),
    ("j", "prompt_drift",        "回复偏离原 query"),
    ("k", "safety_refusal",      "安全拒绝"),
    ("z", "other",               "其它"),
]


# ============================================================
# 2. 输入助手（统一 prompt）
# ============================================================

def select_one(prompt: str, options: list[tuple[str, str, str]],
                allow_skip: bool = False) -> str | None:
    print(f"\n  {prompt}")
    for k, _v, label in options:
        print(f"    [{k}] {label}")
    if allow_skip:
        print(f"    [s] 跳过")
    while True:
        ans = input("  > ").strip().lower()
        if allow_skip and ans == "s":
            return None
        for k, v, _label in options:
            if ans == k:
                return v
        print("  ⚠️ 无效输入，再试")


def select_multi(prompt: str, options: list[tuple[str, str, str]]) -> list[str]:
    print(f"\n  {prompt}（多选，字母连写如 'abc'，无则回车）")
    for k, _v, label in options:
        print(f"    [{k}] {label}")
    ans = input("  > ").strip().lower()
    chosen = []
    for k, v, _label in options:
        if k in ans:
            chosen.append(v)
    return chosen


def input_int(prompt: str, lo: int, hi: int) -> int:
    while True:
        try:
            v = int(input(f"  {prompt} [{lo}-{hi}]: ").strip())
            if lo <= v <= hi:
                return v
        except ValueError:
            pass
        print("  ⚠️ 无效输入")


def input_text(prompt: str, max_len: int = 200) -> str:
    while True:
        s = input(f"  {prompt}: ").strip()
        if s:
            return s[:max_len]
        print("  ⚠️ 不能为空")


# ============================================================
# 3. 渲染 conversation 摘要
# ============================================================

def render_conversation(doc: dict) -> None:
    af = doc["auto_filled"]
    cw = af["conversation_window"]
    ctx = doc["context_for_labeler"]

    print()
    print("=" * 90)
    print(f"  conversation_id: {af['conversation_id']}  |  scenario: {af['scenario_hint']}  |  model: {af['primary_model_full']}")
    print(f"  user/org/canvas: {af['user_id']} / {af['org_id']} / {af['canvas_id']}")
    print(f"  时间:   {cw['first_query_at']}  →  {cw['last_query_at']}")
    print(f"  规模:   runs={cw['total_runs']}  tools={cw['total_tool_calls']}  "
          f"dur={cw['total_duration_s']:.1f}s  cost=${cw['total_cost_usd']}")
    print(f"  状态:   abandoned={ctx['has_abandoned']}  failed={ctx['has_failed']}  "
          f"难度提示={ctx['difficulty_hint']}")
    print()
    print("  ── 用户每轮 query ──")
    for i, q in enumerate(ctx["all_queries"], 1):
        s = ctx["statuses_per_run"][i-1] if i-1 < len(ctx["statuses_per_run"]) else "?"
        print(f"  [{i}/{len(ctx['all_queries'])}] [{s}] {q}")
    print()
    print(f"  ── 调用过的工具（前 30 个） ──")
    print(f"  {ctx['all_tools_called'][:30]}")
    print("=" * 90)


# ============================================================
# 4. 单条标注流程
# ============================================================

def label_one(pending_path: Path, labeler_id: str, is_double: bool = False) -> dict:
    doc: dict[str, Any] = json.loads(pending_path.read_text(encoding="utf-8"))
    render_conversation(doc)

    t0 = time.time()

    # 任务画像
    print("\n【任务画像】")
    doc["task_taxonomy"]["primary_intent"] = select_one(
        "主要意图", PRIMARY_INTENT_OPTIONS,
    )
    doc["task_taxonomy"]["difficulty"] = select_one("难度", DIFFICULTY_OPTIONS)
    doc["task_taxonomy"]["intent_clarity"] = select_one(
        "用户表述清晰度", INTENT_CLARITY_OPTIONS,
    )

    # 黄金标准（可选）
    print("\n【黄金标准 — 可全部跳过】")
    if input("  要标 must_call_tools 吗 [y/N]: ").strip().lower() == "y":
        s = input("  逗号分隔（如 read_canvas_nodes,gen_image）: ").strip()
        doc["gold_outcome"]["must_call_tools"] = [x.strip() for x in s.split(",") if x.strip()]
    if input("  要标 must_not_call 吗 [y/N]: ").strip().lower() == "y":
        s = input("  逗号分隔: ").strip()
        doc["gold_outcome"]["must_not_call"] = [x.strip() for x in s.split(",") if x.strip()]
    if input("  要标 expected_artifacts 吗 [y/N]: ").strip().lower() == "y":
        s = input("  逗号分隔（如 1 image node, 1 text reply）: ").strip()
        doc["gold_outcome"]["expected_artifacts"] = [x.strip() for x in s.split(",") if x.strip()]

    # 人评结论
    print("\n【人评结论 — 必填】")
    doc["human_judgment"]["task_completed"] = select_one(
        "任务完成度", TASK_COMPLETED_OPTIONS,
    )
    doc["human_judgment"]["quality_score"] = input_int("整体质量评分", 1, 5)
    doc["human_judgment"]["user_satisfaction_signal"] = select_one(
        "用户满意度信号", USER_SAT_OPTIONS,
    )
    doc["human_judgment"]["failure_modes"] = select_multi(
        "失败模式", FAILURE_MODES_OPTIONS,
    )
    doc["human_judgment"]["most_critical_observation"] = input_text(
        "用一句话总结最关键的观察",
    )

    # 元数据
    doc["labeler_meta"] = {
        "labeler_id":               labeler_id,
        "labeled_at":               datetime.utcnow().isoformat() + "Z",
        "time_spent_seconds":       int(time.time() - t0),
        "is_double_label":          is_double,
        "agreed_with_first_label":  None,
    }

    return doc


# ============================================================
# 5. 主流程
# ============================================================

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--labeler-id", required=True,
                   help="标注人匿名 ID（如 pm_alice）")
    p.add_argument("--scenario", default=None,
                   help="只标某个场景；不指定则全部场景按顺序")
    p.add_argument("--limit", type=int, default=None,
                   help="本次最多标多少条")
    p.add_argument("--double-label", action="store_true",
                   help="进入复审模式（标已标过的样本，做一致性检验）")
    args = p.parse_args()

    out_dir = COMPLETED_DIR / args.labeler_id
    out_dir.mkdir(parents=True, exist_ok=True)

    # 找待标条目
    if args.scenario:
        pending_paths = sorted((PENDING_DIR / args.scenario).glob("*.json"))
    else:
        pending_paths = sorted(PENDING_DIR.glob("*/*.json"))
    if not pending_paths:
        print("❌ 没有 pending，先跑：python labeling/tools/prepare_pending.py")
        return

    # 跳过本人已标的（除非是 double label）
    if not args.double_label:
        already = {p.stem for p in out_dir.glob("*.json")}
        pending_paths = [p for p in pending_paths if p.stem not in already]
        print(f"  本人已标 {len(already)} 条，剩余 {len(pending_paths)} 条待标")

    if args.limit:
        pending_paths = pending_paths[: args.limit]

    if not pending_paths:
        print("✅ 没有可标的条目")
        return

    print(f"\n>>> 标注会话开始：labeler={args.labeler_id}, 待标 {len(pending_paths)} 条")
    print("    每条预计 90 秒。Ctrl-C 随时退出，已标的会保留。\n")

    completed = 0
    for i, path in enumerate(pending_paths, 1):
        print(f"\n========== [{i}/{len(pending_paths)}] {path.parent.name}/{path.stem} ==========")
        try:
            doc = label_one(path, args.labeler_id, is_double=args.double_label)
        except (KeyboardInterrupt, EOFError):
            print("\n  退出（已标的会保留）")
            break

        out_path = out_dir / f"{path.stem}.json"
        out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2),
                             encoding="utf-8")
        completed += 1
        print(f"  ✓ 写入 {out_path}（用时 {doc['labeler_meta']['time_spent_seconds']}s）")

    print(f"\n>>> 本次完成 {completed} 条，全部落到 {out_dir}")


if __name__ == "__main__":
    main()
