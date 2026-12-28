"""
多轮问题改写节点

当会话存在历史问数记录时，结合历史问题与上一轮 SQL 将当前追问改写为
独立、完整、无指代歧义的标准问数问题，再交给下游关键词抽取与三路召回。
若为首轮提问（history 为空），直接透传，零额外延迟与 Token 消耗。
"""

import yaml
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import PromptTemplate
from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.llm import llm
from app.agent.state import DataAgentState
from app.core.log import logger
from app.prompt.prompt_loader import load_prompt


async def rewrite_query(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """首轮直通，多轮时基于历史上下文改写追问"""

    raw_query = state["query"].strip()
    history = state.get("history") or []

    # 首轮提问无需调用 LLM，直接零开销透传
    if not history:
        return {"raw_query": raw_query, "query": raw_query}

    writer = runtime.stream_writer
    step = "理解多轮上下文"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        prompt = PromptTemplate(
            template=load_prompt("rewrite_query"),
            input_variables=["history", "query"],
        )
        chain = prompt | llm | StrOutputParser()
        rewritten = (
            await chain.ainvoke(
                {
                    "history": yaml.dump(history, allow_unicode=True, sort_keys=False),
                    "query": raw_query,
                }
            )
        ).strip()

        if not rewritten:
            rewritten = raw_query

        logger.info(f"多轮改写：{raw_query} -> {rewritten}")
        writer({"type": "progress", "step": step, "status": "success"})
        if rewritten != raw_query:
            writer({"type": "rewrite", "original": raw_query, "rewritten": rewritten})

        return {"raw_query": raw_query, "query": rewritten}
    except Exception as e:
        logger.warning(f"{step} 降级为原问题：{e}")
        writer({"type": "progress", "step": step, "status": "success"})
        return {"raw_query": raw_query, "query": raw_query}
