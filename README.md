# Canvas Agent Evals

TapNow 画布 Agent 评估框架——系统性分析 Agent 在真实用户场景下的行为表现，支持人工标注、意图分类、失败模式聚类。

> 第一次来：先看 [`docs/README.md`](docs/README.md) 文档索引

---

## 项目结构（按使用场景分组）

```
agent-eval/
│
├── adb_tools/                  ADB (AliCloud AnalyticDB) 连接 + schema 文档
├── evals/                      Kai 共享代码（render_trace.py / label_and_profile.py 等）
│                               annotation_tool 和 reference_intent 都依赖这里
├── labeling/                   人工标注体系（PM 用）
│   ├── SCHEMA.yaml             标注字段定义
│   ├── tools/                  prepare_pending / label_cli / compute_kappa
│   ├── pending/   (gitignore)  待标注样本
│   └── completed/              人工标注产物（按 labeler 分目录）★ git 共享
│
├── annotation_tool/            ★ Web 标注工具
│   ├── server.py               Flask 服务
│   ├── pool.py / db.py / migrate.py   预渲染 + SQLite
│   ├── analyze_scenario.py     场景分布分析（Kai 风格 + B/PM 维度合并）
│   ├── reclassify_existing.py  v1 OSM → v2 query-ref 分类迁移
│   ├── sync_to_lark.py         同步标注到飞书（待用）
│   └── data/      (gitignore)  本地 SQLite + 预渲染 trace HTML
│
├── reference_intent/           ★ 14 天 query 意图分类（PM 11 类 taxonomy）
│   ├── taxonomy.py             11 intent + 100 anchor query
│   ├── method_embedding.py     Gemini-embedding-001 主分类
│   ├── method_llm.py           Gemini-3.1-flash-lite 边界精判
│   ├── pipeline.py             主流程（拉 ADB + embed + 报告）
│   ├── config.json     (gitignore)  Vertex AI 凭证 (embedding 用)
│   ├── tap-testing-env-*.json (gitignore)  Vertex AI 凭证 (LLM 用)
│   └── data/          (gitignore)  embedding cache + 分类结果
│
└── docs/                       方法论 / taxonomy / 报告
    ├── README.md  ★             文档索引（按场景分组）
    ├── canvas_agent_evals_design.md   主设计文档（Kai）
    ├── 06-reference-intent-taxonomy.md PM 写的 11 类意图体系
    ├── standard_case_drafts.md  PM 早期 fixture 草案
    ├── cloud-deployment-plan.md 云部署方案
    ├── labeling-guideline.md    PM 标注 1-pager
    ├── evals-workflow.html      4 阶段 evals 流程示意
    └── scenarios/               真实数据分析报告
        ├── reference-intent-real-distribution-for-pm.md ★ PM-friendly
        ├── reference-intent-classification.md           完整技术报告
        └── archive/             旧版 OSM v1 时期报告（已过时）
```

---

## 核心工作流（按角色）

### PM 想做什么

| 想做的事 | 怎么做 |
|---|---|
| 看真实 image 任务分布 | 读 [`docs/scenarios/reference-intent-real-distribution-for-pm.md`](docs/scenarios/reference-intent-real-distribution-for-pm.md) |
| 给标注开始 | 读 [`docs/labeling-guideline.md`](docs/labeling-guideline.md) → 起 annotation_tool |
| 写 fixture 草案 | 参考 [`docs/standard_case_drafts.md`](docs/standard_case_drafts.md) |

### 工程想做什么

| 想做的事 | 入口 |
|---|---|
| 起标注 Web 工具 | `python annotation_tool/server.py` (本地) |
| 跑场景分布分析 | `python annotation_tool/analyze_scenario.py --scenario image-edit` |
| 给 14 天 query 打 PM 意图标 | `python reference_intent/pipeline.py` |
| LLM 精判 borderline | `python reference_intent/method_llm.py` |
| 单 trace 可视化 | `python evals/render_trace.py --run-id <id>` |
| OSM 自动标注 + 频率统计 | `python evals/label_and_profile.py` |

---

## 4 阶段 evals 流程（项目当前阶段定位）

```
阶段 1: Error Analysis      ← PM 标注 + reference_intent 分类 [当前]
阶段 2: 构建 Evaluator      ← 待 axial coding 完成后
阶段 3: 落地（CI / 监控）    ← Stage 3 部署后
阶段 4: 验证迭代有效性      ← paired replay
```

详见 [`docs/evals-workflow.html`](docs/evals-workflow.html)。

---

## 快速上手

### 0. ADB 凭证

```bash
cp adb_tools/.env.example adb_tools/.env
# 编辑 .env，填 ADB 连接信息（找团队拿）
```

### 1. 装依赖

```bash
pip install -r annotation_tool/requirements.txt
pip install google-cloud-aiplatform google-genai numpy   # reference_intent 用
```

### 2. 抽样 + 起标注 Web

```bash
python labeling/tools/prepare_pending.py  # 抽 14 天样本到 labeling/pending/
python annotation_tool/pool.py             # 预渲染 trace
python annotation_tool/server.py           # http://localhost:8765
```

### 3. 跑 query 意图分类

```bash
# 需要 Google Cloud service account JSON
# 放到 reference_intent/config.json (embedding) + reference_intent/tap-testing-env-*.json (LLM)

python reference_intent/pipeline.py   # 14 天全量分类，第一次 ~10 min，之后 ~3 min（cache）
```

### 4. 看分布报告

```
docs/scenarios/reference-intent-real-distribution-for-pm.md   PM-friendly
docs/scenarios/reference-intent-classification.md             完整技术版
```

---

## 凭证文件清单（全部 gitignore）

| 文件 | 用途 |
|---|---|
| `adb_tools/.env` | ADB 数据库连接 |
| `reference_intent/config.json` | Vertex AI service account (embedding) |
| `reference_intent/tap-testing-env-*.json` | Vertex AI service account (LLM 调 gemini-3.1-flash-lite) |

---

## 数据流

```
ADB 真实生产数据
   ↓ prepare_pending / pipeline 拉数（带 24h cache）
SQLite (annotation_tool/data/annot.db) + reference_intent/data/embeddings_cache/
   ↓
PM 标注 → labeling/completed/<labeler>/<conv>.json (git 共享)
Embedding 分类 → reference_intent/data/classified_results.jsonl
LLM 精判 → reference_intent/data/llm_judged.jsonl
   ↓
分析报告 docs/scenarios/*.md
```
