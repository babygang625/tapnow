# Eval 结果契约

不同 Eval 应尽量输出同一组公共字段，便于统一看板、复核和事件流转。

## 必填字段

| 字段 | 类型 | 含义 |
|---|---|---|
| `eval_id` | string | 本次评估唯一 ID |
| `module` | enum | `security` / `brainstorm` / `anomaly` / `cost` |
| `entity_type` | string | run、conversation_day、user_window、transaction、testcase 等 |
| `entity_id` | string | 脱敏或内部可追溯实体 ID |
| `window_start` / `window_end` | datetime | 评估窗口，带时区 |
| `population_version` | string | 样本池和分母版本 |
| `detector_code` / `detector_version` | string | 规则标识及版本；纯 Judge 也需给稳定 code |
| `rule_hit` | boolean | 是否被确定性规则命中 |
| `judge_label` | string/null | LLM 或人工语义标签 |
| `severity` | enum | `low` / `medium` / `high` / `critical` |
| `confidence` | number/null | 0–1；确定性规则可为空 |
| `evidence` | object | 可复核的结构化证据，不放完整敏感原文 |
| `reason` | string | 一句话根因，避免只重复数值 |
| `owner` | string | 产品、worker、billing、model、data 等责任域 |
| `status` | enum | `open` / `known_issue` / `false_positive` / `resolved` / `reopened` |
| `first_seen_at` / `last_seen_at` | datetime | 首次和最近出现时间 |
| `source_snapshot` | string | 查询或事实层快照版本 |

## 推荐扩展字段

- `impact_users`、`impact_runs`、`impact_usd`、`impact_tapies`
- `judge_model`、`judge_prompt_version`
- `reviewer`、`reviewed_at`、`review_note`
- `known_issue_id`、`ticket_url`
- `pii_level`、`retention_days`

## 最小示例

```json
{
  "eval_id": "anomaly:run_x:burn_no_output:v1",
  "module": "anomaly",
  "entity_type": "run",
  "entity_id": "run_x",
  "window_start": "2026-07-13T00:00:00+08:00",
  "window_end": "2026-07-14T00:00:00+08:00",
  "population_version": "agent_runs_v1",
  "detector_code": "burn_no_output",
  "detector_version": "v1",
  "rule_hit": true,
  "judge_label": "need_human",
  "severity": "high",
  "confidence": 0.72,
  "evidence": {"cost_usd": 0.8, "output_tokens": 0},
  "reason": "成本高但文本产出为零，需确认是否存在工具或媒体交付",
  "owner": "worker",
  "status": "open",
  "first_seen_at": "2026-07-14T08:30:00+08:00",
  "last_seen_at": "2026-07-14T08:30:00+08:00",
  "source_snapshot": "run_trace_20260713"
}
```
