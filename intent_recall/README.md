# Intent Recall — 双轨样本召回

> 把 evals 拆成两个独立问题：**意图理解** vs **执行质量**。两套召回逻辑、两套 ground truth、两套评分器。

---

## 为什么要分两个轨道

之前我们把"改图"当一个问题评估，遇到的核心困惑：

> Agent 没调 gen_image，是因为它**识别错意图**了，还是**故意没执行**？
> 用户标注的"失败"，是因为 Agent **理解错了**，还是**做得不好**？

这两个问题混在一起就**永远讨论不清楚**。拆开后：

| | 问题 1：意图理解 | 问题 2：执行质量 |
|---|---|---|
| 问什么 | 用户的意图是什么？Agent 识别对了吗？ | Agent 决定做某事后，做得好不好？ |
| 典型失败 | 用户想改图 → Agent 当成提问；用户想新画 → Agent 硬塞 reference | 正确识别改图但没引用原图；正确触发 multi-ref 但漏选一张 |
| 评估对象 | Agent 意图分类能力 | Agent 执行准确性 |
| Recall 信号源 | **用户侧信号**（query / canvas / 反馈）| **Agent 侧信号**（实际工具调用）|
| Ground truth | 用户负反馈（重说 / 否定 / 放弃） | 工具入参 + 产物 |

---

## 双轨召回逻辑

### 🟦 轨道 A — 执行质量召回（已有方案）

**目标**：当 Agent 决定改图时，做得对不对？

**召回条件**：Agent 触发了 `gen_image` + 强信号

**实现位置**：[`annotation_tool/analyze_scenario.py`](../annotation_tool/analyze_scenario.py)
- B1 必调工具命中率 / B2 黑名单 / B7 用户参数明示性
- A2 工具序列 pattern / gen_image 调用次数

**ground truth 来源**：Agent tool_input + 实际产出

### 🟩 轨道 B — 意图理解召回（**本目录新增**）

**目标**：当用户想改图时，Agent 是否识别到了？

**召回条件**：基于**用户侧信号**，不看 Agent 行为

用户侧信号（4 类）：

1. **画布状态信号**：用户在画布上选中 image node（点击/挂载/拖拽到对话框），但 query 没明说"改这个"
2. **Query 文本信号**：query 含改图关键词（"改成"、"换成"、"调整"），不管 Agent 怎么响应
3. **多模态信号**：user message 含 image content block + 修改类动词
4. **下文信号** ★ —— 用户下一轮反馈直接告诉你 Agent 之前理解错了

第 4 条是**最准的 ground truth**：

| 反馈类型 | 模式 | 例子 |
|---|---|---|
| **重说且加重语气** | Turn 3 重新说 Turn 1 同一件事 | "我是说把这张图改成蓝色！" |
| **明确否定 Agent 方向** | Turn 3 反问/否定 Turn 2 输出 | "为什么没用我给的角色？" |
| **终止/重启 (abandoned)** | Turn 3 用户走人，看 Turn 1 query | 用脚投票，前一轮就是 Agent 错过的意图 |

---

## 怎么用

### 在已有 SQLite 数据上跑

```bash
# 召回意图识别失败候选样本
python intent_recall/recall_track_b.py

# 输出: docs/scenarios/intent-failure-recall.md
#   - 高置信"用户想改图但 Agent 跑偏了"样本列表
#   - 按信号强度分级（强/中/弱）
#   - 每条带原文证据
```

### 在 ADB 上跑（生产环境）

见 [`sql/intent_failure_recall.sql`](sql/intent_failure_recall.sql)——可以让 Nicky 跑在数仓里做大盘统计。

---

## 文件结构

```
intent_recall/
├── README.md            ← 本文档
├── signals.py           ← 5 个信号检测函数（query / 反馈 / abandoned）
├── recall_track_b.py    ← 跑意图识别失败召回，输出 markdown 报告
└── sql/
    └── intent_failure_recall.sql  ← 给数仓用的 SQL 模板
```

---

## 跟 axial coding 的关系

轨道 B 召回的样本，**不是**意图识别失败的最终判定——是**候选**。

```
用户侧信号召回 → 候选样本 (~10-30 条)
       ↓
   人工 review（dictator）
       ↓
   确认: 真意图识别失败 / 假阳性
       ↓
   sk入 axial coding 池
```

这个流程是**比直接 PM 标 100 条** ROI 高得多的方法——
**用信号过滤先聚焦最可疑的样本**，PM 只需要 review，不需要从茫茫海里捞。

---

## 工业界对应

- **Cursor**：online live traffic 过滤"用户没接受 agent 输出"的 trace
- **Anthropic**：从 bug tracker 反推 evals
- **Label Studio Last Mile**：用户负反馈是最贵的 ground truth

我们这套用 SQLite 的本地实现，做的事是同一件，只是规模小、成本低。
