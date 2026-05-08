# Canvas Agent 标注口径 — PM 必读 1-pager

> 标注前花 5 分钟读完。**不读直接标的话，你的 15 条可能至少要重标一半**。

---

## 一句话：你在标什么

**判 Agent 在某个具体场景下的"决策"对错**——不是判工具是否报错、模型是否聪明、产品是否完善。

---

## ✅ 算 evals / ❌ 不算 evals — 边界

判断标准只有一条：**改 prompt / 工具 schema / Agent 框架能修的，才归 evals。**

| 现象 | 算不算 | 该归谁 |
|---|---|---|
| Agent 该调 `read_canvas_nodes` 没调，直接 `gen_image` | ✅ 算 | evals |
| 用户说"保持人物不变"，Agent 重绘了 | ✅ 算 | evals |
| 反问 5 次都没干活，用户走了 | ✅ 算 | evals |
| `gen_image` 没传 `reference_node_ids` | ✅ 算 | evals |
| Skill 工具死循环调了 24 次 | ✅ 算 | evals |
| `analyze_media` 工具自身抛错 | ❌ 不算 | 工程修 bug |
| 计费失败导致没生成 | ❌ 不算 | 基础设施 |
| Qwen 写 prompt 写得不行 | ❌ 不算 | 模型选型（LLM 层 evals，不是 Scenario 层） |
| svg 上传后 `analyze_media` 不支持 | ❌ 不算 | 产品功能缺失 |
| 用户问的太刁钻，模型本来就做不到 | ❌ 不算 | 模型能力上限 |

**遇到 ❌ 的情况怎么办**：仍然标这条，但 `task_completed` 选 `unable_to_judge`，observation 里写一句"非 evals 范畴：xxx"，让我们后续过滤掉。**别强行套到 evals 框架里**。

---

## 标注 4 步流程（每条预计 90-180 秒）

```
1. 看完整 trace timeline（至少滚 30 秒）
   → 用户每轮 query 在说什么？Agent 调了什么工具？
   → 最终结果用户拿到了吗？

2. 选 task_completed（4 选 1）
   ✓ 完整     —— 用户核心诉求被满足
   △ 部分     —— 部分达成 / 中途修订完成
   ✗ 失败     —— 没解决 / 用户放弃 / 方向跑偏
   ? 不判     —— 是非 evals 范畴 OR 标注者也判不了

3. 写 observation（必填，≥ 30 字）
   见下面"observation 写法"

4. 选 failure_modes（多选，task_completed=fail/partial 时建议至少 1 个）
   见下面"chip 怎么选"
```

---

## Observation 写法 ★ 最重要的字段

### 强制结构（30 字以上）

```
[用户做了 X]
[Agent 做了 Y]
[问题在 Z]（如果有；没问题就写"基本正确，关键点：xxx"）
```

### 反例（数据里真出现的，**不要这么写**）

| obs 文本 | 为什么不行 |
|---|---|
| "没问题" | 没说为什么算没问题，下游聚类时一字不值 |
| "看不出" | 看不出是 trace 太复杂还是工具不熟？需补充 |
| "套技术的" | 别人完全看不懂指什么 |
| "无效案例" | 无效在哪？数据问题？trace 损坏？ |

### 正例（结构清晰，下游能用）

```
✅ 用户说"去掉围脖保持其他不变"。Agent 调了 gen_image 但没传
   reference_node_ids，prompt 里也没出现 image-xxx，导致生成的图跟
   原图人物完全不同——典型的 missing_context_ref。

✅ 用户连续 3 轮说"再亮一点"，Agent 每次都重新生成，没引用前一版的
   image 节点。每次 prompt 几乎一样，导致结果在原地打转。

✅ 基本正确：用户传了 2 张参考图说做同框，Agent 调了 read_canvas
   读了两张图，gen_image 也传了两个 reference_node_ids，结果合理。
   非 evals 但要记一笔：用户只问 4 张，Agent 给了 4 张。
```

### 一个判断：你的 obs 有用吗

**两周后数分拿 100 条 observation 做聚类**——他能从你这条文本里看出失败模式吗？

- 看不出 → 重写
- 看得出但要猜 → 加一句具体的（哪个工具？哪个字段？）
- 一眼明白 → ✓

---

## task_completed 4 选 1 的标准

| 选项 | 什么时候选 |
|---|---|
| `true_complete` | 用户最终拿到了想要的结果，**且过程合理**（Agent 没偷懒、没绕远路）|
| `partial` | 用户最终拿到结果，**但过程有问题**（多轮才达到 / 中间出过错）|
| `false_failed` | 用户没拿到 / 用户放弃 / 方向完全跑偏 |
| `unable_to_judge` | 非 evals 范畴 / trace 损坏 / 信息不足判断 |

**常见错误**：把 `true_complete` 当默认值随便点。**默认值应该是 `unable_to_judge`**——只有你确认了过程才标 complete。

---

## failure_modes 怎么选

`task_completed = false_failed` 或 `partial` 时，**至少选 1 个**（除非真的很例外）。

当前 chip 列表（v0.1，会持续扩展，现在 chip 不全没关系）：

- `wrong_tool_choice` 选错工具
- `tool_loop` 工具死循环
- `tool_pollution` 调了 Read/TodoWrite 等通用工具
- `missing_context_ref` 该引用 canvas 没引用 ★ image-edit 高频
- `wrong_output_modality` 该出图却出文字
- `hallucination` 编造画布元素
- `over_clarify` 反问太多
- `over_generation` 生太多候选（≥ 4 次）
- `prompt_drift` 回复跑题
- `safety_refusal` 安全拒答
- `too_slow` 用户明显在等
- `other` —— **慎用，只在以上都不像时选，且 obs 里详细说明**

如果 50% 以上都标了 `other`，说明 chip 列表过时了，告诉 Elaine 我们扩 chip。

---

## quality_score 啥时填

| 情况 | 填吗 |
|---|---|
| `task_completed = true_complete`，过程也漂亮 | 5 |
| `true_complete` 但有小瑕疵 | 4 |
| `partial` | 2-3 |
| `false_failed` | 1-2 |
| `unable_to_judge` | **留空** |

不强制——但填了的话，跟 `task_completed` 不要打架（标 fail 又给 5 分会触发数据校验）。

---

## 4 个常见陷阱

1. **2-3 秒标完一条** —— 你没认真看 trace，这条数据废了
2. **observation 写"没问题"** —— 1 字符也是字符，但不是 observation
3. **failure_modes 全勾"other"** —— 不是 chip 不够，是你没写清楚是什么 other
4. **看到 Agent 报错就标 fail** —— 工具报错往往不是 Agent 决策错；先问"假设工具没坏，Agent 接下来该怎么做？" 再判

---

## 实际 onboarding 流程

第 1 次标注前：
1. 读这份口径（5 分钟）
2. Elaine 现场带你过 2 条样例（10 分钟）
3. 你独立标 3 条 → Elaine review → 校准（30 分钟）
4. 之后你独立标，每标 20 条来一次 1-on-1 校准

**质量 > 数量**。20 条高质量比 100 条敷衍标更有价值。

---

## 出错也没关系

标错了可以改——左栏选中已标的（绿✓/橙△/红✗）再点"保存"会覆盖。

有疑问随时找 Elaine 在群里@。**遇到拿不准的标 `unable_to_judge` 比硬编一个错的好**。
