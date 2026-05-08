# image-create 场景分布分析

> 生成时间: 2026-05-08 21:07  ·  数据源: `annotation_tool/data/annot.db`  ·  样本数: **18**  ·  时间窗: 最近 14 天

## TL;DR — 数据告诉我们的事

1. **6/18 (33%) 改图请求 Agent 没调 `read_canvas_nodes`** ——直接生图没看原图。这是 PM 草案最强硬规则，命中率 67%。

2. **8/18 (44%) conv 工具调用 > 20 次** ——工具死循环不是 edge case，是常态。Kai 03-results 发现的 Skill 24x bug 在这批数据里有 8 个变体。

3. **模型表现：deepseek 最稳（46% 干净 succeeded），deepseek 最差（failed 0%）。** 样本数 < 5 的模型不计入。

4. **黑名单工具仍在调用**：`Read` 5/18, `create_text_node` 4/18, `TodoWrite` 3/18。PM 草案期望全部 0%。

5. **「工具污染 = 坏」假设不成立**：污染组 failed 0%，干净组 failed 0%——差距 < 10pp，工具污染不预测失败。PM 这条规则该降级为 warning 而不是硬规则。

6. **0/18 (0%) 用户用 `{{node_id:xxx}}` 强引用画布**，剩下 100% 是「这张图改改」类模糊指代——这部分是 image-edit 高难度区。

7. **PM 硬规则覆盖率有限**：5/18 (28%) conv 完全合规（必调齐、无黑名单），但其中仍有 3/5 (60%) failed/abandoned——意味着 ~60% 真实失败 PM 硬规则识别不到，需要 Track B 人工 observation 补盲点。

> 方法论说明：v2 OSM 规则用「用户 query 是否引用画布」区分 edit/create，
> 不再用 canvas state（之前用 S 维度判断误标率 26-65%，已修复）。
> 详见 commit `65ee49c`。

## 0. OSM 定义

**image-create = (O=Derive, S=场景细化, M=生图)    — 新图：画布上还没有同类图节点时生成**

判定规则来自 `labeling/tools/prepare_pending.py:_classify_scenario`：

```python
if (O, M) == ('Derive', '生图'):
    return 'image-edit' if S == '修订' else 'image-create'
```

**信号源**:
- O 来自 tool_calls（调了 gen_image 类工具 = Derive）
- S 来自 canvas_state（已有 image 节点 = 修订；空画布 = 立项；其他 = 场景细化等）
- M 来自 tool_calls（调了 gen_image = 生图）

## 1. 各维度分布

### A. 样本基础  (n = 18)

**模型族分布**

| 模型 | 数量 | 占比 |
|---|---|---|
| deepseek | 13 | 72.2% |
| qwen | 4 | 22.2% |
| claude | 1 | 5.6% |

**自动难度估计分布**

| 难度 | 数量 | 占比 |
|---|---|---|
| medium | 11 | 61.1% |
| hard | 6 | 33.3% |
| easy | 1 | 5.6% |

**总时长分布（秒）**

- p50 = 693s  ·  p75 = 906s  ·  p90 = 1374s  ·  max = 2573s

**对话轮数分布**

- 平均 2.7 轮，中位数 2 轮
- 单轮 9 条
- 多轮（≥ 5） 2 条
- 多轮（≥ 10） 1 条

**最终状态分布**

- 含 abandoned: 10/18 (55.6%) ⚠️
- 含 failed:    0/18 (0.0%)
- 全部 succeeded: 8/18 (44.4%)

### A2. Agent 行为画像（任务怎么完成）

> 参考 [Kai 05-image-edit-profile.md](https://github.com/Tamar-Edge-AI/agent-eval/blob/kai/docs/05-image-edit-profile.md) 的分析框架。

**A2.1 工具调用总次数分布**

| 次数桶 | n | 占比 |
|---|---|---|
| 2-3 次 | 0 | 0.0% |
| 4-6 次 | 1 | 5.6% |
| 7-10 次 | 2 | 11.1% |
| >10 次 | 15 | 83.3% |

`mean=18.1, median=16, max=36`

**A2.2 工具类型命中率**

| 工具 | 总调用次数 | 命中样本 | 命中率 |
|---|---|---|---|
| `gen_image` | 74 | 18/18 | 100.0% |
| `read_canvas_nodes` | 54 | 12/18 | 66.7% |
| `Skill` | 36 | 15/18 | 83.3% |
| `generation_confirmation` | 31 | 17/18 | 94.4% |
| `analyze_media` | 26 | 10/18 | 55.6% |
| `create_text_node` | 24 | 4/18 | 22.2% |
| `Read` | 22 | 5/18 | 27.8% |
| `TodoWrite` | 16 | 3/18 | 16.7% |
| `create_media_node` | 12 | 2/18 | 11.1% |
| `Bash` | 8 | 2/18 | 11.1% |
| `fetch_inspiration` | 8 | 1/18 | 5.6% |
| `inspect_canvas` | 4 | 2/18 | 11.1% |
| `Glob` | 4 | 2/18 | 11.1% |
| `Write` | 4 | 1/18 | 5.6% |
| `update_canvas_node` | 2 | 1/18 | 5.6% |

**A2.3 工具序列模式**

| Pattern | 描述 | n | 占比 |
|---|---|---|---|
| **B_读+分析+生成** | read → analyze → gen_image，完整流程 | 10 | 55.6% |
| **D_无脑直生** | 不读 canvas、不分析、直接 gen_image | 6 | 33.3% |
| **A_读+生成** | read_canvas → gen_image，不分析 | 2 | 11.1% |

**A2.4 gen_image 调用次数**（直接的成本指标）

| 次数 | n | 占比 |
|---|---|---|
| 2 次 | 8 | 44.4% |
| 3-4 次 | 6 | 33.3% |
| ≥ 5 次 ⚠️ | 4 | 22.2% |

`mean=4.1 (排除 0 次), max=14`

### B. PM 视角：草案规则 + 标注反馈（合并）

> 整合 PM 在 `standard_case_drafts.md` 写的硬规则 + 实际标注时反馈的痛点。
> 重复的维度（如「不该调 Read/TodoWrite」）合并展示，不重复列出。

**B1. 必调工具命中率**（PM 草案: must_call_tools）

| 必调工具 | 命中率 | 期望 |
|---|---|---|
| `read_canvas_nodes` | 12/18 (66.7%) | 100% |
| `gen_image` | 18/18 (100.0%) | 100% |

**B2. 不该调用的工具命中**（合并: 工具污染 + 模态错配 + 修改类）

| 工具 | 出现率 | 期望 | 类型 |
|---|---|---|---|
| `gen_video` | 0/18 (0.0%) | 0% | 模态错配（image-edit 不该出视频） |
| `create_text_node` | 4/18 (22.2%) | 0% | 模态错配（image-edit 不该只出文本节点） |
| `update_canvas_node` | 1/18 (5.6%) | 0% | image-edit 不应原地改节点 |
| `delete_node` | 0/18 (0.0%) | 0% | 不该删除现有节点 |
| `Read` | 5/18 (27.8%) | 0% | 工具污染（通用 IDE 工具） |
| `Edit` | 0/18 (0.0%) | 0% | 工具污染 |
| `TodoWrite` | 3/18 (16.7%) | 0% | 工具污染 |
| `Write` | 1/18 (5.6%) | 0% | 工具污染 |
| `Bash` | 2/18 (11.1%) | 0% | 工具污染 |

**B3. 多轮迭代**（n_runs ≥ 2，关联 PM 反馈：多轮才会出现 prompt 不一致问题）

- 多轮 conversation: 9/18 (50.0%)

**B4. analyze_media 工具使用**（关联 PM 反馈：「analyze_media 会报错」）

- 调用过: 10/18 (55.6%)
- 调用过且某轮失败: 0/18 (0.0%)

**B5. 按模型族切分失败率**（关联 PM 反馈：「Qwen 写 prompt 不行」）

| 模型 | 总数 | 含 failed | 含 abandoned | succeeded only |
|---|---|---|---|---|
| deepseek | 13 | 0/13 (0.0%) | 7/13 (53.8%) | 6/13 (46.2%) |
| qwen | 4 | 0/4 (0.0%) | 2/4 (50.0%) | 2/4 (50.0%) |
| claude | 1 | 0/1 (0.0%) | 1/1 (100.0%) | 0/1 (0.0%) |

**B6. 至少一个 run 内部 failed**（关联 PM 反馈：「计费失败 / 工具报错」非 Agent 决策错误）

- 0/18 (0.0%)
> 这部分不是 evals 范畴（基础设施 / 计费），但污染了 task_completed 的判断。

**B7. 用户参数明示性**（PM 草案: 用户给的参数必须映射到结构化字段）

| 参数 | query 中提到 |
|---|---|
| 模型名（banana/midjourney/gpt-image…）| 2/18 (11.1%) |
| 尺寸/比例（4K / 21:9 / 横屏…）| 1/18 (5.6%) |
| 张数（X 张）| 2/18 (11.1%) |
> 用户**没**指定参数时（大多数情况），Agent 用默认值合理；
> 用户指定了参数时，必须映射到结构化字段——需 enrichment 才能算。

**B8. Clarify 行为**（PM 草案: 用户参数明确时不该 over_clarify）

- 反问过（调了 askuserquestion / ask_question）: 0/18 (0.0%)
- 反问 ≥ 2 次（疑似 over_clarify）: 0/18 (0.0%)

**B9. 综合：每条 conv 违反多少条 PM 硬规则**

| 违反数 | conv 数 |
|---|---|
| 0 | 4 |
| 1 | 8 |
| 2 | 4 |
| 3 | 2 |

### C. 新加观察维度（数据驱动）

**C1. query 含 `{{node_id:xxx}}` 占位符**（明确指定改哪张图）

- 0/18 (0.0%)
- 没有占位的多是模糊指代——是 image-edit 高难度区

**C2. first_query 长度分布**

- p50 = 69 字  ·  p75 = 161 字  ·  p90 = 300 字  ·  max = 300
- 短 query（≤ 20 字）: 3/18 (16.7%)
- 长 query（> 200 字）: 4/18 (22.2%)

**C3. 总工具调用次数分布**

- p50 = 16  ·  p75 = 23  ·  p90 = 30  ·  max = 36
- ≤ 3 次（极简）: 0/18 (0.0%)
- 4-10 次（正常）: 3/18 (16.7%)
- 11-20 次（偏多）: 7/18 (38.9%)
- > 20 次（怀疑死循环）⚠️: 8/18 (44.4%)

**C4. OSM 标 image-edit 但实际没调 gen_image**（OSM 误标信号）

- 0/18 (0.0%)

### D. 跨维度交叉洞察

**D1. 模型 × 多轮失败率**

| 模型 | 多轮(≥2) 总数 | 含 failed | 含 abandoned |
|---|---|---|---|
| qwen | 4 | 0/4 (0.0%) | 2/4 (50.0%) |
| deepseek | 5 | 0/5 (0.0%) | 2/5 (40.0%) |

**D2. 工具调用次数 × 失败率**

| 调用区间 | conv 数 | 含 failed | 含 abandoned |
|---|---|---|---|
| 0-5 | 1 | 0/1 (0.0%) | 1/1 (100.0%) |
| 6-10 | 2 | 0/2 (0.0%) | 0/2 (0.0%) |
| 11-20 | 7 | 0/7 (0.0%) | 5/7 (71.4%) |
| ≥ 21 | 8 | 0/8 (0.0%) | 4/8 (50.0%) |

**D3. 工具污染 × 失败率**（验证 PM 假设：调通用工具 = 坏）

| 组 | 总数 | 含 failed | 含 abandoned |
|---|---|---|---|
| 污染组 | 9 | 0/9 (0.0%) | 5/9 (55.6%) |
| 干净组 | 9 | 0/9 (0.0%) | 5/9 (55.6%) |

## 2. 待补充维度（需 enrichment）

以下维度需要从 ADB 拉 raw turns，把 tool_input 字段存进 conversations.data 后才能算。
跑 `python annotation_tool/enrich_conversations.py` 之后会有第二份报告：

- **`gen_image` 入参里 `reference_node_ids` 是否覆盖 query 中所有 image-xxx 引用**（PM 草案核心断言）
- **用户说了模型/尺寸/张数 → 是否真映射到 `model_name`/`aspect_ratio`/`times`**
- **`read_canvas_nodes.include` 是否包含 `media`**
- **多轮迭代时 prompt 一致性**（需 LLM-judge）
- **prompt 是否包含「保持主体/构图不变」类语义约束**（需 LLM-judge）

## 3. 后续动作建议

1. **Track A（PM 规则）哪些立刻上线** — 看 TL;DR 里命中率明显低的硬规则（如 C1 read_canvas）
2. **Track A 哪些需要降级** — 看 TL;DR 里「假设不成立」的（如可能的工具污染规则）
3. **Track B（人工 observation）重点盯什么** — TL;DR 最后一条说的「PM 硬规则识别不到的失败」，PM 标注时要重点写这部分
4. **死循环 P0 修复** — 触发 > 20 次工具调用的 conv，工程层面排查（不归 evals 但严重影响标注）
5. **跑 enrichment 拉 raw turns** — 上面 §2 列的 5 个 PM 草案核心断言（reference_node_ids 覆盖等）需要 enrichment 后才能验证
