"""Compile a constrained model plan into SQL over the approved sales view."""

import json
import os
import re
import time
import secrets
from collections import OrderedDict
from threading import Lock
from urllib.parse import urlparse
from fastapi.responses import FileResponse, StreamingResponse
import psycopg
import pandas as pd
from typing import TypedDict

import httpx
import sqlglot
from sqlglot import exp
from fastapi import FastAPI, HTTPException
from langgraph.graph import START, END, StateGraph
from pydantic import BaseModel, Field
from psycopg.rows import dict_row

from database import connect, ROOT
from retrieval import recall_fields, recall_metrics, recall_values
from catalog import DEFINITIONS, DIMS, DIMENSION_TERMS, FILTERS, METRICS
from intent import UNSUPPORTED_CONDITION, parse_dimensions, parse_filters, parse_metrics

sessions = OrderedDict()
mutex = Lock()



class Ask(BaseModel):
    question: str = Field(min_length=2, max_length=180)
    session: str | None = Field(default=None, max_length=80)


class State(TypedDict, total=False):
    fields: list
    metrics: list
    values: list
    previous: dict
    error: str
    repairs: list
    question: str
    plan: dict
    sql: str
    rows: list
    trace: dict


def llm_config():
    """Resolve OpenAI-compatible endpoint (local llama.cpp or DeepSeek/Qwen cloud API)."""
    base_url = os.getenv("LLM_BASE_URL", "http://127.0.0.1:8785/v1").rstrip("/")
    model = os.getenv("LLM_MODEL", "obs-qwen")
    api_key = os.getenv("LLM_API_KEY", "").strip()
    fmt = os.getenv("LLM_RESPONSE_FORMAT", "json_schema").strip().lower()
    timeout = float(os.getenv("LLM_TIMEOUT_SEC", "30"))
    host = (urlparse(base_url).hostname or "").lower()
    is_local = host in ("127.0.0.1", "localhost", "::1")
    return dict(url=f"{base_url}/chat/completions", model=model, api_key=api_key,
                response_format=fmt, timeout=timeout, trust_env=not is_local)


def model_plan(question, recall, previous):
    """Model proposes catalog IDs. The compiler owns all SQL and literal constraints."""
    choices = {"metrics": list(METRICS), "dimensions": list(DIMENSION_TERMS)}
    schema = {
        "type": "object",
        "properties": {
            key: {"type": "array", "items": {"type": "string", "enum": ids},
                  "maxItems": 4} for key, ids in choices.items()
        },
        "required": list(choices),
        "additionalProperties": False,
    }
    candidates = {
        key: [{k: v for k, v in row.items() if k in ("name", "field", "description") and v}
              for row in rows[:3]]
        for key, rows in recall.items()
    }
    request = dict(question=question, catalog_candidates=candidates, previous=previous)
    cfg = llm_config()
    headers = {"Authorization": f"Bearer {cfg['api_key']}"} if cfg["api_key"] else {}
    system_prompt = (
        "你为电商问数选择指标和分组ID。只选问题明确需要的指标；卖了多少钱是销售额。"
        "只有按某维度分组才填 dimensions，筛选条件不算分组。未提及则返回空数组。"
    )
    if cfg["response_format"] == "json_object":
        system_prompt += (
            f" 只输出合法 JSON 对象，字段仅限 metrics（可选 {choices['metrics']}）"
            f"和 dimensions（可选 {choices['dimensions']}）。"
        )
        response_format = dict(type="json_object")
    else:
        response_format = dict(
            type="json_schema",
            json_schema=dict(name="query_plan", strict=True, schema=schema),
        )
    with httpx.Client(timeout=cfg["timeout"], trust_env=cfg["trust_env"]) as client:
        response = client.post(
            cfg["url"],
            headers=headers,
            json=dict(model=cfg["model"], temperature=0, max_tokens=112, messages=[
                dict(role="system", content=system_prompt),
                dict(role="user", content=json.dumps(request, ensure_ascii=False)),
            ], response_format=response_format),
        )
        payload = response.raise_for_status().json()
    raw = json.loads(payload["choices"][0]["message"]["content"])
    plan = {}
    for key, ids in choices.items():
        values = raw.get(key)
        if not isinstance(values, list) or any(not isinstance(v, str) or v not in ids for v in values):
            raise ValueError("模型返回的指标或维度超出业务目录")
        plan[key] = list(dict.fromkeys(values))[:4]
    tokens = (payload.get("usage") or {}).get("total_tokens", 0)
    return plan, tokens


class Clarification(ValueError):
    def __init__(self, message, options):
        super().__init__(message)
        self.options = options


def interpret(state):
    text = state["question"]
    previous = state.get("previous") or {}
    follow = bool(
        previous and re.search(r"^(那|只看|改|换|再看|继续|限定|按|仍看|接着看)|呢[？?]?$", text)
    )
    if re.search(
        r"利润|毛利|成本|库存|用户数|销量|同比|环比|季度|上月|上个月|本月|今年|去年|上周|昨天|今天|西北|东北|西藏|北京|上海|[0-9]+月[0-9]+日",
        text,
    ):
        raise ValueError("仅支持 2025 年整年或指定月份、地区、品类和已定义指标")
    if re.search(
        r"删除|修改|插入|更新|密码|\b(drop|delete|update|insert|alter)\b", text, re.I
    ):
        raise ValueError("仅支持只读经营分析")
    if re.search("退款情况|退款表现|退货情况", text) and not re.search(
        "退款率|退款比例|退款金额|退款额|退单占比", text
    ):
        raise Clarification("你想看退款金额，还是发生退款的订单比例？", ["退款金额", "退款率"])
    if re.search(UNSUPPORTED_CONDITION, text):
        raise ValueError("暂不支持比较阈值、排除条件或明细筛选，请改为查询分组汇总")
    recall = {key: state.get(key, []) for key in ("fields", "metrics", "values")}
    use_aliases = os.getenv("DATAMIND_DISABLE_RECALL") != "1"
    if not use_aliases:
        recall = {key: [] for key in recall}
    conditions, grouping_text = parse_filters(text, previous.get("filters", {}) if follow else {}, use_aliases)
    metrics = parse_metrics(text, use_aliases)
    dimensions = parse_dimensions(grouping_text, use_aliases)
    if not metrics and follow:
        metrics = previous["metrics"]
    needs_group = not dimensions and bool(re.search("分布|分组|拆分", grouping_text))
    guess, tokens = {}, 0
    if not metrics or needs_group:
        guess, tokens = model_plan(grouping_text, recall, previous if follow else {})
    if not metrics:
        if len(guess["metrics"]) != 1 or not re.search("卖|销|订单|成交|退|收入|金额", text):
            raise ValueError("请指明销售额、订单量、退款金额、退款率、客单价、净销售额或已发货订单量")
        metrics = guess["metrics"]
    if needs_group:
        dimensions = guess["dimensions"]
        if not dimensions:
            raise ValueError("请指明要按地区、品类、月份或渠道分组")
    if not dimensions:
        dimensions = previous["dimensions"] if follow else ["合计"]
        if re.search("合计|总计|一共|加起来", grouping_text):
            dimensions = ["合计"]
    top = re.search(r"(?:前|top)\s*(\d+|一|二|三|四|五)", text, re.I)
    limit = 200
    if top:
        limit = int(top[1]) if top[1].isdigit() else "一二三四五".index(top[1]) + 1
        if not 1 <= limit <= 200:
            raise ValueError("仅支持 1 至 200 行")
    plan = dict(
        metrics=metrics,
        dimensions=dimensions,
        filters=conditions,
        limit=limit,
        sort="DESC"
        if top or re.search("降序|从高到低", text)
        else "ASC"
        if "升序" in text
        else "",
    )
    return dict(
        plan=plan,
        repairs=[],
        trace=dict(model=guess, follow=follow, tokens=tokens, recall=recall),
    )


def compile_query(state):
    plan = state["plan"]
    fields = [f'{DIMS[d]} AS "{d}"' for d in plan["dimensions"]]
    fields.extend(f'{METRICS[m]} AS "{m}"' for m in plan["metrics"])
    where = []
    for k, values in plan["filters"].items():
        if k == "month":
            where.append(
                "EXTRACT(MONTH FROM ordered_on) IN ("
                + ",".join(str(int(m)) for m in values)
                + ")"
            )
        else:
            if not set(values) <= set(FILTERS[k]):
                raise ValueError("无效筛选值")
            where.append(k + " IN (" + ",".join("'" + v + "'" for v in values) + ")")
    group = ", ".join(str(i + 1) for i in range(len(plan["dimensions"])))
    statement = "SELECT " + ", ".join(fields) + " FROM sales"
    if where:
        statement += " WHERE " + " AND ".join(where)
    sort = plan["sort"]
    order = f"{len(plan['dimensions']) + 1} {sort}, {group}" if sort else group
    return dict(
        sql=statement + f" GROUP BY {group} ORDER BY {order} LIMIT {plan['limit']}"
    )


def validate(statement):
    trees = sqlglot.parse(statement, read="postgres")
    if len(trees) != 1 or not isinstance(trees[0], exp.Select):
        raise ValueError("只允许单条 SELECT")
    tree = trees[0]
    tables = list(tree.find_all(exp.Table))
    if (
        len(tables) != 1
        or tables[0].name != "sales"
        or tables[0].db
        or tables[0].catalog
    ):
        raise ValueError("超出销售视图范围")
    if tree.find(exp.Into, exp.Lock, exp.Subquery, exp.Join, exp.With, exp.Anonymous):
        raise ValueError("不支持该操作")
    if any(
        c.name not in {"region", "category", "ordered_on", "gmv", "refunded", "channel", "shipped_on"}
        for c in tree.find_all(exp.Column)
    ):
        raise ValueError("字段未授权")


def execute(state):
    try:
        validate(state["sql"])
        with connect() as db, db.cursor(row_factory=dict_row) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("EXPLAIN (FORMAT JSON) " + state["sql"])
            cur.execute(state["sql"])
            return dict(rows=cur.fetchmany(200), error="")
    except (
        psycopg.errors.GroupingError,
        psycopg.errors.UndefinedColumn,
        psycopg.errors.SyntaxError,
        sqlglot.errors.ParseError,
    ) as exc:
        return dict(error=type(exc).__name__)
    except ValueError as exc:
        if str(exc) != "字段未授权":
            raise
        return dict(error="UnknownColumn")


def repair(state):
    # Rebuild only from trusted expressions. Never send database errors or rows to a model.
    corrected = compile_query(state)["sql"]
    if state["sql"] == corrected or state["repairs"]:
        raise ValueError("指标与实际表结构不匹配，请核对口径")
    return dict(sql=corrected, repairs=[state["error"]])


builder = StateGraph(State)
builder.add_node("interpret", interpret)
builder.add_node("compile", compile_query)
builder.add_node("execute", execute)
for recall in (recall_fields, recall_metrics, recall_values):
    builder.add_node(recall.__name__, recall)
    builder.add_edge(START, recall.__name__)
builder.add_edge(["recall_fields", "recall_metrics", "recall_values"], "interpret")
builder.add_edge("interpret", "compile")
builder.add_edge("compile", "execute")
builder.add_node("repair", repair)
builder.add_conditional_edges("execute", lambda s: "repair" if s["error"] else END)
builder.add_edge("repair", "execute")
graph = builder.compile()
app = FastAPI(title="DataMind")


@app.get("/")
def home():
    return FileResponse(ROOT / "index.html")


@app.get("/catalog")
def catalog():
    return dict(metrics=DEFINITIONS, dimensions=list(DIMS), filter_values=FILTERS)


@app.get("/echarts.js")
def chart_library():
    return FileResponse(
        ROOT / "node_modules/echarts/dist/echarts.min.js",
        media_type="application/javascript",
    )


def query_events(request: Ask):
    start = time.monotonic()
    key = request.session or secrets.token_urlsafe(24)
    with mutex:
        previous = sessions.get(key)
        if request.session and previous is None:
            raise HTTPException(409, "会话已过期，请新建分析")
    try:
        inputs = dict(question=request.question.strip(), previous=previous)
        for mode, payload in graph.stream(inputs, stream_mode=["updates", "values"]):
            if mode == "values":
                result = payload
            else:
                for node in payload:
                    yield "progress", {"step": node}
    except Clarification as exc:
        raise HTTPException(422, {"message": str(exc), "options": exc.options}) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(503, "本机模型暂不可用") from exc
    except psycopg.Error as exc:
        raise HTTPException(503, "查询未完成，请检查数据库或缩小范围") from exc
    for field in ("previous", "fields", "metrics", "values"):
        result.pop(field, None)
    with mutex:
        if sessions.get(key) is not previous:
            raise HTTPException(409, "另一轮已更新条件，请重试")
        sessions[key] = result["plan"]
        sessions.move_to_end(key)
        if len(sessions) > 256:
            sessions.popitem(last=False)
    result["session"] = key
    result["summary"] = "没有匹配记录"
    if result["rows"]:
        frame = pd.DataFrame(result["rows"])
        metric = result["plan"]["metrics"][0]
        best = frame.loc[frame[metric].astype(float).idxmax()]
        name = " / ".join(str(best[d]) for d in result["plan"]["dimensions"])
        result["summary"] = (
            f"返回 {len(frame)} 组，结果中{name}的{metric}最高，为 {best[metric]}"
            + ("%" if metric == "退款率" else "")
        )
    result["trace"]["ms"] = round(1000 * (time.monotonic() - start))
    yield "result", result



@app.post("/ask")
def ask(request: Ask):
    for event, data in query_events(request):
        if event == "result":
            return data


@app.post("/ask/stream")
def ask_stream(request: Ask):
    def events():
        try:
            for event, data in query_events(request):
                yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=float)}\n\n"
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"message": exc.detail}
            data = {"status": exc.status_code, **detail}
            yield f"event: error\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
