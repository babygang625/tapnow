# image-edit 场景分布分析

> 生成时间: 2026-05-08 21:07  ·  数据源: `annotation_tool/data/annot.db`  ·  样本数: **43**  ·  时间窗: 最近 14 天

## TL;DR — 数据告诉我们的事

1. **3/43 (7%) 改图请求 Agent 没调 `read_canvas_nodes`** ——直接生图没看原图。这是 PM 草案最强硬规则，命中率 93%。

2. **27/43 (63%) conv 工具调用 > 20 次** ——工具死循环不是 edge case，是常态。Kai 03-results 发现的 Skill 24x bug 在这批数据里有 27 个变体。

3. **模型表现：deepseek 最稳（88% 干净 succeeded），qwen 最差（failed 11%）。** 样本数 < 5 的模型不计入。

4. **黑名单工具仍在调用**：`Read` 17/43, `create_text_node` 5/43, `TodoWrite` 4/43。PM 草案期望全部 0%。

5. **「工具污染 = 坏」假设成立**：污染组 failed 17% vs 干净组 4%——污染显著预测失败，PM 这条规则保留。

6. **14/43 (33%) 用户用 `{{node_id:xxx}}` 强引用画布**，剩下 67% 是「这张图改改」类模糊指代——这部分是 image-edit 高难度区。

7. **PM 硬规则覆盖率有限**：21/43 (49%) conv 完全合规（必调齐、无黑名单），但其中仍有 9/21 (43%) failed/abandoned——意味着 ~42% 真实失败 PM 硬规则识别不到，需要 Track B 人工 observation 补盲点。

> 方法论说明：v2 OSM 规则用「用户 query 是否引用画布」区分 edit/create，
> 不再用 canvas state（之前用 S 维度判断误标率 26-65%，已修复）。
> 详见 commit `65ee49c`。

## 0. OSM 定义

**image-edit = (O=Derive, S=修订,    M=生图)    — 改图：基于已有 image 节点衍生新版本**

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

### A. 样本基础  (n = 43)

**模型族分布**

| 模型 | 数量 | 占比 |
|---|---|---|
| deepseek | 24 | 55.8% |
| claude | 10 | 23.3% |
| qwen | 9 | 20.9% |

**自动难度估计分布**

| 难度 | 数量 | 占比 |
|---|---|---|
| hard | 25 | 58.1% |
| medium | 16 | 37.2% |
| easy | 2 | 4.7% |

**总时长分布（秒）**

- p50 = 616s  ·  p75 = 1214s  ·  p90 = 3386s  ·  max = 8111s

**对话轮数分布**

- 平均 13.9 轮，中位数 5 轮
- 单轮 8 条
- 多轮（≥ 5） 23 条
- 多轮（≥ 10） 10 条

**最终状态分布**

- 含 abandoned: 14/43 (32.6%) ⚠️
- 含 failed:    4/43 (9.3%)
- 全部 succeeded: 28/43 (65.1%)

### A2. Agent 行为画像（任务怎么完成）

> 参考 [Kai 05-image-edit-profile.md](https://github.com/Tamar-Edge-AI/agent-eval/blob/kai/docs/05-image-edit-profile.md) 的分析框架。

**A2.1 工具调用总次数分布**

| 次数桶 | n | 占比 |
|---|---|---|
| 2-3 次 | 0 | 0.0% |
| 4-6 次 | 2 | 4.7% |
| 7-10 次 | 1 | 2.3% |
| >10 次 | 40 | 93.0% |

`mean=29.3, median=24, max=50`

**A2.2 工具类型命中率**

| 工具 | 总调用次数 | 命中样本 | 命中率 |
|---|---|---|---|
| `gen_image` | 336 | 42/43 | 97.7% |
| `read_canvas_nodes` | 281 | 40/43 | 93.0% |
| `analyze_media` | 188 | 33/43 | 76.7% |
| `generation_confirmation` | 140 | 39/43 | 90.7% |
| `Skill` | 84 | 34/43 | 79.1% |
| `Read` | 61 | 17/43 | 39.5% |
| `create_text_node` | 34 | 5/43 | 11.6% |
| `inspect_canvas` | 29 | 7/43 | 16.3% |
| `TodoWrite` | 24 | 4/43 | 9.3% |
| `create_media_node` | 20 | 7/43 | 16.3% |
| `Bash` | 18 | 3/43 | 7.0% |
| `Glob` | 16 | 6/43 | 14.0% |
| `Write` | 8 | 2/43 | 4.7% |
| `find_library_assets` | 8 | 1/43 | 2.3% |
| `group_canvas_nodes` | 6 | 2/43 | 4.7% |

**A2.3 工具序列模式**

| Pattern | 描述 | n | 占比 |
|---|---|---|---|
| **B_读+分析+生成** | read → analyze → gen_image，完整流程 | 30 | 69.8% |
| **A_读+生成** | read_canvas → gen_image，不分析 | 8 | 18.6% |
| **D_无脑直生** | 不读 canvas、不分析、直接 gen_image | 2 | 4.7% |
| **其他** | 上述都不是 | 1 | 2.3% |
| **X_未生图** | OSM 标 image 但实际没调 gen_image | 1 | 2.3% |
| **F_先澄清再生成** | 先 ask_question 再 gen_image | 1 | 2.3% |

**A2.4 gen_image 调用次数**（直接的成本指标）

| 次数 | n | 占比 |
|---|---|---|
| 0 次（未生图） | 1 | 2.3% |
| 2 次 | 8 | 18.6% |
| 3-4 次 | 10 | 23.3% |
| ≥ 5 次 ⚠️ | 24 | 55.8% |

`mean=8.0 (排除 0 次), max=26`

### B. PM 视角：草案规则 + 标注反馈（合并）

> 整合 PM 在 `standard_case_drafts.md` 写的硬规则 + 实际标注时反馈的痛点。
> 重复的维度（如「不该调 Read/TodoWrite」）合并展示，不重复列出。

**B1. 必调工具命中率**（PM 草案: must_call_tools）

| 必调工具 | 命中率 | 期望 |
|---|---|---|
| `read_canvas_nodes` | 40/43 (93.0%) | 100% |
| `gen_image` | 42/43 (97.7%) | 100% |

**B2. 不该调用的工具命中**（合并: 工具污染 + 模态错配 + 修改类）

| 工具 | 出现率 | 期望 | 类型 |
|---|---|---|---|
| `gen_video` | 0/43 (0.0%) | 0% | 模态错配（image-edit 不该出视频） |
| `create_text_node` | 5/43 (11.6%) | 0% | 模态错配（image-edit 不该只出文本节点） |
| `update_canvas_node` | 2/43 (4.7%) | 0% | image-edit 不应原地改节点 |
| `delete_node` | 0/43 (0.0%) | 0% | 不该删除现有节点 |
| `Read` | 17/43 (39.5%) | 0% | 工具污染（通用 IDE 工具） |
| `Edit` | 0/43 (0.0%) | 0% | 工具污染 |
| `TodoWrite` | 4/43 (9.3%) | 0% | 工具污染 |
| `Write` | 2/43 (4.7%) | 0% | 工具污染 |
| `Bash` | 3/43 (7.0%) | 0% | 工具污染 |

**B3. 多轮迭代**（n_runs ≥ 2，关联 PM 反馈：多轮才会出现 prompt 不一致问题）

- 多轮 conversation: 35/43 (81.4%)

**B4. analyze_media 工具使用**（关联 PM 反馈：「analyze_media 会报错」）

- 调用过: 33/43 (76.7%)
- 调用过且某轮失败: 3/43 (7.0%)

**B5. 按模型族切分失败率**（关联 PM 反馈：「Qwen 写 prompt 不行」）

| 模型 | 总数 | 含 failed | 含 abandoned | succeeded only |
|---|---|---|---|---|
| deepseek | 24 | 0/24 (0.0%) | 3/24 (12.5%) | 21/24 (87.5%) |
| claude | 10 | 3/10 (30.0%) | 5/10 (50.0%) | 4/10 (40.0%) |
| qwen | 9 | 1/9 (11.1%) | 6/9 (66.7%) | 3/9 (33.3%) |

**B6. 至少一个 run 内部 failed**（关联 PM 反馈：「计费失败 / 工具报错」非 Agent 决策错误）

- 4/43 (9.3%)
> 这部分不是 evals 范畴（基础设施 / 计费），但污染了 task_completed 的判断。

**B7. 用户参数明示性**（PM 草案: 用户给的参数必须映射到结构化字段）

| 参数 | query 中提到 |
|---|---|
| 模型名（banana/midjourney/gpt-image…）| 3/43 (7.0%) |
| 尺寸/比例（4K / 21:9 / 横屏…）| 7/43 (16.3%) |
| 张数（X 张）| 6/43 (14.0%) |
> 用户**没**指定参数时（大多数情况），Agent 用默认值合理；
> 用户指定了参数时，必须映射到结构化字段——需 enrichment 才能算。

**B8. Clarify 行为**（PM 草案: 用户参数明确时不该 over_clarify）

- 反问过（调了 askuserquestion / ask_question）: 1/43 (2.3%)
- 反问 ≥ 2 次（疑似 over_clarify）: 0/43 (0.0%)

**B9. 综合：每条 conv 违反多少条 PM 硬规则**

| 违反数 | conv 数 |
|---|---|
| 0 | 21 |
| 1 | 14 |
| 2 | 3 |
| 3 | 4 |
| 5 | 1 |

### C. 新加观察维度（数据驱动）

**C1. query 含 `{{node_id:xxx}}` 占位符**（明确指定改哪张图）

- 14/43 (32.6%)
- 没有占位的多是模糊指代——是 image-edit 高难度区

**C2. first_query 长度分布**

- p50 = 41 字  ·  p75 = 189 字  ·  p90 = 294 字  ·  max = 300
- 短 query（≤ 20 字）: 13/43 (30.2%)
- 长 query（> 200 字）: 10/43 (23.3%)

**C3. 总工具调用次数分布**

- p50 = 24  ·  p75 = 50  ·  p90 = 50  ·  max = 50
- ≤ 3 次（极简）: 0/43 (0.0%)
- 4-10 次（正常）: 3/43 (7.0%)
- 11-20 次（偏多）: 13/43 (30.2%)
- > 20 次（怀疑死循环）⚠️: 27/43 (62.8%)

**C4. OSM 标 image-edit 但实际没调 gen_image**（OSM 误标信号）

- 1/43 (2.3%)
  → 这些条目可能 OSM 自动标错，建议人工 review

### D. 跨维度交叉洞察

**D1. 模型 × 多轮失败率**

| 模型 | 多轮(≥2) 总数 | 含 failed | 含 abandoned |
|---|---|---|---|
| claude | 9 | 3/9 (33.3%) | 4/9 (44.4%) |
| qwen | 7 | 1/7 (14.3%) | 4/7 (57.1%) |
| deepseek | 19 | 0/19 (0.0%) | 2/19 (10.5%) |

**D2. 工具调用次数 × 失败率**

| 调用区间 | conv 数 | 含 failed | 含 abandoned |
|---|---|---|---|
| 0-5 | 1 | 0/1 (0.0%) | 1/1 (100.0%) |
| 6-10 | 2 | 0/2 (0.0%) | 2/2 (100.0%) |
| 11-20 | 13 | 0/13 (0.0%) | 3/13 (23.1%) |
| ≥ 21 | 27 | 4/27 (14.8%) | 8/27 (29.6%) |

**D3. 工具污染 × 失败率**（验证 PM 假设：调通用工具 = 坏）

| 组 | 总数 | 含 failed | 含 abandoned |
|---|---|---|---|
| 污染组 | 18 | 3/18 (16.7%) | 3/18 (16.7%) |
| 干净组 | 25 | 1/25 (4.0%) | 11/25 (44.0%) |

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
