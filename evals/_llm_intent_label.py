"""
用 Gemini 2.5 Flash 给 reference-dependent 样本批量打标。

设计:
  - 输入: evals/output/ref_intent_v1/ref_intent_samples.jsonl 中 is_ref_dep=True
  - 模型: gemini-2.5-flash via Vertex AI (project=tap-testing-env, location=global)
  - 输出 schema (structured output):
      primary_intent: I01-I10 | I11 (叙事驱动) | AMB
      secondary_intents: list[str]
      session_role: first_request | iterative_revision | continuation
                  | comment_complaint | context_supplement
      is_narrative_style: bool
      confidence: 0.0-1.0
      reasoning: 30 字以内
  - 并发: asyncio + Semaphore(N)
  - 增量: 每条立刻 append jsonl，重启自动跳过已完成

用法:
  # 凭证
  $env:GOOGLE_APPLICATION_CREDENTIALS="<abs path>\tap-testing-env-8cd7d5735154.json"

  # dry-run 10 条
  python evals/_llm_intent_label.py --n 10 --concurrency 5

  # 全量
  python evals/_llm_intent_label.py --n 0 --concurrency 20
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from google import genai
from google.genai import types

# ============================================================
# 1. 任务定义 prompt
# ============================================================

INTENT_DEFS = """\
你是图像生成场景的意图分类专家。每条用户 query 在画布 Agent 上触发了 gen_image。
请按以下 12 类给 query 打主意图标签（必须从中选一个）:

I01 局部改图: 只改主图里某一处具体元素（衣服/物体/文字/姿态等），保持主图整体不变。
I02 多图合成: 把多个参考主体（人/物）放进同一张新图。
I03 主体一致性生成: 保持人/角色/商品的身份外观，但生成新动作、新场景、新角度。
I04 风格/颜色/光影迁移: 主体内容不变，调整画风、色调、光影、氛围。
I05 背景/场景替换: 主体不变，换环境/背景。
I06 构图/尺寸/版式重排: 改比例、做横版/竖版、海报/封面、留白、平台适配。
I07 变体扩展: 基于现有图继续出多版方案，方向不变只换变量。
I08 系列图/分镜延展: 生成连续画面/分镜/故事板/同角色多镜头。
I09 修复增强: 高清化、去噪、修脸/手/字、去水印、补细节。
I10 纯理解/提示词反推: 用户希望 Agent 先理解图、写 prompt、给修改建议，不强求生成。
I11 叙事/创作驱动: ★ 用户用「剧本/小说/对话」式语言描述场景或新一帧画面，
    例如「在 X 时候 Y 应该 Z」「让镜头转向...」「图中 X 错了，应该 Y」。
    这类语言不是产品规格描述，常见于长篇创作会话。
AMB 模糊: 极简延续指令（"好"/"go on"/"重新生成"），或意图无法判断。
"""

SESSION_ROLE_DEFS = """\
此外，每条 query 还要标注「会话角色」(L2):
- first_request: 这是会话首次需求或开启新主题。
- iterative_revision: 基于上一轮结果指出问题、要求修改（可能含「图中 X 错了」「应该 Y」）。
- continuation: 极简触发上一轮延续（"好"/"go on"/"继续"），意图全在上下文。
- comment_complaint: 用户在评论/质疑/吐槽，未明确给指令（"为什么变了"）。
- context_supplement: 用户在补背景信息（"刚才忘了告诉你..."）。
"""

FEW_SHOT = """\
示例:
Query: "把这张图里人物的衣服换成黑色西装，其他都不要动"
→ {"primary_intent":"I01","secondary_intents":[],"session_role":"first_request",
   "is_narrative_style":false,"confidence":0.95,
   "reasoning":"产品语言式局部改图，明确保留其他"}

Query: "图中熊往上走但应该往下走"
→ {"primary_intent":"I11","secondary_intents":["I01"],"session_role":"iterative_revision",
   "is_narrative_style":true,"confidence":0.9,
   "reasoning":"叙事性指出错误，本质局部改图"}

Query: "好，go on"
→ {"primary_intent":"AMB","secondary_intents":[],"session_role":"continuation",
   "is_narrative_style":false,"confidence":0.95,
   "reasoning":"极简延续指令，意图在上下文"}

Query: "把这张图改成日系胶片风"
→ {"primary_intent":"I04","secondary_intents":[],"session_role":"first_request",
   "is_narrative_style":false,"confidence":0.95,
   "reasoning":"明确风格迁移"}
"""

SYSTEM_INSTRUCTION = INTENT_DEFS + "\n" + SESSION_ROLE_DEFS + "\n" + FEW_SHOT + """
任务规则:
1. primary_intent 必须从 [I01-I11, AMB] 中选一个，且只选一个。
2. secondary_intents 是同时合理的次要意图（不含 primary），可空。
3. session_role 必须从给定 5 个枚举中选一个。
4. is_narrative_style: 用户语言是叙事/创作风格则 true，产品规格风格则 false。
5. reasoning 用中文，≤30 字，给最关键的判断依据。
6. confidence: 你对 primary_intent 的把握，0~1 浮点。

只输出 JSON，不要其他文字。
"""


# 强约束的 schema
RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "primary_intent": {
            "type": "STRING",
            "enum": ["I01", "I02", "I03", "I04", "I05", "I06",
                     "I07", "I08", "I09", "I10", "I11", "AMB"],
        },
        "secondary_intents": {
            "type": "ARRAY",
            "items": {"type": "STRING",
                      "enum": ["I01", "I02", "I03", "I04", "I05", "I06",
                               "I07", "I08", "I09", "I10", "I11"]},
        },
        "session_role": {
            "type": "STRING",
            "enum": ["first_request", "iterative_revision", "continuation",
                     "comment_complaint", "context_supplement"],
        },
        "is_narrative_style": {"type": "BOOLEAN"},
        "confidence": {"type": "NUMBER"},
        "reasoning": {"type": "STRING"},
    },
    "required": ["primary_intent", "secondary_intents", "session_role",
                 "is_narrative_style", "confidence", "reasoning"],
}


# ============================================================
# 2. 客户端 + 调用
# ============================================================

def make_client() -> genai.Client:
    cred_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if not cred_path or not Path(cred_path).exists():
        raise RuntimeError(
            "请设置 GOOGLE_APPLICATION_CREDENTIALS 指向 service-account JSON")
    project = "tap-testing-env"
    location = "global"
    print(f"  ▸ Vertex AI: project={project} location={location}")
    return genai.Client(vertexai=True, project=project, location=location)


async def label_one(
    client: genai.Client,
    sample: dict,
    sem: asyncio.Semaphore,
    model: str = "gemini-2.5-flash",
    max_retry: int = 3,
) -> dict:
    """单条打标，含重试。"""
    query = (sample.get("query") or "")[:1500]  # 截断保护
    user_prompt = f"Query: {query}"

    async with sem:
        for attempt in range(max_retry):
            last_err = None
            last_raw = None
            try:
                resp = await asyncio.to_thread(
                    client.models.generate_content,
                    model=model,
                    contents=user_prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_INSTRUCTION,
                        response_mime_type="application/json",
                        response_schema=RESPONSE_SCHEMA,
                        temperature=0.0,
                        max_output_tokens=2048,
                        thinking_config=types.ThinkingConfig(thinking_budget=0),
                    ),
                )
                last_raw = resp.text
                if not last_raw:
                    finish = ""
                    try:
                        finish = str(resp.candidates[0].finish_reason)
                    except Exception:
                        pass
                    raise ValueError(f"empty response (finish_reason={finish})")
                data = json.loads(last_raw)
                return {
                    "run_id": sample["run_id"],
                    "ok": True,
                    "label": data,
                    "attempt": attempt + 1,
                }
            except Exception as e:
                last_err = e
                if attempt == max_retry - 1:
                    return {
                        "run_id": sample["run_id"],
                        "ok": False,
                        "error": f"{type(e).__name__}: {str(e)[:200]}",
                        "raw": (last_raw or "")[:500],
                        "attempt": attempt + 1,
                    }
                await asyncio.sleep(1 + attempt)
    return {"run_id": sample["run_id"], "ok": False, "error": "unreachable"}


# ============================================================
# 3. 主流程
# ============================================================

async def run(args):
    src = Path(args.src)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    # ── 加载样本，只保留 ref-dep ──
    rows = [json.loads(line) for line in src.open(encoding="utf-8")]
    ref_dep = [r for r in rows if r.get("is_ref_dep")]
    print(f"\n样本: {len(rows)} 全量, {len(ref_dep)} ref-dependent")

    # ── 断点续传：跳过已 ok 的（fail 的会重试）──
    done_ids = set()
    if out.exists():
        if args.overwrite:
            out.unlink()
            print(f"  --overwrite：已清空 {out}")
        else:
            for line in out.open(encoding="utf-8"):
                try:
                    rec = json.loads(line)
                    if rec.get("ok"):
                        done_ids.add(rec["run_id"])
                except Exception:
                    continue
            print(f"  续传: 已 ok 完成 {len(done_ids)} 条，仅跑剩余 + 失败重试")

    pending = [r for r in ref_dep if r["run_id"] not in done_ids]
    if args.n > 0:
        pending = pending[: args.n]
    print(f"  本次待打标: {len(pending)} 条")
    if not pending:
        print("  全部完成，退出。")
        return

    # ── 构建 client ──
    client = make_client()

    sem = asyncio.Semaphore(args.concurrency)
    n_done = 0
    n_ok = 0
    n_fail = 0
    t_start = time.time()

    # 写文件锁（asyncio 串行追加）
    write_lock = asyncio.Lock()

    async def task(s):
        nonlocal n_done, n_ok, n_fail
        result = await label_one(client, s, sem, model=args.model)
        async with write_lock:
            with out.open("a", encoding="utf-8") as f:
                f.write(json.dumps(result, ensure_ascii=False) + "\n")
            n_done += 1
            if result.get("ok"):
                n_ok += 1
            else:
                n_fail += 1
            if n_done % max(1, args.print_every) == 0 or n_done == len(pending):
                elapsed = time.time() - t_start
                rate = n_done / max(0.01, elapsed)
                eta = (len(pending) - n_done) / max(0.01, rate)
                print(f"  [{n_done}/{len(pending)}] ok={n_ok} fail={n_fail} "
                      f"rate={rate:.1f}/s eta={eta:.0f}s")

    print(f"  开始并发打标（concurrency={args.concurrency}, model={args.model}）...")
    await asyncio.gather(*(task(s) for s in pending))

    elapsed = time.time() - t_start
    print(f"\n完成: {n_ok} ok / {n_fail} fail，总耗时 {elapsed:.1f}s "
          f"(平均 {n_done/max(0.01,elapsed):.1f}/s)")
    print(f"  输出: {out}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="evals/output/ref_intent_v1/ref_intent_samples.jsonl")
    ap.add_argument("--out", default="evals/output/ref_intent_v1/llm_labels.jsonl")
    ap.add_argument("--model", default="gemini-3.1-flash-lite")
    ap.add_argument("--n", type=int, default=10,
                    help="只打标前 N 条（dry-run 用），0 = 全量")
    ap.add_argument("--concurrency", type=int, default=10)
    ap.add_argument("--overwrite", action="store_true",
                    help="忽略已存在的 jsonl，重新打标")
    ap.add_argument("--print-every", type=int, default=10)
    args = ap.parse_args()

    asyncio.run(run(args))


if __name__ == "__main__":
    main()
