"""
SQL 校验节点（双层护栏）

1. 第一层：基于 SQLGlot 的静态 AST 安全校验（只读、单语句、禁高危函数、表白名单、LIMIT 上限）
2. 第二层：交由真实数仓执行 EXPLAIN 校验语法、表名、字段名与可执行性

校验失败时将错误信息写入 state["error"]，由 graph.py 的条件边决定是否进入修正重试闭环。
"""

from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.state import DataAgentState
from app.core.log import logger
from app.core.sql_guard import (
    DEFAULT_ALLOWED_TABLES,
    SQLSecurityError,
    validate_and_sanitize_sql,
)
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository


async def validate_sql(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """执行静态安全校验 + 数据库 EXPLAIN 校验，返回规范化 SQL 与 error 状态"""

    writer = runtime.stream_writer
    step = "校验SQL"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        raw_sql = state["sql"]
        dw_mysql_repository: DWMySQLRepository = runtime.context["dw_mysql_repository"]

        retry_count = state.get("retry_count", 0)
        max_retries = state.get("max_retries", 2)

        # 第一层：SQLGlot AST 静态安全校验与 LIMIT 规范化
        try:
            guard_result = validate_and_sanitize_sql(
                raw_sql,
                allowed_tables=DEFAULT_ALLOWED_TABLES,
                max_rows=500,
                dialect="mysql",
            )
            sanitized_sql = guard_result.sql
        except SQLSecurityError as exc:
            err_msg = f"[安全校验拒绝] {exc}"
            logger.warning(f"SQL静态安全校验未通过：{exc}")
            writer({"type": "progress", "step": step, "status": "success"})
            if retry_count >= max_retries:
                writer({"type": "error", "message": f"SQL 校验未通过且已达最大重试次数：{err_msg}"})
            return {"error": err_msg}

        # 第二层：真实数仓 EXPLAIN 校验语法、字段与可执行性
        try:
            await dw_mysql_repository.validate(sanitized_sql)
            writer({"type": "progress", "step": step, "status": "success"})
            logger.info(f"SQL双层校验通过：{sanitized_sql}")
            return {"sql": sanitized_sql, "error": None}
        except Exception as exc:
            err_msg = str(exc)
            logger.info(f"SQL语法/执行计划错误：{err_msg}")
            writer({"type": "progress", "step": step, "status": "success"})
            if retry_count >= max_retries:
                writer({"type": "error", "message": f"SQL 校验未通过且已达最大重试次数：{err_msg}"})
            return {"sql": sanitized_sql, "error": err_msg}

    except Exception as e:
        logger.error(f"{step} failed: {e}")
        writer({"type": "progress", "step": step, "status": "error"})
        raise
