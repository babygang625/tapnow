# Agent 异常 Eval

## 1. 目标

把散点式排查变成可复现、可判因、可流转的异常事件：

`源表 → run 事实层 → 分模型基线 → detector → 轨迹回捞 → 语义判因 → 事件状态 → 报告/派单`

## 2. run 事实层

一行一个 `run_id`，至少保留：

- 身份与上下文：conversation、request、user/org（展示时脱敏）、canvas、model；
- 运行：status、result subtype、stop reason、error、turns、duration；
- 工具：调用数、失败数、重复失败、主导工具、orphaned；
- 产出：文本 token、图片/视频任务、画布/文件写入；
- 成本：运行汇总、逐 turn 成本、计费中心成本；
- 计费：流水数、应扣、实扣、余额、结算时间；
- 时间：run 创建、完成、计费落账、当前 age。

不要把所有成本提前合成一个字段。报告可以选择展示成本，但事实层必须保留各来源，便于发现观测缺失。

## 3. 分模型动态基线

按模型分别计算 turns、duration、cost 的 P95/P99。Detector 使用：

`threshold = max(model_baseline, static_floor)`

动态基线避免把不同模型放在同一水位比较；静态 floor 避免小样本模型的 P99 过低。生产应使用滚动窗口，并给低样本模型设置 fallback cohort。

## 4. 七类成熟 detector

| code | 判据 | 主要风险 | 典型误报/排除 |
|---|---|---|---|
| `leak` | 内部成本 > 0，超过结算宽限期后仍无完成计费流水 | 收入泄漏 | 异步后计费尚未落账 |
| `undercharge` | requested > charged | 少扣费 | 余额不足属于已知机制，应与新计费异常分开 |
| `extreme_turns` | turns ≥ max(模型 P99, floor) | 兜圈、复杂度失控 | 合理的大任务 |
| `extreme_duration` | duration ≥ max(模型 P99, floor) | 卡死、等待、超时 | 合理长任务或外部生成等待 |
| `idle_zombie` | 长耗时且文本 output token 为 0 | 空转 | 已通过图片/视频/画布完成交付 |
| `burn_no_output` | 高成本且文本 output token 为 0 | 烧钱无产出 | 工具交付未接入事实层 |
| `hard_fail` | 执行期错误必报，或有显著成本的错误 | 高损失失败 | 低成本琐碎错误噪声 |

具体 floor 是运行参数，不应写死为永久业务标准。每次调整需回放前后命中和误报。

## 5. 规则判因与 LLM 判因

计费类优先确定性判因，不需要 LLM：是否有流水、应扣与实扣差额、是否超过结算窗都可直接验证。

执行和产出类在候选池上补语义 Judge。输入包括：

- 当前及必要的前序用户意图；
- 本次 turns、耗时、成本、产出；
- 同模型基线；
- 工具失败、重复失败、结束状态；
- 命中的 detector 与规则初判。

输出建议固定为：`intent`、`task_scale`、`resource_match`、`verdict`、`severity`、`why`、`confidence`。Judge 失败应降级为 `need_human`，不能阻断规则层。

## 6. 报告与分母

报告至少同时提供：

1. detector 原始列表；
2. 产品、工程、计费/商业、运维、模型、数据质量的影响视图。

默认展示“命中 run / 全部目标 run”，并明确 detector 多标签可重叠。另给去重异常 run 数，禁止把各 detector 命中数直接相加。

每个重点问题写清：发生了什么、为什么重要、当前证据、可能根因、owner、下一步动作。只罗列数字不构成判因。

## 7. 事件生命周期

用 `(run_id, detector_code, detector_version)` 幂等写入，保留首次/最近出现、次数、人工状态和 known issue。日报默认突出：

- 新出现；
- 严重度上升；
- 已知问题之外的新根因；
- 修复后复发；
- 高金额或大面积影响。

## 8. 已知边界

- `agent_runs.total_cost_usd=0` 可能是观测缺失，不代表真实零成本。
- `output_tokens=0` 只代表零文本 token，不代表没有媒体或工具交付。
- waiting/cancelled 等状态本身不等于漏扣，必须等待结算并查流水。
- 当日 P99 会受当日异常污染，生产应使用滚动历史基线。
- Detector 是多标签，不是互斥分类。
