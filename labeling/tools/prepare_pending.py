"""
L3 标注 — 抽 100 条 conversation 到 labeling/pending/

抽样策略：
  - 5 场景 × 每场景 20 条 = 100 条（首批）
  - 必须包含 ≥ 20% abandoned 样本（解决 03 §7.8 信号缺失）
  - 必须分散到不同 model（claude / qwen / deepseek 各占一定比例）
  - 必须分散到不同 difficulty（easy / medium / hard，按 num_turns / 工具数粗估）
  - 可复现：MD5 排序 + 固定盐

输出：
  labeling/pending/<scenario>/<conversation_id>.json
  labeling/pending/_index.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent.parent.parent
LABEL_DIR = Path(__file__).parent.parent
PENDING_DIR = LABEL_DIR / "pending"
PENDING_DIR.mkdir(exist_ok=True)

sys.path.insert(0, str(ROOT / "adb_tools"))
sys.path.insert(0, str(ROOT / "evals"))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import re  # noqa: E402

from adb_tool import query as adb_query  # noqa: E402
from label_and_profile import (  # noqa: E402
    extract_tool_names, label_O, label_O_primary, label_M, label_S,
)


# Query 是否引用画布的判定 — 用于区分 image-edit/create + video-edit/create + Query/Discuss
_CANVAS_REF_WORDS = [
    # 直接指代
    "这张图", "这个图", "这张", "原图", "上图", "画布", "canvas",
    "这个节点", "这张照片", "这张图片", "图中", "画面中", "图里",
    "上面这", "刚才那", "上一", "之前的", "把它", "那张",
    # 修订动词（强信号：意味着基于已有产物再加工）
    "保持", "不变", "参考", "去掉", "改成", "调整", "修改", "重新生成",
    "替换", "再加", "去掉", "保留", "微调",
]


def _query_has_canvas_ref(q: str) -> bool:
    """检测 query 是否引用画布元素（区分 edit/create + Query/Discuss 的关键判据）。"""
    if not q:
        return False
    # 强信号：占位符 / 显式 node ID
    if re.search(r"\{\{\s*node_id\s*:[^}]+\}\}", q):
        return True
    if re.search(r"(?:image|video|character|scene|audio)-[0-9a-f-]{6,}", q, re.I):
        return True
    # 弱信号：中文指代词 / 修订动词
    return any(w in q for w in _CANVAS_REF_WORDS)


def _queries_have_canvas_ref(queries) -> bool:
    """对话里任意一轮 query 引用画布即为 True。"""
    if not queries:
        return False
    if isinstance(queries, str):
        queries = [queries]
    return any(_query_has_canvas_ref(q) for q in queries)


# ============================================================
# 1. 拉一批 conversation（注意：必须含 abandoned）
# ============================================================

def fetch_conversations(
    days=None,
    start_date=None,
    end_date=None,
    models=None,
    limit: int = 8000,
) -> list[dict]:
    """
    拉一批 run 按 conversation 聚合。

    时间范围（三种用法，三选一；都不传则默认最近 30 天）:
      - days=7                                   等价 "最近 7 天"
      - start_date='2026-05-01'                  从这天到今天
      - start_date='2026-05-01', end_date='2026-05-07'   闭区间

    其他过滤:
      - models=['claude','qwen']                 只要某些模型族（substring 匹配）
    """
    # —— 时间范围条件 ——
    where_time = []
    if start_date:
        where_time.append(f"DATE(r.created_at) >= '{start_date}'")
    if end_date:
        where_time.append(f"DATE(r.created_at) <= '{end_date}'")
    if not where_time:
        n = days if days is not None else 30
        where_time.append(f"DATE(r.created_at) >= DATE_SUB(CURDATE(), INTERVAL {n} DAY)")
    time_clause = " AND ".join(where_time)

    # —— 模型过滤 ——
    model_clause = ""
    if models:
        ors = " OR ".join(f"LOWER(r.model) LIKE '%{m.lower()}%'" for m in models)
        model_clause = f"AND ({ors})"

    print(f">>> 拉数据  时间: {time_clause}"
          + (f"  模型: {models}" if models else "")
          + f"  limit: {limit}")

    sql = f"""
        WITH base AS (
            SELECT
                r.id                                AS run_id,
                r.conversation_id,
                r.canvas_id,
                r.user_id,
                r.org_id,
                r.created_at,
                r.conversation_run_seq,
                r.query,
                r.status,
                r.model,
                ar.duration_ms,
                ar.total_cost_usd,
                ar.num_turns,
                ar.total_tool_calls,
                ar.is_error,
                l.turns,
                l.user_content_blocks
            FROM saas.agent_worker_runs r
            LEFT JOIN saas.agent_runs        ar ON ar.run_id = r.id
            LEFT JOIN saas.agent_llm_call_logs l ON l.run_id = r.id
            WHERE r.deleted_at IS NULL
              AND r.canvas_id NOT LIKE '%smoke%'
              AND r.query IS NOT NULL AND r.query != ''
              AND r.status IN ('succeeded', 'abandoned', 'failed')
              AND {time_clause}
              {model_clause}
        )
        SELECT * FROM base
        ORDER BY conversation_id, conversation_run_seq
        LIMIT {limit}
    """
    rows = adb_query(sql, max_rows=limit)
    print(f"    pulled {len(rows)} runs")
    return rows


# ============================================================
# 2. 按 conversation 聚合 + 自动标注
# ============================================================

def aggregate_conversations(rows: list[dict]) -> list[dict]:
    """按 conversation_id 聚合，每个 conversation 给一份元数据 + 自动场景识别。"""
    by_conv: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_conv[r["conversation_id"]].append(r)

    convs = []
    for conv_id, runs in by_conv.items():
        runs = sorted(runs, key=lambda x: x.get("conversation_run_seq") or 0)
        if not runs:
            continue
        first_run = runs[0]
        last_run = runs[-1]

        # 收集所有 turns 工具名
        all_tools = []
        for r in runs:
            all_tools.extend(extract_tool_names(r.get("turns")))

        O_seq = label_O(all_tools)
        O = label_O_primary(O_seq)
        first_query = str(first_run.get("query") or "")
        if O == "Query" and not all_tools and not _query_has_canvas_ref(first_query):
            O = "Discuss"
        M = label_M(all_tools)
        S = label_S(first_run.get("user_content_blocks"), first_query)

        # 所有轮 query 是否引用画布（区分 edit vs create 的关键信号）
        all_queries_text = [str(r.get("query") or "") for r in runs]
        has_canvas_ref = _queries_have_canvas_ref(all_queries_text)

        # 场景 alias（与 fixtures/export_fixtures 一致）
        scenario = _classify_scenario(O, M, S, has_canvas_ref=has_canvas_ref)

        # 模型族（取这条对话用得最多的 model）
        model_cnt = Counter(r.get("model") for r in runs)
        primary_model_full = model_cnt.most_common(1)[0][0] or "unknown"
        primary_model = _family_of(primary_model_full)

        # 整体状态
        statuses = [r["status"] for r in runs]
        has_abandoned = "abandoned" in statuses
        has_failed = "failed" in statuses

        # 难度粗估
        total_runs = len(runs)
        total_tools = sum(int(r.get("total_tool_calls") or 0) for r in runs)
        if total_runs <= 1 and total_tools <= 2:
            difficulty_hint = "easy"
        elif total_runs <= 4 and total_tools <= 10:
            difficulty_hint = "medium"
        else:
            difficulty_hint = "hard"

        total_duration_ms = sum(int(r.get("duration_ms") or 0) for r in runs)
        total_cost = sum(float(r.get("total_cost_usd") or 0) for r in runs)

        convs.append({
            "conversation_id":  conv_id,
            "run_ids":          [r["run_id"] for r in runs],
            "user_id":          first_run.get("user_id"),
            "org_id":           first_run.get("org_id"),
            "canvas_id":        first_run.get("canvas_id"),
            "primary_model":    primary_model,
            "primary_model_full": primary_model_full,
            "scenario_hint":    scenario,
            "_O":               O,
            "_S":               S,
            "_M":               M,
            "has_abandoned":    has_abandoned,
            "has_failed":       has_failed,
            "difficulty_hint":  difficulty_hint,
            "conversation_window": {
                "first_query_at":   str(first_run["created_at"]),
                "last_query_at":    str(last_run["created_at"]),
                "total_runs":       total_runs,
                "total_user_turns": total_runs,
                "total_tool_calls": total_tools,
                "total_duration_s": round(total_duration_ms / 1000, 1),
                "total_cost_usd":   round(total_cost, 4),
            },
            "queries":          [(r.get("query") or "")[:300] for r in runs],
            "all_tools":        all_tools,
            "statuses":         statuses,
        })
    return convs


def _classify_scenario(O: str, M: str, S: str, has_canvas_ref: bool = False) -> str:
    """
    场景分类规则 (v2 — 2026-05 修订)

    旧规则: 用 S（canvas 是否已有产物）区分 edit vs create —— 误标率 26%
    新规则: 用 has_canvas_ref（用户 query 是否引用画布）区分 edit vs create

    理由: 画布上有产物 ≠ 用户在改它（用户可能在画布有 5 张图的情况下要新生成
    一张完全无关的图）。判定意图必须看 query，而不是看画布状态。
    """
    if (O, M) == ("Derive", "生图"):
        return "image-edit" if has_canvas_ref else "image-create"
    if (O, M) == ("Derive", "生视频"):
        return "video-edit" if has_canvas_ref else "video-create"
    if (O, M) == ("Discuss", "纯文本"):
        return "text-discuss"
    if (O, M) == ("Query", "纯文本"):
        return "text-query"
    return "other"


def _family_of(model: str | None) -> str:
    if not model:
        return "unknown"
    m = model.lower()
    if "claude" in m or "anthropic" in m:
        return "claude"
    if "qwen" in m:
        return "qwen"
    if "deepseek" in m or "ds-v" in m:
        return "deepseek"
    return "other"


# ============================================================
# 3. 分层抽样
# ============================================================

ALL_SCENARIOS = ["text-discuss", "text-query",
                 "image-create", "image-edit",
                 "video-create", "video-edit"]


def stratified_sample(convs: list[dict], per_scenario: int,
                       abandoned_min_ratio: float = 0.20,
                       scenarios: list = None) -> list[dict]:
    """
    按场景分层抽样，每场景至少 abandoned_min_ratio 的样本来自 abandoned。
    """
    target_scenarios = scenarios or ALL_SCENARIOS
    out = []
    for scenario in target_scenarios:
        sub = [c for c in convs if c["scenario_hint"] == scenario]
        if not sub:
            print(f"  ⚠️ 场景 {scenario} 无数据")
            continue
        sub_aban = [c for c in sub if c["has_abandoned"]]
        sub_norm = [c for c in sub if not c["has_abandoned"]]

        # 排序（伪随机但可复现）
        import hashlib

        def _seed(c):
            return hashlib.md5(
                (c["conversation_id"] + "label-2026-05-05").encode()
            ).hexdigest()

        sub_aban.sort(key=_seed)
        sub_norm.sort(key=_seed)

        # 进一步按 model 分层
        target_aban = max(1, int(per_scenario * abandoned_min_ratio))
        target_norm = per_scenario - target_aban

        picked_aban = _stratify_by_model(sub_aban, target_aban)
        picked_norm = _stratify_by_model(sub_norm, target_norm)
        picked = picked_aban + picked_norm

        # 不够 abandoned 时用 normal 补
        if len(picked) < per_scenario:
            need = per_scenario - len(picked)
            extra = [c for c in sub_norm if c not in picked][:need]
            picked.extend(extra)

        print(
            f"  {scenario:<14}: abandoned {len(picked_aban)}/{target_aban}, "
            f"normal {len(picked_norm)}/{target_norm}, total {len(picked)}"
        )
        out.extend(picked[:per_scenario])
    return out


def _stratify_by_model(items: list[dict], target_n: int) -> list[dict]:
    """在剩下的样本里按模型族均衡选。"""
    if not items:
        return []
    by_model = defaultdict(list)
    for c in items:
        by_model[c["primary_model"]].append(c)

    families = sorted(by_model.keys())
    if not families:
        return items[:target_n]

    per_fam = max(1, target_n // len(families))
    picked = []
    for fam in families:
        picked.extend(by_model[fam][:per_fam])
    if len(picked) < target_n:
        leftover = [c for c in items if c not in picked]
        picked.extend(leftover[: target_n - len(picked)])
    return picked[:target_n]


# ============================================================
# 4. 落盘
# ============================================================

def write_pending(picked: list[dict]) -> dict:
    print(f">>> 写 pending 文件...")
    index: dict = {
        "version":  "0.1",
        "created_at": datetime.utcnow().isoformat() + "Z",
        "total":    0,
        "by_scenario": defaultdict(list),
        "by_model":    Counter(),
        "by_status_mix": Counter(),
    }
    for c in picked:
        scenario = c["scenario_hint"]
        sc_dir = PENDING_DIR / scenario
        sc_dir.mkdir(exist_ok=True)
        out_path = sc_dir / f"{c['conversation_id']}.json"

        # pending 文件 = 标注模板（auto_filled 字段已填，待标字段留空）
        pending_doc = {
            "schema_version": "0.1",

            # ── 自动带入字段 ──
            "auto_filled": {
                "conversation_id": c["conversation_id"],
                "run_ids":         c["run_ids"],
                "user_id":         c["user_id"],
                "org_id":          c["org_id"],
                "canvas_id":       c["canvas_id"],
                "primary_model":   c["primary_model"],
                "primary_model_full": c["primary_model_full"],
                "scenario_hint":   scenario,
                "conversation_window": c["conversation_window"],
                "_OSM": {"O": c["_O"], "S": c["_S"], "M": c["_M"]},
            },

            # ── 给标注人参考的对话摘要 ──
            "context_for_labeler": {
                "first_query":          c["queries"][0] if c["queries"] else "",
                "all_queries":          c["queries"],
                "all_tools_called":     c["all_tools"][:50],
                "statuses_per_run":     c["statuses"],
                "has_abandoned":        c["has_abandoned"],
                "has_failed":           c["has_failed"],
                "difficulty_hint":      c["difficulty_hint"],
            },

            # ── 待填字段（label_cli.py 会引导 PM 填） ──
            "task_taxonomy":  {"primary_intent": None, "difficulty": None,
                               "intent_clarity": None},
            "gold_outcome":   {"must_call_tools": None, "must_not_call": None,
                               "expected_artifacts": None},
            "human_judgment": {"task_completed": None, "quality_score": None,
                               "user_satisfaction_signal": None,
                               "failure_modes": [],
                               "most_critical_observation": None},

            "labeler_meta":   {"labeler_id": None, "labeled_at": None,
                               "time_spent_seconds": None,
                               "is_double_label": False,
                               "agreed_with_first_label": None},
        }

        out_path.write_text(json.dumps(pending_doc, ensure_ascii=False, indent=2),
                             encoding="utf-8")
        index["total"] += 1
        index["by_scenario"][scenario].append(c["conversation_id"])
        index["by_model"][c["primary_model"]] += 1
        status_key = "abandoned" if c["has_abandoned"] else (
            "failed" if c["has_failed"] else "succeeded"
        )
        index["by_status_mix"][status_key] += 1

    # 序列化 defaultdict / Counter
    index["by_scenario"] = dict(index["by_scenario"])
    index["by_model"]    = dict(index["by_model"])
    index["by_status_mix"] = dict(index["by_status_mix"])

    (PENDING_DIR / "_index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return index


# ============================================================
# 5. 主流程
# ============================================================

def main():
    p = argparse.ArgumentParser(
        description="抽样 pending conversation 池",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  # 默认: 最近 30 天，每场景 20 条
  python labeling/tools/prepare_pending.py

  # 只抽 5 月 1 日 ~ 5 月 7 日的样本
  python labeling/tools/prepare_pending.py --start-date 2026-05-01 --end-date 2026-05-07

  # 只抽最近 7 天
  python labeling/tools/prepare_pending.py --days 7

  # 只要 image-edit 和 video-edit
  python labeling/tools/prepare_pending.py --scenarios image-edit,video-edit --per-scenario 50

  # 只要 claude 模型
  python labeling/tools/prepare_pending.py --models claude
""",
    )
    # 时间范围
    p.add_argument("--days", type=int, default=None,
                   help="最近 N 天（默认 30；和 --start-date 互斥）")
    p.add_argument("--start-date", type=str, default=None,
                   help="开始日期 YYYY-MM-DD")
    p.add_argument("--end-date", type=str, default=None,
                   help="结束日期 YYYY-MM-DD（默认今天）")
    # 抽样配额
    p.add_argument("--per-scenario", type=int, default=20,
                   help="每场景目标条数（默认 20）")
    p.add_argument("--abandoned-ratio", type=float, default=0.20,
                   help="每场景 abandoned 最低占比")
    # 过滤
    p.add_argument("--scenarios", type=str, default=None,
                   help="只要某些场景，逗号分隔。可选: " + ",".join(ALL_SCENARIOS))
    p.add_argument("--models", type=str, default=None,
                   help="只要某些模型族，逗号分隔。如 claude,qwen,deepseek")
    # 其他
    p.add_argument("--limit", type=int, default=10000,
                   help="ADB 拉取最大行数（按 run 计）")
    p.add_argument("--from-jsonl", type=str, default=None,
                   help="离线模式：从已落盘 JSONL 读 raw runs")
    p.add_argument("--dump-raw", action="store_true",
                   help="把原始 ADB 结果落到 pending/_raw_runs.jsonl")
    args = p.parse_args()

    # 参数校验
    if args.days is not None and args.start_date:
        p.error("--days 和 --start-date 不能同时用")
    scenarios = [s.strip() for s in args.scenarios.split(",")] if args.scenarios else None
    if scenarios:
        bad = [s for s in scenarios if s not in ALL_SCENARIOS]
        if bad:
            p.error(f"未知场景: {bad}，可选: {ALL_SCENARIOS}")
    models = [m.strip() for m in args.models.split(",")] if args.models else None

    if args.from_jsonl:
        rows = [json.loads(line) for line in Path(args.from_jsonl).open(encoding="utf-8")]
        print(f">>> 从 {args.from_jsonl} 加载 {len(rows)} runs")
    else:
        rows = fetch_conversations(
            days=args.days,
            start_date=args.start_date,
            end_date=args.end_date,
            models=models,
            limit=args.limit,
        )
        if args.dump_raw:
            dump_p = PENDING_DIR / "_raw_runs.jsonl"
            with dump_p.open("w", encoding="utf-8") as f:
                for r in rows:
                    f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
            print(f"    dumped raw to {dump_p}")

    print(">>> 按 conversation 聚合 + 自动标注...")
    convs = aggregate_conversations(rows)
    print(f"    {len(convs)} conversations")

    print(">>> 分层抽样...")
    picked = stratified_sample(convs, args.per_scenario, args.abandoned_ratio,
                                scenarios=scenarios)
    print(f"    选出 {len(picked)} 条")

    index = write_pending(picked)

    print("\n" + "="*70)
    print(f"[DONE] pending 池写完")
    print(f"  总条数:    {index['total']}")
    print(f"  按场景:    {index['by_scenario'].keys()} ...")
    for s, ids in index["by_scenario"].items():
        print(f"    {s:<15} {len(ids)}")
    print(f"  按模型族:  {dict(index['by_model'])}")
    print(f"  按状态:    {dict(index['by_status_mix'])}")
    print(f"  Index:     {PENDING_DIR / '_index.json'}")
    print(f"\n  下一步: python labeling/tools/label_cli.py --labeler-id <你的ID>")
    print("="*70)


if __name__ == "__main__":
    main()
