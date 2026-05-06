"""
L3 标注 — 一致性检验

跑双标 PM 之间的一致性：
  - task_completed: Cohen's κ
  - quality_score:  Spearman ρ
  - failure_modes:  Jaccard 平均

输入：labeling/completed/<labeler_id>/<conversation_id>.json
输出：labeling/_kappa_report.md

阈值（与 SCHEMA.yaml.consistency_check 对齐）：
  Cohen's κ ≥ 0.60
  Spearman   ≥ 0.65
"""

from __future__ import annotations

import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path

LABEL_DIR = Path(__file__).parent.parent
COMPLETED_DIR = LABEL_DIR / "completed"

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


# ============================================================
# 1. 加载所有标注
# ============================================================

def load_all() -> dict[str, list[tuple[str, dict]]]:
    """conversation_id -> [(labeler_id, doc), ...]"""
    out: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    for labeler_dir in sorted(COMPLETED_DIR.iterdir()):
        if not labeler_dir.is_dir():
            continue
        labeler_id = labeler_dir.name
        for path in labeler_dir.glob("*.json"):
            doc = json.loads(path.read_text(encoding="utf-8"))
            out[path.stem].append((labeler_id, doc))
    return out


# ============================================================
# 2. 统计辅助
# ============================================================

def cohen_kappa(a: list[str], b: list[str]) -> float | None:
    """Cohen's κ for categorical variables."""
    if not a or len(a) != len(b):
        return None
    cats = sorted(set(a) | set(b))
    n = len(a)
    po = sum(1 for x, y in zip(a, b) if x == y) / n
    pe = sum((a.count(c) / n) * (b.count(c) / n) for c in cats)
    if pe == 1:
        return 1.0 if po == 1 else 0.0
    return (po - pe) / (1 - pe)


def spearman(a: list[float], b: list[float]) -> float | None:
    """简易 Spearman 等级相关。"""
    if not a or len(a) != len(b):
        return None
    n = len(a)
    if n < 2:
        return None
    ra = _rank(a)
    rb = _rank(b)
    mean_a = sum(ra) / n
    mean_b = sum(rb) / n
    cov = sum((ra[i] - mean_a) * (rb[i] - mean_b) for i in range(n))
    var_a = sum((x - mean_a) ** 2 for x in ra)
    var_b = sum((x - mean_b) ** 2 for x in rb)
    if var_a == 0 or var_b == 0:
        return None
    return cov / math.sqrt(var_a * var_b)


def _rank(xs: list[float]) -> list[float]:
    pairs = sorted(enumerate(xs), key=lambda p: p[1])
    ranks = [0.0] * len(xs)
    for i, (idx, _v) in enumerate(pairs, 1):
        ranks[idx] = i
    return ranks


def jaccard(a: list[str], b: list[str]) -> float:
    sa, sb = set(a or []), set(b or [])
    if not sa and not sb:
        return 1.0
    return len(sa & sb) / max(1, len(sa | sb))


# ============================================================
# 3. 主流程
# ============================================================

def main():
    all_labels = load_all()
    if not all_labels:
        print(f"❌ {COMPLETED_DIR} 下无标注")
        return

    # 找双标对（同一 conversation 有 ≥ 2 个 labeler）
    pairs = {cid: docs for cid, docs in all_labels.items() if len(docs) >= 2}
    if not pairs:
        print("❌ 无双标对（每条 conversation 至少需要 2 个 labeler）")
        return

    print(f"\n>>> 总标注 conversation 数: {len(all_labels)}")
    print(f">>> 双标对数: {len(pairs)}")

    # 收集 pairwise 数据
    pair_completed_a: list[str] = []
    pair_completed_b: list[str] = []
    pair_quality_a: list[float] = []
    pair_quality_b: list[float] = []
    jaccards: list[float] = []
    pair_intent_a: list[str] = []
    pair_intent_b: list[str] = []

    for cid, docs in pairs.items():
        # 取前 2 个 labeler 比对
        (la, doc_a), (lb, doc_b) = docs[0], docs[1]
        ja = doc_a["human_judgment"]
        jb = doc_b["human_judgment"]
        if ja.get("task_completed") and jb.get("task_completed"):
            pair_completed_a.append(ja["task_completed"])
            pair_completed_b.append(jb["task_completed"])
        if ja.get("quality_score") is not None and jb.get("quality_score") is not None:
            pair_quality_a.append(float(ja["quality_score"]))
            pair_quality_b.append(float(jb["quality_score"]))
        jaccards.append(jaccard(ja.get("failure_modes") or [],
                                  jb.get("failure_modes") or []))
        ta = doc_a.get("task_taxonomy", {}).get("primary_intent")
        tb = doc_b.get("task_taxonomy", {}).get("primary_intent")
        if ta and tb:
            pair_intent_a.append(ta)
            pair_intent_b.append(tb)

    # 算指标
    kappa_complete = cohen_kappa(pair_completed_a, pair_completed_b)
    kappa_intent = cohen_kappa(pair_intent_a, pair_intent_b)
    rho_quality = spearman(pair_quality_a, pair_quality_b)
    j_avg = statistics.mean(jaccards) if jaccards else None

    print("\n" + "=" * 70)
    print("  双标一致性结果")
    print("=" * 70)
    print(f"  task_completed Cohen's κ:      {_fmt(kappa_complete):<10}  阈值 ≥ 0.60")
    print(f"  primary_intent Cohen's κ:      {_fmt(kappa_intent):<10}  阈值 ≥ 0.60")
    print(f"  quality_score Spearman ρ:      {_fmt(rho_quality):<10}  阈值 ≥ 0.65")
    print(f"  failure_modes Jaccard avg:     {_fmt(j_avg):<10}")
    print()

    issues = []
    if kappa_complete is not None and kappa_complete < 0.60:
        issues.append(f"task_completed κ={kappa_complete:.2f} 低于 0.60")
    if kappa_intent is not None and kappa_intent < 0.60:
        issues.append(f"primary_intent κ={kappa_intent:.2f} 低于 0.60")
    if rho_quality is not None and rho_quality < 0.65:
        issues.append(f"quality_score ρ={rho_quality:.2f} 低于 0.65")

    # 写报告
    report = LABEL_DIR / "_kappa_report.md"
    report.write_text(f"""# L3 标注 — 一致性报告

> 生成自 `compute_kappa.py`，对 `completed/` 下的双标对计算指标

## 概览

- 总标注 conversation 数: {len(all_labels)}
- 双标对数: {len(pairs)}

## 一致性指标

| 维度 | 指标 | 数值 | 阈值 | 通过 |
|---|---|---|---|---|
| task_completed | Cohen's κ | {_fmt(kappa_complete)} | ≥ 0.60 | {_pass(kappa_complete, 0.60)} |
| primary_intent | Cohen's κ | {_fmt(kappa_intent)} | ≥ 0.60 | {_pass(kappa_intent, 0.60)} |
| quality_score | Spearman ρ | {_fmt(rho_quality)} | ≥ 0.65 | {_pass(rho_quality, 0.65)} |
| failure_modes | Jaccard avg | {_fmt(j_avg)} | — | — |

## 解读

{('- 全部通过 — 这批标注可作为 LLM-Judge 校准 gold' if not issues else chr(10).join('- ⚠️ ' + s for s in issues))}

## 下一步

- 不达标 → 召集双标 PM 复盘 disagree case，细化 schema 定义后重训
- 达标 → 进入 LLM-Judge 校准阶段（待 API key 接入）
""", encoding="utf-8")
    print(f"  报告已写入: {report}")


def _fmt(x):
    return f"{x:.3f}" if isinstance(x, (int, float)) else "n/a"


def _pass(x, threshold):
    if x is None:
        return "n/a"
    return "✅" if x >= threshold else "❌"


if __name__ == "__main__":
    main()
