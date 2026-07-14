# Agent 成本 Eval

## 1. 目标

Agent 成本 Eval 分开回答四类问题：

1. **记录完整性**：运行汇总是否漏记成本；
2. **计费正确性**：应扣、实扣、取整和价格映射是否正确；
3. **收入风险**：是否存在漏扣、少扣或不支持模型的 fail-open；
4. **资源效率**：高成本 run 是否产生与任务体量匹配的价值。

这四类问题的 source of truth 不完全相同，不能用一个 `total_cost_usd` 包办。

## 2. 三层成本证据

| 层 | 典型来源 | 用途 | 注意 |
|---|---|---|---|
| 运行汇总 | `agent_runs.total_cost_usd` | 日常观测、run 级分布、画布/会话分析 | 失败链路可能未回写，属于观测字段 |
| 逐 turn / 调用 | `agent_run_turns`、LLM call logs、proxy usage | 重建内部实际消耗、定位哪一轮烧钱 | 需确认覆盖率和模型价格版本 |
| 计费流水 | `tapies_transactions` completed rows | 客户应扣/实扣、最终价格路径、收入对账 | 要处理配额、余额、取整和异步落账 |

事实层必须分别保留 `observed_run_cost`、`turn_cost`、`sdk_actual_cost`、`computed_cost`、`effective_cost`、`requested_tapies` 和 `charged_tapies`。只有在展示层才能按问题选择字段。

## 3. 标准对账流程

### Step 1：固定 cohort

- 精确模型名或版本，不用宽泛 substring；
- 固定环境、时区和 run 创建窗口；
- 如有实验，使用 experiment/cohort ID；
- 先抽样验证 schema 和 join key，再做全量。

### Step 2：以 run 为锚聚合

- 运行和逐 turn 表按 `run_id` 聚合；
- 计费流水按 `reference_id` 中确认过的 run key 聚合；
- 一个 run 可对应多条 `CONSUME` / `QUOTA_CONSUME`，先聚合再比较；
- 保留未匹配的左右两侧记录，不能只做 inner join。

### Step 3：处理异步结算

Run 窗口与计费查询窗口不同：计费窗口要覆盖 run 后的结算延迟，并在判断漏扣前应用 grace period。状态不是是否计费的替代条件。

### Step 4：逐项校验

- **coverage**：run 是否有逐 turn 成本和完成计费流水；
- **observation gap**：run 汇总与逐 turn/计费成本差异；
- **price mapping**：service type、模型版本、汇率、markup、quota 策略是否命中预期版本；
- **rounding**：最终 charged 是否符合计费中心规定的取整；
- **balance**：requested > charged 是否由余额不足导致；
- **duplicate/missing**：重复扣费、零扣费、缺流水和孤儿流水。

### Step 5：下钻高成本尾部

按模型计算 P50/P90/P95/P99 和静态金额档位。对尾部 run 再按成功、失败、取消、等待、产出和工具失败拆分。高成本本身不是异常；需判断任务规模与产出是否匹配。

## 4. 核心一致性检查

| 检查 | 条件 | 解释 |
|---|---|---|
| 运行观测缺失 | run 汇总为 0，但逐 turn 或计费成本 > 0 | 多为收尾/观测链路缺口，不能当真实零成本 |
| 疑似漏扣 | 内部成本 > 0，过 grace period 仍无完成流水 | 收入风险，需计费 owner 复核 |
| 少扣 | requested > charged | 单列余额不足等已知机制，不与新异常混合 |
| 价格不一致 | charged 与有效价格路径不符 | 检查模型映射、汇率、markup、取整 |
| 孤儿流水 | 有计费但无法关联 run | join key、环境或链路完整性问题 |
| 高成本低价值 | 高于同模型尾部阈值且失败/取消/无交付 | 资源效率问题，需结合完整 trace |

## 5. 指标与分母

- `billing_coverage = 有完成计费流水的应计费 run / 全部应计费 run`
- `turn_cost_coverage = 有逐 turn 成本的 run / 全部目标 run`
- `observation_gap_rate = run 汇总与可信明细不一致的 run / 可对账 run`
- `leak_rate = 过结算窗仍无流水的有成本 run / 全部有成本 run`
- `undercharge_rate = requested > charged 的流水或 run / 全部完成扣费流水或 run`
- `tail_cost_rate = 超过同模型 P99 或业务 floor 的 run / 该模型全部 run`
- `high_cost_low_value_rate = 尾部中失败、取消或无可验证交付的 run / 全部尾部 run`

分母必须与 grain 一致：流水级金额差异和 run 级异常率不能混在同一个比例里。

## 6. 风险决策原则

- 用户最终扣费以计费中心完成流水及其有效价格路径为准；运行汇总用于观测，不替代账本。
- 当运行观测与计费有效成本不一致时，先保护收入完整性，同时把差异作为观测缺口修复。
- 余额不足导致的少扣是已知商业机制时，应单独展示规模和影响，不伪装成未知系统 bug。
- 新模型上线前必须回归 service mapping、价格版本、预扣/后扣、配额和异常路径，防止 unsupported model 静默放行。

## 7. 已知边界

- 不同环境可能只有部分表或不同模型映射，结论必须注明环境。
- 宽泛模型匹配可能把相邻版本混入同一 cohort。
- 内部实际成本、计算成本、有效收费成本和用户实扣不是同一个概念。
- 计费异步会制造短时“假漏扣”；必须等 grace period。
- 仅凭金额无法判断价值，需要任务意图和工具/媒体交付证据。
