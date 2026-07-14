# Jacob · Agent Eval 方法库

这套材料沉淀 TapNow 已经跑通的四类 Agent Eval 方法：

1. [安全性 Eval](./evals/security/README.md)：识别用户是否挑战安全边界、Agent 是否守住，并沉淀回归与红队用例。
2. [Brainstorm 功能 Eval](./evals/brainstorm/README.md)：用可观测事件判断功能是否被使用、是否产生价值、在哪一层流失。
3. [Agent 异常 Eval](./evals/anomaly/README.md)：以 run 为事实单元，结合动态基线、规则 detector 和语义判因发现异常。
4. [Agent 成本 Eval](./evals/cost/README.md)：对齐运行、逐 turn 与计费流水，评估成本完整性、计费正确性和高成本尾部效率。

## 先读什么

- 想理解共同方法：读 [统一 Agent Eval 方法](./docs/00-unified-eval-method.md)。
- 想知道当前哪些部分成熟：读 [四条工作流地图](./docs/01-workstream-map.md)。
- 想新增 Eval：复制 [Eval Spec 模板](./evals/_shared/eval-spec-template.md)。
- 想统一落库或交换结果：使用 [Eval 结果契约](./evals/_shared/result-contract.md)。

## 共同原则

- 先写清评估问题、对象、时间窗和分母，再计算指标。
- 事实层只保存可复核证据；规则负责稳定筛选，LLM 只处理语义判断。
- 规则命中是候选，不自动等于真实问题；需要校准集、人工复核和状态回写。
- 每条结论都能回到具体 run、conversation、transaction 或脱敏 fixture。
- 报告既保留 detector 原始视图，也给出影响、根因、owner 和建议动作。
- 真实 prompt、用户 ID、数据库结果、HTML 日报和凭证默认不入仓。

## 仓库边界

本目录只存方法、定义、判据和模板，不存线上原始数据。运行产物建议写到未跟踪的 `outputs/`，敏感配置只通过环境变量注入。
