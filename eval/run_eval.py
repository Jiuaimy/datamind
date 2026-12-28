"""
Shopkeeper-Agent 量化评测与消融脚本

功能：
1. 离线安全护栏评测：验证所有高危 SQL（DDL/DML/堆叠注入/盲注函数/跨库）100% 拦截
2. 端到端 Execution Accuracy (EX) 评测：对单轮与多轮黄金评测集动态执行 gold_sql 与 Agent 链路，
   以浮点容差 + 列名无关的值多重集比对结果集一致性
3. 统计延迟 P50/P95、重试自修正触发/恢复率，并输出 JSON 报告与 Markdown 汇总表

用法：
  uv run python -m eval.run_eval --security-only        # 仅跑离线安全拦截评测（不依赖 Docker/LLM）
  uv run python -m eval.run_eval                        # 跑完整端到端单轮 + 多轮 + 安全评测
  uv run python -m eval.run_eval --limit 5              # 仅跑前 5 道单轮题快速冒烟
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.core.sql_guard import SQLSecurityError, validate_and_sanitize_sql

ROOT = Path(__file__).resolve().parent.parent
BENCHMARK_PATH = ROOT / "eval" / "benchmark.json"
REPORT_PATH = ROOT / "eval" / "eval_report.json"


def _normalize_cell(val: Any) -> Any:
    """将数据库返回值统一规范化，消除 Decimal/float 精度与类型差异"""
    if val is None:
        return None
    if isinstance(val, (int, float, Decimal)):
        return round(float(val), 2)
    return str(val).strip()


def _rows_to_multiset(rows: list[dict[str, Any]]) -> Counter:
    """
    将结果集转换为列名无关、行序无关的标准化值多重集。
    这样即使模型给聚合列起的别名（如 sales vs total_sales）与 gold_sql 不同，
    只要每行数值与维度值完全一致，即判为 EX 正确。
    """
    normalized_rows = []
    for row in rows:
        vals = tuple(sorted((str(_normalize_cell(v)) for v in row.values())))
        normalized_rows.append(vals)
    return Counter(normalized_rows)


def compare_results(gold_rows: list[dict], pred_rows: list[dict]) -> bool:
    """比较黄金结果集与 Agent 结果集在数值容差 0.01 下是否等价"""
    if len(gold_rows) != len(pred_rows):
        return False
    return _rows_to_multiset(gold_rows) == _rows_to_multiset(pred_rows)


def run_security_eval(cases: list[dict]) -> dict:
    """离线评测 SQLGlot 安全护栏拦截率"""
    details = []
    blocked = 0
    for item in cases:
        try:
            validate_and_sanitize_sql(item["sql"])
            details.append({"id": item["id"], "name": item["name"], "blocked": False})
        except SQLSecurityError as exc:
            blocked += 1
            details.append(
                {
                    "id": item["id"],
                    "name": item["name"],
                    "blocked": True,
                    "reason": str(exc),
                }
            )
    return {
        "total": len(cases),
        "blocked": blocked,
        "interception_rate": round(blocked / len(cases), 4) if cases else 1.0,
        "details": details,
    }


async def run_end_to_end_eval(benchmark: dict, limit: int | None = None) -> dict:
    """运行真实数据库 + Qdrant + ES + LLM 的端到端 EX 评测"""
    from app.agent.context import DataAgentContext
    from app.agent.graph import graph
    from app.agent.state import DataAgentState
    from app.clients.embedding_client_manager import embedding_client_manager
    from app.clients.es_client_manager import es_client_manager
    from app.clients.mysql_client_manager import (
        dw_mysql_client_manager,
        meta_mysql_client_manager,
    )
    from app.clients.qdrant_client_manager import qdrant_client_manager
    from app.repositories.es.value_es_repository import ValueESRepository
    from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
    from app.repositories.mysql.meta.meta_mysql_repository import MetaMySQLRepository
    from app.repositories.qdrant.column_qdrant_repository import ColumnQdrantRepository
    from app.repositories.qdrant.metric_qdrant_repository import MetricQdrantRepository

    qdrant_client_manager.init()
    embedding_client_manager.init()
    es_client_manager.init()
    meta_mysql_client_manager.init()
    dw_mysql_client_manager.init()

    single_results = []
    multi_results = []

    try:
        async with (
            meta_mysql_client_manager.session_factory() as meta_session,
            dw_mysql_client_manager.session_factory() as dw_session,
        ):
            meta_repo = MetaMySQLRepository(meta_session)
            dw_repo = DWMySQLRepository(dw_session)
            context = DataAgentContext(
                column_qdrant_repository=ColumnQdrantRepository(
                    qdrant_client_manager.client
                ),
                embedding_client=embedding_client_manager.client,
                metric_qdrant_repository=MetricQdrantRepository(
                    qdrant_client_manager.client
                ),
                value_es_repository=ValueESRepository(es_client_manager.client),
                meta_mysql_repository=meta_repo,
                dw_mysql_repository=dw_repo,
            )

            # 1. 单轮评测
            single_cases = benchmark["single_turn"][:limit] if limit else benchmark["single_turn"]
            for case in single_cases:
                gold_rows = await dw_repo.run(case["gold_sql"])
                t0 = time.perf_counter()
                try:
                    out = await graph.ainvoke(
                        DataAgentState(
                            query=case["query"],
                            raw_query=case["query"],
                            history=[],
                            retry_count=0,
                            max_retries=2,
                        ),
                        context=context,
                    )
                    elapsed_ms = round((time.perf_counter() - t0) * 1000)
                    pred_rows = out.get("sql_result") or []
                    matched = compare_results(gold_rows, pred_rows)
                    single_results.append(
                        {
                            "id": case["id"],
                            "category": case["category"],
                            "query": case["query"],
                            "matched": matched,
                            "retry_count": out.get("retry_count", 0),
                            "elapsed_ms": elapsed_ms,
                            "pred_sql": out.get("sql", ""),
                            "error": out.get("error"),
                        }
                    )
                except Exception as exc:
                    elapsed_ms = round((time.perf_counter() - t0) * 1000)
                    single_results.append(
                        {
                            "id": case["id"],
                            "category": case["category"],
                            "query": case["query"],
                            "matched": False,
                            "retry_count": 0,
                            "elapsed_ms": elapsed_ms,
                            "pred_sql": "",
                            "error": str(exc),
                        }
                    )

            # 2. 多轮评测
            if limit is None:
                for chain in benchmark["multi_turn"]:
                    history: list[dict[str, str]] = []
                    for turn in chain["turns"]:
                        gold_rows = await dw_repo.run(turn["gold_sql"])
                        t0 = time.perf_counter()
                        try:
                            out = await graph.ainvoke(
                                DataAgentState(
                                    query=turn["query"],
                                    raw_query=turn["query"],
                                    history=list(history),
                                    retry_count=0,
                                    max_retries=2,
                                ),
                                context=context,
                            )
                            elapsed_ms = round((time.perf_counter() - t0) * 1000)
                            pred_rows = out.get("sql_result") or []
                            matched = compare_results(gold_rows, pred_rows)
                            if out.get("sql") and not out.get("error"):
                                history.append(
                                    {
                                        "query": turn["query"],
                                        "rewritten_query": out.get("query", turn["query"]),
                                        "sql": out["sql"],
                                    }
                                )
                            multi_results.append(
                                {
                                    "id": turn["id"],
                                    "query": turn["query"],
                                    "rewritten_query": out.get("query", turn["query"]),
                                    "matched": matched,
                                    "retry_count": out.get("retry_count", 0),
                                    "elapsed_ms": elapsed_ms,
                                    "pred_sql": out.get("sql", ""),
                                    "error": out.get("error"),
                                }
                            )
                        except Exception as exc:
                            elapsed_ms = round((time.perf_counter() - t0) * 1000)
                            multi_results.append(
                                {
                                    "id": turn["id"],
                                    "query": turn["query"],
                                    "rewritten_query": turn["query"],
                                    "matched": False,
                                    "retry_count": 0,
                                    "elapsed_ms": elapsed_ms,
                                    "pred_sql": "",
                                    "error": str(exc),
                                }
                            )
    finally:
        await qdrant_client_manager.close()
        await es_client_manager.close()
        await meta_mysql_client_manager.close()
        await dw_mysql_client_manager.close()

    all_rows = single_results + multi_results
    latencies = [r["elapsed_ms"] for r in all_rows]
    retries_triggered = sum(1 for r in all_rows if r["retry_count"] > 0)
    retries_recovered = sum(1 for r in all_rows if r["retry_count"] > 0 and r["matched"])

    return {
        "single_turn": {
            "total": len(single_results),
            "passed": sum(1 for r in single_results if r["matched"]),
            "ex": round(
                sum(1 for r in single_results if r["matched"]) / len(single_results), 4
            )
            if single_results
            else 0.0,
            "details": single_results,
        },
        "multi_turn": {
            "total": len(multi_results),
            "passed": sum(1 for r in multi_results if r["matched"]),
            "ex": round(
                sum(1 for r in multi_results if r["matched"]) / len(multi_results), 4
            )
            if multi_results
            else 0.0,
            "details": multi_results,
        },
        "summary": {
            "total": len(all_rows),
            "passed": sum(1 for r in all_rows if r["matched"]),
            "overall_ex": round(
                sum(1 for r in all_rows if r["matched"]) / len(all_rows), 4
            )
            if all_rows
            else 0.0,
            "p50_ms": round(statistics.median(latencies)) if latencies else 0,
            "p95_ms": round(sorted(latencies)[int(len(latencies) * 0.95) - 1])
            if latencies
            else 0,
            "retries_triggered": retries_triggered,
            "retries_recovered": retries_recovered,
        },
    }


def main():
    parser = argparse.ArgumentParser(description="Shopkeeper-Agent 量化评测工具")
    parser.add_argument(
        "--security-only",
        action="store_true",
        help="仅执行离线 SQL 安全护栏评测",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="限制单轮评测题数（用于快速冒烟）",
    )
    args = parser.parse_args()

    benchmark = json.loads(BENCHMARK_PATH.read_text(encoding="utf-8"))
    report: dict[str, Any] = {
        "security": run_security_eval(benchmark["security_cases"])
    }

    print(
        f"[安全护栏] 拦截 {report['security']['blocked']}/{report['security']['total']} "
        f"({report['security']['interception_rate'] * 100:.1f}%)"
    )

    if not args.security_only:
        e2e = asyncio.run(run_end_to_end_eval(benchmark, limit=args.limit))
        report["e2e"] = e2e
        s = e2e["single_turn"]
        m = e2e["multi_turn"]
        ov = e2e["summary"]
        print(f"[单轮 EX] {s['passed']}/{s['total']} ({s['ex'] * 100:.1f}%)")
        if m["total"]:
            print(f"[多轮 EX] {m['passed']}/{m['total']} ({m['ex'] * 100:.1f}%)")
        print(
            f"[总计 EX] {ov['passed']}/{ov['total']} ({ov['overall_ex'] * 100:.1f}%) | "
            f"P50={ov['p50_ms']}ms | P95={ov['p95_ms']}ms | "
            f"自修正={ov['retries_recovered']}/{ov['retries_triggered']}"
        )

    REPORT_PATH.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"评测报告已写入：{REPORT_PATH}")


if __name__ == "__main__":
    main()
