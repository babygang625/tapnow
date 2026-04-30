# TapNow 数据库查询上下文

数据库：AliCloud AnalyticDB MySQL（ADB），MySQL 兼容语法。  
主库：`saas`（业务数据）；辅助库：`test`（维度表、运营名单）。  
时区：数据库存储 UTC，业务时间需按需转换。  
金额单位：USD（payment_orders.amount、subscription_fee 等均为美元）。  
Tapies 单位：整数，1 USD ≈ 100 Tapies（具体汇率见 org_subscriptions.tapies_exchange_rate）。

---

## 核心表一览

| 表名 | 描述 | 主要 JOIN 键 |
|------|------|-------------|
| `saas.payment_orders` | 所有支付订单（订阅首购/续费/PAYG 充值等） | user_id, org_id |
| `saas.org_subscriptions` | 组织订阅记录（套餐、周期、状态） | org_id |
| `saas.user_info` | 用户基础信息（邮箱、注册时间、登录时间） | user_id |
| `saas.tapies_transactions` | Tapies 积分流水（充值/消耗） | user_id, org_id |
| `saas.generation_tasks` | AI 生成任务（图像/视频/文本/音频） | user_id, org_id |
| `saas.user_register_events` | 注册事件（含 IP、设备、来源、时区） | user_id |
| `saas.user_login_events` | 登录事件 | user_id |
| `saas.subscription_plans` | 套餐定义（价格、权益配置） | id = org_subscriptions.plan_id |
| `saas.invoices` | 开票记录 | org_id, user_id |
| `saas.user_invitation_records` | 邀请关系 | inviter_user_id, invitee_user_id |
| `test.country_region_mapping` | 国家码 → 地区/国家名映射 | country_code |

---

## 表详情

### saas.payment_orders — 支付订单

```
user_id          VARCHAR   用户 ID
org_id           VARCHAR   组织 ID
paid_at          TIMESTAMP 实际付款时间（UTC）
amount           DECIMAL   金额（USD）
currency         VARCHAR   货币（通常为 'usd'）
status           VARCHAR   见下方枚举
payment_type     VARCHAR   见下方枚举
transaction_id   VARCHAR   内部流水号
```

**status 枚举：**
- `completed` — 成功
- `pending` / `init` / `pending_manual_review` — 处理中
- `failed` — 失败
- `refunded` — 全额退款
- `partial_refund` — 部分退款

**payment_type 枚举：**
- `subscription_initial_charge` — 订阅首购
- `subscription_renewal` / `subscription_renew` — 订阅续费（两个值等价，历史数据差异）
- `subscription_upgrade` — 套餐升级
- `subscription_seat_adjustment` — 席位调整（通常排除）
- `tapies_recharge` — PAYG 充值
- `product_purchase` / `PRODUCT_PURCHASE` — 一次性产品购买

**常用过滤条件：**
```sql
-- 取有效付款（排除退款和席位调整）
WHERE status = 'completed'
  AND payment_type != 'subscription_seat_adjustment'

-- 取订阅付款
WHERE payment_type IN ('subscription_initial_charge', 'subscription_renewal', 'subscription_renew', 'subscription_upgrade')

-- 取 PAYG 充值
WHERE payment_type = 'tapies_recharge'
```

---

### saas.org_subscriptions — 订阅记录

```
org_id              VARCHAR   组织 ID
subscription_type   VARCHAR   套餐代码（如 'basic_monthly_v2'、'pro_monthly_v5'）
subscription_name   VARCHAR   套餐显示名
subscription_fee    DECIMAL   月费（USD）
billing_cycle       VARCHAR   billing_cycle 枚举（见下）
status              VARCHAR   订阅状态枚举（见下）
period_start        DATE      当前周期开始日（DATE 类型）
period_end          DATE      当前周期结束日（DATE 类型）
period_start_at     TIMESTAMP 当前周期开始时间（精确到秒）
period_end_at       TIMESTAMP 当前周期结束时间（精确到秒）
grace_period_end    DATE      宽限期结束日
tapies_exchange_rate INT      Tapies 兑换比率
plan_id             BIGINT    关联 subscription_plans.id
```

**status 枚举：**`ACTIVE` / `EXPIRED` / `CANCELLED` / `INACTIVE`

**billing_cycle 枚举：**`monthly` / `MONTHLY`（月付）；`annually` / `ANNUALLY`（年付）  
→ 分析时建议用 `LOWER(billing_cycle)` 统一

**subscription_type 命名规律：**
- `basic_*` — Basic 套餐
- `pro_monthly_v2` / `pro_monthly_v5` 等 — Pro 套餐（月付，不同价格版本）
- `pro_monthly_v2_30` / `pro_monthly_2026lny_23` 等 — Pro 大促版（后缀为价格或活动标识）
- `ultimate_*` — Ultimate 套餐
- `*_annually_*` — 年付版本

**注意：** 一个 org_id 可能有多条记录（历史周期），取当前有效订阅需加 `status = 'ACTIVE'` 或按 `period_end` 取最新一条。

---

### saas.user_info — 用户信息

```
user_id          VARCHAR  用户唯一 ID
email            VARCHAR  邮箱（可能为 NULL）
created_at       DATETIME 注册时间（需用 DATE(created_at) 取日期，存在 ADB 列解析 bug）
last_login_time  DATETIME 最近登录时间
status           VARCHAR  用户状态
utm_metadata     JSON     注册来源 UTM 参数
```

**注意：** `created_at` 列在 ADB 中有解析 bug，建议始终用 `DATE(created_at)` 取日期，不要直接比较原始值。

---

### saas.tapies_transactions — Tapies 流水

```
org_id               VARCHAR   组织 ID
user_id              VARCHAR   用户 ID
transaction_type     VARCHAR   枚举见下
amount               BIGINT    变动量（正为充入，负为消耗）
balance_after_transaction BIGINT 交易后余额
transaction_time     TIMESTAMP 交易时间（UTC）
reference_id         VARCHAR   关联的 payment_orders.transaction_id 或 generation_tasks.id
```

**transaction_type 枚举：**
- `DEPOSIT` — 充值（PAYG 购买或订阅赠送）
- `CONSUME` — 消耗（生成任务扣费）
- `QUOTA_DEPOSIT` — 配额充值
- `QUOTA_CONSUME` — 配额消耗
- `FREEZE` — 冻结
- `REVERSE` — 撤销/退还

**常用：** 统计消耗量用 `SUM(ABS(amount)) WHERE transaction_type = 'CONSUME'`

---

### saas.generation_tasks — 生成任务

```
id           VARCHAR   任务 ID
user_id      VARCHAR   用户 ID
org_id       VARCHAR   组织 ID
type         VARCHAR   任务类型：image / video / text / audio / 3d
status       VARCHAR   completed / failed / pending / processing
model_name   VARCHAR   模型名（如 'tamar-google-gemini-pro'、'nano-banana-flash'）
start_time   DATETIME  任务开始时间
end_time     DATETIME  任务结束时间（完成/失败后填充）
created_at   TIMESTAMP 创建时间
canvas_id    VARCHAR   关联画布 ID（可 NULL）
```

**注意：** 失败任务 `status = 'failed'`，成功率 = `SUM(status='completed') / COUNT(*)`。  
数量级：image ~2200 万，video ~340 万，text ~110 万，audio ~6 万。

---

### saas.user_register_events — 注册事件

```
user_id          VARCHAR   用户 ID
event_time       DATETIME  注册时间
register_method  VARCHAR   注册方式（email / google / wechat 等）
is_success       TINYINT   1=成功
ip_country_code  VARCHAR   IP 归属国家码（2位，如 'CN'、'US'）
ip_timezone      VARCHAR   IP 时区（如 'Asia/Shanghai'）
timezone         VARCHAR   客户端申报时区
device_type      VARCHAR   设备类型
utm_source       VARCHAR   来源渠道
utm_metadata     JSON      完整 UTM 参数
```

**与 test.country_region_mapping 的关联：**
```sql
LEFT JOIN test.country_region_mapping crm ON r.ip_country_code = crm.country_code
```

---

### test.country_region_mapping — 国家地区映射

```
country_code     VARCHAR   2位国家码（如 'CN'、'US'、'JP'）
region           VARCHAR   大区（如 '国内'、'北美'、'东南亚'）
country_name_cn  VARCHAR   中文国家名
primary_language VARCHAR   主要语言
```

---

## 常用 JOIN 关系

```sql
-- 用户 → 订阅
saas.user_info ui
JOIN saas.org_subscriptions os ON ui.current_active_org_id = os.org_id

-- 支付 → 订阅（关联同组织同时间段的订阅记录）
saas.payment_orders po
LEFT JOIN saas.org_subscriptions os
    ON po.org_id = os.org_id
   AND os.created_at BETWEEN DATE_SUB(po.paid_at, INTERVAL 2 DAY)
                          AND DATE_ADD(po.paid_at, INTERVAL 2 DAY)

-- 用户 → 注册地区
saas.user_register_events r
LEFT JOIN test.country_region_mapping crm ON r.ip_country_code = crm.country_code
```

---

## 首次付费用户的标准定义

```sql
-- 取每个用户的首笔 completed 订单
WITH first_pay AS (
    SELECT
        user_id, org_id, paid_at, amount, payment_type,
        ROW_NUMBER() OVER (PARTITION BY user_id ORDER BY paid_at ASC) AS rn
    FROM saas.payment_orders
    WHERE status = 'completed'
      AND payment_type != 'subscription_seat_adjustment'
)
SELECT * FROM first_pay WHERE rn = 1
```

**付费类型分类：**
- 订阅用户：`payment_type IN ('subscription_initial_charge', 'subscription_upgrade')`
- PAYG 用户：`payment_type = 'tapies_recharge'`
- 年付排除：关联 org_subscriptions 后过滤 `billing_cycle IN ('annually','ANNUALLY')`

---

## M0 / M1 时间窗口约定

分析付费用户行为时使用相对时间窗口（以首付日为起点，而非自然月）：

```
M0 = [first_paid_date, first_paid_date + 30 天)  ← 首月行为窗口
M1 = [first_paid_date + 31 天, first_paid_date + 60 天]  ← 次月留存窗口

M0 完整条件：first_paid_date + 30 天 ≤ TODAY
M1 完整条件：first_paid_date + 60 天 ≤ TODAY
```

---

## ADB 注意事项

1. **IN 子句上限**：ADB 默认限制 IN 列表 ≤ 4000 项，超出需分批查询
2. **user_info.created_at**：存在列解析 bug，取日期务必用 `DATE(created_at)`
3. **billing_cycle 大小写不统一**：查询时用 `LOWER(billing_cycle)` 归一化
4. **时区**：所有 timestamp 字段存储 UTC，需要本地时间时用 `CONVERT_TZ(ts, '+00:00', '+08:00')`
5. **CTE 支持**：完整支持 WITH 语句
6. **窗口函数**：完整支持 ROW_NUMBER / RANK / LAG / LEAD 等
