#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
method_embedding.py — Embedding 法主力（pipeline 第 1 步）
=============================================================

流程:
  1. 把 PM 提供的 100+14 条 anchor query 全部 embed
  2. 每个 intent 求 anchor 平均 → 得到 11 个 intent centroid + 1 个 non_reference centroid
  3. 把待打标的真实 query 也 embed
  4. 跟 12 个 centroid 算余弦相似度，最近的就是 top intent
  5. 如果 top1 - top2 距离差 < margin，标记为 borderline，转交 LLM 精判

支持 provider:
  - gemini (default):  gemini-embedding-001  (3072 dim, 走 Vertex AI)
                       config.json 在 reference_intent/ 下提供 service account 凭证
  - openai:            text-embedding-3-small (1536 dim, $0.02/1M tokens)
                       需 OPENAI_API_KEY

环境变量:
  EMBED_PROVIDER=gemini | openai   (默认 gemini)
  EMBED_MODEL=...                  (可覆盖 default model)

数据文件:
  reference_intent/data/embeddings_cache/<md5>.npy   单条 embedding 缓存（避免重复调 API）
  reference_intent/data/centroids_<provider>.json    centroid 数据持久化
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from taxonomy import (
    INTENTS, INTENT_BY_CODE,
    ANCHOR_QUERIES, NON_REFERENCE_ANCHOR_QUERIES,
)

DATA_DIR = HERE / "data"
CACHE_DIR = DATA_DIR / "embeddings_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)


# ============================================================
# 1. Embedding API（多 provider）
# ============================================================

def _cache_path(text: str, model: str) -> Path:
    key = hashlib.md5(f"{model}::{text}".encode("utf-8")).hexdigest()
    return CACHE_DIR / f"{key}.npy"


def _embed_openai(texts: list[str], model: str) -> list[np.ndarray]:
    """OpenAI batch embed (≤ 2048 per call)，遇错重试。"""
    from openai import OpenAI
    client = OpenAI()  # 自动读 OPENAI_API_KEY

    BATCH = 256
    results: list[np.ndarray | None] = [None] * len(texts)
    for start in range(0, len(texts), BATCH):
        batch = texts[start:start + BATCH]
        for attempt in range(3):
            try:
                resp = client.embeddings.create(input=batch, model=model)
                break
            except Exception as e:
                print(f"  ⚠️  OpenAI embed retry {attempt+1}/3: {e}")
                time.sleep(2 * (attempt + 1))
        else:
            raise RuntimeError("OpenAI embed failed after 3 retries")
        for j, item in enumerate(resp.data):
            results[start + j] = np.array(item.embedding, dtype=np.float32)
    return results


def _embed_gemini(texts: list[str], model: str) -> list[np.ndarray]:
    """Gemini batch embed via Vertex AI (用 reference_intent/config.json service account)。"""
    import json as _json
    from google import genai

    config_path = HERE / "config.json"
    if not config_path.exists():
        raise RuntimeError(
            f"config.json 缺失: {config_path}\n"
            "请把 Google Cloud service account JSON 放到 reference_intent/config.json"
        )
    config = _json.loads(config_path.read_text(encoding="utf-8"))
    os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(config_path.resolve())

    client = genai.Client(
        vertexai=True,
        project=config["project_id"],
        location=os.environ.get("VERTEX_LOCATION", "us-central1"),
    )

    # Vertex AI embed_content 单次最多 ~250 输入
    BATCH = 100  # 保守一点
    out = []
    for start in range(0, len(texts), BATCH):
        batch = texts[start:start + BATCH]
        for attempt in range(3):
            try:
                resp = client.models.embed_content(model=model, contents=batch)
                for e in resp.embeddings:
                    out.append(np.array(e.values, dtype=np.float32))
                break
            except Exception as e:
                print(f"  ⚠️  Gemini retry {attempt+1}/3: {e}")
                time.sleep(2 * (attempt + 1))
        else:
            raise RuntimeError("Gemini embed failed after 3 retries")
    return out


def embed_texts(texts: list[str], provider: str = None, model: str = None) -> np.ndarray:
    """统一接口（带磁盘缓存）。返回 [N, D] np array。"""
    provider = provider or os.environ.get("EMBED_PROVIDER", "gemini")
    if model is None:
        model = os.environ.get("EMBED_MODEL")
    if model is None:
        model = ("text-embedding-3-small" if provider == "openai"
                 else "gemini-embedding-001")

    # 看哪些命中 cache
    out: list[np.ndarray | None] = [None] * len(texts)
    miss_idx, miss_texts = [], []
    for i, t in enumerate(texts):
        p = _cache_path(t, model)
        if p.exists():
            out[i] = np.load(p)
        else:
            miss_idx.append(i)
            miss_texts.append(t)

    if miss_texts:
        if len(miss_texts) >= 5 or os.environ.get("EMBED_VERBOSE"):
            print(f"  embed: cache miss {len(miss_texts)}/{len(texts)} (provider={provider}, model={model})")
        if provider == "openai":
            embs = _embed_openai(miss_texts, model)
        elif provider == "gemini":
            embs = _embed_gemini(miss_texts, model)
        else:
            raise ValueError(f"unknown provider: {provider}")
        for j, e in enumerate(embs):
            i = miss_idx[j]
            out[i] = e
            np.save(_cache_path(miss_texts[j], model), e)

    return np.stack(out, axis=0)


# ============================================================
# 2. 构建 centroid
# ============================================================

def build_centroids(provider: str = None, model: str = None) -> dict[str, np.ndarray]:
    """每个 intent 的 anchor queries 求平均向量 → centroid。"""
    centroids = {}

    # 10 个真意图的 centroid
    all_anchors = []
    all_codes = []
    for code, queries in ANCHOR_QUERIES.items():
        if not queries:
            continue  # ambiguous_reference_task 没 anchor
        all_anchors.extend(queries)
        all_codes.extend([code] * len(queries))

    # non_reference centroid
    if NON_REFERENCE_ANCHOR_QUERIES:
        all_anchors.extend(NON_REFERENCE_ANCHOR_QUERIES)
        all_codes.extend(["non_reference"] * len(NON_REFERENCE_ANCHOR_QUERIES))

    print(f">>> 给 {len(all_anchors)} 条 anchor query embed...")
    embs = embed_texts(all_anchors, provider=provider, model=model)

    # 按 code group 求平均
    by_code: dict[str, list[np.ndarray]] = {}
    for code, emb in zip(all_codes, embs):
        by_code.setdefault(code, []).append(emb)
    for code, lst in by_code.items():
        centroids[code] = np.stack(lst, axis=0).mean(axis=0)
    print(f"    建好 {len(centroids)} 个 centroid: {list(centroids.keys())}")
    return centroids


def save_centroids(centroids: dict, provider: str):
    """持久化 centroid 数据，避免每次重新 embed anchor。"""
    p = DATA_DIR / f"centroids_{provider}.json"
    serializable = {k: v.tolist() for k, v in centroids.items()}
    p.write_text(json.dumps(serializable), encoding="utf-8")
    print(f"    centroid 已保存到 {p}")


def load_centroids(provider: str) -> dict[str, np.ndarray] | None:
    p = DATA_DIR / f"centroids_{provider}.json"
    if not p.exists():
        return None
    raw = json.loads(p.read_text(encoding="utf-8"))
    return {k: np.array(v, dtype=np.float32) for k, v in raw.items()}


# ============================================================
# 3. 分类
# ============================================================

def cosine_sim(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-8))


# ============================================================
# 阈值校准 (data-driven, 不再用拍脑袋的绝对值)
# ============================================================

def calibrate_thresholds(centroids: dict, provider: str = None) -> dict:
    """
    用 anchor 距离分布定阈值。

    返回的阈值来自 PM 100 条 anchor 的真实分布:
      - intra: anchor X 跟自己 intent centroid 的距离 (~0.85-0.92 一般)
      - inter: anchor X 跟其他 intent centroid 的距离 (~0.65-0.75)

    阈值定义:
      high_threshold:  anchor intra p25 (75% anchor 在这值以上 → "稳定归类")
      low_threshold:   anchor inter p90 (90% 跨类距离都低于这值 → "比跨类还远 = 找不到家")
      multi_label_ratio: 0.97 (top2/top1 > 这值 = multi-label)
    """
    intra_scores = []
    inter_scores = []
    for code, queries in ANCHOR_QUERIES.items():
        if not queries:
            continue
        embs = embed_texts(queries, provider=provider)
        for emb in embs:
            for c_code, c_vec in centroids.items():
                if c_code == "non_reference":
                    continue
                sim = cosine_sim(emb, c_vec)
                if c_code == code:
                    intra_scores.append(sim)
                else:
                    inter_scores.append(sim)

    intra = np.array(intra_scores)
    inter = np.array(inter_scores)

    return {
        "intra_mean":   float(intra.mean()),
        "intra_p25":    float(np.percentile(intra, 25)),
        "intra_p50":    float(np.percentile(intra, 50)),
        "inter_mean":   float(inter.mean()),
        "inter_p75":    float(np.percentile(inter, 75)),
        "inter_p90":    float(np.percentile(inter, 90)),
        "high_threshold": float(np.percentile(intra, 25)),
        "low_threshold":  float(np.percentile(inter, 90)),
        "multi_label_ratio": 0.97,
    }


# ============================================================
# Multi-label 分类
# ============================================================

def classify_multi_label(
    queries_meta: list[dict],
    centroids: dict,
    thresholds: dict,
    provider: str = None,
    top_k: int = 3,
) -> list[dict]:
    """
    给每条 query 输出 multi-label。

    返回每条:
      primary_intent       — top-1
      primary_score
      secondary_intents    — list of (code, score) where score/top1 >= multi_label_ratio
                              (除了 primary 之外，离 top1 距离 < 3% 的全部算)
      conf_level           — high / medium / low (找不到家)
      is_multi_label       — len(secondary_intents) > 0
      is_reference         — primary != non_reference
    """
    texts = [q["first_query"] for q in queries_meta]
    embs = embed_texts(texts, provider=provider)

    HIGH = thresholds["high_threshold"]
    LOW  = thresholds["low_threshold"]
    RATIO = thresholds["multi_label_ratio"]

    out = []
    for meta, q_emb in zip(queries_meta, embs):
        scores = {code: cosine_sim(q_emb, c) for code, c in centroids.items()}
        sorted_intents = sorted(scores.items(), key=lambda x: -x[1])

        primary, primary_score = sorted_intents[0]

        # multi-label: 除 primary 外 score / primary_score >= RATIO 都算
        secondaries = []
        for code, s in sorted_intents[1:top_k + 1]:
            if code == "non_reference":
                continue
            if primary_score > 0 and (s / primary_score) >= RATIO:
                secondaries.append((code, float(s)))

        is_reference = (primary != "non_reference")
        if primary_score >= HIGH:
            conf = "high"
        elif primary_score >= LOW:
            conf = "medium"
        else:
            conf = "low"

        out.append({
            **meta,
            "primary_intent": primary,
            "primary_score":  float(primary_score),
            "secondary_intents": secondaries,
            "is_multi_label": len(secondaries) > 0,
            "is_reference":   is_reference,
            "conf_level":     conf,
            "all_scores":     {k: float(v) for k, v in scores.items()},
        })
    return out


def classify_query(
    query: str,
    centroids: dict[str, np.ndarray],
    provider: str = None,
    model: str = None,
    borderline_margin: float = 0.05,
    non_reference_threshold: float = 0.55,
) -> dict:
    """
    分类一条 query。

    返回 dict:
      query: 原文
      is_reference: bool                    是否属于 reference-dependent 伞类
      top_intent: str                       top1 intent code
      top_score: float                      top1 余弦相似度
      second_intent / second_score: top2
      is_borderline: bool                   top1-top2 < margin → 需要 LLM 精判
      all_scores: 全部 12 个 centroid 的得分

    关键逻辑:
      - top intent 若是 non_reference → is_reference=False
      - top intent 若所有得分都 < non_reference_threshold → 视为 ambiguous (is_reference=True 但需澄清)
    """
    q_emb = embed_texts([query], provider=provider, model=model)[0]
    scores = {code: cosine_sim(q_emb, c) for code, c in centroids.items()}
    sorted_intents = sorted(scores.items(), key=lambda x: -x[1])
    top1, top1_score = sorted_intents[0]
    top2, top2_score = sorted_intents[1] if len(sorted_intents) > 1 else (None, None)

    is_reference = (top1 != "non_reference")
    is_borderline = (top2_score is not None) and ((top1_score - top2_score) < borderline_margin)

    # 如果 top1 是 non_reference 但 top2 是某个真实 intent 且 score 很接近 → 也算 borderline
    if top1 == "non_reference" and top2 and (top1_score - top2_score) < borderline_margin:
        is_borderline = True

    return {
        "query": query,
        "is_reference": is_reference,
        "top_intent": top1,
        "top_score": top1_score,
        "second_intent": top2,
        "second_score": top2_score,
        "is_borderline": is_borderline,
        "all_scores": scores,
    }


def classify_batch(
    queries: list[str],
    centroids: dict[str, np.ndarray],
    provider: str = None,
    model: str = None,
    borderline_margin: float = 0.05,
) -> list[dict]:
    """批量分类（共享 embed API 调用，省钱）。"""
    print(f">>> 给 {len(queries)} 条 query embed...")
    embs = embed_texts(queries, provider=provider, model=model)

    out = []
    for i, q_emb in enumerate(embs):
        scores = {code: cosine_sim(q_emb, c) for code, c in centroids.items()}
        sorted_intents = sorted(scores.items(), key=lambda x: -x[1])
        top1, top1_score = sorted_intents[0]
        top2, top2_score = sorted_intents[1] if len(sorted_intents) > 1 else (None, None)

        is_reference = (top1 != "non_reference")
        is_borderline = (top2_score is not None) and ((top1_score - top2_score) < borderline_margin)
        if top1 == "non_reference" and top2 and (top1_score - top2_score) < borderline_margin:
            is_borderline = True

        out.append({
            "query": queries[i][:300],   # 截断便于报告
            "is_reference": is_reference,
            "top_intent": top1,
            "top_score": float(top1_score),
            "second_intent": top2,
            "second_score": float(top2_score) if top2_score is not None else None,
            "is_borderline": is_borderline,
            "all_scores": {k: float(v) for k, v in scores.items()},
        })
    return out


# ============================================================
# 4. CLI: 自检 anchor 内部一致性
# ============================================================

def main():
    """CLI: 跑 anchor 自校验——把 100 条 anchor 当作输入，看分对不对。"""
    provider = os.environ.get("EMBED_PROVIDER", "gemini")
    print(f">>> Provider: {provider}")
    print(f">>> 步骤 1/2: 构建 centroid")
    centroids = build_centroids(provider=provider)
    save_centroids(centroids, provider)

    print(f"\n>>> 步骤 2/2: anchor 自校验（每条 anchor 应该被分到自己的 intent）")
    correct = 0
    total = 0
    confusions = []
    for code, queries in ANCHOR_QUERIES.items():
        for q in queries:
            r = classify_query(q, centroids, provider=provider)
            total += 1
            if r["top_intent"] == code:
                correct += 1
            else:
                confusions.append((code, r["top_intent"], q[:50]))
    print(f"\n  Anchor 内部准确率: {correct}/{total} ({correct/total*100:.1f}%)")
    if confusions:
        print(f"  混淆样例（前 5）:")
        for true_code, pred_code, q in confusions[:5]:
            print(f"    {true_code} → 误判 {pred_code}: {q}")


if __name__ == "__main__":
    main()
