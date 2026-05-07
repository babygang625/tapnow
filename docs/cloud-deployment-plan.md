# 标注工具 — 云端部署改造方案

> 把 `annotation_tool` 从"每人本地起服务"改造成"统一云端部署，30 PM 共用"。
>
> **现状**：PM 各自 clone 仓库 + 本地起 Flask + 文件存储 + git 共享标注
> **目标**：单 VM 部署 + 飞书 SSO + 共享 PG + 自定义抽样 UI
> **不动**：[`labeling/SCHEMA.yaml`](../labeling/SCHEMA.yaml) 标注 schema、PM 操作流程、`evals/fixtures/` 框架

---

## 0. 设计原则

1. **这是内部工具，不是产品** —— 单 VM 起步，不上 K8s / 多区 / 多 PG
2. **不耦合生产 ADB** —— 标注 PG 是独立内部 DB；要把数据交给业务方走"按需导出"，不做实时双写
3. **现有 schema 不变** —— 字段定义、文件格式、failure mode 枚举都保持
4. **本地模式仍可用** —— 开发 / 离线场景，PM 仍能 clone 跑本地（共享同一份代码）
5. **可丢失 ≤ 1 天数据** —— 每日 cron 备份够用，不上实时主从

---

## 1. 现状 vs 目标架构

### 现状（每人本地）

```
PM A 机器                    PM B 机器
├── git clone                ├── git clone
├── prepare_pending.py    ←──┤  各自抽样
│   labeling/pending/        │  labeling/pending/      (互不可见)
├── pool.py                  ├── pool.py
│   data/traces/             │  data/traces/           (各自渲染)
├── server.py :8765          ├── server.py :8765
└── labeling/completed/A/    └── labeling/completed/B/
        │                            │
        └──── git push ──→ GitHub ←── git pull ─┘
                            │
                            └── kappa / 分析手动跑
```

**问题**：抽样不一致 / 渲染重复跑（每人 5-15min）/ 标注靠 git 同步（异步）/ 真实用户 query 散在各 PM 笔记本

### 目标（云端共享）

```
                  https://annotation.tapnow.top
                            │
                            ▼ Caddy (HTTPS)
                  ┌─────────────────────┐
PM A 浏览器 ──→  │ Flask :8080          │
PM B 浏览器 ──→  │ - 飞书 SSO 中间件     │
PM C 浏览器 ──→  │ - /api/sample (异步)  │
                  │ - /api/queue          │
                  │ - /api/label          │
                  │ - /trace_html/:cid    │
                  └─────────────────────┘
                            │            │
                            ▼            ▼
                  ┌─────────────┐  ┌──────────────┐
                  │ PostgreSQL  │  │ /var/traces/ │
                  │  conversa-  │  │  (持久卷)    │
                  │  tions      │  │  HTML 文件   │
                  │  labels     │  │              │
                  │  jobs       │  └──────────────┘
                  └─────────────┘
                        ▲
                        │ 每日 cron
                  ┌─────────────┐
                  │ pg_dump → S3 │
                  └─────────────┘

            ─── 数据团队按需 ───
                   │
                   ▼
      手动 / cron 导出 CSV
                   │
                   ▼
      ADB / 业务 dashboard
                   │
                   └── 不实时回写 ★
```

---

## 2. 四类改造

### 2.1 存储：文件 → PostgreSQL

把 `labeling/pending/` `labeling/completed/` `annotation_tool/data/traces/` 这三类数据搬进 DB。

#### Schema 设计原则：Hybrid（少数高频列 + 一个 JSONB 大筐）

**为什么不全用结构化字段**：标注 schema 仍在演进——加新失败模式、加新观察维度都很常见。
全结构化每次都要找 DBA 跑 `ALTER TABLE`，迭代摩擦大。

**为什么不全用 JSONB**：常用过滤（按时间、按 sample_tag、按状态）走 JSONB 慢且难加索引。

**最小可用 schema**（4 张表 14 个字段）：

```sql
-- ============================================================
-- 1. labels — PM 的人工标注
-- ============================================================
CREATE TABLE labels (
    conversation_id  TEXT NOT NULL,
    labeler_id       TEXT NOT NULL,
    labeled_at       TIMESTAMP DEFAULT NOW(),    -- ★ 99% 查询带时间，独立成列
    data             JSONB NOT NULL,             -- 其余所有字段（schema 演进无成本）
    PRIMARY KEY (conversation_id, labeler_id)
);
CREATE INDEX idx_labels_time ON labels (labeled_at);

-- data JSONB 内容（结构对齐 labeling/SCHEMA.yaml）：
-- {
--   "task_completed": "false_failed",         -- pass/partial/fail/unsure
--   "quality_score": 3,
--   "user_satisfaction_signal": "negative",
--   "failure_modes": ["missing_context_ref", "over_clarify"],
--   "most_critical_observation": "...",       -- open coding 自由文本
--   "primary_intent": "image_revision",
--   "difficulty": "hard",
--   "intent_clarity": "clear",
--   "must_call_tools": [...],                 -- gold (可空)
--   "must_not_call": [...],
--   "expected_artifacts": [...],
--   "time_spent_seconds": 47,
--   "is_double_label": false
-- }


-- ============================================================
-- 2. conversations — 抽样池（所有 PM 共享）
-- ============================================================
CREATE TABLE conversations (
    conversation_id  TEXT PRIMARY KEY,
    sample_tag       TEXT NOT NULL,              -- ★ 切换 pool 必备
    sampled_at       TIMESTAMP DEFAULT NOW(),
    data             JSONB NOT NULL              -- 其余全部
);
CREATE INDEX idx_conv_tag ON conversations (sample_tag);

-- data JSONB 内容（来自 prepare_pending 抽样产出）:
-- {
--   "canvas_id": "...",
--   "user_id": "...",
--   "org_id": "...",
--   "scenario": "image-edit",
--   "primary_model": "claude",
--   "primary_model_full": "claude-sonnet-4-7",
--   "OSM": {"O": "Derive", "S": "修订", "M": "生图"},
--   "has_abandoned": true,
--   "has_failed": false,
--   "difficulty_hint": "hard",
--   "first_query_at": "2026-05-04T10:57:15",
--   "conversation_window": {"total_runs": 9, "total_duration_s": 672, ...},
--   "context_for_labeler": {"queries": [...], "tools": [...], "statuses": [...]}
-- }


-- ============================================================
-- 3. rendered_traces — 预渲染 HTML 元数据（HTML 本体在文件系统）
-- ============================================================
CREATE TABLE rendered_traces (
    conversation_id  TEXT PRIMARY KEY,
    file_path        TEXT NOT NULL,              -- /var/traces/<cid>.html
    rendered_at      TIMESTAMP DEFAULT NOW()
);


-- ============================================================
-- 4. sampling_jobs — 异步抽样任务状态
-- ============================================================
CREATE TABLE sampling_jobs (
    job_id           TEXT PRIMARY KEY,
    status           TEXT NOT NULL,              -- queued/fetching/rendering/done/failed
    created_at       TIMESTAMP DEFAULT NOW(),
    data             JSONB NOT NULL              -- params + progress + error
);

-- data JSONB 内容:
-- {
--   "requested_by": "elaine",
--   "sample_tag": "elaine_may7",
--   "params": {"start_date": "2026-05-01", "scenarios": ["image-edit"], ...},
--   "progress": {"fetched": 100, "rendered": 30},
--   "error": null,
--   "finished_at": null
-- }
```

#### 查询示例

JSONB 操作不复杂，几个常用语法：`->` 取对象、`->>` 取文本、`?` 检查 key 存在、`@>` 包含。

```sql
-- 算各 failure mode 频次（最常用的 axial coding 准备工作）
SELECT jsonb_array_elements_text(data->'failure_modes') AS mode,
       COUNT(*) AS n
FROM labels GROUP BY mode ORDER BY n DESC;

-- 上周 elaine 标了多少
SELECT COUNT(*) FROM labels
WHERE labeler_id = 'elaine' AND labeled_at >= NOW() - INTERVAL '7 days';

-- 改图场景的 fail 案例
SELECT l.conversation_id, l.data->>'most_critical_observation'
FROM labels l JOIN conversations c USING (conversation_id)
WHERE c.data->>'scenario' = 'image-edit'
  AND l.data->>'task_completed' = 'false_failed';

-- 难度 hard 的样本质量分均值
SELECT AVG((data->>'quality_score')::int) FROM labels
WHERE data->>'difficulty' = 'hard';
```

#### 后悔了想加索引怎么办

PG 支持 **generated column**——任何 JSONB 字段都能事后提升为索引列，**不用改已有数据**：

```sql
ALTER TABLE labels
    ADD COLUMN task_completed TEXT
    GENERATED ALWAYS AS (data->>'task_completed') STORED;
CREATE INDEX idx_labels_tc ON labels (task_completed);
```

所以 schema 设计**不要纠结现在抽不抽某个字段**——永远可以反悔。

#### 关键改动

| 文件 | 改动 |
|---|---|
| `server.py` | 所有 file IO 换成 SQL；保留同样的 API 形状 |
| `pool.py` | 从 ADB 拉 trace 后，把 conversation 写入 DB + HTML 写到 `/var/traces/` |
| `prepare_pending.py` | 不再写文件，直接 INSERT 到 conversations 表 |
| `sync_to_lark.py` | 弃用（不再需要：业务方直接读 PG / 数据团队按需导出）|

### 2.2 抽样：CLI → UI

后端：

```python
# POST /api/sample
{
    "sample_tag": "elaine_may7",
    "start_date": "2026-05-01",
    "end_date":   "2026-05-07",
    "scenarios":  ["image-edit", "video-edit"],
    "models":     ["claude"],
    "per_scenario": 50,
    "abandoned_ratio": 0.20
}
→ 返回 job_id，异步执行

# GET /api/sample/<job_id>
→ {"status": "rendering", "progress": {"fetched": 100, "rendered": 30}}
```

执行用 thread pool 起步：

```python
# server.py
from concurrent.futures import ThreadPoolExecutor
EXECUTOR = ThreadPoolExecutor(max_workers=2)

def run_sampling_job(job_id, params):
    # 1. 跑 prepare_pending.fetch_conversations
    # 2. 写 conversations 表
    # 3. 跑 pool.render_one_conversation 循环
    # 4. 更新 sampling_jobs.progress 每 N 条
```

前端：

```
┌─ 顶栏：[新建抽样] ────────────┐
└──────────────────────────────┘

点击 → modal:
┌─ 新建抽样 ────────────────────┐
│ 标签: [pm_alice_may7        ] │
│ 时间: [2026-05-01] - [2026-05-07] │
│ 场景: ☑image-edit ☑video-edit │
│ 模型: ☑claude ☐qwen ☐deepseek │
│ 每场景: [50]                   │
│ abandoned 比例: [0.20]         │
│      [取消]   [开始]           │
└──────────────────────────────┘

进度：
┌─ 抽样进度 ────────────────────┐
│ ⏵ pm_alice_may7              │
│   抽样 100/100 ✓              │
│   渲染 32/100 ▒▒▒▒░░░░░ 32%   │
└──────────────────────────────┘
```

队列左栏增加 **"切换 pool"** dropdown：

```
当前 pool: [default ▾]
            └ default
              elaine_may7
              pm_alice_may7
              + 新建...
```

### 2.3 认证：飞书 SSO

```python
# Flask 中间件
@app.before_request
def require_auth():
    if request.path.startswith("/static/"): return
    if request.path == "/login":            return
    if "user" not in session:
        return redirect("/login")

# /login → 跳转飞书 OAuth
# /oauth/callback → 拿 user_id + name → session["user"] = {...}
```

UI 顶栏：

- labeler ID 自动 = 飞书 user 名（不能改、不能伪造）
- 右上角"退出"按钮

权限设计起步**不分级**：所有登录用户都能看 / 标 / 抽样。后续按需要再加角色。

### 2.4 部署：Docker + Caddy + 单 VM

`docker-compose.yml`：

```yaml
services:
  app:
    build: .
    environment:
      DATABASE_URL: postgres://annot:xxx@db:5432/annot
      LARK_APP_ID: cli_xxxxx
      LARK_APP_SECRET: xxxxx
      ADB_USER: ...
      ADB_PASSWORD: ...
    volumes:
      - traces:/var/traces
    depends_on: [db]

  db:
    image: postgres:16
    environment:
      POSTGRES_DB: annot
      POSTGRES_USER: annot
      POSTGRES_PASSWORD: xxx
    volumes:
      - pgdata:/var/lib/postgresql/data

  caddy:
    image: caddy:2
    ports: ["443:443", "80:80"]
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile
      - caddydata:/data
    depends_on: [app]

  backup:
    image: postgres:16
    volumes:
      - pgbackup:/backup
    entrypoint: |
      sh -c 'while true; do
        pg_dump -h db -U annot annot | gzip > /backup/$(date +%F).sql.gz;
        find /backup -mtime +30 -delete;
        sleep 86400;
      done'
    depends_on: [db]

volumes:
  pgdata:
  traces:
  caddydata:
  pgbackup:
```

`Caddyfile`：

```
annotation.tapnow.top {
    reverse_proxy app:8080
    encode gzip
}
```

---

## 3. 数据流

### 3.1 PM 标注一条 conversation

```
PM 浏览器
  │
  ├─[1] GET /api/queue?tag=default
  │       Flask: SELECT * FROM conversations WHERE sample_tag='default'
  │              LEFT JOIN labels ON ... WHERE labeler_id=<session.user>
  │
  ├─[2] 用户点一条 → GET /api/conversation/<cid>
  │       Flask: SELECT FROM conversations WHERE conversation_id=...
  │              + SELECT FROM labels WHERE conversation_id=... AND labeler_id=...
  │
  ├─[3] iframe 加载 GET /trace_html/<cid>
  │       Flask: 读 /var/traces/<cid>.html 直接返回
  │
  └─[4] PM 标完点保存 → POST /api/label/<cid>
          Flask: INSERT INTO labels ... ON CONFLICT (cid, labeler) DO UPDATE
          → 立即对所有 PM 可见 (没有 git push 延迟)
```

### 3.2 PM 自定义抽样

```
PM 点"新建抽样"
  │
  ├─[1] POST /api/sample {tag, start_date, scenarios, ...}
  │       Flask:
  │         INSERT INTO sampling_jobs (job_id, status='queued', ...)
  │         executor.submit(run_sampling_job, job_id, params)
  │       → 立刻返回 job_id
  │
  ├─[2] 轮询 GET /api/sample/<job_id>
  │       Flask: SELECT progress FROM sampling_jobs
  │
  └─[3] 后台 thread:
          a. 跑 prepare_pending.fetch_conversations(...)
          b. INSERT INTO conversations (sample_tag=<tag>, ...)
          c. for conv: render HTML → 写 /var/traces/<cid>.html
                       INSERT INTO rendered_traces
                       UPDATE sampling_jobs.progress
          d. UPDATE sampling_jobs SET status='done'
```

### 3.3 数据团队拿 evals 数据

不通过 API。直接从 PG 拉：

```sql
-- 直接 SQL 给数据分析
SELECT c.scenario, c.osm_o, c.osm_m,
       l.task_completed, l.failure_modes, l.most_critical_observation,
       l.labeler_id, l.labeled_at
FROM labels l
JOIN conversations c USING (conversation_id)
WHERE c.sample_tag = 'default'
  AND l.labeled_at >= NOW() - INTERVAL '7 days';
```

或者每周 cron 导一份 CSV 给数据团队：

```bash
psql -c "\copy (SELECT ...) TO 'labels_weekly.csv' CSV HEADER"
```

**ADB 永远不被 annotation_tool 写入**。如果业务 dashboard 想看 evals 数据，让数据团队从 PG 拉过去（pull，不是 push）。

---

## 4. 实施 Stage

### Stage 1：文件 → SQLite （1 天）

**目的**：先把 file IO 抽出来，但**仍然能在本地跑**。SQLite 是中间步骤，部署时换成 PG 只是换 URL。

- 引入 SQLAlchemy（轻量 ORM）
- 写 schema migration（Alembic）
- 改 server.py / pool.py / prepare_pending.py 用 SQLAlchemy
- 默认 DB URL = `sqlite:///./data/annot.db`
- 提供迁移脚本：把现有 `labeling/completed/<labeler>/*.json` 一次性导入 SQLite

**对现有 PM 影响**：`git pull` 之后第一次跑会自动建本地 SQLite 并迁移已有 JSON。**无感切换**。

### Stage 2：自定义抽样 UI （2 天）

- 后端 `/api/sample` + `/api/sample/<job_id>`
- thread pool + 任务表
- 前端 modal + 进度条 + pool 切换 dropdown
- 仍然本地跑

### Stage 3：Docker + PG + 飞书 SSO + 部署 （3 天）

- Dockerfile + docker-compose.yml
- SQLite → PG（schema 不变，只改 DATABASE_URL）
- 飞书开放平台建应用，拿 LARK_APP_ID / SECRET
- Flask OAuth 中间件
- Caddyfile + 域名解析
- pg_dump cron
- Matthew 配合：申请 VM、域名、防火墙白名单、部署、HTTPS 验证

### Stage 4（可选）：HTML 上 OSS （0.5 天）

- 当 traces 数到几千、磁盘吃紧再做
- 把 `/var/traces/` 改成 OSS bucket
- `/trace_html/<cid>` 改成跳转到签名 URL（短时效）

### Stage 5（暂不做）：写 ADB

观察半年。业务真有需要就写一个独立的导出 cron job，不放进 annotation_tool 的请求路径。

---

## 5. 部署清单

| 项 | 规格 / 内容 |
|---|---|
| VM | 2 vCPU / 4GB RAM / 50GB 磁盘 起步（30 PM 够用）|
| OS | Ubuntu 22.04 LTS |
| 域名 | `annotation.tapnow.top`（找 Matthew 申请 + DNS）|
| HTTPS | Caddy 自动 Let's Encrypt |
| ADB 网络 | VM IP 加白名单（标注后端要拉 trace）|
| 备份 | pg_dump 每日，保留 30 天，存独立磁盘或 OSS |
| 监控起步 | docker logs + 简单 healthcheck (`/health`) |
| 升级 | `git pull && docker-compose up --build -d`|

---

## 6. 边界 — 明确不做什么

| 不做的事 | 理由 |
|---|---|
| K8s / 多区部署 | 单 VM 30 PM 够用，K8s 是过度工程 |
| 多人实时协作（同一 conv 多人编辑）| 主键 (cid, labeler) 已天然隔离，没需求 |
| 标注质量自动审 | axial coding 之后再说 |
| 可视化 dashboard | 用 Metabase / Superset 直接接 PG 即可 |
| Evaluator-as-a-Service（API）| evals 体系还没稳定，太早 |
| 角色权限分级 | 内部工具，所有登录用户同权 |
| 标注修订历史 | 当前覆盖式更新够用，必要时再加 audit log 表 |
| 双写 ADB | 关注点分离，PG 是源 |
| 多语言 / 国际化 | 内部中文团队 |
| 移动端适配 | 标注本来就要看大量 trace，桌面浏览器更合适 |

---

## 7. 风险 + 缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| PG 数据丢失 | 标注全没 | 每日 pg_dump 备份到 OSS 或独立磁盘 |
| ADB 拉数失败导致渲染卡住 | 抽样任务 hang | 任务状态机 + 超时 + 失败重试机制 |
| 飞书 SSO 服务挂 | PM 登不上 | 临时开 backdoor token（仅 admin）|
| 单 VM 重启 | 几分钟不可用 | 内部工具可接受；PM 重连即可 |
| 真实 user query 泄漏（VM 被入侵）| 用户隐私事故 | 防火墙最小开放 / 飞书 SSO 强制 / VM 不暴露 SSH 公网 |
| 标注 schema 演进 | DB 字段要加 | Alembic migration，向后兼容 |

---

## 8. 数据治理

### 8.1 谁能看什么

- **登录的 PM**：所有 conversations + 所有 PM 的 labels（透明，方便互校）
- **未登录用户**：什么都看不到（飞书 SSO 拦截）
- **数据团队**：直连 PG read replica（如果有），或定期收 CSV

### 8.2 数据保留

- **conversations + labels**：永久保留（小数据量，不删）
- **rendered HTML**：超过 90 天且没有人点开过的可以归档到冷存储
- **sampling_jobs**：保留 90 天，用于审计"谁在什么时候抽了什么"

### 8.3 隐私

- 真实 user_query 落 PG 是必要的（不然标注没法做）
- 不出 VM 边界：API 不暴露 raw query 给未登录用户
- 不进 ADB：不污染生产 DB
- 备份加密上传 OSS

---

## 9. 第一周开发节奏（建议）

| Day | 干什么 | 谁 |
|---|---|---|
| 1 | Stage 1 SQLite 化 + 数据迁移脚本 | 我 |
| 2 | Stage 1 测试 + PM `git pull` 平滑切换 | 我 + PM 试用 |
| 3 | Stage 2 抽样 API + thread pool | 我 |
| 4 | Stage 2 前端 modal + 进度条 + pool 切换 | 我 |
| 5 | Stage 3 Dockerfile + docker-compose + 飞书 SSO 集成 | 我 |
| 6 | 协调 Matthew：VM / 域名 / 白名单 / 部署 | Matthew + 我 |
| 7 | 灰度（先 3 个 PM 试用云端版本）+ 修 bug | 我 + 早鸟 PM |

部署稳定 1 周后全员切换。本地版本仍保留作为 fallback / 离线场景。

---

## 附录 A：环境变量清单

```bash
# 应用
DATABASE_URL=postgres://annot:xxx@db:5432/annot
TRACES_DIR=/var/traces
SECRET_KEY=<random 32 bytes>

# 飞书 SSO
LARK_APP_ID=cli_xxx
LARK_APP_SECRET=xxx
LARK_REDIRECT_URI=https://annotation.tapnow.top/oauth/callback

# ADB（保留只读凭证）
ADB_USER=...
ADB_PASSWORD=...
ADB_HOST=...
ADB_DATABASE=...

# 可选
SENTRY_DSN=  # 错误追踪
```

## 附录 B：API 端点（Stage 3 之后完整列表）

| 方法 | 端点 | 说明 |
|---|---|---|
| GET | `/login` | 跳转飞书 OAuth |
| GET | `/oauth/callback` | 飞书回调 |
| GET | `/logout` | 退出 |
| GET | `/health` | 健康检查（不需 auth）|
| GET | `/api/queue?tag=...` | 拉某个 pool 的队列 |
| GET | `/api/conversation/<cid>` | 单条 conversation 元数据 + 当前 labeler 已有标注 |
| POST | `/api/label/<cid>` | 写标注 (upsert) |
| DELETE | `/api/label/<cid>` | 撤销标注 |
| GET | `/api/export?labeler=...&tag=...` | 导出某个 labeler 的全部标注 (JSON) |
| GET | `/trace_html/<cid>` | 预渲染 HTML |
| POST | `/api/sample` | 触发抽样 job，返回 job_id |
| GET | `/api/sample/<job_id>` | 查 job 进度 |
| GET | `/api/sample/jobs?status=running` | 列出所有 job |
| GET | `/api/tags` | 列出所有 sample_tag |
