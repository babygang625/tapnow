# Labeling — L3 业务结果人审池

> 关联：[`docs/05-multi-layer-design.md`](../docs/05-multi-layer-design.md) §4 L3 层设计  
> 标注 schema：[`SCHEMA.yaml`](./SCHEMA.yaml)

L3 评测要回答的问题是机器无法自动判定的：**用户的实际任务被解决了吗？质量是几分？**——必须 PM / 业务人审。本目录是这个人审池的工程实现。

## 1. 目录结构

```
labeling/
├── README.md           ← 本文档
├── SCHEMA.yaml         ← 标注字段定义（v0.1）
├── pending/            ← 待标注（自动生成，按场景分组）
│   ├── _index.json
│   ├── text-discuss/
│   ├── text-query/
│   ├── image-create/
│   ├── image-edit/
│   └── video-edit/
├── completed/          ← 已标注（按 labeler_id 分文件夹）
│   └── <labeler_id>/<conversation_id>.json
└── tools/              ← 标注辅助工具
    ├── prepare_pending.py     ← 从 ADB 抽样 + 生成 pending
    ├── label_cli.py           ← CLI 标注界面（极简，能在 90s/条 完成）
    └── compute_kappa.py       ← 一致性检验（Cohen's κ + Spearman）
```

## 2. 完整流程

```bash
# Step 1：抽样（首批 100 条，5 场景 × 20 条；保证 abandoned 也被抽到）
python labeling/tools/prepare_pending.py --per-scenario 20 --days 30

# Step 2：分发给 PM。每个 PM 在自己的 labeler_id 下标注：
python labeling/tools/label_cli.py --labeler-id pm_alice --scenario image-edit

# Step 3：跑双标一致性
python labeling/tools/compute_kappa.py

# Step 4：把 PM 标注作为 gold，校准 LLM-Judge（待 LLM 接入后实现）
# python labeling/tools/calibrate_judge.py
```

## 3. 设计要点

### 3.1 为什么是 conversation 级，不是 run 级

业务结果只能在一段对话最终结束时回看："这次用户想要的图最后拿到了吗？"——单 run 没这个完整信息。所以 1 标注 = 1 conversation。

`agent_worker_runs.conversation_id` 直接做 grouping。

### 3.2 为什么 abandoned 必须抽到

`mvp_eval` 的 SQL 限定了 `status='succeeded'`，所以历史跑分里**完全看不到 abandoned 样本**（详见 `03-results.md` §7.8）。但 abandoned 才是最严重的体验灾难——用户中途关页面 = 100% 没满意。

`prepare_pending.py` 必须 **强制保留 ≥ 20% 的 abandoned 样本**，让 PM 看真灾难，校准黄金标注。

### 3.3 标注负担控制

设计目标：**每条 90 秒以内**。

- 必填字段控制在 8 个以下（task_taxonomy 3 + human_judgment 4 + comment 1）
- 大部分字段是单选 enum，鼠标点击就行
- failure_modes 多选但不强制（默认空）
- gold_outcome.must_call_tools 可留空（不留空时才参与 intent 校准）

100 条 × 90s = 2.5 小时 = 1 PM 半天。这是首批可承受预算。

### 3.4 双标比例 = 20%

100 条里随机抽 20 条让另一个 PM 复标。计算：
- `task_completed` Cohen's κ
- `quality_score` Spearman ρ
- `failure_modes` Jaccard 相似度

阈值：κ ≥ 0.60 / ρ ≥ 0.65 才能上 LLM-Judge 校准。否则要重训标注人或细化 schema。

### 3.5 与 mvp_eval 6 维的映射

| 6 维 | L3 标注字段对照 |
|---|---|
| intent | `gold_outcome.must_call_tools` 与实际 tool_names 的命中率 |
| tool | `failure_modes` 含 `tool_loop` / `over_generation` |
| output | `gold_outcome.expected_artifacts` 与实际产出对比 |
| context_ref | `failure_modes` 含 `missing_context_ref` |
| user_followup | `human_judgment.user_satisfaction_signal` |
| latency | 不在标注范围（机器算 `total_duration_s` 即可） |

L3 数据出来后，可以反过来**校准 mvp_eval 的 6 维权重和阈值**。

## 4. 已知 Caveats

| Caveat | 影响 | 缓解 |
|---|---|---|
| PM 视角可能与真实终端用户不一致 | quality_score 偏向"专业判断" | 后续可加客户成功 / 销售视角的二审池 |
| 100 条样本太少做模型对比 | 单模型样本 < 20 不足以 confirm 模型差异 | 100 条仅做 Judge 校准；模型对比仍依赖 L1 fixture replay |
| failure_modes 枚举可能不全 | 新型失败模式被漏标 | 标注阶段允许 `other` + comment，季度 review 一次 enum |
| 涉及用户隐私 | conversation 含真实 query | 落到 completed/ 时去掉 user_id 之外的可识别信息 |
