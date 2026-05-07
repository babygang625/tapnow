# Canvas Agent Annotation Tool

> Web 标注工具，配 Hamel-style error analysis 用。
> 跑通流程：从 Kai 已抽样的 conversation pending → 本地 Web UI 标注 → 同步到飞书表格备份。

---

## 0. 这个工具长什么样

```
┌────────┬────────────────────────────────┬────────────────────┐
│ 队列    │  Conversation Timeline         │  标注表单            │
│        │  （render_trace 渲染）           │                     │
│ ◯ 改图  │   • Round 1/9                  │  ① 完成度 [1234]    │
│ ✓ 改图  │   • Round 2/9 …                │  ② 一句话观察 *     │
│ ◯ 新图  │     - thinking / tool calls    │  ③ 用户满意度       │
│ ◯ 视频  │     - artifacts (图片/视频)     │  ④ 质量分           │
│ ...    │   • Round 9/9                  │  ⑤ 失败模式         │
│        │                                │  ⑥/⑦（可折叠）       │
└────────┴────────────────────────────────┴────────────────────┘
```

- 单位 = 一段 conversation（不是单 run），对齐 Kai 的 SCHEMA.yaml
- 完全键盘驱动：`j/k` 切换 · `1234` 表态 · `⌘+Enter` 保存并下一条
- 数据 source-of-truth = **本地 SQLite**（`annotation_tool/data/annot.db`），同时兼容写一份 JSON 到 `labeling/completed/<labeler>/` 供 git push 共享

---

## 1. 本地起服务（每个 PM 都跑一次）

### Step 0：Clone & 装依赖

```bash
git clone https://github.com/Tamar-Edge-AI/agent-eval.git
cd agent-eval
pip install -r annotation_tool/requirements.txt
```

ADB 连接需要 `.env` 文件（**不在 git 里**，找团队拿）：
```
adb_tools/.env
```

### Step 1：抽样（含 abandoned 配额）

```bash
# 默认: 最近 30 天，每场景 20 条 = 100 条
python labeling/tools/prepare_pending.py

# 自定义时间范围 / 场景 / 模型
python labeling/tools/prepare_pending.py --start-date 2026-05-01 --end-date 2026-05-07
python labeling/tools/prepare_pending.py --scenarios image-edit,video-edit --per-scenario 50
python labeling/tools/prepare_pending.py --models claude --days 7

python labeling/tools/prepare_pending.py --help    # 查所有参数
```

产物落到 `labeling/pending/<scenario>/<conv_id>.json`。
**这个目录在 .gitignore 里**——每个 PM 自己抽，含真实用户 query 不入仓。

> 想重新抽？`rm -rf labeling/pending && python labeling/tools/prepare_pending.py ...`

### Step 2：预渲染 conversation timeline（一次性，5–15 分钟）

```bash
python annotation_tool/pool.py
```

可选：
- `--scenario image-edit` 只渲染某个场景
- `--conv-id <id>` 只渲染一条
- `--skip-existing` 已渲染的跳过（增量场景）

产物：
- HTML 文件 → `annotation_tool/data/traces/<conv_id>.html`
- 元数据 → 自动写入 SQLite（conversations + rendered_traces 表）

### Step 3：起标注服务

```bash
python annotation_tool/server.py
```

打开 [http://localhost:8765](http://localhost:8765)，填名字（labeler ID），开始标。

> **首次升级到 SQLite 的 PM**：跑一次 `python annotation_tool/migrate.py` 把已有的
> `labeling/pending/` `labeling/completed/` `data/traces/` 文件一次性导入 SQLite。
> 跑过一次后续就不用再跑（pool.py 和 server.py 自动维护 DB）。

**键盘速记**

| 键 | 作用 |
|---|---|
| `j` / `k` | 下一条 / 上一条 |
| `1` `2` `3` `4` | 完成度：完整 / 部分 / 失败 / 不判 |
| `⌘+S` | 保存 |
| `⌘+Enter` | 保存并跳下一条 |

---

## 2. 标注结果存在哪

### ① 本地 SQLite（source of truth）

```
annotation_tool/data/annot.db
```

4 张表：`conversations` / `labels` / `rendered_traces` / `sampling_jobs`。
schema 设计见 [`docs/cloud-deployment-plan.md`](../docs/cloud-deployment-plan.md) §2.1。

查数据：

```bash
# 看各表行数
python annotation_tool/db.py stats

# SQL 查标了多少
sqlite3 annotation_tool/data/annot.db \
    "SELECT labeler_id, COUNT(*) FROM labels GROUP BY labeler_id"

# 拉某场景所有 observation 做 axial coding
sqlite3 -json annotation_tool/data/annot.db \
    "SELECT json_extract(l.data, '\$.most_critical_observation') AS obs
     FROM labels l JOIN conversations c USING (conversation_id)
     WHERE json_extract(c.data, '\$.scenario') = 'image-edit'"
```

### ② JSON 兜底（git 共享用）

为方便目前的 git push 协作流程，server.py 保存时**同时**会写一份到：

```
labeling/completed/<你的 labeler_id>/<conv_id>.json
```

按 labeler_id 分目录，PM 之间不冲突。**Stage 3 部署到云端后这部分会去掉**——
届时所有 PM 共享同一个 PostgreSQL，git 共享路径退役。

### ③ Git 共享（团队 PM 互相能看到对方标的）

按 labeler_id 分目录，PM 之间不冲突。**只 commit 自己的**：
```bash
git add labeling/completed/<你的 labeler_id>/
git commit -m "label: <你的名字> 标了 N 条"
git push
```
其他 PM `git pull` 就拿到全员的标注。**指定一个人定期同步到飞书**（见下节）。

### ③ 一次性导出
```bash
curl 'http://localhost:8765/api/export?labeler=<你的名字>' > labels.json
```

---

## 3. 同步到飞书（推荐：一个人集中做）

> **职责分工**：标注是分布式的（每个 PM 本地标 + git push），同步到飞书是集中式的（**1 个指定的人**跑同步脚本即可）。
> 这样 PM 不用装 lark-cli、不用 OAuth，飞书凭证只有 1 份。

### Step 0：同步人配置（一次性）

```bash
# 装 lark-cli（按官方文档）
# 然后用 bot 身份（不需要 OAuth，永不过期）
lark-cli auth status   # 确认 bot identity 可用
```

然后告诉工具表在哪。两种方式任选其一：

**方式 A：环境变量**
```bash
export LARK_BASE_TOKEN=xxxxxxxx     # 真实 base token，不是 wiki token
export LARK_TABLE_ID=tblXXXXX
```

**方式 B：写到本地配置文件**
```bash
cat > agent-eval_from_elaine/annotation_tool/.lark_config.json <<EOF
{
  "base_token": "xxxxxxxx",
  "table_id": "tblXXXXX"
}
EOF
```

> **wiki 链接 vs base token**：
> 如果你拿到的是 `https://xxx.larksuite.com/wiki/<wiki_token>` 这种链接，
> 那个 `wiki_token` **不是** base_token。要先解析出真实 token：
> ```bash
> lark-cli wiki spaces get_node --params '{"token":"<wiki_token>"}'
> # 返回里取 node.obj_token，那才是 LARK_BASE_TOKEN
> ```
> URL 里 `?table=tblxxx` 那段就是 `LARK_TABLE_ID`。

### Step 1：跑同步

```bash
# 全量同步（所有 labeler 都推一遍）
python agent-eval_from_elaine/annotation_tool/sync_to_lark.py

# 只同步某个人
python agent-eval_from_elaine/annotation_tool/sync_to_lark.py --labeler elaine

# 只看会推哪些（不真写 Lark）
python agent-eval_from_elaine/annotation_tool/sync_to_lark.py --dry-run
```

### 同步行为（重要）

- 主键 = `(conversation_id, labeler_id)`：同一条 conversation 多个 labeler 标的会作为不同行
- **upsert** 语义：同一 (conv_id, labeler) 第二次同步会**覆盖**已有行（不会重复）
- 本地是 source of truth，本地有的、Lark 没有 → 新增；本地有的、Lark 有 → 更新；**Lark 有但本地没有的不会被删**
- Lark 不可用 / 超时不影响标注流程，标注永远写本地

---

## 4. 飞书表格字段（首次同步前需在表里建好）

> 如果表是空的，第一次同步会失败——飞书 API 不能自动建字段。请先在 Lark Base 里建好这些列。

| 字段名 | 类型 | 说明 |
|---|---|---|
| `conversation_id` | 文本 | 主键① |
| `labeler_id` | 文本 | 主键② |
| `scenario` | 单选 | image-edit / image-create / video-edit / text-discuss / text-query |
| `primary_model` | 单选 | claude / qwen / deepseek / mixed |
| `primary_model_full` | 文本 | 详细模型名 |
| `O` `S` `M` | 单选 | (Operation, Stage, Modality) 自动标注 |
| `n_runs` | 数字 | conversation 总轮数 |
| `duration_s` | 数字 | 总耗时秒 |
| `cost_usd` | 数字 | 总花费 |
| `has_abandoned` | 单选 | yes/no |
| `has_failed` | 单选 | yes/no |
| `difficulty_hint` | 单选 | easy/medium/hard |
| `first_query` | 文本 | 第一句 query 截断 500 字 |
| `primary_intent` | 单选 | 9 个 enum，见 SCHEMA.yaml |
| `difficulty` | 单选 | easy/medium/hard |
| `intent_clarity` | 单选 | clear/ambiguous/changing |
| `task_completed` | 单选 | true_complete / partial / false_failed / unable_to_judge |
| `quality_score` | 数字 | 1-5 |
| `user_satisfaction_signal` | 单选 | positive/neutral/negative/abandoned/no_signal |
| `failure_modes` | 文本 | 多个 enum 用逗号拼接 |
| `observation` | 文本 | open coding 一句话 |
| `must_call_tools` | 文本 | gold（可空） |
| `must_not_call` | 文本 | gold（可空） |
| `expected_artifacts` | 文本 | gold（可空） |
| `labeled_at` | 文本 | ISO8601 |
| `time_spent_seconds` | 数字 | |

---

## 5. 部署到服务器（可选，未实现）

> 当前推荐每个 PM 本地跑——避免部署运维成本，数据通过飞书表格汇总。

如果未来要部署：
- Flask 服务直接部署即可（建议 gunicorn + nginx）
- 服务器需要 ADB 网络可达 + Lark API 可达
- pending / completed 目录需要持久化卷
- 多人并发标注时，按 labeler_id 隔离已天然解决冲突

---

## 6. 文件结构

```
<repo root> (Tamar-Edge-AI/agent-eval, main 分支)
├── adb_tools/             ← ADB 数据库连接（.env 不入仓）
├── evals/                 ← render_trace.py 等
├── labeling/              ← 标注体系（与 annotation_tool 配合使用）
│   ├── README.md
│   ├── SCHEMA.yaml        ← 标注字段定义
│   ├── tools/
│   │   ├── prepare_pending.py    ← 抽样
│   │   ├── label_cli.py          ← 备用 CLI 标注
│   │   └── compute_kappa.py      ← 一致性检验
│   ├── pending/<scenario>/*.json     ← 待标 (gitignore，本地生成)
│   └── completed/<labeler>/*.json    ← 已标 (★ git 共享)
└── annotation_tool/       ← Web 标注工具
    ├── README.md          ← 本文档
    ├── pool.py            ← 预渲染 trace timeline
    ├── server.py          ← Flask 标注服务
    ├── sync_to_lark.py    ← 同步到飞书
    ├── templates/index.html
    ├── data/traces/*.html ← 不入仓（每人本地生成）
    ├── .lark_config.json  ← 不入仓（含 token）
    ├── requirements.txt
    └── .gitignore
```

---

## 7. 排错速查

| 症状 | 原因 / 解法 |
|---|---|
| `pending 目录不存在` | 先跑 `prepare_pending.py` 抽样 |
| `trace 未渲染` | 先跑 `pool.py` 预渲染 |
| `param baseToken is invalid` | 你给的是 wiki_token；用 `lark-cli wiki spaces get_node` 解析出 obj_token |
| 同步报 `permission denied` | bot 没被加为 Base 协作者，去 Lark 表里加 bot 为可编辑 |
| `1254045 字段名不存在` | Lark 表里少建字段，按本文档第 4 节补 |
| `1254015 字段值类型不匹配` | 检查 Lark 表字段类型，按第 4 节定义 |
| 标注切换样本卡顿 | trace HTML 太大，正常；首次切换浏览器要解析 200KB+ |
| 端口 8765 被占 | `PORT=9000 python server.py` |

---

## 8. 关于工程哲学

- **本地是 source of truth**：飞书是 mirror，断网/挂掉不影响标注
- **conversation 级**：业务结果只能在对话结束时回看
- **binary 优先**：task_completed 4 选 1 是核心；quality_score 是辅助
- **open coding 必填**：observation 是 axial coding 的原料，不是装饰
- **schema 完全对齐 Kai**：`compute_kappa.py` / 未来 `calibrate_judge.py` 直接复用产物
