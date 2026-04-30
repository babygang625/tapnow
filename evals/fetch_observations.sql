-- ============================================================
-- 画布 Agent Evals — 观察记录原始数据拉取
-- ============================================================
--
-- 输出：每行 = 一条 agent run（对应 ObservationRecord 的原始素材）
--
-- 字段覆盖（对照 canvas_agent_evals_design.md §3.2）：
--
--   input 块：
--     user_query             ← agent_worker_runs.query
--     canvas_state_before    ← agent_llm_call_logs.user_content_blocks
--                              ⚠️ compact 后为摘要版，非完整快照
--     canvas_state_after     ← 同对话下一轮的 user_content_blocks（LEAD 代理）
--                              ⚠️ 最后一轮为 NULL；中间有 compact 时精度下降
--
--   agent_behavior 块：
--     turns                  ← agent_llm_call_logs.turns（JSON）
--                              Python 端解析以下子字段：
--                              - turns[].tool_calls         → tool_calls + args
--                              - turns[].output_text        → agent_response_text
--                              - turns[].output_thinking    → thinking_content
--     session_status         ← agent_worker_runs.status
--     round_count            ← agent_worker_runs.conversation_run_seq
--     total_latency_ms       ← agent_runs.duration_ms
--     total_cost_usd         ← agent_runs.total_cost_usd
--     stop_reason            ← agent_runs.stop_reason
--
--   元数据：
--     run_id / conversation_id / canvas_id / user_id / org_id
--     model_id / created_at
--
--   ❌ 当前无法获取（需研发埋点）：
--     system_prompt_snapshot / tool_schema_snapshot
--     tool_call_validation_status / memory_load_events
--     latency_breakdown（只有总耗时，无 LLM/工具分项）
--     retry_attempts
--
-- 用法：
--   调整底部 WHERE 时间窗口 + LIMIT，直接在 ADB 执行或通过 adb_tool.query() 调用
--   建议先跑 LIMIT 100 验证字段，再放量
-- ============================================================


WITH base AS (
    SELECT
        -- ── 元数据 ──────────────────────────────────────────
        r.id                                        AS run_id,
        r.conversation_id,
        r.canvas_id,
        ar.user_id,
        ar.org_id,
        r.created_at,

        -- ── input 块 ────────────────────────────────────────
        LEFT(r.query, 2000)                         AS user_query,
        l.user_content_blocks                       AS canvas_state_before,

        -- ── agent_behavior 块（JSON，Python 端解析 tool_calls / output_text / thinking）
        l.turns,

        -- ── agent_behavior 标量字段 ──────────────────────────
        r.status                                    AS session_status,
        r.conversation_run_seq                      AS round_count,
        ar.duration_ms                              AS total_latency_ms,
        ar.total_cost_usd,
        ar.stop_reason,

        -- ── LLM 层字段 ────────────────────────────────────────
        r.model                                     AS model_id,

        -- ── canvas_state_after（代理：同对话下一轮的 canvas_state_before）──
        -- 注意：最后一轮 = NULL；对话中有 compact event 时下一轮快照可能为摘要
        LEAD(l.user_content_blocks) OVER (
            PARTITION BY r.conversation_id
            ORDER BY     r.conversation_run_seq
        )                                           AS canvas_state_after_proxy

    FROM saas.agent_worker_runs r
    JOIN saas.agent_llm_call_logs l
        ON l.run_id = r.id
    LEFT JOIN saas.agent_runs ar
        ON ar.run_id = r.id

    WHERE r.canvas_id  NOT LIKE '%smoke%'
      AND r.deleted_at IS NULL
      AND r.query      IS NOT NULL
      AND r.query      != ''
      -- ── 时间窗口（按需调整）────────────────────────────────
      AND DATE(r.created_at) >= DATE_SUB(CURDATE(), INTERVAL 14 DAY)
)

SELECT *
FROM   base
-- ── 可选：只看某个对话段，方便抽样验证 ──────────────────────
-- WHERE conversation_id = 'xxxx'
-- ── 可选：只看有工具调用的 run（M != 纯文本）───────────────
-- WHERE turns LIKE '%gen_image%' OR turns LIKE '%gen_video%'
LIMIT  1000;
