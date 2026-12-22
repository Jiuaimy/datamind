# DataMind · 电商经营问数

用中文查询销售额、退款率、客单价等指标，支持连续追问、查看 SQL、切换图表和导出 CSV。项目使用 2025 年的合成订单，可在本机复现。

**Python · FastAPI · LangGraph · PostgreSQL · SQLGlot · Qwen2.5 · ECharts**

## 试一遍

1. 输入「按地区统计 3 月销售额、退款率、客单价」。
2. 追问「改看 4 月」与「只看华东」，分别验证月份替换与地区筛选。
3. 输入「改按品类看订单量」，查看分组变更后的表格、图表和 SQL。

## 架构

~~~mermaid
flowchart LR
  U["中文问题与会话"] --> F["字段召回"]
  U --> M["指标召回"]
  U --> K["取值召回"]
  F --> P["目录约束的查询计划"]
  M --> P
  K --> P
  P --> G{"计划明确？"}
  G -->|是| C["按白名单编译聚合 SQL"]
  G -->|歧义| Q["Qwen 输出结构化计划"]
  Q --> C
  C --> V["SQLGlot 校验与 EXPLAIN"]
  V --> S[("PostgreSQL 只读业务视图")]
  S --> T["表格、图表及 CSV"]
  V -->|可修复错误| R["有限重编译"]
  R --> V
~~~

- [查询编排](app.py)将筛选、分组和追问状态分别解析。明确计划直接编译，歧义再调用模型。
- [指标目录](catalog.py)统一实付销售额、净销售额及退款率等业务口径。[种子脚本](seed.sql)生成 12,000 单与 11,077 笔支付，按订单汇总退款，避免多笔退款重复计数。
- [独立结果校验](evaluate.py)从基础事实表重新计算数值，用 Decimal 和预期顺序核对 SQL 输出。执行角色仅能查询 `sales` 业务视图，单条查询限时 3 秒。

## Windows 快速开始

准备 Python 3.13、Node.js 24、PowerShell 7，以及本地 [llama.cpp](https://github.com/ggml-org/llama.cpp/releases) 和 [Qwen2.5-1.5B-Instruct GGUF](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF)。在单独终端启动模型，按实际位置替换文件路径。

~~~powershell
llama-server.exe -m qwen2.5-1.5b-instruct-q4_k_m.gguf --alias obs-qwen --host 127.0.0.1 --port 8785 -c 16384 --jinja
~~~

在仓库根目录执行。

~~~powershell
py -3.13 -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
npm ci --ignore-scripts
.venv/Scripts/python.exe install_pg.py
pwsh -File Start.ps1
~~~

打开 [DataMind](http://127.0.0.1:8092/)。首次启动会生成本地合成数据，PostgreSQL 使用回环端口 55439。已有 PostgreSQL 17 本地二进制时，可设置 `DATAMIND_PG_BIN` 后跳过下载步骤。查询会话保存在应用进程中，重启后重新创建。查询结果最多返回 200 行。

## 评测

| 场景 | 修改前 | 修改后 |
| --- | ---: | ---: |
| 原冻结百题综合通过 | 81/100 | **100/100** |
| 其中查数结果匹配 | 68/85 | **85/85** |
| 新增同域冻结题综合通过 | 13/30 | **30/30** |
| 原百题端到端 P50 / P95 | 1415.5 / 2079 ms | **78 / 190 ms** |

总通过包含查数、拒答与澄清。两套题共享合成数据和指标口径，新题用于验证同类表达。延迟为本机串行 HTTP 实测，含规则路径和拒答，未做并发压测。详见 [评测口径与错误归因](docs/evaluation.md)。

~~~powershell
.venv/Scripts/python.exe verify_stage.py 4 --regression
.venv/Scripts/python.exe compare_revision.py after
~~~

前者核对并行召回、模型兜底、页面与 24 条数值回归。后者验证题集哈希并复跑冻结百题和新 30 题。

三路并行元数据召回参考 [shopkeeper-agent](https://github.com/didilili/shopkeeper-agent)。DataMind 使用别名和字符二元组匹配，并独立实现受约束 SQL 编译、只读执行和结果校验。

