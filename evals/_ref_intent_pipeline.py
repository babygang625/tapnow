"""
Reference-dependent Image Generation 意图画像流水线
====================================================

按 docs/08-reference-intent-taxonomy.md (PM 出品) 的口径重新做：

1. **样本范围**：近 7 日 + 调用过 gen_image 的 succeeded run
2. **Reference-dependent 判定**：是否是"依赖参考图的图像任务"
   - gen_image 入参带 reference_node_ids/source_node_ids 等
   - 或 prompt 含 image-xxxx 节点 ID
   - 或 user_content_blocks 含上传图（来自画布或用户上传）
   - 或 query 含明确画布指代词
3. **意图分类（I01-I10 + ambiguous）**：rule-based 把 query 映射到 PM 10 类
4. **画像分析**：意图分布、工具链、联合分布、跟 PM tool_expectation 对照
5. **质疑分类**：边界 case + 多类共存 + 模糊指令占比

用法:
  python evals/_ref_intent_pipeline.py --days 7 --fetch-limit 8000 --out-dir evals/output/ref_intent_v1
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "evals"))

# 复用 mvp_eval 已经写好的能力
from mvp_eval import (
    fetch_runs,
    extract_gen_tool_inputs,
    gen_input_has_canvas_ref,
    _summarize_ev,
)
from label_and_profile import extract_tool_names

# ============================================================
# 0. 常量与正则
# ============================================================

GEN_IMAGE_KEYWORDS = ("gen_image", "generate_image")
READ_TOOLS = {"read_canvas_nodes", "inspect_canvas"}
ANALYZE_TOOLS_KEY = ("analyze_image", "analyze_media")

# Query 里的"画布指代"词
CANVAS_REF_WORDS = (
    "这张图", "这个图", "这张", "原图", "上图", "画布", "canvas",
    "这个节点", "这张照片", "这张图片", "图中", "画面中", "图里",
    "上面这", "刚才那", "上一张", "这个产品", "这个人", "这个角色",
    "这个商品",
)

NODE_ID_PATTERN = re.compile(
    r"(?:image|video|character|scene|audio)-[0-9a-f-]{6,}", re.I
)
NODE_ID_PLACEHOLDER = re.compile(r"\{\{\s*node_id\s*:[^}]+\}\}", re.I)
IMAGE_PLACEHOLDER = re.compile(r"\{\{\s*Image\s*\d+\s*\}\}", re.I)


# ============================================================
# 1. Reference-dependent 判定（伞类）
# ============================================================

def has_user_uploaded_image(user_content_blocks_raw) -> bool:
    """user_content_blocks 含图片块就算上传/引用了图。"""
    if not user_content_blocks_raw:
        return False
    if isinstance(user_content_blocks_raw, str):
        try:
            blocks = json.loads(user_content_blocks_raw)
        except Exception:
            return False
    else:
        blocks = user_content_blocks_raw
    if not isinstance(blocks, list):
        return False
    for b in blocks:
        if not isinstance(b, dict):
            continue
        t = (b.get("type") or "").lower()
        if "image" in t or "media" in t or "node" in t:
            return True
        if b.get("file_id") or b.get("image_url") or b.get("node_id"):
            return True
    return False


def query_has_canvas_ref(q: str) -> bool:
    if not q:
        return False
    if NODE_ID_PATTERN.search(q):
        return True
    if NODE_ID_PLACEHOLDER.search(q):
        return True
    return any(w in q for w in CANVAS_REF_WORDS)


def classify_reference_dependency(sample: dict) -> tuple[bool, str]:
    """
    返回 (is_reference_dependent, evidence_summary)。
    判定依据：任一为真即视作 reference-dependent。
      A) gen_image 入参带显式 ref_node_ids / source_node_ids 等
      B) gen_image 入参 prompt/字段含 image-xxx 节点 ID 或 {{Image N}}
      C) user_content_blocks 含图片/media 块（用户在画布上选了图）
      D) query 文本含画布指代（"这张"/"原图"/node_id 占位）
    """
    sigs = []
    gen_inputs = sample.get("_gen_inputs") or []
    if gen_inputs:
        has_ref, ev = gen_input_has_canvas_ref(gen_inputs)
        if has_ref:
            sigs.append(f"gen_input有引用({_summarize_ev(ev)})")

    if has_user_uploaded_image(sample.get("user_content_blocks")):
        sigs.append("画布有图片块")

    if query_has_canvas_ref(sample.get("query") or ""):
        sigs.append("query含指代词")

    return bool(sigs), " | ".join(sigs) if sigs else "无引用证据"


# ============================================================
# 2. 意图分类（rule-based，对齐 PM I01-I10）
# ============================================================
#
# 设计原则：
#  - 高优先级类别（独特性强）先匹配：I02 多图 / I10 纯理解 / I08 系列 /
#    I09 修复 / I06 比例 → 这些类别有非常显式的关键词
#  - 低优先级类别（容易和其他混）后匹配：I07 变体 / I04 风格 / I05 背景 /
#    I03 主体一致 / I01 局部改图
#  - 都匹配不上 → ambiguous_reference_task
#  - 同时收集所有 hit 的类别（用于"多意图"统计）

INTENT_RULES: list[tuple[str, str, list[str]]] = [
    # (intent_id, intent_name, regex 列表)
    (
        "I10", "纯理解/提示词反推",
        [
            r"(分析|帮我分析|看看)\s*(这张|这个|这几张|参考图)",
            r"反推", r"prompt(?!.*生成)", r"提示词反推",
            r"(描述|帮我描述).{0,8}(这张|这个|图)",
            r"(总结|归纳).{0,10}风格",
            r"先\s*不要\s*生成", r"暂时\s*不\s*生成",
            r"(对比|比较)\s*这两张",
            r"识别\s*这张",
            r"判断这张",
        ],
    ),
    (
        "I02", "多图合成",
        [
            r"(把|将)?\s*这\s*(两|三|几)\s*(张|个|位).{0,30}(放|合成|组合|放进|放在|站在|做成|生成|出)",
            r"(两|三|多)\s*个?\s*(人物|主体|商品|角色|玩偶).{0,15}(同(框|一张|个场景)|合(照|成))",
            r"\{\{\s*image\s*\d+\s*\}\}.*\{\{\s*image\s*\d+\s*\}\}",
            r"用\s*第一\s*张.{0,8}第二\s*张",
            r"(把|将).*第一张.*第二张.*(合|放|组合|生成)",
            r"(合\s*成|组\s*合).*一张",
            r"同时\s*出现",
        ],
    ),
    (
        "I08", "系列图/分镜延展",
        [
            r"分镜", r"故事板", r"storyboard",
            r"(连续|一组|一套).{0,4}(画面|分镜|镜头|图)",
            r"(\d+|N|n)\s*张\s*连续",
            r"(从|由).{1,4}到.{1,4}的?\s*(\d+格|画面|分镜)",
            r"(开场|开头).{0,4}(冲突|高潮|结尾)",
            r"下\s*一\s*帧",
            r"(早|白天|清晨).{0,4}到.{0,4}(晚|夜|傍晚)",
        ],
    ),
    (
        "I09", "修复增强",
        [
            r"(修复|高清|高清化|增强|去噪)",
            r"(去掉|消除).{0,4}(水印|噪点|模糊|瑕疵|logo|文字)",
            r"补全\s*背景", r"补\s*细节",
            r"修(复)?\s*(脸|手|手指|眼睛|嘴|文字)",
            r"还原\s*成?\s*(高清|彩色|清晰)",
            r"老照片",
            r"画质\s*(提升|更清楚|更清晰)",
        ],
    ),
    (
        "I06", "构图/尺寸/版式重排",
        [
            r"(扩成|改成|做成|生成).{0,6}(\d+\s*[:：]\s*\d+|横版|竖版|横屏|竖屏|海报|封面|banner|主图|壁纸)",
            r"\d+\s*[:：]\s*\d+",  # 比例数字
            r"(留白|留\s*(标题|文案|空间))",
            r"(改|调整)\s*(比例|尺寸|画幅)",
            r"(主体|商品|人物)\s*(居中|放大|占画面)",
            r"扩\s*(图|画面|背景)",
            r"(竖|横)\s*版?\s*(封面|海报|banner)",
        ],
    ),
    (
        "I04", "风格/颜色/光影迁移",
        [
            r"(改|换|调).{0,4}成?\s*(日系|韩系|动画|动漫|3D|插画|手绘|油画|水彩|赛博|电影|奢侈品|高级|港风|复古|胶片|杂志)",
            r"(色调|画风|风格|质感|氛围).{0,8}(改|换|调|做|更|要|不够|太|不对)",
            r"(更|要)\s*(温暖|冷|高级|清爽|电影|文艺|高对比|低饱和|柔和|高级感)",
            r"参考.{0,6}(色彩|光影|色调|氛围|风格)",
            r"(光影|色彩|饱和|对比度|明度)",
        ],
    ),
    (
        "I05", "背景/场景替换",
        [
            r"(背景|场景)\s*(换成|替换|改成|改为|换个|做成)",
            r"(放|放到|放在|换到).{0,8}(咖啡馆|街头|海边|草地|客厅|卧室|厨房|户外|室内|大堂|沙滩|街道|森林|沙漠|台面|背景|环境|场景)",
            r"(人物|主体|商品|猫|狗)\s*(不(变|动)|保持).{0,6}(背景|场景)",
            r"换\s*(成|个)\s*(纯白|白底|黑底|灰色|大理石|镜面)",
            r"(去掉|换掉)\s*杂乱?\s*背景",
        ],
    ),
    (
        "I07", "变体扩展",
        [
            r"(再|多)\s*(生成|出|来|画|做)\s*(\d+|N|n|几|多)\s*(张|版|个|套|款)",
            r"再\s*(扩展|出|来)\s*几",
            r"(\d+|几)\s*(版|套|款)\s*(不同|新)",
            r"基于.{0,8}(再|继续).{0,4}(生成|出|来)",
            r"(更多|多几个|多版本)\s*方案",
            r"(这个方向|这个风格).{0,4}(不错|可以|延续)",
        ],
    ),
    (
        "I03", "主体一致性生成",
        [
            r"(保持|保留)\s*(这个|这张|该|此|图中)?\s*(人物|脸|长相|外观|形象|角色|宠物|商品|IP|主体|车|产品)\s*(不变|一致|相同)",
            r"(保持|保留).{0,8}(不变|一致|相同).{0,15}(生成|换|做|出)",
            r"五官\s*(保持|不变|一致)",
            r"同\s*一?\s*角色\s*(不同|多)\s*(姿势|场景|动作|角度|表情|服装|镜头)",
            r"基于.{0,4}(角色|玩偶|人设)\s*生成",
            r"用\s*这\s*(个|张)\s*(角色|人设|商品).{0,4}生成",
        ],
    ),
    (
        "I01", "局部改图",
        [
            r"(只|仅).{0,4}(改|换|去掉|保留|动|修改|调整)",
            r"(其他|其余).{0,4}(不要|保持|不变|不动)",
            r"(把|将).{0,15}(改|换|换成|改成)\s*(?!.*整张)",
            r"去掉.{0,8}(?!背景)",  # 去掉xx但不是去掉背景
            r"(替换|更换)\s*(掉)?\s*(?!背景)",
            r"(衣服|裙子|裤子|鞋|帽|包|发型|表情|文字|logo|颜色)\s*(改|换|换成|改成)",
            r"(加|增加|添加)\s*(一个|一些|几个|个)",
            r"(移除|去除|擦掉)\s*(?!背景)",
        ],
    ),
]

# 已经在前面了，放进 priority 顺序（高优先 → 低优先）
INTENT_PRIORITY = ["I10", "I02", "I08", "I09", "I06", "I04", "I05", "I07", "I03", "I01"]


def classify_intent(query: str) -> tuple[str, list[str], dict]:
    """
    返回 (primary_intent, all_hits, debug_info)。
    primary_intent: 按优先级取的主意图（找不到则 'AMB'）
    all_hits: 所有命中的意图 ID 列表（用于多意图统计）
    """
    if not query or len(query.strip()) < 2:
        return "AMB", [], {"reason": "query 过短"}

    hits = []
    matched_patterns = {}
    for intent_id, name, patterns in INTENT_RULES:
        for pat in patterns:
            try:
                m = re.search(pat, query)
            except re.error:
                continue
            if m:
                hits.append(intent_id)
                matched_patterns[intent_id] = m.group(0)[:30]
                break

    primary = "AMB"
    for pid in INTENT_PRIORITY:
        if pid in hits:
            primary = pid
            break

    return primary, hits, {"matched": matched_patterns}


# ============================================================
# 3. 画像统计辅助
# ============================================================

def count_tool_calls(tools: list[str], keywords: tuple[str, ...]) -> int:
    return sum(1 for t in tools if any(k in t.lower() for k in keywords))


def has_tool(tools: list[str], names: set[str]) -> bool:
    return any(t in names for t in tools)


def followup_label(next_query: str | None, next_status: str | None) -> str:
    """简化版的 followup 分类（与 mvp_eval 一致大致）"""
    if not next_query:
        return "no_followup"
    nq = next_query.strip()
    # 强负向
    strong_neg = ["不对", "不行", "还是不", "完全不", "重新", "重做", "都不",
                  "不是", "没有", "搞错", "理解不了"]
    if any(s in nq for s in strong_neg):
        return "negative"
    # 修正
    correction = ["改", "换成", "调整", "修改", "重新生成", "去掉", "再生成",
                  "再来", "稍微", "希望", "请把", "需要"]
    if any(c in nq for c in correction):
        return "correction"
    # 正向
    pos = ["好的", "可以", "不错", "perfect", "完美", "👍", "ok", "OK",
           "棒", "可", "确认"]
    if any(p in nq for p in pos):
        return "positive"
    return "neutral"


# ============================================================
# 4. 主 pipeline
# ============================================================

def run_pipeline(days: int, fetch_limit: int, out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"\n{'='*88}")
    print(f"Reference-dependent Image Generation 意图画像 (近 {days} 日)")
    print(f"{'='*88}\n")

    # ── Step 1: 取数 ──
    t0 = time.time()
    rows = fetch_runs(days, fetch_limit=fetch_limit)
    print(f"  ADB 拉取 {len(rows)} 条 succeeded run（耗时 {time.time()-t0:.1f}s）")

    # ── Step 2: 提取工具名 + gen_image 入参 ──
    print(f"\n>>> Step 2: 提取 tool_calls + gen_image 入参...")
    samples = []
    for row in rows:
        try:
            tools = extract_tool_names(row.get("turns"))
            gen_inputs = extract_gen_tool_inputs(row.get("turns"))
        except Exception as e:
            continue
        row["_tools"] = tools
        row["_gen_inputs"] = gen_inputs
        samples.append(row)
    print(f"  解析成功 {len(samples)} 条")

    # ── Step 3: 筛选"调用了 gen_image"的 run ──
    gen_runs = [s for s in samples if any(
        any(kw in t.lower() for kw in GEN_IMAGE_KEYWORDS) for t in s["_tools"]
    )]
    print(f"\n>>> Step 3: 筛选调用了 gen_image 的 run...")
    print(f"  全部 succeeded run     : {len(samples)}")
    print(f"  调用了 gen_image 的 run: {len(gen_runs)} ({len(gen_runs)/max(1,len(samples))*100:.1f}%)")

    # ── Step 4: 判定 reference-dependent ──
    print(f"\n>>> Step 4: 判定 reference-dependent (按 PM 伞类口径)...")
    ref_dep_runs = []
    non_ref_runs = []
    for s in gen_runs:
        is_ref, ev = classify_reference_dependency(s)
        s["_is_ref_dep"] = is_ref
        s["_ref_evidence"] = ev
        (ref_dep_runs if is_ref else non_ref_runs).append(s)
    print(f"  reference-dependent     : {len(ref_dep_runs)} ({len(ref_dep_runs)/max(1,len(gen_runs))*100:.1f}%)")
    print(f"  纯文本生图 (非 ref-dep) : {len(non_ref_runs)}")

    # ── Step 5: 意图分类（只对 ref-dep 做） ──
    print(f"\n>>> Step 5: 意图分类（rule-based, I01-I10 + AMB）...")
    for s in ref_dep_runs:
        q = s.get("query") or ""
        primary, hits, dbg = classify_intent(q)
        s["_intent"] = primary
        s["_intent_hits"] = hits
        s["_intent_dbg"] = dbg

    # 也跑一下 non-ref 的，看看有没有"看似不带引用但意图明显是 image-edit"的
    for s in non_ref_runs:
        q = s.get("query") or ""
        primary, hits, _ = classify_intent(q)
        s["_intent"] = primary
        s["_intent_hits"] = hits

    # ── Step 6: 画像统计 ──
    print(f"\n>>> Step 6: 画像统计...")
    profile = build_profile(ref_dep_runs, non_ref_runs)

    # ── Step 7: 输出 ──
    write_outputs(profile, ref_dep_runs, non_ref_runs, out_dir)


def build_profile(ref_dep: list[dict], non_ref: list[dict]) -> dict:
    """构造画像数据。"""
    intent_names = {iid: name for iid, name, _ in INTENT_RULES}
    intent_names["AMB"] = "ambiguous（未匹配/模糊指令）"

    p = {"total_ref_dep": len(ref_dep), "total_non_ref": len(non_ref)}

    # 6.1 意图分布
    p["intent_dist"] = Counter(s["_intent"] for s in ref_dep)
    p["intent_dist_non_ref"] = Counter(s["_intent"] for s in non_ref)

    # 6.2 多意图共存
    multi_intent = [s for s in ref_dep if len(s["_intent_hits"]) >= 2]
    p["multi_intent_count"] = len(multi_intent)
    p["multi_intent_combos"] = Counter(
        " + ".join(sorted(set(s["_intent_hits"])))
        for s in multi_intent
    )

    # 6.3 每类意图的工具调用分布
    p["intent_tool_stats"] = {}
    for iid, name, _ in INTENT_RULES + [("AMB", "ambiguous", [])]:
        bucket = [s for s in ref_dep if s["_intent"] == iid]
        if not bucket:
            continue
        p["intent_tool_stats"][iid] = {
            "name": name,
            "n": len(bucket),
            "pct": round(len(bucket) / len(ref_dep) * 100, 1),
            "read_canvas_pct": round(
                sum(1 for s in bucket if has_tool(s["_tools"], READ_TOOLS)) / len(bucket) * 100, 1),
            "analyze_pct": round(
                sum(1 for s in bucket if count_tool_calls(s["_tools"], ANALYZE_TOOLS_KEY) > 0)
                / len(bucket) * 100, 1),
            "avg_gen_image_calls": round(
                sum(count_tool_calls(s["_tools"], GEN_IMAGE_KEYWORDS) for s in bucket)
                / len(bucket), 2),
            "avg_total_tools": round(
                sum(len(s["_tools"]) for s in bucket) / len(bucket), 2),
            "avg_duration_s": round(
                sum((s.get("duration_ms") or 0) / 1000 for s in bucket) / len(bucket), 1),
        }

    # 6.4 每类意图的用户反馈
    p["intent_followup"] = {}
    for iid in p["intent_tool_stats"].keys():
        bucket = [s for s in ref_dep if s["_intent"] == iid]
        fu = Counter(followup_label(s.get("next_query"), s.get("next_status"))
                     for s in bucket)
        p["intent_followup"][iid] = dict(fu)

    # 6.5 PM tool_expectation 表对照
    pm_expect = {
        "I01": {"read": "强需要", "analyze": "复杂图可需要"},
        "I02": {"read": "强需要", "analyze": "强建议"},
        "I03": {"read": "强需要", "analyze": "建议"},
        "I04": {"read": "需要", "analyze": "风格参考复杂时需要"},
        "I05": {"read": "强需要", "analyze": "建议"},
        "I06": {"read": "需要", "analyze": "可选"},
        "I07": {"read": "需要", "analyze": "可选"},
        "I08": {"read": "强需要", "analyze": "建议"},
        "I09": {"read": "强需要", "analyze": "问题不明确时需要"},
        "I10": {"read": "强需要", "analyze": "强建议"},
    }
    p["pm_expect"] = pm_expect

    # 6.6 不满率
    p["intent_dissat_rate"] = {}
    for iid in p["intent_tool_stats"].keys():
        bucket = [s for s in ref_dep if s["_intent"] == iid]
        bad = sum(1 for s in bucket
                  if followup_label(s.get("next_query"), s.get("next_status"))
                  in ("negative", "correction"))
        p["intent_dissat_rate"][iid] = round(bad / len(bucket) * 100, 1)

    p["intent_names"] = intent_names
    return p


def write_outputs(profile: dict, ref_dep: list[dict], non_ref: list[dict],
                  out_dir: Path):
    md = []
    iname = profile["intent_names"]

    md.append(f"# Reference-dependent Image Generation 意图画像\n")
    md.append(f"> 样本: 近 7 日 + 调用 gen_image 的 succeeded run")
    md.append(f"> Reference-dependent: **{profile['total_ref_dep']}** 条 "
              f"(占调过 gen_image 的 {profile['total_ref_dep']/max(1,profile['total_ref_dep']+profile['total_non_ref'])*100:.0f}%)")
    md.append(f"> 纯文本生图（非 ref-dep）: {profile['total_non_ref']} 条\n")

    # 1. 意图分布
    md.append("## 1. 意图分布（仅 reference-dependent 集合）\n")
    md.append("| 意图 | 名称 | n | 占比 | PM tool_expect (read / analyze) |")
    md.append("|------|------|--:|----:|---|")
    total = profile["total_ref_dep"]
    for iid, _, _ in INTENT_RULES:
        n = profile["intent_dist"].get(iid, 0)
        pct = round(n/max(1,total)*100, 1)
        ex = profile["pm_expect"].get(iid, {})
        md.append(f"| {iid} | {iname[iid]} | {n} | {pct}% | "
                  f"{ex.get('read','-')} / {ex.get('analyze','-')} |")
    n_amb = profile["intent_dist"].get("AMB", 0)
    md.append(f"| AMB | {iname['AMB']} | {n_amb} | "
              f"{round(n_amb/max(1,total)*100,1)}% | - / - |")

    # 2. 工具调用 vs PM 期望
    md.append("\n## 2. 实际工具调用 vs PM 期望\n")
    md.append("| 意图 | n | read_canvas 实际 | PM 期望 | analyze 实际 | PM 期望 | "
              "avg gen_image | avg duration | avg #tools |")
    md.append("|------|--:|--:|---|--:|---|--:|--:|--:|")
    for iid, _, _ in INTENT_RULES:
        st = profile["intent_tool_stats"].get(iid)
        if not st:
            continue
        ex = profile["pm_expect"].get(iid, {})
        md.append(f"| {iid} {iname[iid]} | {st['n']} | "
                  f"{st['read_canvas_pct']}% | {ex.get('read','-')} | "
                  f"{st['analyze_pct']}% | {ex.get('analyze','-')} | "
                  f"{st['avg_gen_image_calls']} | {st['avg_duration_s']}s | "
                  f"{st['avg_total_tools']} |")

    # 3. 用户反馈
    md.append("\n## 3. 各意图的用户反馈\n")
    md.append("| 意图 | n | negative | correction | neutral | positive | "
              "no_followup | 不满率 |")
    md.append("|------|--:|--:|--:|--:|--:|--:|--:|")
    for iid, _, _ in INTENT_RULES:
        if iid not in profile["intent_followup"]:
            continue
        fu = profile["intent_followup"][iid]
        n = profile["intent_tool_stats"][iid]["n"]
        diss = profile["intent_dissat_rate"][iid]
        md.append(f"| {iid} {iname[iid]} | {n} | "
                  f"{fu.get('negative',0)} | {fu.get('correction',0)} | "
                  f"{fu.get('neutral',0)} | {fu.get('positive',0)} | "
                  f"{fu.get('no_followup',0)} | **{diss}%** |")

    # 4. 多意图共存
    md.append(f"\n## 4. 多意图共存（同时命中 ≥2 类）\n")
    md.append(f"- 共 {profile['multi_intent_count']} 条 "
              f"({profile['multi_intent_count']/max(1,total)*100:.1f}% of ref-dep)\n")
    md.append("| 共存组合 | n |")
    md.append("|---------|--:|")
    for combo, c in profile["multi_intent_combos"].most_common(15):
        md.append(f"| {combo} | {c} |")

    # 5. 非 ref-dep 集合中的意图分布（用于 sanity check）
    md.append(f"\n## 5. 纯文本生图（非 ref-dep, n={profile['total_non_ref']}）的意图\n")
    md.append("> 注：这些样本没有引用画布，但意图分类器仍命中了某类——说明它们")
    md.append("> 可能是用 PM 类别但无参考（"
              "如 I04 风格迁移没参考图、I07 变体扩展但不参考、纯生图）")
    md.append("\n| 意图 | n | 占比 |")
    md.append("|------|--:|----:|")
    nrt = profile["total_non_ref"]
    for iid, _, _ in INTENT_RULES:
        n = profile["intent_dist_non_ref"].get(iid, 0)
        if n > 0:
            md.append(f"| {iid} {iname[iid]} | {n} | "
                      f"{round(n/max(1,nrt)*100,1)}% |")
    md.append(f"| AMB | {iname['AMB']} | "
              f"{profile['intent_dist_non_ref'].get('AMB',0)} | "
              f"{round(profile['intent_dist_non_ref'].get('AMB',0)/max(1,nrt)*100,1)}% |")

    # 6. 每类意图的样例 query（采样）
    md.append("\n## 6. 各意图样例 query（每类 5 条）\n")
    by_intent: dict[str, list[dict]] = defaultdict(list)
    for s in ref_dep:
        by_intent[s["_intent"]].append(s)
    for iid, _, _ in INTENT_RULES:
        bucket = by_intent.get(iid, [])[:5]
        if not bucket:
            continue
        md.append(f"\n### {iid} {iname[iid]} (n={len(by_intent[iid])})\n")
        for s in bucket:
            tools_seq = ' → '.join(s['_tools'][:8])
            md.append(f"- `{s['run_id'][:8]}` Q: {(s.get('query') or '')[:160]}")
            md.append(f"  - tools: `{tools_seq}`{' …' if len(s['_tools'])>8 else ''}")
            md.append(f"  - 命中规则: {s['_intent_hits']}, "
                      f"匹配片段: {s['_intent_dbg'].get('matched',{})}")

    # 7. AMB 样例（这是质疑分类的核心证据）
    amb = by_intent.get("AMB", [])
    md.append(f"\n## 7. AMB（未分类）样例 query — 质疑 PM 分类完备性的证据\n")
    md.append(f"- 共 {len(amb)} 条 ({round(len(amb)/max(1,total)*100,1)}%)\n")
    for s in amb[:25]:
        md.append(f"- `{s['run_id'][:8]}` Q: {(s.get('query') or '')[:200]}")
        md.append(f"  - tools: `{' → '.join(s['_tools'][:6])}`")

    # ── 写出 ──
    md_path = out_dir / "ref_intent_profile.md"
    md_path.write_text("\n".join(md), encoding="utf-8")
    print(f"\n  ✓ markdown: {md_path}")

    # JSONL 明细（按意图归档）
    jsonl_path = out_dir / "ref_intent_samples.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as f:
        for s in ref_dep + non_ref:
            f.write(json.dumps({
                "run_id": s["run_id"],
                "conversation_id": s.get("conversation_id"),
                "query": s.get("query"),
                "next_query": s.get("next_query"),
                "model": s.get("model"),
                "duration_ms": s.get("duration_ms"),
                "is_ref_dep": s.get("_is_ref_dep", False),
                "ref_evidence": s.get("_ref_evidence", ""),
                "intent_primary": s.get("_intent"),
                "intent_hits": s.get("_intent_hits", []),
                "tools": s["_tools"],
            }, ensure_ascii=False) + "\n")
    print(f"  ✓ jsonl   : {jsonl_path}")

    # 简要 JSON 概览
    summary_path = out_dir / "ref_intent_summary.json"
    summary = {
        "total_ref_dep": profile["total_ref_dep"],
        "total_non_ref": profile["total_non_ref"],
        "intent_dist": dict(profile["intent_dist"]),
        "intent_dist_non_ref": dict(profile["intent_dist_non_ref"]),
        "intent_tool_stats": profile["intent_tool_stats"],
        "intent_followup": profile["intent_followup"],
        "intent_dissat_rate": profile["intent_dissat_rate"],
        "multi_intent_count": profile["multi_intent_count"],
        "multi_intent_combos": dict(profile["multi_intent_combos"]),
    }
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                            encoding="utf-8")
    print(f"  ✓ summary : {summary_path}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--fetch-limit", type=int, default=8000)
    ap.add_argument("--out-dir", type=str, default="evals/output/ref_intent_v1")
    args = ap.parse_args()
    run_pipeline(args.days, args.fetch_limit, Path(args.out_dir))


if __name__ == "__main__":
    main()
