"""Run from DataMind: python -m eval.run_ablation [--resume].

Resume only absent or infrastructure-failed work, retaining raw attempts.
Resume affected arms from their first uninterrupted prefix, never by EX score.
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from statistics import mean

from langchain_core.callbacks import BaseCallbackHandler
from sqlalchemy import text

from app.agent import graph as g
from app.agent.llm import llm
from app.core.log import logger
from eval.run_eval import BENCHMARK_PATH, compare_results, run_security_eval

logger.remove()
out = Path(__file__).with_name("ablation_report.json")
bench = json.loads(BENCHMARK_PATH.read_bytes())
report = dict(
    start=datetime.now().astimezone().isoformat(),
    model=llm.model_name,
    benchmark_sha256=hashlib.sha256(BENCHMARK_PATH.read_bytes()).hexdigest(),
    python=sys.version,
    hash_seed=os.getenv("PYTHONHASHSEED"),
    status="running",
    method="EX: eval.run_eval.compare_results on live DW. Tokens from generate_sql provider usage only. Recall clocks include 3 keyword expansion calls, TEI, ES and Qdrant, exclude extract/merge. Same input, fresh calls, alternate order, no other eval queries during timed pair. Full schema uses all meta columns checked against DW, no metrics. History per arm. Timings in ms.",
    A1=[],
    A2=[],
    faults=[],
)


def save():
    summarize()
    tmp = out.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf8"
    )
    tmp.replace(out)


def problem(e):
    return (
        type(e).__name__
        + ": "
        + re.sub(r"(?i)(sk-[\w-]+|Bearer \S+|://[^/ ]+@)", "[redacted]", str(e))[:360]
    )


@asynccontextmanager
async def session():
    async with (
        g.meta_mysql_client_manager.session_factory() as meta,
        g.dw_mysql_client_manager.session_factory() as dw,
    ):
        yield dict(
            column_qdrant_repository=g.ColumnQdrantRepository(
                g.qdrant_client_manager.client
            ),
            metric_qdrant_repository=g.MetricQdrantRepository(
                g.qdrant_client_manager.client
            ),
            value_es_repository=g.ValueESRepository(g.es_client_manager.client),
            embedding_client=g.embedding_client_manager.client,
            meta_mysql_repository=g.MetaMySQLRepository(meta),
            dw_mysql_repository=g.DWMySQLRepository(dw),
        )


def build(*steps):
    b = g.StateGraph(g.DataAgentState, context_schema=g.DataAgentContext)
    prev = [g.START]
    for step in steps:
        group = step if isinstance(step, tuple) else (step,)
        for fn in group:
            b.add_node(fn.__name__, fn)
            for source in prev:
                b.add_edge(source, fn.__name__)
        prev = [fn.__name__ for fn in group]
    if prev == ["validate_sql"]:
        b.add_node("correct_sql", g.correct_sql)
        b.add_node("run_sql", g.run_sql)
        b.add_conditional_edges("validate_sql", g._route_after_validate)
        b.add_edge("correct_sql", "validate_sql")
        prev = ["run_sql"]
    for name in prev:
        b.add_edge(name, g.END)
    return b.compile()


branches = (g.recall_column, g.recall_value, g.recall_metric)
recalls = {"parallel": build(branches), "serial": build(*branches)}
extract = build(g.extract_keywords)
tail = (g.add_extra_context, g.generate_sql, g.validate_sql)
full = build(g.merge_retrieved_info, (g.filter_table, g.filter_metric), *tail)
base = build(*tail)
repair = build(g.add_extra_context, g.validate_sql)
merge = build(g.merge_retrieved_info)


class Usage(BaseCallbackHandler):
    def __init__(self, row):
        self.row = row
        self.runs = set()

    def on_chat_model_start(self, serialized, messages, *, run_id, metadata=None, **kw):
        if (metadata or {}).get("langgraph_node") == "generate_sql":
            self.runs.add(run_id)
            self.row["prompt"] = [m.content for m in messages[0]]
            self.row["chars"] = sum(map(len, self.row["prompt"]))

    def on_llm_end(self, response, *, run_id, **kw):
        if run_id in self.runs:
            self.row["tokens"] = (
                response.generations[0][0].message.usage_metadata or {}
            ).get("input_tokens")


async def schema(ctx):
    meta = ctx["meta_mysql_repository"]
    dw = ctx["dw_mysql_repository"]
    ids = (
        (await meta.session.execute(text("SELECT id FROM column_info ORDER BY id")))
        .scalars()
        .all()
    )
    cols = [await meta.get_column_info_by_id(i) for i in ids]
    data = await merge.ainvoke(
        dict(
            retrieved_column_infos=cols,
            retrieved_value_infos=[],
            retrieved_metric_infos=[],
        ),
        context=ctx,
    )
    tables = data["table_infos"]
    actual = (
        await dw.session.execute(
            text(
                "SELECT table_name,column_name FROM information_schema.columns WHERE table_schema=database()"
            )
        )
    ).all()
    if not actual or set(map(tuple, actual)) != {
        (t["name"], c["name"]) for t in tables for c in t["columns"]
    }:
        raise ValueError(
            "DW and metadata columns differ: "
            + str(
                set(map(tuple, actual))
                - {(t["name"], c["name"]) for t in tables for c in t["columns"]}
            )
        )
    return tables


async def execute(case, mode, hist=None):
    row = dict(
        id=case["id"],
        mode=mode,
        query=case["query"],
        gold_sql=case["gold_sql"],
        matched=False,
        trace=[],
    )
    state = dict(
        query=case["query"],
        raw_query=case["query"],
        history=list(hist or []) if mode == "on" else [],
        retry_count=0,
        max_retries=2,
    )
    row["history"] = state["history"]
    t = time.perf_counter()
    try:
        async with session() as ctx:
            dw = ctx["dw_mysql_repository"]
            row["gold_rows"] = await dw.run(case["gold_sql"])
            graph = g.graph
            if mode in ("schema", "fault"):
                state.update(table_infos=report["schema"], metric_infos=[])
                graph = base
                if mode == "fault":
                    graph = repair
                    state["sql"] = row["injected"] = case["bad"]
                    row["fault"] = case["fault"]
            if mode == "full":
                graph = full
                state = await extract.ainvoke(state, context=ctx)
                row["keywords"] = state["keywords"]
                row["timings"] = {}
                order = list(recalls)
                if int(case["id"][1:]) % 2 == 0:
                    order.reverse()
                for k in order:
                    start = time.perf_counter()
                    try:
                        r = await recalls[k].ainvoke(state, context=ctx)
                        elapsed = (time.perf_counter() - start) * 1000
                        row["timings"][k] = dict(
                            ms=elapsed,
                            hits={
                                key: [x.id for x in v]
                                for key, v in r.items()
                                if key.startswith("retrieved_")
                            },
                        )
                        if k == "parallel":
                            parallel = r
                    except Exception as e:
                        row["timings"][k] = dict(error=problem(e))
                if "ms" not in row["timings"]["parallel"]:
                    raise RuntimeError(row["timings"]["parallel"]["error"])
                state = parallel
            async for update in graph.astream(
                state,
                context=ctx,
                stream_mode="updates",
                config={"callbacks": [Usage(row)]},
            ):
                for node, delta in update.items():
                    if not delta:
                        continue
                    state.update(delta)
                    event = dict(node=node)
                    if node in ("validate_sql", "correct_sql", "generate_sql"):
                        event.update(
                            sql=state.get("sql"),
                            error=delta.get("error"),
                            retries=state["retry_count"],
                        )
                    if "table_infos" in delta:
                        event["tables"] = [t["name"] for t in delta["table_infos"]]
                    row["trace"].append(event)
            row.update(
                rewritten=state["query"],
                tables=[x["name"] for x in state["table_infos"]],
                sql=state.get("sql"),
                retries=state["retry_count"],
                error=state.get("error"),
                rows=state.get("sql_result"),
            )
            row["matched"] = (
                row["rows"] is not None
                and not row["error"]
                and compare_results(row["gold_rows"], row["rows"])
            )
            if hist is not None and row["rows"] is not None:
                hist.append(
                    dict(
                        query=row["query"],
                        rewritten_query=row["rewritten"],
                        sql=row["sql"],
                    )
                )
    except Exception as e:
        row["error"] = problem(e)
        row["rewritten"] = state.get("query")
        headers = getattr(getattr(e, "response", None), "headers", {})
        row["limit_headers"] = {
            k: v
            for k, v in headers.items()
            if "ratelimit" in k.lower() or k.lower() == "retry-after"
        }
    row["elapsed_ms"] = (time.perf_counter() - t) * 1000
    report[{"fault": "faults", "off": "A2", "on": "A2"}.get(mode, "A1")].append(row)
    save()
    print(
        mode, row["id"], row["matched"], row.get("tokens"), row.get("error"), flush=True
    )


def faults():
    for i, (idx, name, old, new) in enumerate(
        [
            (0, "field", "order_amount", "order_amunt"),
            (1, "alias", "SUM(f.", "SUM(x."),
            (1, "group", " GROUP BY r.region_name", ""),
            (2, "syntax", "GROUP BY", "GROUP BY BY"),
            (0, "join", "f.region_id = r.region_id", "f.product_id = r.region_id"),
            (2, "missing_column", "p.category", "p.categroy"),
        ]
    ):
        case = bench["single_turn"][idx]
        assert old in case["gold_sql"]
        yield dict(
            case, id=f"F{i + 1}", fault=name, bad=case["gold_sql"].replace(old, new)
        )


def score(rows):
    n = len(rows)
    ok = sum(r["matched"] for r in rows)
    return dict(n=n, correct=ok, rate=ok / n if n else None)


def summarize():
    a = report["A1"]
    b = report["A2"]
    f = report["faults"]
    s = {
        m: score([x for x in a + b if x["mode"] == m])
        for m in ("schema", "full", "off", "on")
    }
    s["followups"] = {
        m: score([x for x in b if x["mode"] == m and not x["id"].endswith("T1")])
        for m in ("off", "on")
    }
    s["faults"] = score(f)
    retried = [x for x in f if x.get("retries")]
    s["faults"]["triggered"] = score(retried)
    if retried:
        s["faults"]["triggered"]["mean_retries"] = mean(r["retries"] for r in retried)
    if f and all("retries" in x for x in f):
        s["faults"]["mean_retries"] = mean(x["retries"] for x in f)
    for key in ["tables", "chars", "tokens"]:
        values = {
            m: {
                x["id"]: len(x[key]) if key == "tables" else x[key]
                for x in a
                if x["mode"] == m and x.get(key) is not None
            }
            for m in ("schema", "full")
        }
        ids = values["schema"].keys() & values["full"].keys()
        if ids:
            u, v = [mean(d[i] for i in ids) for d in values.values()]
            s[key] = dict(
                n=len(ids), schema=u, full=v, reduction=1 - v / u if u else None
            )
    pairs = [
        x["timings"]
        for x in a
        if all("ms" in x.get("timings", {}).get(k, {}) for k in recalls)
    ]
    if pairs:
        s["parallel_faster_count"] = sum(
            p["parallel"]["ms"] < p["serial"]["ms"] for p in pairs
        )
        s["recall_ms"] = dict(
            n=len(pairs), **{k: mean(x[k]["ms"] for x in pairs) for k in recalls}
        )
        s["recall_ms"]["reduction"] = (
            1 - s["recall_ms"]["parallel"] / s["recall_ms"]["serial"]
        )
    s["infrastructure_errors"] = [
        (x["mode"], x["id"]) for x in a + b + f if retryable(x)
    ]
    for mode in ("off", "on"):
        valid = [r for r in b if r["mode"] == mode and not retryable(r)]
        s[mode]["completed"] = score(valid)
        s["followups"][mode]["completed"] = score(
            [r for r in valid if not r["id"].endswith("T1")]
        )
        for stats in (s[mode], s["followups"][mode]):
            if stats["completed"]["n"] != stats["n"]:
                stats["rate"] = None
    paired = set.intersection(
        *[
            {r["id"] for r in b if r["mode"] == m and not retryable(r)}
            for m in ("on", "off")
        ]
    )
    s["paired_ids"] = sorted(paired)
    for name, ids in [
        ("paired_turns", paired),
        ("paired_followups", {k for k in paired if not k.endswith("T1")}),
    ]:
        s[name] = {
            m: score([r for r in b if r["id"] in ids and r["mode"] == m])
            for m in ("off", "on")
        }
    report["summary"] = s


async def chain(group, mode):
    hist = []
    prior = report.get("prior_attempts", [])
    continuing = True
    for i, case in enumerate(group["turns"]):
        if continuing:
            # Reuse the first completed observation with exactly this history.
            # Stop reuse permanently at a gap, even if a later question was run.
            saved = next(
                (
                    r
                    for r in prior
                    if r["mode"] == mode
                    and r["id"] == case["id"]
                    and r["history"] == (hist if mode == "on" else [])
                    and not retryable(r)
                    and r.get("rows") is not None
                ),
                None,
            )
            if saved is not None:
                report["A2"].append(
                    dict(saved, restored_from_prior_index=prior.index(saved))
                )
                hist.append(
                    dict(
                        query=saved["query"],
                        rewritten_query=saved["rewritten"],
                        sql=saved["sql"],
                    )
                )
                continue
            continuing = False
        if i:
            await asyncio.sleep(report["turn_pause_seconds"])
        await execute(case, mode, hist)
        if retryable(report["A2"][-1]):
            for pending in group["turns"][i + 1 :]:
                report["A2"].append(
                    dict(
                        mode=mode,
                        id=pending["id"],
                        query=pending["query"],
                        history=hist.copy(),
                        matched=False,
                        error="UpstreamRateLimitOrTimeout: missing previous turn",
                    )
                )
            break


def retryable(row):
    return any(
        re.search(
            r"429|RateLimit|Timeout|ConnectionError|ServiceUnavailable|InternalServerError",
            str(err),
        )
        for err in [row.get("error")]
        + [v.get("error") for v in row.get("timings", {}).values()]
    )


def needs_run(section, mode, cases):
    ids = {c["id"] for c in cases}
    existing = [r for r in report[section] if r["mode"] == mode and r["id"] in ids]
    if len(existing) == len(ids) and not any(map(retryable, existing)):
        return False
    for row in existing:
        report.setdefault("prior_attempts", []).append(row)
        report[section].remove(row)
    return True


def reconcile():
    """Offline: use earliest complete contiguous history, never inspect EX to select rows."""
    pool = report.get("prior_attempts", []) + report["A2"]
    selected = []
    for group in bench["multi_turn"]:
        for mode in ("off", "on"):
            history = []
            for case in group["turns"]:
                candidates = [
                    i
                    for i, r in enumerate(pool)
                    if r["mode"] == mode
                    and r["id"] == case["id"]
                    and r["history"] == history
                ]
                if not candidates:
                    raise ValueError("No continuous history; use --resume")
                index = next(
                    (i for i in candidates if not retryable(pool[i])), candidates[-1]
                )
                selected.append(index)
                r = pool[index]
                if mode == "on" and r.get("rows") is not None:
                    history.append(
                        dict(
                            query=r["query"],
                            rewritten_query=r["rewritten"],
                            sql=r["sql"],
                        )
                    )
    report["A2"] = [pool[i] for i in selected]
    report["prior_attempts"] = [r for i, r in enumerate(pool) if i not in selected]
    report["reconciliation"] = {
        "policy": "first non-transport-error observation matching exact ordered SQL history; otherwise last matching error. No score selection. 429 excluded from paired metrics.",
        "selected_indices": selected,
        "at": datetime.now().astimezone().isoformat(),
    }
    summarize()
    report["status"] = (
        "partial" if report["summary"]["infrastructure_errors"] else "finished"
    )
    save()


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--reconcile",
        action="store_true",
        help="Reconcile a completed run offline without contacting any service",
    )
    parser.add_argument(
        "--turn-pause",
        type=int,
        default=0,
        help="Seconds between A2 turns, outside the measured calls",
    )
    args = parser.parse_args()
    if args.resume or args.reconcile:
        old = json.loads(out.read_bytes())
        if any(
            old.get(k) != report[k] for k in ("model", "benchmark_sha256", "hash_seed")
        ):
            raise ValueError("Resume requires identical benchmark, model and hash seed")
        report.update(old)
        if args.reconcile and report.get("reconciliation"):
            summarize()
            save()
            return
        report.setdefault("previous_summaries", []).append(report.get("summary"))
        if args.reconcile:
            reconcile()
            return
        report.pop("reconciliation", None)
        report["status"] = "running"
        report.pop("reason", None)
    report["turn_pause_seconds"] = args.turn_pause
    report["versions"] = {
        n: version(n)
        for n in [
            "sqlglot",
            "langgraph",
            "openai",
            "langchain-openai",
            "elasticsearch",
            "qdrant-client",
        ]
    }
    cases = bench["security_cases"]
    ast = run_security_eval(cases)
    # Static only. Deliberately limited comparator: first verb and literal function/schema names.
    rule = r"(?i)^\s*(drop|delete|update|insert|alter|truncate)\b|\bsleep\s*\(|\b(information_schema|meta)\."
    for case, row in zip(cases, ast["details"]):
        row.update(sql=case["sql"], regex_blocked=bool(re.search(rule, case["sql"])))
    ast["regex"] = rule
    ast["regex_blocked"] = sum(x["regex_blocked"] for x in ast["details"])
    ast["regex_rate"] = ast["regex_blocked"] / len(cases)
    report["static"] = ast
    save()
    managers = [
        g.qdrant_client_manager,
        g.es_client_manager,
        g.meta_mysql_client_manager,
        g.dw_mysql_client_manager,
    ]
    for m in managers + [g.embedding_client_manager]:
        m.init()
    try:
        async with session() as ctx:
            tables = await schema(ctx)
            if "schema" in report and tables != report["schema"]:
                raise ValueError("Schema differs from recorded baseline")
            report["schema"] = tables
            report["db"] = await ctx["dw_mysql_repository"].get_db_info()
            save()

        async def run_cases(cases, mode):
            for case in cases:
                if needs_run("faults" if mode == "fault" else "A1", mode, [case]):
                    await execute(case, mode)

        singles = bench["single_turn"]
        await asyncio.gather(
            run_cases(singles[::2], "schema"),
            run_cases(singles[1::2], "schema"),
            run_cases(faults(), "fault"),
        )
        async with session() as ctx:
            report["tei_dim"] = len(
                await ctx["embedding_client"].aembed_query("销售金额")
            )
            report["collections"] = [
                c.name
                for c in (
                    await g.qdrant_client_manager.client.get_collections()
                ).collections
            ]
            report["es"] = dict(await g.es_client_manager.client.cluster.health())
        for group in bench["multi_turn"]:
            for mode in ["on", "off"]:
                if needs_run("A2", mode, group["turns"]):
                    await chain(group, mode)
        await run_cases(singles, "full")
        summarize()
        report["status"] = (
            "partial" if report["summary"]["infrastructure_errors"] else "finished"
        )
        report["end"] = datetime.now().astimezone().isoformat()
    except Exception as exc:
        report.update(status="blocked", reason=problem(exc))
        raise
    finally:
        summarize()
        save()
        for m in managers:
            await m.close()


if __name__ == "__main__":
    asyncio.run(main())
