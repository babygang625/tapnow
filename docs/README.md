# 文档索引

> 想找什么先看这里。按"我现在想做什么"分组。

## 🔭 总览 / 方法论

| 文档 | 给谁看 | 一句话 |
|---|---|---|
| [`canvas_agent_evals_design.md`](canvas_agent_evals_design.md) | 工程 / 数分 | Kai 的 evals 主设计文档 (OSM 三维框架 / 评测层次划分) |
| [`evals-workflow.html`](evals-workflow.html) | 跨团队 | 4 阶段 evals 全流程示意 (error analysis → 构建 → 落地 → 验证迭代)，可视化 |

## 📐 Taxonomy / 标准

| 文档 | 给谁看 | 一句话 |
|---|---|---|
| [`06-reference-intent-taxonomy.md`](06-reference-intent-taxonomy.md) | PM + 工程 | PM 写的 reference-dependent image generation 11 类意图体系（I01-I10 + ambiguous）|
| [`standard_case_drafts.md`](standard_case_drafts.md) | 工程 | 2 条 fixture 模板（multi_ref + local_edit），用于阶段 3 的 evaluator |
| [`labeling-guideline.md`](labeling-guideline.md) | PM | 给 PM 的标注 1-pager（边界 / 流程 / observation 模板）|

## 🚀 部署

| 文档 | 给谁看 | 一句话 |
|---|---|---|
| [`cloud-deployment-plan.md`](cloud-deployment-plan.md) | 工程 + 数仓 | annotation_tool 云端部署改造方案 (PG + Docker + 飞书 SSO) |

## 📊 真实数据分析报告 (scenarios/)

| 文档 | 给谁看 | 一句话 |
|---|---|---|
| [`scenarios/reference-intent-real-distribution-for-pm.md`](scenarios/reference-intent-real-distribution-for-pm.md) ★ | **PM** | 14 天 7596 条 query 真实分布 + PM taxonomy 完备性结论 (PM-friendly) |
| [`scenarios/reference-intent-classification.md`](scenarios/reference-intent-classification.md) | 工程 | 完整技术报告（含 multi-label / 共现 / borderline 候选 / 各 intent 样例）|
| [`scenarios/archive/`](scenarios/archive/) | 历史归档 | 旧版 OSM v1 时期的报告（image-edit/create/intent-failure-recall），方法论已过时 |

---

## 推荐阅读路径

### 新人加入项目，按这个顺序读

1. `canvas_agent_evals_design.md` § 0 (评测的边界)
2. `evals-workflow.html` (整体流程感)
3. `06-reference-intent-taxonomy.md` (image 任务怎么分类)
4. `scenarios/reference-intent-real-distribution-for-pm.md` (真实数据现状)
5. 看代码: `../reference_intent/`、`../annotation_tool/`

### PM 想看 evals 当前进展

→ `scenarios/reference-intent-real-distribution-for-pm.md`

### 工程想给某个 intent 写 evaluator

1. `06-reference-intent-taxonomy.md` 看该 intent 的"评估重点"
2. `standard_case_drafts.md` 看 fixture 模板
3. 跟 `scenarios/reference-intent-classification.md` 里该 intent 的真实样例对照

### 想修改 evals 流程定义

→ 编辑 `evals-workflow.html` (HTML，可视化)
