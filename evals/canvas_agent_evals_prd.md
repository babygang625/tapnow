# 画布 Agent EVals PRD

> 版本：v0.4  
> 最后更新：2026-04-29  
> 状态：Phase 0 进行中

---

## 一、背景与目标

### 1.1 为什么要做 EVals

画布 Agent 目前缺乏系统性的评估体系，导致：
- 模型迭代 / Prompt 调整后，无法量化判断是否真的变好了
- 已知的用户问题（首次生成不满意、多轮才收敛）缺乏可追踪的 metric
- 无法对外（横向）说明 Agent 能力水平

### 1.2 当前阶段目标

> **先观察，再抽象。**  
> 在定义任何评价指标之前，必须先把 Agent 在各场景下的真实行为整理清楚。  
> 只有基于观察，指标才能反映真实问题，而不是拍脑袋定的。

**Phase 0 目标（当前）：**
1. 从 ADB 拉取真实 query 数据并聚类，识别核心 scenario
2. 可视化每个 scenario 下的完整会话 trace（query → thinking → 工具调用 → 输出）
3. 从观察中识别模式，为后续评价指标提供素材

---

## 二、数据资产

### 2.1 三条输入来源

| 来源 | 负责方 | 现状 |
|---|---|---|
| 用户调研与反馈 | PM 跟进 | 进行中 |
| 行业公开 Benchmark | 数据/研发 | 未开始（见第五节）|
| 用户 prompt 数据挖掘 | 数分 | **Phase 0 主力，直接可用** |

### 2.2 文件夹结构（整理后）

```
agent_evals/
├── adb_tools/
│   ├── adb_tool.py           # ADB 连接工具，封装 query() 函数
│   └── adb_context.md        # 业务表 schema 文档
│
├── agent/                    # 日常监控 SQL 参考（不属于 EVals 主链路）
│   ├── 01~09_*.sql           # 用量/成本/延迟/错误/工具/对话深度等指标 SQL
│   ├── daily_monitor.sql
│   └── *.py                  # 日常监控脚本（generate_report / upload 等）
│
├── user_query_analysis/      # 历史分析参考脚本（过滤规则来源）
│   ├── tapnow_query_analysis.py   # ★ 过滤规则定义（SIMPLE_COMMANDS 等）
│   ├── step1~3_*.py               # 原聚类三步流程（已被 evals/fetch_and_cluster.py 替代）
│   └── step_*.py                  # 其他历史分析脚本
│
└── evals/                    # ★ EVals 主目录
    ├── canvas_agent_evals_prd.md   # 本文档
    ├── fetch_and_cluster.py        # Step 0：数据拉取 + 聚类
    └── output/                     # 生成产物
        ├── df_segments.pkl         # 段粒度聚类结果（★ 采样主文件）
        ├── cluster_summary.csv     # 各簇摘要
        ├── cluster_summary.json    # 各簇摘要（含样例 query）
        └── fetch_meta.json         # 本次拉取元数据
```

> ⚠️ `user_query_analysis/ADB数据库账号.py` 含明文凭据，注意不要提交到 git。

### 2.3 ADB 五张核心表

| 表名 | 关键字段 | EVals 用途 |
|---|---|---|
| `saas.agent_worker_runs` | `id`, `conversation_id`, `conversation_run_seq`, `query`, `status`, `metadata` | 用户输入 + 会话排序 |
| `saas.agent_llm_call_logs` | `run_id`, `turns`(JSON), `system_prompt`, `user_content_blocks` | **完整 trace**：thinking / output / tool_calls / tool_results |
| `saas.agent_tool_calls` | `run_id`, `tool_name`, `tool_category`, `status`, `error_message` | 工具调用汇总 |
| `saas.agent_runs` | `run_id`, `stop_reason`, `is_error`, `total_cost_usd`, `*_tokens`, `duration_ms` | 性能指标 |
| `saas.agent_compact_events` | `run_id`, `pre/post_input_tokens`, `tokens_saved`, `summarizer_duration_ms` | 上下文压缩事件 |

**数据链路：**
```
agent_worker_runs.id  =  agent_llm_call_logs.run_id
                      =  agent_tool_calls.run_id
                      =  agent_runs.run_id
                      =  agent_compact_events.run_id
```

**`agent_llm_call_logs.turns` 结构（最核心）：**
```json
[
  { "role": "assistant", "turn_no": 1, "output_thinking": "Agent 的推理过程..." },
  { "role": "assistant", "turn_no": 2,
    "tool_calls": [{ "tool_name": "read_canvas_nodes", "tool_input": {...完整输入...} }] },
  { "role": "tool_result", "turn_no": 2,
    "tool_results": [{ "content": "...", "is_error": false }] },
  { "role": "assistant", "turn_no": 3, "output_text": "Agent 输出给用户的文本..." }
]
```

**`agent_worker_runs.status` 枚举：**
- `succeeded` — 正常完成
- `failed` — 执行失败
- `cancelled` — 用户主动取消
- `abandoned` — 用户中途放弃（未等完成就发下一条）
- `running` — 执行中

**`agent_compact_events` 关键数据：**
- 压缩触发阈值：~108K tokens
- 压缩后：~2K tokens（节省 97%）
- 压缩耗时：**45~82 秒**（用户等待）

---

## 三、EVals Scenario 框架

### 评估粒度：对话段（segment）

**层级：场景 → 对话段 → 轮次**

一个 `conversation_id` 内可能包含多个独立目标（如先聊分镜、再转角色设计）。  
以**对话段**作为评估单元——同一 conversation 内相邻 query 时间差 > 60 分钟则切断为新段。  
每个对话段拼接其内部所有 query 作为一个文档，在段粒度上做聚类，每个 cluster 对应一个 scenario 候选。

> 以段为单位聚类解决了 query 级聚类的核心问题：  
> follow-up query（"有点不对""再调整一下"）不再孤立聚成"通用迭代"大簇，  
> 而是和同段的开场 query 合并成一个语义连贯的文档。

### 正式场景定义

> 以段级聚类结果为准，完成后在此更新。当前版本基于 query 级聚类的初步命名，供参考。

| # | 场景名 | 特征 |
|---|---|---|
| S1 | **影视创作** | 镜头/特写/分镜/电影质感/视频生成 |
| S2 | **图片生成与编辑** | 生成/产品图/换背景/换元素/局部修改 |
| S3 | **风格参考与灵感** | 找参考图/画面感觉/风格方向 |
| S4 | **角色与视觉设计** | 角色设定/人物构思/多视图设计 |
| S5 | **Prompt 工程** | 提示词生成/英文 prompt/反推/中文转提示 |

> S3 风格参考与灵感是否并入 S1 待定（见 Open Questions Q5）。

---

### Phase 1 评测框架：三维坐标系

每条 eval 样本通过 **(A, B, C)** 三维坐标唯一定位：

| 维度 | 含义 | 取值 |
|---|---|---|
| **A 操作类型** | Agent 对画布的动作 | Create / Modify / Restructure / Derive / Query / Clarify |
| **B 创作阶段** | 用户在创作流程的位置 | 立项 / 角色构建 / 剧情结构 / 场景细化 / 修订 |
| **C 模态能力** | Agent 调用的生成能力 | 纯文本 / 生图 / 生视频 / 生语音 / 多模态组合 |

> **三个维度的数据来源不同：**
> - **C** 大多可从 query 文本推断（生图/视频关键词明显）
> - **A** 需要看 Agent 实际执行了什么工具调用（从 `turns.tool_calls` 读取）
> - **B** 必须看画布快照——同一条 query，画布空白时是"立项"，画布有 30 个节点时是"修订"
>
> 这是 trace 可视化必须展示 `user_content_blocks`（画布快照）的直接原因。

### 评测样本 Schema

```python
EvalSample = {
    # 输入
    "canvas_state_before": ...,  # ← 从 agent_llm_call_logs.user_content_blocks 抽取
                                 #   Agent 执行前的画布快照，replay 时必须还原
    "user_query":          ...,  # ← query 文本

    # Ground Truth（人工标注）
    "expected_operations": ...,  # A 维度：期望的节点操作（工具调用序列）
    "expected_modality":   ...,  # C 维度：期望调用的生成能力
    "stage_label":         ...,  # B 维度：创作阶段（用于分层统计，不直接评分）

    # 元数据
    "scenario":     ...,         # S1/S2/S3/S4/S5
    "segment_id":   ...,         # 来源对话段（可追溯到原始 trace）
    "source_run_id": ...,        # 来源 run，可重跑对比
}
```

**关键工程推论：画布状态需要版本化存储。**

Eval replay 时，Agent 必须接收到"标注时画布是什么样"的快照作为输入，否则评测无意义（同一条 query 在不同画布上答案完全不同）。

当前 `agent_llm_call_logs.user_content_blocks` 已包含 LLM 接收到的画布内容，是目前可用的 `canvas_state_before` 来源。  
⚠️ **注意**：若该轮次前发生过 compact（上下文压缩），`user_content_blocks` 中的画布描述可能是压缩摘要而非完整快照，replay 保真度会下降。  
→ Phase 1 开始前需确认：压缩后的 `user_content_blocks` 是否足够还原画布状态，或是否需要从画布存储系统单独版本化快照。

---

## 四、Phase 0：数据拉取 & 聚类

### 4.1 脚本：`evals/fetch_and_cluster.py`

**功能：** 从 ADB 拉取真实数据，切割对话段，在段粒度上聚类识别 scenario。

**完整流程：**

```
Step 1  从 ADB 拉取 agent_worker_runs
        SQL: SELECT id, conversation_id, conversation_run_seq, query,
                    status, model, metadata, DATE(created_at), created_at
             FROM saas.agent_worker_runs
             WHERE canvas_id NOT LIKE '%smoke%'
               AND deleted_at IS NULL
               AND query IS NOT NULL AND query != ''
               AND DATE(created_at) >= DATE_SUB(CURDATE(), INTERVAL {days} DAY)
             LIMIT {limit}
        注意: SQL 不加 ORDER BY（ADB 大表排序极慢），拉取后在 Python 内按
             (conversation_id, conversation_run_seq) 排序

Step 2  有机过滤（沿用 tapnow_query_analysis.py 的规则）
        - 压测 query: {"1+1=?"}
        - 系统模板: 20 条固定模板 query（画布快捷按钮触发的）
        - 简单指令: {"继续", "可以", "重试", "确认", ...} 约 30 条
        - 长度过滤: 默认 5~5000 字符
        典型过滤率: 约 8~18%

Step 3  对话段切割（核心新增步骤）
        - 按 (conversation_id, conversation_run_seq) 排序
        - 同一 conversation 内相邻 query 时间差 > gap_minutes（默认 60 分钟）→ 切出新 segment
        - 每个 segment 分配全局唯一 segment_id
        - 把同一 segment 内所有 query 拼接为一个文档（all_queries_text），作为聚类单元
        典型结果: segment 数 ≈ conversation 数的 1.1~1.3x（大多数 conversation 只有一段）

        ▶ 这一步解决了 query 级聚类的根本问题：
          follow-up query（"有点不对""再调整"）融入同段的开场 query，
          不再孤立聚成意义模糊的"通用迭代"大簇。

Step 4  jieba 分词（对 segment 文档，而非单条 query）
        - 去掉英文/数字/标点，只保留中文
        - 过滤停用词（约 70 个通用词）
        - 最短词长: 2 字

Step 5  TF-IDF 向量化
        - max_features=5000, min_df=3, max_df=0.8
        - ngram_range=(1,2), sublinear_tf=True

Step 6  SVD 降维
        - n_components=100

Step 7  KMeans 聚类（自动选最佳 K）
        - 在抽样数据上遍历 K=8~24（步长 2）
        - 取轮廓系数最高的 K，最低保底 10
        - 用 MiniBatchKMeans 全量拟合

Step 8  输出
        - evals/output/df_segments.pkl       （段粒度，★ 采样主文件）
        - evals/output/cluster_summary.csv / .json
        - evals/output/fetch_meta.json
```

**用法：**
```bash
# 默认 30 天，60 分钟断层
python3 evals/fetch_and_cluster.py

# 自定义参数
python3 evals/fetch_and_cluster.py --days 14 --limit 100000 --gap-minutes 30

# 测试用（小样本验证流程）
python3 evals/fetch_and_cluster.py --days 7 --limit 5000 --k-min 5 --k-max 10
```

### 4.2 输出说明

**`df_segments.pkl`（段粒度）★ 采样主文件** 列：

| 列名 | 说明 | 后续用途 |
|---|---|---|
| `segment_id` | 段唯一 ID（`conv_id__全局序号`） | 采样键 |
| `conversation_id` | 所属会话 ID | ADB 拉取完整 trace |
| `first_query` | 段内第一条 query | 展示 / 人工命名参考 |
| `query_count` | 段内 query 条数 | 过滤单轮段 |
| `segment_start` | 段开始时间 | 时序分析 |
| `segment_end` | 段结束时间 | 时序分析 |
| `run_ids` | 段内所有 run_id 列表 | JOIN agent_llm_call_logs |
| `model` | 使用的模型 | 区分模型版本 |
| `user_lang` | 用户语言 | 语言分层 |
| `model_tier` | pro/basic | 用户层级分层 |
| `cluster` | 段级聚类标签 | Scenario 分组 ★ |

---

## 五、Phase 0 下一步：Scenario Trace 可视化

### 5.1 目标产出与双重用途

**用途一（直接目标）：观察报告**  
一个可浏览的 HTML 单文件报告，对每个 scenario 展示 10~15 个抽样会话的完整 trace，供人工走查 Agent 行为模式。

**用途二（工程基础）：eval 样本原料**  
trace 里的每一个 turn 都是一个潜在的 eval 样本：  
`canvas_state_before`（`user_content_blocks`）+ `user_query` + Agent 实际执行的操作 = 一条带标注候选的真实记录。  
trace 可视化做完后，Phase 1 的标注工作直接在这份报告上进行，不需要重新拉数据。

> trace 可视化是 Phase 0 → Phase 1 的桥梁，不只是观察工具。

Trace 格式：

```
[场景导航]  S1 影视创作 | S2 图片生成 | S3 风格参考 | S4 角色设计 | S5 Prompt

[S1 影视创作]
  概览: 平均 X 轮 | 最常用工具: gen_image/read_canvas_nodes | abandoned 率 X%

  段 1/15  ██ succeeded  |  8 轮  |  segment_id: xxxx__42
  ─────────────────────────────────────────────────
  Turn 1  [succeeded  4.2s]
  📋 画布状态（标注用）: 3 个节点 — [角色小传:林薇] [场景:第一幕] [参考图:3张]
      ↑ canvas_state_before，来自 user_content_blocks，eval replay 必须还原此状态
  👤 帮我把这场戏拆成分镜脚本，人物：妈妈30岁...
  🧠 用户粘贴了人物描述，需要先读画布再生成脚本...
  🔧 read_canvas_nodes {"include":["content"], "node_ids":["abc"]}  →  247ms ✅
  🔧 create_text_node {"title":"第一场 分镜脚本", ...}  →  13ms ✅
  💬 好的，我根据你描述的场景拆了7个镜头...

  Turn 2  [abandoned  —]
  📋 画布状态: 4 个节点（新增了分镜脚本节点）
  👤 第三镜头情绪再给力一点
  （用户未等回复就放弃）
  ─────────────────────────────────────────────────
```

### 5.2 数据链路

```
df_segments.pkl                               ← 采样起点（段粒度）
  → 人工阅读 cluster_summary，为每个 cluster 命名 scenario
  → 按 cluster 分层抽取 segment_id（每个 scenario 10~15 个段）
  → 通过 segment.conversation_id + segment.run_ids 定位 trace
  → ADB: SELECT * FROM saas.agent_worker_runs
         WHERE conversation_id IN (...)
         ORDER BY conversation_run_seq           ← 会话内按轮次排序
  → ADB: JOIN saas.agent_llm_call_logs ON run_id = id
         → 解析 turns JSON：thinking / output_text / tool_calls / tool_results
  → ADB: JOIN saas.agent_runs ON run_id = id
         → stop_reason / duration_ms / total_cost_usd / tokens
  → ADB: LEFT JOIN saas.agent_compact_events ON run_id = id
         → 标注压缩触发位置
  → 渲染 HTML（以 segment 为边界展示，跨 segment 的同一 conversation 分开展示）
```

### 5.3 开发步骤

```
Step 1  阅读 cluster_summary.csv，人工为每个 cluster 命名 scenario
        ▶ 场景标签打在"对话段"上；段级聚类下通用迭代类簇应已大幅减少

Step 2  写 trace 提取脚本（从 ADB 按 conversation_id 批量拉完整 trace）
Step 3  写 HTML 渲染脚本（输入 JSON → 输出 HTML，以 segment 为展示边界）
Step 4  人工走查，标注观察（哪些 tool_call 路径合理/异常，哪些 thinking 偏离等）
```

---

## 六、后续阶段（Phase 0 完成后讨论）

### Phase 1：构建 Eval 样本集

**输入：** Phase 0 trace HTML 报告中的每一个 turn

**步骤：**
1. 人工在 trace 报告上标注每个 turn 的 (A, B, C) 坐标
   - A 操作类型：从 `turns.tool_calls` 读实际执行，判断符合/偏离预期
   - B 创作阶段：从 `canvas_state_before`（`user_content_blocks`）判断
   - C 模态：从 `turns.tool_calls` 中的工具名读取
2. 从标注结果中筛选 Ground Truth 明确的 turn，写入 EvalSample schema
3. 按 **真实流量 × 失败风险** 加权分配样本量：
   - 流量权重：各 (A,B,C) 坐标点在 30 天日志中的占比
   - 风险权重：生视频 > 生图 > 纯文本；Restructure > Modify > Create；修订 > 场景细化 > 立项

**⚠️ 前置确认（开始 Phase 1 前）：**  
压缩（compact）发生后 `user_content_blocks` 的保真度——若已压缩，需确认是否要从画布存储系统单独拉版本化快照支持 replay。

### Phase 2：自动化评分

| 坐标点 | 优先级 | 评分方式 |
|---|---|---|
| (Create, 剧情结构, 纯文本) | 高，S1 核心 | 结构化输出 → 规则 + LLM-judge |
| (Modify, 修订, 生图) | 高，S2 核心 | 工具参数准确率 |
| (Query, 任意, 纯文本) | 高，负样本 | Agent 是否正确"不动手" |
| (Create, 任意, 生视频) | 中，成本高 | 模态路由正确性 |
| (Derive, 场景细化, 多模态) | 低，复杂 | 跨模态一致性 |

### Phase 3：对标行业 Benchmark（对外用）
| Benchmark | 关联坐标 |
|---|---|
| T2I-CompBench | (Create/Derive, *, 生图) |
| BFCL | (Query/Clarify, *, *)——function relevance detection |
| MT-Bench | (*, 修订, 纯文本) |

---

## 七、Open Questions

| # | 问题 | 状态 |
|---|---|---|
| Q1 | 30 天聚类结果出来后，cluster → scenario 的人工命名由谁来做？ | ✅ 已完成（2026-04-29） |
| Q2 | Trace HTML 报告主要给谁看？（影响信息密度）| 待定 |
| Q3 | 压缩（compact）发生后上下文几乎清零，是否以压缩为边界把会话分段评估？ | 待定 |
| Q4 | 观察期结束后，谁来主导从 trace 中提炼评价指标？ | 待定 |
| Q5 | S3 风格参考与灵感是否并入 S1 影视创作？两者锚定 query 有重叠，独立看有助于识别纯灵感阶段的 Agent 行为差异。 | 待定 |
| Q6 | Compact 后 `user_content_blocks` 是画布压缩摘要，还是仍足够还原画布状态用于 eval replay？如不够，Phase 1 前需建画布状态版本化存储。 | ⚠️ 需研发确认 |
