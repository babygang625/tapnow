#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
method_llm.py — LLM 精判 borderline / 找不到家 候选 (pipeline 第 2 步)
====================================================================

用 Gemini 2.5 Flash Lite 给 query 做 multi-label 精判。

什么时候用:
  - embedding 给的 top1/top2 距离很近（borderline）
  - top_score 低（找不到家）
  - 想跟 embedding 互校

输入: data/classified_results.jsonl (pipeline.py 的产出)
输出: data/llm_judged.jsonl

凭证:
  reference_intent/tap-testing-env-*.json (gitignore)
  project=tapnow-global-growth-project, location=global

跑法:
  python reference_intent/method_llm.py                 # 默认只判 borderline
  python reference_intent/method_llm.py --all           # 全量判（贵）
  python reference_intent/method_llm.py --limit 100     # 限量测试
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

warnings.filterwarnings("ignore")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from taxonomy import INTENTS, INTENT_BY_CODE, ANCHOR_QUERIES

DATA_DIR = HERE / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

# ============================================================
# 1. 凭证 + Gemini Client
# ============================================================

# 找 tap-testing-env 凭证
_CRED_FILES = list(HERE.glob("tap-testing-env-*.json"))
if not _CRED_FILES:
    raise RuntimeError(
        "找不到 LLM 凭证 reference_intent/tap-testing-env-*.json\n"
        "需要 service account JSON 才能调 Gemini"
    )
CRED_PATH = _CRED_FILES[0]
os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(CRED_PATH.resolve())

PROJECT_ID = os.environ.get("LLM_PROJECT", "tapnow-global-growth-project")
LOCATION   = os.environ.get("LLM_LOCATION", "global")
MODEL      = os.environ.get("LLM_MODEL", "gemini-3.1-flash-lite")


def _client():
    from google import genai
    return genai.Client(vertexai=True, project=PROJECT_ID, location=LOCATION)


# ============================================================
# 2. Prompt 构造
# ============================================================

def build_intent_descriptions() -> str:
    """把 PM 的 11 类 intent 整理成 LLM 看的清单。"""
    lines = []
    for it in INTENTS:
        anchors = ANCHOR_QUERIES.get(it.code, [])
        example = anchors[0] if anchors else "(无 anchor)"
        lines.append(
            f"- **{it.code}** ({it.label_zh}): {it.definition}\n"
            f"  典型 query: {example}"
        )
    # 加 non_reference 选项
    lines.append(
        "- **non_reference**: 不属于 reference-dependent image task。"
        "纯文本讨论 / 查询画布信息 / 完全从零生图（无参考） / 视频任务等。"
    )
    return "\n".join(lines)


SYSTEM_PROMPT = """你是图像 AI 任务分类专家。给定一条用户 query，从下列分类中选择最准确的 1-3 个 intent (multi-label)。

## 11 个 intent 候选

{intent_list}

## 输出格式

严格输出 JSON（不要 markdown / 注释 / 任何解释文字）:

```json
{{
  "primary_intent": "<one of intent codes above>",
  "secondary_intents": ["<intent_code>", ...],
  "confidence": "high" | "medium" | "low",
  "reasoning": "<一句话, ≤ 50 字>"
}}
```

规则:
- primary_intent 必填，是最匹配的 1 个
- secondary_intents 可空 (`[]`)，若 query 同时强烈贴近多个意图就列出（最多 2 个）
- confidence: high (一眼就清楚) / medium (有推断成分) / low (query 模糊或信息不足)
- reasoning: 简短说明，重点说"为什么是这个 intent 而不是其他相邻类"
"""


def build_user_prompt(query: str, embedding_top3: list[tuple[str, float]] = None) -> str:
    parts = [f"User query:\n```\n{query[:600]}\n```"]
    if embedding_top3:
        parts.append("\nEmbedding 给出的参考 top-3（仅供参考，不是必须采纳）:")
        for code, score in embedding_top3:
            parts.append(f"- {code} (cosine={score:.3f})")
    return "\n".join(parts)


# ============================================================
# 3. 单条调用
# ============================================================

def classify_one(query: str, embedding_top3=None, model=MODEL) -> dict:
    """调一次 Gemini 给 query 分类。返回 parsed JSON dict。"""
    client = _client()
    sys_prompt = SYSTEM_PROMPT.format(intent_list=build_intent_descriptions())
    user_prompt = build_user_prompt(query, embedding_top3)

    from google.genai import types
    config = types.GenerateContentConfig(
        system_instruction=sys_prompt,
        response_mime_type="application/json",
        temperature=0.1,
    )

    for attempt in range(3):
        try:
            resp = client.models.generate_content(
                model=model,
                contents=user_prompt,
                config=config,
            )
            text = resp.text.strip()
            return json.loads(text)
        except json.JSONDecodeError as e:
            if attempt == 2:
                return {"error": f"json_decode_failed: {text[:200]}"}
            time.sleep(1)
        except Exception as e:
            if attempt == 2:
                return {"error": str(e)[:300]}
            time.sleep(2 * (attempt + 1))


# ============================================================
# 4. 批量并发调用
# ============================================================

def classify_batch(items: list[dict], max_workers: int = 8, model: str = MODEL) -> list[dict]:
    """并发调 LLM。每条 item 期望含 query + embedding 候选。"""
    out: list[dict | None] = [None] * len(items)

    def _process(i, item):
        q = item.get("first_query") or item.get("query")
        # 从 embedding 结果取 top-3
        emb_top3 = []
        if "all_scores" in item:
            sorted_s = sorted(item["all_scores"].items(), key=lambda x: -x[1])[:3]
            emb_top3 = [(c, float(s)) for c, s in sorted_s]
        elif "primary_intent" in item:
            emb_top3 = [(item["primary_intent"], item.get("primary_score", 0))]
            for c, s in (item.get("secondary_intents") or []):
                emb_top3.append((c, s))
        result = classify_one(q, emb_top3, model=model)
        return i, result

    with ThreadPoolExecutor(max_workers=max_workers) as exe:
        futures = {exe.submit(_process, i, it): i for i, it in enumerate(items)}
        done = 0
        for fut in as_completed(futures):
            i, result = fut.result()
            out[i] = result
            done += 1
            if done % 20 == 0:
                print(f"  llm: {done}/{len(items)}")
    return out


# ============================================================
# 5. 主流程: 读 pipeline 产出 → 选 borderline / 找不到家 → LLM 精判 → 落盘
# ============================================================

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default=str(DATA_DIR / "classified_results.jsonl"),
                    help="pipeline.py 的产出")
    ap.add_argument("--output", default=str(DATA_DIR / "llm_judged.jsonl"))
    ap.add_argument("--all", action="store_true",
                    help="全量判（贵）；默认只判 borderline + 找不到家")
    ap.add_argument("--limit", type=int, default=0, help="限量测试（0=不限）")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    inp = Path(args.input)
    if not inp.exists():
        print(f"❌ 输入不存在: {inp}\n   先跑 pipeline.py")
        sys.exit(1)

    items = [json.loads(l) for l in inp.open(encoding="utf-8")]
    print(f">>> 读到 {len(items)} 条 embedding 分类结果")

    # 默认筛: borderline 或 找不到家
    if args.all:
        candidates = items
    else:
        candidates = [
            it for it in items
            if it.get("is_multi_label") or it.get("conf_level") in ("low", "medium")
        ]
    if args.limit > 0:
        candidates = candidates[:args.limit]

    print(f">>> 待 LLM 精判: {len(candidates)} 条 (model={MODEL}, workers={args.workers})")
    print(f"    project={PROJECT_ID}, location={LOCATION}")

    t0 = time.time()
    judged = classify_batch(candidates, max_workers=args.workers)
    elapsed = time.time() - t0
    print(f"\n  耗时 {elapsed:.1f}s ({elapsed/max(len(candidates),1):.2f}s/条)")

    # 合并到原 result
    for src, llm_result in zip(candidates, judged):
        src["llm"] = llm_result

    # 落盘
    Path(args.output).write_text(
        "\n".join(json.dumps(it, ensure_ascii=False) for it in candidates),
        encoding="utf-8",
    )
    print(f"\n✓ 写出: {args.output}")

    # 统计
    from collections import Counter
    agreement = Counter()
    for it in candidates:
        emb_primary = it.get("primary_intent")
        llm_result = it.get("llm") or {}
        llm_primary = llm_result.get("primary_intent") if not llm_result.get("error") else None
        if llm_primary is None:
            agreement["llm_failed"] += 1
        elif llm_primary == emb_primary:
            agreement["agree"] += 1
        else:
            agreement[f"disagree"] += 1

    print(f"\n  Embedding vs LLM 一致性:")
    for k, v in agreement.most_common():
        print(f"    {k}: {v}")


if __name__ == "__main__":
    main()
