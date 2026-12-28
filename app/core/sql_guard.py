"""
SQL 静态安全护栏（基于 SQLGlot AST）

在 SQL 进入数据库 EXPLAIN 与执行前，完成静态安全校验与规范化：
1. 清理 LLM 可能输出的 Markdown 代码块包裹
2. 仅允许单条只读查询（SELECT / UNION / WITH CTE），拦截多语句注入
3. 遍历 AST 拦截所有写操作、DDL、INTO OUTFILE 及高危系统函数（SLEEP/LOAD_FILE 等）
4. 禁止访问系统库（information_schema/mysql/sys/meta 等），并支持表名白名单校验
5. 自动注入或收紧 LIMIT 上限，防止全表扫描拖垮后端与前端
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import sqlglot
from sqlglot import exp

# 默认允许查询的数仓表白名单（与 docker/mysql/dw.sql 保持一致）
DEFAULT_ALLOWED_TABLES: frozenset[str] = frozenset(
    {
        "dim_region",
        "dim_customer",
        "dim_product",
        "dim_date",
        "fact_order",
    }
)

# 禁止访问的系统库 / 非数仓库
FORBIDDEN_SCHEMAS: frozenset[str] = frozenset(
    {
        "information_schema",
        "mysql",
        "performance_schema",
        "sys",
        "meta",
    }
)

# 禁止出现的 AST 节点类型（DML / DDL / 管理命令 / 文件导出）
FORBIDDEN_EXPRESSIONS: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.Command,
    exp.Merge,
    exp.TruncateTable,
    exp.Grant,
    exp.Revoke,
    exp.Set,
    exp.Use,
    exp.Lock,
    exp.Into,
    exp.LoadData,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
)

# 禁止调用的高危函数名（小写）
FORBIDDEN_FUNCTIONS: frozenset[str] = frozenset(
    {
        "sleep",
        "benchmark",
        "load_file",
        "sys_exec",
        "sys_eval",
        "extractvalue",
        "updatexml",
        "get_lock",
        "release_lock",
        "is_free_lock",
        "is_used_lock",
    }
)

_FENCE_RE = re.compile(
    r"^\s*```(?:sql)?\s*\n?(.*?)\n?\s*```\s*$",
    flags=re.IGNORECASE | re.DOTALL,
)


class SQLSecurityError(ValueError):
    """SQL 未通过静态安全校验时抛出的异常"""


@dataclass(frozen=True)
class SQLGuardResult:
    """静态安全校验结果"""

    sql: str
    tables: tuple[str, ...]
    limit_applied: bool


def strip_sql_fences(raw_sql: str) -> str:
    """移除模型可能输出的 Markdown ```sql ... ``` 代码块及首尾空白"""
    cleaned = (raw_sql or "").strip()
    match = _FENCE_RE.match(cleaned)
    if match:
        cleaned = match.group(1).strip()
    return cleaned


def validate_and_sanitize_sql(
    raw_sql: str,
    *,
    allowed_tables: set[str] | frozenset[str] | None = DEFAULT_ALLOWED_TABLES,
    max_rows: int = 500,
    dialect: str = "mysql",
) -> SQLGuardResult:
    """
    对候选 SQL 执行 AST 级静态安全检查并自动附加行数上限。

    Args:
        raw_sql: 模型生成或修正后的 SQL 文本
        allowed_tables: 允许访问的表名集合；传 None 则跳过白名单仅做系统库拦截
        max_rows: 返回结果最大行数限制
        dialect: SQLGlot 解析方言，默认 mysql

    Returns:
        SQLGuardResult: 规范化后的安全 SQL、涉及到的物理表名及是否自动追加了 LIMIT

    Raises:
        SQLSecurityError: 任何违反只读、单语句、无高危函数或表白名单规则时抛出
    """
    cleaned = strip_sql_fences(raw_sql)
    if not cleaned:
        raise SQLSecurityError("SQL 为空")

    try:
        statements = sqlglot.parse(cleaned, read=dialect)
    except sqlglot.errors.ParseError as exc:
        raise SQLSecurityError(f"SQL AST 解析失败：{exc}") from exc

    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        raise SQLSecurityError(f"仅允许执行单条 SELECT 查询，当前检测到 {len(statements)} 条语句")

    stmt = statements[0]

    # 仅允许 SELECT 或 UNION/INTERSECT/EXCEPT（均继承自 exp.Union / exp.Select）
    if not isinstance(stmt, (exp.Select, exp.Union)):
        raise SQLSecurityError(
            f"安全策略仅允许只读 SELECT 查询，拒绝语句类型：{type(stmt).__name__}"
        )

    # 深度遍历 AST，拦截子查询或任意位置隐藏的写操作、INTO OUTFILE 与高危函数
    for node in stmt.walk():
        if isinstance(node, FORBIDDEN_EXPRESSIONS):
            raise SQLSecurityError(f"检测到禁止的 SQL 操作：{type(node).__name__}")

        if isinstance(node, (exp.Func, exp.Anonymous)):
            func_name = (
                node.name.lower()
                if isinstance(node, exp.Anonymous)
                else node.sql_name().lower()
            )
            if func_name in FORBIDDEN_FUNCTIONS:
                raise SQLSecurityError(f"检测到禁止的高危函数：{func_name}")

    # 收集 CTE 名称，避免把 WITH 子句定义的临时表误判为未授权物理表
    cte_names = {
        cte.alias_or_name.lower()
        for cte in stmt.find_all(exp.CTE)
        if cte.alias_or_name
    }

    referenced_tables: list[str] = []
    allowed_lower = (
        {t.lower() for t in allowed_tables} if allowed_tables is not None else None
    )

    for table in stmt.find_all(exp.Table):
        schema_name = (table.db or "").lower()
        if schema_name and (schema_name in FORBIDDEN_SCHEMAS or schema_name != "dw"):
            raise SQLSecurityError(f"禁止跨库或访问系统库：{table.db}.{table.name}")

        table_name = (table.name or "").lower()
        if not table_name or table_name in cte_names:
            continue

        if allowed_lower is not None and table_name not in allowed_lower:
            raise SQLSecurityError(f"访问了未授权的数据表：{table.name}")

        if table_name not in referenced_tables:
            referenced_tables.append(table_name)

    # 自动注入或收紧 LIMIT 上限
    limit_applied = False
    limit_node = stmt.args.get("limit")
    if limit_node is None:
        stmt = stmt.limit(max_rows)
        limit_applied = True
    elif isinstance(limit_node, exp.Limit) and isinstance(
        limit_node.expression, exp.Literal
    ):
        try:
            current_limit = int(limit_node.expression.this)
            if current_limit > max_rows:
                stmt = stmt.limit(max_rows)
                limit_applied = True
        except (TypeError, ValueError):
            pass

    sanitized_sql = stmt.sql(dialect=dialect)
    return SQLGuardResult(
        sql=sanitized_sql,
        tables=tuple(referenced_tables),
        limit_applied=limit_applied,
    )
