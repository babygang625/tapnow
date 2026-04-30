"""
TapNow ADB 查询工具
===================
对外暴露两个函数，可直接注册为任意 Agent 框架的 tool：

  query(sql)        → 执行 SQL，返回 list[dict]
  get_context()     → 返回 adb_context.md 全文（供 Agent 理解 schema）

Agent 接入示例（OpenAI function calling / LangChain / 自定义）：
  见文件底部 TOOL_SCHEMA
"""

import os
from pathlib import Path
from sqlalchemy import create_engine, text

# 从 .env 加载凭据（如果安装了 python-dotenv）
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / '.env')
except ImportError:
    pass

# ── 连接配置（从环境变量读取）──────────────────────────────
_DB_CONFIG = {
    'user':     os.environ['ADB_USER'],
    'password': os.environ['ADB_PASSWORD'],
    'host':     os.environ['ADB_HOST'],
    'database': os.environ.get('ADB_DATABASE', 'saas'),
    'port':     int(os.environ.get('ADB_PORT', 3306)),
}

_engine = create_engine(
    f"mysql+pymysql://{_DB_CONFIG['user']}:{_DB_CONFIG['password']}"
    f"@{_DB_CONFIG['host']}:{_DB_CONFIG['port']}/{_DB_CONFIG['database']}?charset=utf8mb4",
    pool_pre_ping=True,
    pool_recycle=240,
    pool_size=3,
    max_overflow=2,
)

_CONTEXT_PATH = Path(__file__).parent / 'adb_context.md'

# ADB IN 子句上限
_ADB_IN_LIMIT = 4000


# ── 公开 API ──────────────────────────────────────────────

def query(sql: str, max_rows: int = 5000) -> list[dict]:
    """
    执行任意只读 SQL，返回 list[dict]。

    Args:
        sql:      SQL 字符串（SELECT 语句）
        max_rows: 最多返回行数，默认 5000，防止意外拉取全表

    Returns:
        list[dict]，每行是一个字典，key 为列名

    Raises:
        ValueError:  非 SELECT 语句
        RuntimeError: 查询执行失败
    """
    sql_stripped = sql.strip()
    if not (sql_stripped.upper().startswith('SELECT') or sql_stripped.upper().startswith('WITH')):
        raise ValueError("只允许 SELECT 语句")

    # 自动加 LIMIT 防超量
    sql_limited = _add_limit(sql_stripped, max_rows)

    try:
        with _engine.connect() as conn:
            result = conn.execute(text(sql_limited))
            cols = list(result.keys())
            rows = result.fetchall()
        return [dict(zip(cols, _cast_row(r))) for r in rows]
    except Exception as e:
        raise RuntimeError(f"查询失败: {e}") from e


def get_context() -> str:
    """
    返回 adb_context.md 全文。
    将此内容放入 Agent 的 system prompt 或 context，
    Agent 即可理解表结构、枚举值和常用查询模式。
    """
    return _CONTEXT_PATH.read_text(encoding='utf-8')


# ── 内部工具 ──────────────────────────────────────────────

def _add_limit(sql: str, n: int) -> str:
    """如果 SQL 没有 LIMIT，自动追加"""
    if 'limit' not in sql.lower():
        return f"{sql.rstrip(';')} LIMIT {n}"
    return sql


def _cast_row(row) -> list:
    """将 ADB 返回的 decimal.Decimal 等类型转为 Python 原生类型"""
    import decimal, datetime
    result = []
    for v in row:
        if isinstance(v, decimal.Decimal):
            result.append(float(v))
        elif isinstance(v, (datetime.datetime, datetime.date)):
            result.append(str(v))
        else:
            result.append(v)
    return result


# ── Agent Tool Schema（OpenAI / 兼容格式）────────────────
# 将此 schema 注册到任意支持 function calling 的框架即可

TOOL_SCHEMA = [
    {
        "name": "query_adb",
        "description": (
            "查询 TapNow 业务数据库（ADB MySQL）。"
            "支持 saas.payment_orders、saas.org_subscriptions、saas.user_info、"
            "saas.tapies_transactions、saas.generation_tasks 等核心表。"
            "只允许 SELECT 语句，最多返回 5000 行。"
            "调用前先通过 get_schema 了解表结构。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "sql": {
                    "type": "string",
                    "description": "要执行的 SELECT SQL 语句"
                },
                "max_rows": {
                    "type": "integer",
                    "description": "最多返回行数，默认 5000",
                    "default": 5000
                }
            },
            "required": ["sql"]
        }
    },
    {
        "name": "get_schema",
        "description": (
            "返回数据库 schema 文档，包含所有表的字段说明、枚举值、"
            "常用 JOIN 关系和查询注意事项。"
            "不确定表结构时优先调用此函数。"
        ),
        "parameters": {
            "type": "object",
            "properties": {},
            "required": []
        }
    }
]

# 对应的执行函数映射（供框架调用）
TOOL_FUNCTIONS = {
    "query_adb":  lambda args: query(args["sql"], args.get("max_rows", 5000)),
    "get_schema": lambda args: get_context(),
}


# ── 命令行快速测试 ─────────────────────────────────────────
if __name__ == '__main__':
    import json, sys
    sql = sys.argv[1] if len(sys.argv) > 1 else "SELECT COUNT(*) AS cnt FROM saas.payment_orders WHERE status='completed'"
    rows = query(sql)
    print(json.dumps(rows, ensure_ascii=False, indent=2))
