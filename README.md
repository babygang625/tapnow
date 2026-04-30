# Canvas Agent Evals

TapNow 画布 Agent 评估框架 — 用于系统性分析和可视化画布 Agent 在真实用户场景下的行为表现。

---

## 项目结构

```
agent-eval/
├── adb_tools/
│   ├── adb_tool.py          # ADB (AliCloud AnalyticDB) 查询工具
│   ├── adb_context.md       # 数据库 schema 文档
│   └── .env.example         # 连接配置示例
└── evals/
    ├── render_trace.py          # 单条 run 可视化为 HTML 报告
    ├── label_and_profile.py     # OSM 自动标注 + 坐标频率分析
    ├── fetch_and_cluster.py     # 从 ADB 拉取数据 + 对话段聚类
    ├── query_cluster.ipynb      # 用户 query 聚类分析 notebook
    ├── fetch_observations.sql   # 观察记录原始数据拉取 SQL
    ├── canvas_agent_evals_design.md  # eval 设计文档（OSM 框架、数据结构）
    ├── canvas_agent_evals_prd.md     # eval PRD
    └── output/                  # 本地生成文件（不上传）
```

---

## OSM 评估框架

所有 run 按三个维度标注，形成坐标系：

| 维度 | 含义 | 主要取值 |
|------|------|---------|
| **O**（操作类型） | Agent 这一轮做了什么 | Derive · Query · Modify · Create · Clarify |
| **S**（创作阶段） | 用户当前处于哪个阶段 | 场景细化 · 修订 · 立项 · 角色构建 · 剧情结构 |
| **M**（媒体模态） | 输出了哪类媒体 | 生图 · 生视频 · 纯文本 · 多模态组合 |

真实流量 90% 收敛在 4 个坐标：`(Derive, 场景细化, 生图)`、`(Query, 场景细化, 纯文本)`、`(Derive, 场景细化, 纯文本)`、`(Derive, 场景细化, 生视频)`。

---

## 快速上手

**1. 配置数据库连接**

```bash
cp adb_tools/.env.example adb_tools/.env
# 编辑 adb_tools/.env，填入 ADB 连接信息
```

**2. 安装依赖**

```bash
pip install sqlalchemy pymysql pandas scikit-learn umap-learn python-dotenv
```

**3. 可视化一条 run**

```bash
# 自动选取最近 3 天内最典型的一条 run
python evals/render_trace.py

# 指定 run_id
python evals/render_trace.py --run-id <run_id>

# 扩大时间窗口
python evals/render_trace.py --days 7
```

输出 HTML 报告到 `evals/output/`，包含：对话历史、context 压缩事件、用户输入、画布状态（前/后）、Agent 思考过程、工具调用链（按 turn 分组）、Agent 回复。

**4. OSM 标注 + 频率分析**

```bash
python evals/label_and_profile.py           # 默认 14 天，5000 条
python evals/label_and_profile.py --days 7 --limit 2000
```

输出 `output/coord_frequency.csv`，用于指导 eval 用例配额规划。

**5. Query 聚类分析**

```bash
# 拉取数据 + 自动聚类
python evals/fetch_and_cluster.py

# 在 notebook 中交互式分析
jupyter notebook evals/query_cluster.ipynb
```

使用 TF-IDF + KMeans + UMAP 对用户 query 做对话段级聚类，识别 11 个用户场景。

---

## 主要数据表

| 表 | 用途 |
|----|------|
| `saas.agent_worker_runs` | 每轮 run（query、status、conversation_run_seq） |
| `saas.agent_llm_call_logs` | turns JSON + 画布快照（user_content_blocks） |
| `saas.agent_runs` | duration_ms、total_cost_usd、stop_reason |
| `saas.generation_tasks` | 生图 / 视频任务（outputs、model_name、translated_prompt） |
| `saas.agent_compact_events` | context 压缩事件（pre/post_input_tokens、tokens_saved） |

---

## 环境变量

| 变量 | 说明 |
|------|------|
| `ADB_USER` | 数据库用户名 |
| `ADB_PASSWORD` | 数据库密码 |
| `ADB_HOST` | ADB 主机地址 |
| `ADB_DATABASE` | 数据库名（默认 `saas`） |
| `ADB_PORT` | 端口（默认 `3306`） |
