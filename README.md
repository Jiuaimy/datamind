# DataMind | 电商数仓智能问数 Agent（Text-to-SQL）

面向电商运营与数据分析场景的多轮 Text-to-SQL 智能问数系统，支持中文自然语言提问、三库元数据混合召回、多表 JOIN 聚合 SQL 生成与双层安全校验、多轮追问改写、流式图表可视化展示及自动化 EX 评测。

## 系统架构

```mermaid
flowchart LR
    U[用户提问 / 多轮追问] --> RW[rewrite_query 多轮改写]
    RW --> KW[extract_keywords 关键词抽取]
    KW --> RC[Qdrant 字段向量召回]
    KW --> RM[Qdrant 指标向量召回]
    KW --> RV[Elasticsearch IK 取值召回]
    RC & RM & RV --> MG[merge_retrieved_info 元数据补全]
    MG --> FT[filter_table 候选表过滤]
    MG --> FM[filter_metric 候选指标过滤]
    FT & FM --> EX[add_extra_context 方言/日期上下文]
    EX --> GEN[generate_sql 多表 SQL 生成]
    GEN --> VAL[validate_sql SQLGlot AST + EXPLAIN]
    VAL -->|校验失败且未超上限| COR[correct_sql SQL 修正]
    COR --> VAL
    VAL -->|校验通过| RUN[run_sql 超时/行数受控执行]
    RUN --> UI[SSE 流式进度 / 表格 / 图表 / CSV]
```

## 核心特性

* **三库元数据知识库与混合检索**：基于 MySQL（数仓 `dw` + 元数据 `meta` 双库）、Qdrant（`BAAI/bge-large-zh-v1.5` 字段/指标语义向量）与 Elasticsearch（IK 分词字段取值索引）实现字段、指标、取值三路并行召回，解决中文字段定位难与口径漂移问题。
* **SQL 双层安全护栏与有界自修正闭环**：在 `EXPLAIN` 之前引入 [app/core/sql_guard.py](app/core/sql_guard.py)（基于 SQLGlot AST），强制单条只读 `SELECT/UNION/CTE`，拦截 DML/DDL、堆叠注入、高危系统函数（`SLEEP`/`LOAD_FILE` 等）及跨库访问，校验物理表白名单并自动注入 `LIMIT 500`；重构 `validate_sql <-> correct_sql` 有界重试闭环（上限 2 次），并叠加 MySQL `max_execution_time` 超时保护。
* **多轮追问改写与全栈交互可视化**：基于 [app/core/session_store.py](app/core/session_store.py)（线程安全 LRU 会话存储）与 [app/agent/nodes/rewrite_query.py](app/agent/nodes/rewrite_query.py) 实现首轮零开销透传、多轮结合历史 SQL 消解指代并继承条件（如“改看华东地区”“按商品品类拆一下”）；React 前端支持 `session_id` 透传、改写提示、安全 SQL 预览、表格/柱状图/折线图切换及 UTF-8 BOM CSV 导出。
* **自动化量化评测与离线单测**：提供黄金评测集 [eval/benchmark.json](eval/benchmark.json) 与动态核算评测脚本 [eval/run_eval.py](eval/run_eval.py)，通过真实执行标准 SQL 与列名无关多重集比对验证 Execution Accuracy（EX）。

## 实测评测结果

详见 [eval/eval_report.json](eval/eval_report.json)：

| 评测项 | 实测结果 | 说明 |
| :--- | :--- | :--- |
| SQLGlot 静态安全拦截 | **6 / 6 (100.0%)** | 覆盖 DDL、DML、堆叠注入、时间盲注、系统库、越权跨库 |
| 单轮 Execution Accuracy (EX) | **12 / 12 (100.0%)** | 覆盖多表 JOIN、分组聚合、时间区间过滤、TopK 排序 |
| 多轮追问 EX | **5 / 5 (100.0%)** | 含 3 轮连续追问与跨月条件继承 |
| 核心护栏与路由单测 | **10 / 10 (100.0%)** | `tests/test_sql_guard.py` + `tests/test_session_and_graph.py` |

## 技术栈

* **后端与编排**：Python 3.14 / FastAPI / LangGraph / LangChain / SQLAlchemy (asyncmy) / SQLGlot
* **存储与检索**：MySQL 8.0 / Qdrant / Elasticsearch 8 + IK / TEI (`BAAI/bge-large-zh-v1.5`)
* **前端与部署**：React / TypeScript / Vite / Tailwind CSS / Docker Compose

## 快速启动

### 1. 环境准备与依赖安装

```bash
cp .env.example .env
# 在 .env 中填写 LLM_API_KEY
uv sync
```

### 2. 下载 Embedding 模型并启动 Docker 基础服务

```bash
uv run hf download BAAI/bge-large-zh-v1.5 --local-dir docker/embedding/bge-large-zh-v1.5
docker compose -f docker/docker-compose.yaml up -d
```

### 3. 构建三库元数据知识库

```bash
uv run python -m app.scripts.build_meta_knowledge -c conf/meta_config.yaml
```

### 4. 启动后端与前端

```bash
# 启动 FastAPI（默认 8000 端口）
uv run uvicorn main:app --host 127.0.0.1 --port 8000

# 启动 React 前端（默认 5173 端口）
cd frontend && npm install && npm run dev
```

### 5. 运行单测与评测

```bash
# 离线单测（无需启动 Docker）
uv run python -m unittest discover -s tests -v

# 离线安全护栏评测
uv run python -m eval.run_eval --security-only

# 端到端 EX 评测（需启动 Docker 与配置 LLM_API_KEY）
uv run python -m eval.run_eval
```
