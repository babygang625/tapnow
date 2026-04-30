#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
画布 Agent EVals — Step 0: 从 ADB 拉取真实数据，切割对话段，段级聚类
======================================================================
评估粒度：场景 → 对话段（segment）→ 轮次（turn）

同一 conversation 内相邻 query 时间差 > gap_minutes → 切出新 segment。
每个 segment 拼接其内部所有 query 作为一个文档，在段粒度上做聚类。
follow-up query 融入同段文档，不再孤立聚成"通用迭代"大簇。

用法：
    python evals/fetch_and_cluster.py              # 默认 30 天，60 分钟断层
    python evals/fetch_and_cluster.py --gap-minutes 30
    python evals/fetch_and_cluster.py --days 7 --limit 5000 --k-min 5 --k-max 10
"""

import argparse
import os
import re
import sys
import json
import warnings
from pathlib import Path
from collections import Counter

import numpy as np
import pandas as pd
import jieba
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.cluster import MiniBatchKMeans
from sklearn.decomposition import TruncatedSVD
from sklearn.metrics import silhouette_score

warnings.filterwarnings("ignore")

ROOT = Path(__file__).parent.parent
ADB_TOOLS_DIR = ROOT / "adb_tools"
OUTPUT_DIR = Path(__file__).parent / "output"
OUTPUT_DIR.mkdir(exist_ok=True)

sys.path.insert(0, str(ADB_TOOLS_DIR))
from adb_tool import query as adb_query

# ============================================================
# 1. 过滤规则（沿用 tapnow_query_analysis.py）
# ============================================================

STRESS_TEST_QUERIES = {"1+1=?"}

SYSTEM_TEMPLATES_CN = {
    "目前这个故事是怎么推进的？帮我讲讲故事主线，以及哪里最值得继续深挖。",
    "帮我看看这张画布目前聊了些什么，主线和重点分别在哪。",
    "帮我检查一下画布里有没有明显没接上的地方，哪里有断裂感。",
    "帮我找一些场景方面的参考，我想先有个视觉上的方向感。",
    "有没有什么同类型的作品值得看看？帮我推荐几个，说说各自好在哪。",
    "接下来这场戏怎么拍？帮我想几个不同方向的场景方案。",
    "恐惧、愤怒、惊讶……帮我想想什么片段能作为情绪参考来用。",
    "我想先定镜头语言的方向，不同的镜头风格分别适合讲什么？",
    "我还不确定要做什么类型的片子，帮我理理有哪些值得试的方向。",
    "我现在还没什么想法，帮我随便聊几个方向，看看哪个能打动我。",
    "帮我推荐一些值得参考的影片或风格方向，我想先找到感觉对的方向。",
    "我想从世界观开始搭，帮我想几个有意思的设定，能长出故事的那种。",
    "帮我理理这些节点之间的关系，看看有没有可以加强的连接。",
    "给我几个一句话就能说清楚的故事概念，我想从最简单的点开始。",
    "离别、成长、执念……帮我想想哪种母题适合做成短片，为什么。",
    "帮我想几个有画面感的开场，我想先找到一个能接着往下走的起点。",
    "我想从外形开始，帮我描述一个有画面感的角色——穿什么、什么神态。",
    "有没有什么海报或视觉方向适合拿来参考？我想先把审美感觉定下来。",
    "故事该往下走了，下一步往哪走比较好？帮我想几个走法。",
    "帮我想几个一上来就能看到画面的开头，我想先找到能接着往下走的那个。",
}

SIMPLE_COMMANDS = {
    "继续", "可以", "重试", "确认", "需要", "生成", "开始", "好的", "好",
    "重新生成", "是", "是的", "yes", "ok", "OK", "Yes", "不", "要", "？",
    "你好", "不用", "嗯", "对", "行", "收到", "可以的", "不了", "好吧",
    "行吧", "不是", "取消", "完成", "提交", "hi", "hello", "test", "测试",
    "5秒", "10秒", "4秒", "5", "停", "算了", "不要了", "再来",
}

STOPWORDS = {
    "的", "了", "是", "在", "我", "有", "和", "就", "不", "人", "都", "一", "一个",
    "上", "也", "到", "说", "还", "要", "会", "对", "你", "他", "她", "它",
    "这", "那", "又", "但", "把", "被", "从", "给", "让", "向", "往", "跟",
    "吗", "吧", "啊", "哦", "呢", "嗯", "哈", "嘛", "呀", "哇",
    "可以", "没有", "什么", "怎么", "这个", "那个", "一下", "这些", "那些",
    "比较", "已经", "然后", "所以", "因为", "如果", "虽然", "或者",
    "帮我", "帮忙", "请", "谢谢", "好的", "好吧", "需要", "想要", "想",
    "可能", "觉得", "知道", "看看", "一些", "这样", "现在", "能不能",
    "怎么样", "为什么", "是不是", "有没有", "能", "会不会", "请问",
    "继续", "好", "做", "用", "来", "去", "过", "着", "得", "地",
    "很", "太", "最", "都", "非常", "特别", "一点", "一些", "一下",
    "下", "里", "中", "个", "些", "么", "等", "等等", "之", "与",
    "及", "并", "而", "或", "且", "以", "为", "于", "其", "再",
    "更", "还是", "不是", "就是", "可以", "应该", "不要", "没",
}


def is_organic(q: str, min_len: int, max_len: int) -> bool:
    if not q or not q.strip():
        return False
    q = q.strip()
    if len(q) < min_len or len(q) > max_len:
        return False
    if q in STRESS_TEST_QUERIES:
        return False
    if q in SYSTEM_TEMPLATES_CN:
        return False
    if q in SIMPLE_COMMANDS:
        return False
    if q.lower() in {s.lower() for s in SIMPLE_COMMANDS}:
        return False
    return True


# ============================================================
# 2. 从 ADB 拉取数据
# ============================================================

def fetch_from_adb(days: int, limit: int = 50000) -> pd.DataFrame:
    print(f">>> 从 ADB 拉取最近 {days} 天的 agent_worker_runs (limit={limit:,})...", flush=True)
    # SQL 不加 ORDER BY（ADB 大表排序极慢），拉取后在 Python 内排序
    sql = f"""
        SELECT
            id,
            conversation_id,
            conversation_run_seq,
            LEFT(query, 2000) AS query,
            status,
            model,
            metadata,
            DATE(created_at) AS date,
            created_at
        FROM saas.agent_worker_runs
        WHERE canvas_id NOT LIKE '%smoke%'
          AND deleted_at IS NULL
          AND query IS NOT NULL
          AND query != ''
          AND DATE(created_at) >= DATE_SUB(CURDATE(), INTERVAL {days} DAY)
        LIMIT {limit}
    """
    rows = adb_query(sql, max_rows=limit)
    df = pd.DataFrame(rows)
    print(f"  拉取到 {len(df):,} 条原始数据", flush=True)
    return df


# ============================================================
# 3. 清洗与过滤
# ============================================================

def clean_and_filter(df: pd.DataFrame, min_len: int, max_len: int) -> pd.DataFrame:
    print(">>> 清洗与过滤...", flush=True)
    total = len(df)

    df["query"] = df["query"].astype(str).str.strip()
    df["is_organic"] = df["query"].apply(lambda q: is_organic(q, min_len, max_len))
    n_removed = (~df["is_organic"]).sum()
    df = df[df["is_organic"]].copy()
    print(f"  过滤后: {len(df):,} 条 (移除 {n_removed:,} 条, {n_removed/total*100:.1f}%)", flush=True)

    def parse_meta(m):
        try:
            d = json.loads(m) if isinstance(m, str) else {}
            return d.get("user_lang", ""), d.get("model_tier", "")
        except Exception:
            return "", ""

    df[["user_lang", "model_tier"]] = df["metadata"].apply(
        lambda m: pd.Series(parse_meta(m))
    )

    def detect_lang(q):
        cn = len(re.findall(r"[一-鿿]", q))
        en = len(re.findall(r"[a-zA-Z]", q))
        if cn == 0 and en > 0:
            return "en"
        if cn > 0 and en == 0:
            return "zh"
        return "mixed"

    df["lang"] = df["query"].apply(detect_lang)
    return df.drop(columns=["is_organic", "metadata"])


# ============================================================
# 4. 对话段切割（核心步骤）
# ============================================================

def segment_conversations(df: pd.DataFrame, gap_minutes: int = 60) -> pd.DataFrame:
    """
    将 query 流按时间断层切割为对话段（segment）。

    同一 conversation 内相邻两条 query 时间差 > gap_minutes → 切出新 segment。
    每个 segment 把内部所有 query 拼接为一个文档（all_queries_text），作为聚类单元。
    """
    print(f"\n>>> 对话段切割（时间断层 > {gap_minutes} 分钟）...", flush=True)

    df = df.copy()
    df["created_at"] = pd.to_datetime(df["created_at"])
    df["_run_seq"] = pd.to_numeric(df["conversation_run_seq"], errors="coerce").fillna(0)

    # Python 内排序（不依赖 ADB ORDER BY）
    df = df.sort_values(["conversation_id", "_run_seq"]).reset_index(drop=True)

    # 计算同一 conversation 内相邻 query 的时间差
    df["_prev_conv"] = df["conversation_id"].shift(1)
    df["_prev_ts"]   = df["created_at"].shift(1)
    df["_gap_min"] = (
        (df["created_at"] - df["_prev_ts"]).dt.total_seconds() / 60
    ).where(df["conversation_id"] == df["_prev_conv"], other=None)

    # 打断点：conversation 换了，或时间差超过阈值
    df["_new_seg"] = (
        (df["conversation_id"] != df["_prev_conv"]) |
        (df["_gap_min"].notna() & (df["_gap_min"] > gap_minutes))
    )
    df["_seg_global"] = df["_new_seg"].cumsum()

    # 聚合到 segment 粒度
    segments = []
    for seg_global_id, grp in df.groupby("_seg_global", sort=True):
        grp = grp.sort_values("_run_seq")
        conv_id = grp["conversation_id"].iloc[0]
        seg = {
            "segment_id":      f"{conv_id}__{seg_global_id}",
            "conversation_id": conv_id,
            "first_query":     grp["query"].iloc[0],
            "all_queries_text": " ".join(grp["query"].tolist()),
            "query_count":     len(grp),
            "segment_start":   str(grp["created_at"].min()),
            "segment_end":     str(grp["created_at"].max()),
            "run_ids":         grp["id"].tolist(),
            "status_list":     grp["status"].tolist(),
            "model":           grp["model"].iloc[0],
            "user_lang":       grp["user_lang"].iloc[0] if "user_lang" in grp.columns else "",
            "model_tier":      grp["model_tier"].iloc[0] if "model_tier" in grp.columns else "",
        }
        segments.append(seg)

    df_segs = pd.DataFrame(segments)

    gap_splits = int((df["_gap_min"].notna() & (df["_gap_min"] > gap_minutes)).sum())
    n_convs    = df["conversation_id"].nunique()
    print(f"  独立会话数: {n_convs:,}", flush=True)
    print(f"  时间断层切割: {gap_splits:,} 次", flush=True)
    print(f"  对话段总数: {len(df_segs):,}  (平均每段 {df_segs['query_count'].mean():.1f} 条 query)", flush=True)

    return df_segs


# ============================================================
# 5. 分词
# ============================================================

def tokenize(df_segs: pd.DataFrame) -> pd.DataFrame:
    print(">>> jieba 分词（对 segment 文档）...", flush=True)
    jieba.setLogLevel("ERROR")

    def _tokenize(text: str) -> list:
        text = re.sub(r"[a-zA-Z0-9]+", " ", text)
        text = re.sub(r"[^一-鿿\s]", "", text)
        text = text.strip()
        if not text:
            return []
        words = jieba.lcut(text)
        return [w for w in words if len(w) >= 2 and w not in STOPWORDS]

    df_segs = df_segs.copy()
    df_segs["tokens"]      = df_segs["all_queries_text"].apply(_tokenize)
    df_segs["tokens_text"] = df_segs["tokens"].apply(lambda t: " ".join(t))

    before = len(df_segs)
    df_segs = df_segs[df_segs["tokens_text"].str.strip() != ""].copy()
    print(f"  分词后有效段: {len(df_segs):,} (过滤空 token {before - len(df_segs)} 段)", flush=True)
    return df_segs


# ============================================================
# 6. TF-IDF + SVD + KMeans 聚类
# ============================================================

def cluster(df_segs: pd.DataFrame, k_range=(8, 24)) -> tuple[pd.DataFrame, list]:
    print("\n>>> TF-IDF 向量化...", flush=True)
    tfidf = TfidfVectorizer(
        max_features=5000,
        min_df=3,
        max_df=0.8,
        ngram_range=(1, 2),
        sublinear_tf=True,
    )
    tfidf_matrix  = tfidf.fit_transform(df_segs["tokens_text"])
    feature_names = tfidf.get_feature_names_out()
    print(f"  TF-IDF 矩阵: {tfidf_matrix.shape}, 特征词: {len(feature_names)}", flush=True)

    print(">>> SVD 降维...", flush=True)
    svd   = TruncatedSVD(n_components=100, random_state=42)
    X_svd = svd.fit_transform(tfidf_matrix)
    print(f"  SVD 降维后: {X_svd.shape}, 方差解释率: {svd.explained_variance_ratio_.sum():.3f}", flush=True)

    print(">>> 选最佳 K（轮廓系数）...", flush=True)
    np.random.seed(42)
    sample_size = min(10000, len(X_svd))
    sample_idx  = np.random.choice(len(X_svd), sample_size, replace=False)
    X_sample    = X_svd[sample_idx]

    best_k, best_sil = k_range[0], -1
    for k in range(k_range[0], k_range[1] + 1, 2):
        km  = MiniBatchKMeans(n_clusters=k, random_state=42, batch_size=1000, n_init=3)
        lbl = km.fit_predict(X_sample)
        sil = silhouette_score(X_sample, lbl, sample_size=min(3000, sample_size))
        print(f"  K={k:2d} | silhouette={sil:.4f}", flush=True)
        if sil > best_sil:
            best_sil, best_k = sil, k

    FINAL_K = max(best_k, 10)
    print(f"\n>>> 正式聚类 K={FINAL_K}...", flush=True)
    km_final = MiniBatchKMeans(n_clusters=FINAL_K, random_state=42, batch_size=2000, n_init=5)
    df_segs["cluster"] = km_final.fit_predict(X_svd)

    print(">>> 分析各簇特征...", flush=True)
    cluster_stats = []
    for cid in range(FINAL_K):
        mask       = df_segs["cluster"] == cid
        cluster_df = df_segs[mask]
        size       = len(cluster_df)
        pct        = round(size / len(df_segs) * 100, 1)

        top_word_idx = tfidf_matrix[mask.values].mean(axis=0).A1.argsort()[-15:][::-1]
        top_words    = [feature_names[i] for i in top_word_idx]

        distances     = np.linalg.norm(X_svd[mask.values] - km_final.cluster_centers_[cid], axis=1)
        sample_segs   = cluster_df.iloc[distances.argsort()[:5]]
        sample_queries = sample_segs["first_query"].tolist()

        stat = {
            "cluster_id":    cid,
            "size":          size,
            "pct":           pct,
            "top_words":     ", ".join(top_words[:10]),
            "sample_queries": sample_queries,
            "avg_query_count": round(cluster_df["query_count"].mean(), 1),
        }
        cluster_stats.append(stat)
        print(f"\n  Cluster {cid:2d} ({size:5d} 段, {pct:.1f}%, 均{stat['avg_query_count']}轮) "
              f"| 关键词: {', '.join(top_words[:6])}", flush=True)
        for q in sample_queries[:2]:
            print(f"    「{q[:80]}{'…' if len(q) > 80 else ''}」", flush=True)

    return df_segs, cluster_stats


# ============================================================
# 7. 保存结果
# ============================================================

def save(df_segs: pd.DataFrame, cluster_stats: list, days: int, gap_minutes: int):
    seg_path  = OUTPUT_DIR / "df_segments.pkl"
    csv_path  = OUTPUT_DIR / "cluster_summary.csv"
    json_path = OUTPUT_DIR / "cluster_summary.json"
    meta_path = OUTPUT_DIR / "fetch_meta.json"

    keep_cols = [
        "segment_id", "conversation_id", "first_query", "query_count",
        "segment_start", "segment_end", "run_ids", "status_list",
        "model", "user_lang", "model_tier", "cluster",
    ]
    df_out = df_segs[[c for c in keep_cols if c in df_segs.columns]]
    df_out.to_pickle(seg_path)
    print(f"\n>>> 已保存: {seg_path}", flush=True)

    summary_df = pd.DataFrame([
        {
            "cluster_id":       s["cluster_id"],
            "size":             s["size"],
            "pct":              s["pct"],
            "avg_query_count":  s["avg_query_count"],
            "top_words":        s["top_words"],
            "sample_query_1":   s["sample_queries"][0] if s["sample_queries"] else "",
            "sample_query_2":   s["sample_queries"][1] if len(s["sample_queries"]) > 1 else "",
        }
        for s in cluster_stats
    ])
    summary_df.to_csv(csv_path, index=False, encoding="utf-8-sig")
    print(f">>> 已保存: {csv_path}", flush=True)

    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(cluster_stats, f, ensure_ascii=False, indent=2)
    print(f">>> 已保存: {json_path}", flush=True)

    import datetime
    meta = {
        "fetch_date":    datetime.date.today().isoformat(),
        "days_window":   days,
        "gap_minutes":   gap_minutes,
        "total_segments": len(df_segs),
        "n_clusters":    int(df_segs["cluster"].nunique()),
        "n_conversations": df_segs["conversation_id"].nunique(),
    }
    with open(meta_path, "w") as f:
        json.dump(meta, f, indent=2)
    print(f">>> 已保存: {meta_path}", flush=True)
    print(f"\n完成。{df_segs['conversation_id'].nunique():,} 个会话 → "
          f"{len(df_segs):,} 个对话段 → {df_segs['cluster'].nunique()} 个簇。", flush=True)


# ============================================================
# 主流程
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="从 ADB 拉取数据，切割对话段，段级聚类")
    parser.add_argument("--days",        type=int, default=30,    help="拉取最近 N 天数据（默认 30）")
    parser.add_argument("--limit",       type=int, default=50000, help="ADB 查询最大行数（默认 50000）")
    parser.add_argument("--gap-minutes", type=int, default=60,    help="对话段时间断层阈值（分钟，默认 60）")
    parser.add_argument("--min-len",     type=int, default=5,     help="query 最小长度（字符，默认 5）")
    parser.add_argument("--max-len",     type=int, default=5000,  help="query 最大长度（字符，默认 5000）")
    parser.add_argument("--k-min",       type=int, default=8,     help="聚类 K 最小值（默认 8）")
    parser.add_argument("--k-max",       type=int, default=24,    help="聚类 K 最大值（默认 24）")
    args = parser.parse_args()

    print("=" * 60, flush=True)
    print("画布 Agent EVals — 数据拉取 & 段级聚类", flush=True)
    print(f"时间窗口: 最近 {args.days} 天  |  limit: {args.limit:,}", flush=True)
    print(f"对话段断层阈值: {args.gap_minutes} 分钟", flush=True)
    print("=" * 60, flush=True)

    df_raw    = fetch_from_adb(args.days, limit=args.limit)
    df_clean  = clean_and_filter(df_raw, args.min_len, args.max_len)
    df_segs   = segment_conversations(df_clean, gap_minutes=args.gap_minutes)
    df_tok    = tokenize(df_segs)
    df_clust, stats = cluster(df_tok, k_range=(args.k_min, args.k_max))
    save(df_clust, stats, args.days, args.gap_minutes)


if __name__ == "__main__":
    main()
