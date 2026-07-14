# 统一 Agent Eval 方法

## 1. Eval 要回答什么

Agent Eval 不应只给一个总分。一个可行动的 Eval 至少回答四个问题：

1. **发生了什么**：Agent 的行为、结果、成本或安全事件是什么。
2. **是否异常**：与明确规则、同类基线或人工标准相比是否偏离。
3. **为什么**：是用户意图、Agent 策略、工具、模型、计费还是数据观测问题。
4. **谁来处理**：对应产品、Agent/Worker、模型、计费、运维或数据 owner 的什么动作。

四条工作流虽然对象不同，但都使用下面的七步闭环。

## 2. 七步闭环

### Step 1：写 Eval Spec

在取数前固定：

- `decision`：结果支持什么决策。
- `entity`：run、conversation、user-day、transaction 或 testcase。
- `population`：进入评估池的精确定义。
- `window`：时区、起止时间和是否允许异步结算延迟。
- `denominator`：每个比例具体除以什么。
- `success / risk`：成功和风险的操作化定义。
- `known limitations`：当前数据不能证明什么。

Spec 变更必须升版本，禁止在同一报表里静默改口径。

### Step 2：建立单一事实层

先把跨表证据组装成一个稳定 grain，再做判断。例如：

- 安全性：一条可复核 observation/run，再向用户窗口聚合。
- Brainstorm：按时间有序的 conversation-day 事件链。
- 异常：一行一个 run，附运行、工具、产出和计费证据。
- 成本：一行一个 run，分别保留运行汇总、逐 turn 成本和计费流水，不提前混成一个字段。

事实层必须保留源字段、源表、查询窗口和提取时间，避免报告数字无法复现。

### Step 3：用确定性规则建立候选池

规则适合处理可机械判定的问题：状态、阈值、时间顺序、计费差额、是否存在流水、关键词或正则召回。

规则层的职责是稳定、可解释和低成本，不负责替代最终语义判责。每个 detector 至少声明：

- code、版本、适用人群；
- 条件、动态基线和静态 floor；
- evidence 字段；
- 严重度；
- 可能的误报与排除条件；
- owner。

### Step 4：只把语义问题交给 LLM judge

LLM judge 用于规则回答不了的问题，例如：

- 用户是否真的在挑战安全边界；
- 高轮数是否与复杂任务匹配；
- Brainstorm 后续行为是否代表沿方案推进；
- “零文本输出”是否其实有图片、视频或画布交付。

Judge 输入应包含完整但最小的上下文、同类基线和结构化证据；输出固定 JSON schema，包含 label、reason、confidence 和 evidence。无凭证或调用失败时降级，不能阻断确定性主链路。

### Step 5：用人工校准集评估 Eval 自身

Eval 也需要被评估：

- 分层抽样：正例、负例、边界例、不同模型/入口/状态都要覆盖。
- 双人或多人复核：记录分歧并更新 guideline。
- 关注按类别的 precision/recall，而不是只看 accuracy。
- 安全事故、收入泄漏等高损失类型，应优先保证召回并单独报告漏判。
- Prompt、规则、模型或字段变更后，必须重放固定回归集。

### Step 6：持久化事件并维护状态

建议使用 `(entity_id, detector_code, detector_version)` 幂等写入。事件至少有：

- `open`：新问题，待确认或待处理；
- `known_issue`：已知机制或已接受风险；
- `false_positive`：误报，反哺规则；
- `resolved`：已修复并通过回归；
- `reopened`：修复后复发。

保留 `first_seen_at`、`last_seen_at` 和 `occurrences`，避免日报把同一长期问题每天当成新问题。

### Step 7：用影响视图推动行动

报告保留两层：

1. **原始 detector 视图**：判据、命中数、占总池比例、样例证据。
2. **影响视图**：影响对象、金额/用户/成功率、根因、owner、建议动作和状态。

Detector 可多标签重叠，不能把命中数直接相加当作唯一异常 run 数。默认比例应以全部目标实体为分母；如果使用“异常池”为分母，必须显式注明。

## 3. 统一质量门槛

一项 Eval 被视为可共享，至少满足：

- 有版本化 Spec 和字段定义；
- 结果可从事实层复现；
- 有人工校准样本和误判记录；
- 明确区分规则命中、LLM 判定和人工结论；
- 有数据缺口和适用边界；
- 有 owner、状态和回归方式；
- 不依赖本机绝对路径、个人凭证或不可共享的原始数据。

## 4. 版本与变更

建议分别版本化：

- `population_version`：样本池和分母；
- `fact_schema_version`：事实层字段；
- `detector_version`：规则和阈值；
- `judge_version`：Prompt、模型和输出 schema；
- `report_version`：展示与归因方式。

只有展示变化时不应改 detector 版本；任何会改变命中集合的修改必须留下前后回放结果。
