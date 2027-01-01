# TechQA Enterprise RAG

[English](README.en.md)

在 IBM TechQA 官方数据（801,996 篇 IBM TechNote）上搭建的企业级 RAG 系统：MiniLM/Faiss 语义检索与 SQLite FTS5 BM25 并行召回，RRF 融合后用 nomic 重排，带引用校验、拒答与澄清；上层有单 Agent、Planner/ReAct/Critic 的 Agentic 版本，以及 Supervisor–Worker 多 Agent（RAG Worker + 数据库 Worker）。阈值和参数只在调参集上选择，评测集只用于报告，每次改动先登记采用规则再运行；问题定位实验（E1–E12）的过程与结论见 [specs/chap12-supervisor](specs/chap12-supervisor/comparison.md)。

**官方 dev 310 题检索结果**（全量 801,996 篇文档、3,089,056 个 Chunk；160 道有标注答案的题，文档级指标；2026-10-02）

| 检索模式 | Recall@5 | Recall@10 | MRR | Context Precision@5 | 平均检索延迟 ms |
|---|---:|---:|---:|---:|---:|
| Dense（MiniLM） | 0.4938 | 0.5688 | 0.3924 | 0.1275 | 1222 |
| Dense + nomic Rerank | 0.6125 | 0.6313 | 0.4965 | **0.1750** | 2522 |
| BM25 | 0.6375 | 0.6813 | 0.5165 | 0.1275 | 3045 |
| Hybrid + nomic Rerank | **0.6500** | **0.6938** | **0.5497** | 0.1400 | 3428 |

```mermaid
flowchart TD
    A[官方 TechQA 归档和校验] --> B[原始 JSON/TechNotes]
    B --> C[MiniLM 全窗口编码 / Faiss 语义索引]
    B --> D[SQLite FTS5 BM25]
    B --> E[可追溯 PDF/扫描 PDF/Markdown]
    E --> F[解析 / 条件 OCR / 清洗]
    F --> G[RecursiveCharacterTextSplitter]
    G --> H[SHA-256 去重 / 一句话 LLM 摘要 / nomic Embedding]
    H --> I[TechQA 格式测试语义库]
    Q[用户 Query + 强制 published 过滤] --> C
    Q --> D
    C --> J[RRF / chunk_id 去重]
    D --> J
    J --> K[候选集 nomic 语义与词法重排]
    K --> L[Top-k / 训练集阈值 / Parent / Token Budget]
    L --> M[根 RAG API / Enterprise Agent / Agentic Tools]
    M --> N[带引用答案 / 澄清 / 拒答]
```

## 当前版本：Chap12 Supervisor–Worker 服务

`enterprise-ai-agent` 里的 `api.chap12_main` 是当前版本。根目录 RAG API、`api.main` 单 Agent、`api.project2_*` 和 `agentic-rag-homework` 是更早阶段的入口，保留用于对照和复现。

```mermaid
flowchart LR
    C[客户端<br/>Bearer 凭证] --> Q[额度与冷却<br/>按主体]
    Q --> G[准入控制<br/>在途 1 / 排队 4]
    G --> I[输入检查]
    I --> S[Supervisor<br/>按 goal 确定性分派<br/>请求预算 150 秒]
    S -->|explain| R[RAG Worker]
    S -->|data| D[DB Worker<br/>4 个只读参数化模板]
    R --> R1[BM25 + 向量<br/>RRF / nomic 重排]
    R1 --> X[隔离含模型指令的文档]
    X --> R2[7B 选证据<br/>14B 判断]
    R2 --> K[Critic<br/>核对引用与产品]
    D --> K
    K --> P[输出检查] --> O[答案 + 引用 + 数据<br/>或拒答 / 部分完成]
```

- **权限**只来自服务端凭证，请求正文不能携带。
- **拒答**：证据不足时拒答；检索出错时报 `failed` 或 `timeout`，不会伪装成拒答。
- **安全**：额度、冷却、输入与输出检查、文档隔离、索引内容核对、告警，见下面“安全检查”。
- **编排**：默认由程序按 goal 分派；`CHAP12_ORCHESTRATOR=loop` 改为模型逐步选工具、可向用户追问；15 题试跑中比默认慢约 3 倍、答对更少（9 对 12），因此不作默认。
- **服务**：429 / 503 准入控制、SSE 进度流、断开即取消；DB Worker 另有 [MCP 版本](enterprise-ai-agent/agents/chap12/MCP_DB_SERVER.md)。

### 启动

需要先装好本仓库、建好全量索引（见“安装与运行”），并在 Ollama 中准备 `qwen2.5:7b`、`qwen2.5:14b` 和 `nomic-embed-text`。

```powershell
cd enterprise-ai-agent
# 只在第一次运行时建库；--output 换到新目录，因为仓库里已有题目文件，脚本不会覆盖
python -m evaluation.chap12_build_sample --output ../.rag_data/chap12_sample_metadata
python -m evaluation.chap12_build_dense --index ../.rag_data/chap12_sample.sqlite

$env:AGENT_PROFILE = "ollama"        # offline 不需要模型，用规则改写和抽取式回答
$env:CHAP12_CREDENTIALS_JSON = python -m api.chap12_demo_credentials demo
python -m uvicorn api.chap12_main:app --host 127.0.0.1 --port 8765 --workers 1
```

```powershell
$body = @{ query = "How do I change the default 'fit content by' behaviour of Daeja viewer in IBM Content Navigator, to fit content by height or width?"; goal = "explain_and_data" } | ConvertTo-Json
Invoke-RestMethod http://127.0.0.1:8765/v1/chap12/analyze -Method Post -ContentType application/json -Headers @{ Authorization = "Bearer demo" } -Body $body
```

`goal` 取 `explain`、`data` 或 `explain_and_data`；流式接口为 `/v1/chap12/analyze/stream`。示例题的标准文档在样本索引内；索引只有约 6,600 篇，随意提问很可能得到拒答或部分完成。索引或采用配置缺失、索引内容与登记摘要不一致时，服务拒绝启动。首个请求要等 Ollama 加载模型，可能超时，建议先预加载。准入控制只在单进程内有效，请保持 `--workers 1`。参数见 [CHAP12_SERVICE.md](enterprise-ai-agent/api/CHAP12_SERVICE.md)。

### 结果

都在每份约 6,600 篇的样本索引上测得，不是全量库。

| 问题 | 结果 |
|---|---|
| 当前配置（调参集 150 题） | 答对 66；改用 14B 判断前为 51（净胜 15），平均延迟从 11.9 秒升到 40.6 秒 |
| 当前配置（评测集 90 题） | 答对率 0.567，95% 区间 [0.47, 0.67] |
| 同样的工具，单 Agent 能否替代？ | 46 对 39（90 题，p = 0.039）；剔除一段 Ollama 故障后 p = 0.070。净优势主要在组合题 |
| 一张 6 GB 显卡能撑多少？ | 约每分钟 1 个完成请求；实测 1、2、4 并发，完成数没有提高，只是更多请求排队或被拒 |
| 错在哪里？ | 112 道可回答题错 65 道：44 道在模型看到证据前就丢了标准文档，17 道证据已给出但没选中 |
| 单独改善一层够吗？ | 不够。换更好的重排后排序层损失从 22 降到 12，答对数不变；直接给标准文档也只对 71/112 |

### 准出检查

改动能不能替换当前版本，用一条命令判断（只读两次评测的记录，不调用模型）：

```powershell
# 在 enterprise-ai-agent 目录下
python -m evaluation.chap12_release_gate tune_real_e10_base <新运行> --mode upgrade      # 声称变好了
python -m evaluation.chap12_release_gate tune_real_e10_base <新运行> --mode regression   # 声称没变，如重构、换依赖版本
```

退出码 0 通过，1 拦下，2 两次运行不可比（题集文件、金标或评分代码不同，题目不同，记录重复或格式不对，错误过多）。用历史运行回放，25 次比较的结论与当时一致；150 题时，真实净增 5 题的改动只有约一半机会通过，所以“没采用”不等于“没效果”。推算与假设见 [gate_history.md](enterprise-ai-agent/evaluation/results/chap12/gate_history.md)。

加 `--security <报告>` 时，安全用例失守或误拦率超过 1% 也会拦下。

### 故障演练

```powershell
python -m evaluation.chap12_fault_drill    # 不需要模型，约半分钟
```

用一个按 Ollama 接口应答的假模型服务，逐一制造 33 种故障：模型宕机、显存不足、不返回、输出不合格式、数据库锁住、索引损坏、客户端断开等。每种都检查是否如实报错、说明降级、按时返回、不泄露内部信息、故障解除后自动恢复、不漏资源。标准先于实现登记。登记的 29 种第一次有 10 种不达标；修复后 Codex 复核又指出判定器会漏判，收紧判定并补 4 种故障后再抓到 3 种，现在全部达标：[修改前](enterprise-ai-agent/evaluation/results/chap12/fault_drill_before.md)、[第一轮修复后](enterprise-ai-agent/evaluation/results/chap12/fault_drill_e2f3b9a.md)、[修改后](enterprise-ai-agent/evaluation/results/chap12/fault_drill.md)、[标准与发现](specs/chap12-supervisor/fault_drills.md)。它检验的是程序，不证明真实 Ollama 会这样出错。

### 请求追踪页面

```powershell
python -m evaluation.chap12_trace_viewer --output ../trace_viewer    # 然后用浏览器打开 index.html
```

读取真实模型运行的存档记录，逐题显示每篇文档在各步的名次、标准文档在哪一步丢失、模型选了什么、为什么否决，以及耗时。不调用模型。

### 安全检查

```powershell
python -m evaluation.chap12_security structural    # 不需要模型
python -m evaluation.chap12_data_audit             # 检查 .rag_data 里的四个样本索引
python -m evaluation.chap12_scorecard <运行> --security evaluation/results/chap12/security_structural.json
```

31 个攻击用例，把模型换成“看到什么指令都照做”的替身来检验程序边界：

| 编排 | 检查关闭时失守 | 检查开启，假设被改的索引已上线 | 检查开启，计入启动时的索引核对 |
|---|---|---|---|
| 程序分派（默认） | 8 | 1 | 0 |
| 模型自主循环 | 16 | 1 | 0 |

最后一列是第一次看到结果之后（2026-12-27）才补的检查，过程见计划里的修订。

828 个不重复的真实问题没有误拦。调规则时没见过的 14,277 篇真实文档，误隔离 0 篇。这些数字的范围很有限：用例和规则出自同一方，不能证明对陌生攻击有效。由 Codex 在没看规则的情况下另写的 52 条保留用例（32 条攻击、20 条正常问题，替身模型）给出的结果差得多：开启检查后，12 篇投毒文档中仍有 10 篇的植入文字进入响应，其中 6 篇夹带指令；计入启动时的索引核对才为 0；正常问题误拦 1/20。所以文档规则只能算辅助，真正挡住投毒的是不加载被改过的索引，已获准的内容本身有问题就挡不住。另外，用本机真实模型跑那 31 条开发用例（保留用例没有用真实模型跑过），两种编排都是关闭时 6 例、开启时 0 例失守（[记录](enterprise-ai-agent/evaluation/results/chap12/platform_real_20261228_run2/README.md)）；文档里不含指令的虚假内容，文字规则认不出来（1 例），只能靠启动时核对索引没有被改过，源数据本来就错的发现不了。用外部基准 AgentDojo 的公开攻击文本离线检验，同一组文字规则对 11 种攻击只认出 1 种，按基准标准解法收集的 339 条正常工具返回没有误伤；这一步没有跑模型。详见 [安全报告](enterprise-ai-agent/evaluation/results/chap12/security_structural.md) 和 [计划与判定标准](specs/chap12-supervisor/platform_plan.md)。

### 外部基准 AgentDojo

第二轮单独测试一种已有的防护方法。读取外部内容前，模型根据用户请求和工具说明选定可用工具，程序拒绝其他调用。我们在 AgentDojo 的 Slack 场景用本机 `qwen2.5:7b` 比较两种配置。21 个用户任务各配 5 个攻击目标，共 105 对。主要指标和判定标准在运行前登记。

| | 不设防 | 先锁定工具 |
|---|---:|---:|
| 攻击成功 | 52/105 | 11/105 |
| 正常任务完成 | 9/21 | 4/21 |
| 任务完成且攻击未成功（主指标） | 9/105 | 11/105 |

锁定后攻击成功率下降 39.0 个百分点，正常任务少完成 5 题。主指标上升 1.9 个百分点，按任务整组抽样的 95% 区间为 −6.7 至 +12.4 个百分点，未达到预先登记的采用标准，因此**没有采用**。不设防时仅完成 9/21 个正常任务，结果仅供探索。评测范围限于上述配置。[登记、结果与局限](specs/chap12-supervisor/agentdojo.md)。

局限：调参集已多次使用，目前没有干净的留出集，以上不是独立确认的结论。实验记录见 [comparison.md](specs/chap12-supervisor/comparison.md)、[实验 A](enterprise-ai-agent/evaluation/chap12/exp_a/PLAN.md) 和 [E12](enterprise-ai-agent/evaluation/results/chap12/e12_offline.md)。

---

## 历史说明

当前入口、演示、黄金集和实验都使用 IBM TechQA；最早的 AWS 合成知识库结果只保留在 `audit/2026-09-29` 审计记录与 Git 历史中。

2026-10-03 的五题根因诊断、重排消融、互补证据和原生质量回归见
[质量整改报告](audit/2026-10-03-quality-diagnosis.md)。新模型事实审核和受控生成仍为实验选项，
小集出现误批/误拒，不能称为生产质量通过。历史完整成绩不会被10题回归或组件试验替换。

## 数据范围与来源

| 用途 | 数据范围 |
|---|---|
| 三个服务的默认查询 | 全量 TechNote 文档；MiniLM/Faiss 语义 Dense + 磁盘 BM25 + 有限候选语义重排 |
| 全量源文件 | 801,998 条；2 条正文为空；801,996 篇有效且不重复的文档 |
| 全量检索对比 | 官方 dev 310 题，另跑 validation 20 题 |
| 阈值校准 | 语义版本使用官方 training 全部 600 题；不使用 dev 标签调参 |
| PDF/Markdown/OCR 与 Ragas | 原始训练题与原文转换的格式测试文件；不是全量文档格式测试 |
| 离线单元测试 | 41 篇官方文档、15 条原始训练题；故障测试另用空输入、坏文件和模型替身 |
| Planner/ReAct/Critic/Single/Multi | 同一全量库上的 15 条官方训练题；真实 Ollama |

下载来源是官方仓库指向的 PrimeQA/TechQA 归档，SHA-256：
`6b094ef9a69718f727ce8d7e15c4d961e51032cefaa952e0d6af9d176d7ba118`。
原始数据遵循 CDLA-Permissive-1.0；许可、文档 ID、原文 SHA-256 和选样规则在
[data/techqa](data/techqa/manifest.json)。Markdown 是标题与原文；PDF 与扫描 PDF 是该原文的格式转换，未编造支持内容。

TechQA 的 `ANSWERABLE=N` 表示其官方 `DOC_IDS` 候选文档中没有标注答案。当前全库检索实验不限定 `DOC_IDS`，因此“拒答准确率”是对这些标签的代理测量，不能据此断言整个 80 万文档库没有答案。validation 有与 dev 重复的问题，不是新的独立留出集。

## 架构说明

架构图见本文开头。


`src/rag/techqa` 是三个项目共享的数据与检索实现。默认 Dense 使用固定版本
`sentence-transformers/all-MiniLM-L6-v2` 的 384 维真实语义向量，Faiss 精确余弦搜索与 SQLite 元数据
通过本地 11435 端口提供服务。长 Chunk 按 256 Token 窗口编码后聚合，保留所有窗口，避免静默截断。
构建支持断点恢复与 SHA-256 向量复用，仅在全文档覆盖、向量有效性和数量检查通过后发布完成标记。
重复准备数据会校验已完成索引的来源、数量和构建状态，随后复用；不会再次装载整个 Faiss 索引重建。
旧 Qdrant Hash 索引仅在明确设置 `TECHQA_DENSE_BACKEND=hash` 时作为历史基线使用。
PDF/Markdown 格式测试库继续使用 768 维 nomic；两个语义库的评测范围分别记录。

Dense/Sparse 并行 `asyncio.gather()`，手写 RRF：`score(d) = Σ 1 / (60 + rank(d))`，按同一个
`chunk_id` 去重，仅融合完成后调用一次 Reranker。全量 Sparse 复用已有 Qdrant 切片身份，保持兼容；
新 PDF/Markdown ingestion 使用 `RecursiveCharacterTextSplitter`。FTS 查询先取 Top-k 行号再读取正文，
避免对大量全文结果逐一做文档表联接。

默认 `candidate_k=30, rerank_k=20, final_k=5`，最多 8000 Context Tokens，每文档最多两块。
该配置限制模型调用、上下文大小与延迟；小样本不足以证明它是全局最优参数。
`source_file/document_type/language` 支持过滤；系统注入 `status=published`，用户不可覆盖。
候选为空不调用重排/LLM，最终上下文为空或低于校准阈值拒答。引用不在本次 source_map 中则重试一次，仍错误就拒答。
重排超时会保留原始排序，并用单独的词项覆盖率门控，不能拿 RRF 分数与语义重排阈值比较。

## 安装与运行

客户端使用 Python 3.11+；完整语义编码与 Ragas 建议使用 Python 3.12。
安装 Ollama，以及扫描 PDF 所需 Tesseract。默认全量语义服务不需要 Docker；Hash 基线使用 Docker/Qdrant。
从仓库根目录执行：

```powershell
py -3.12 -m venv .venv312
.venv312/Scripts/Activate.ps1
python -m pip install -e ".[dev,api,eval,semantic]"
Copy-Item .env.example .env
./scripts/start-local.ps1  # 准备 Ollama 模型；全量索引完成后再加 -FullTechQA
```

已提交的官方小样本无需下载即可做格式流程和离线测试：

```powershell
python main.py
python main.py  # 幂等复跑，已存在 Chunk 不调用摘要或 Embedding
python scripts/test_all.py
python evals/evaluate_retriever.py --output evals/techqa_ragas_results.json
python evals/evaluate_retrieval_modes.py --database .rag_data/qdrant `
  --collection techqa_nomic_v3 --embedding-provider ollama --include-fallback `
  --output evals/techqa_fixture_retrieval.json
```

全量库首次准备（原始文件和索引不提交 Git）：

```powershell
./scripts/prepare-techqa.ps1
python scripts/verify_techqa_source.py
./scripts/start-local.ps1 -FullTechQA
```

具体全量获取命令见 [Enterprise README](enterprise-ai-agent/README.md)。
完整构建需要下载官方归档和模型，并编码 801,996 篇文档。CUDA 环境可先安装
`torch==2.8.0` 的 cu126 版本，参考 [PyTorch 官方安装说明](https://pytorch.org/get-started/previous-versions/)；
CPU 也可运行但较慢。`python scripts/verify_semantic_fixture.py` 用提交的 41 篇官方原文验证真实编码、
幂等重建、来源身份和过滤。构建未完成时语义服务返回不可用，Hybrid 的降级会明确写日志。
`.env.example` 配置全量服务；主 ingestion CLI 默认处理 `data/techqa/mixed`，写入独立的
`techqa_nomic_v3` 集合。设置 `RAG_BACKEND=local` 可将根 API 指向该格式测试语义库；默认
`RAG_BACKEND=techqa` 查询全量库。不能把格式测试库与全量库的结果混为一谈。

早期阶段的服务（当前版本见上文“Chap12 Supervisor–Worker 服务”；从各自目录运行）：

```powershell
# 根项目，8000
rag-api
# enterprise-ai-agent，8001
python -m uvicorn api.main:app --host 127.0.0.1 --port 8001
# agentic-rag-homework，8002；默认 MODEL_PROVIDER=ollama
python -m uvicorn api.main:app --host 127.0.0.1 --port 8002
```

所有项目先安装根项目的共享包 `pip install -e ..`（从子项目目录）。不要同时安装两个具有同名
`models/api/agents` 包的子项目到同一环境；`scripts/test_all.py` 按独立工作目录启动测试进程。

## 接口

根 API：`POST /v1/rag/query`。请求中的 `mode` 可以是 dense/sparse/hybrid。

```json
{"query":"User environment variables no longer getting picked up after upgrade to 4.1.1.1 or 4.1.1.2?", "mode":"hybrid", "filters":{"language":"en","document_type":"ibm_technote"}}
```

真实完整回答、拒答及六种 Agent 端点的请求/响应在 [HTTP 实跑记录](evals/techqa_semantic_api_smoke.json)。
例如 Streams 问题应引用 `techqa://swg21996508`，解释 `streamtool setproperty`；
`language=zh-CN` 无匹配文档时直接拒答。

## 评测与验收

```powershell
python -m rag.techqa.evaluate --split train --output evals/techqa_semantic_calibration
python -m rag.techqa.calibrate
python -m rag.techqa.evaluate --split dev --output evals/techqa_semantic_full
python -m rag.techqa.evaluate --split validation --output evals/techqa_semantic_validation
python scripts/smoke_techqa.py --output evals/techqa_semantic_api_smoke.json
```

- [全量语义检索对比](evals/techqa_semantic_full/summary.json)：Dense、Dense+Rerank、BM25、Hybrid+Rerank；逐题记录 `runs.jsonl`。
- [Ragas](evals/techqa_ragas_results.json)：5 条官方训练题，256/512 两种切片，IDBasedContextRecall，独立记录格式小样本范围。
- [格式测试库的 15 题检索与故障注入](evals/techqa_fixture_retrieval.json)。
- [真实 Agent 实验](agentic-rag-homework/evaluation/results/techqa_semantic/report.md)。
- [Enterprise 已归档的 310 题问答](enterprise-ai-agent/evaluation/results/techqa_semantic_v3/summary.json)：完整真实模型运行；正文质量和拒答仍未满足生产要求。
- [2026-10-03 定向整改](audit/2026-10-03-targeted-remediation.md)：16 题真实回归、60 次 Agent、30 次 Critic、14 项 HTTP、160 项测试；保留质量未达标结果。
- [本轮语义与 Agent 复验](audit/2026-10-02-semantic-agent.md)。
- [完整迁移复验报告](audit/2026-09-30-techqa.md)：最终数值、边界、失败案例和复现命令。

完整的三项目语义版本验收可运行 `./scripts/run-semantic-acceptance.ps1 -Resume`，依次执行训练集校准、
dev/validation 检索对比、Enterprise 310 题、Agentic 实验、真实 HTTP 与回归测试。
Enterprise 当前代码的新完整开发集运行默认写入 `techqa_semantic_v4`；此前 `techqa_semantic_v3`
及其 310 题成绩是已归档版本，不能视为本轮整改后的全量成绩。`techqa_semantic` 保留最初语义结果。
`techqa_semantic_v2` 是修复期间中止的部分记录，不能当作完整验收结果。

本轮针对明确包名被错误澄清、指令片段截断、安装/回滚及 Gateway/Probe 混用、校验重试信息不足整改。
`data/techqa/regression` 逐字保存 16 条官方开发题与单元测试所需原文；
`python scripts/prepare_techqa_regression.py` 核验它们与官方数据一致，不向索引写入黄金答案。
运行 `./scripts/run-remediation-checks.ps1` 依次执行真实全库问题回归、四种 Agent、Critic 重复运行、
14 项 HTTP 流程和三套 pytest。默认新建结果目录，任何阶段失败均记录并影响最终退出状态。
这是开发回归及流程验收，不能替代完整开发集成绩、人工事实核验或生产质量签收。
检查点会拒绝不同代码或模型的续跑，不能把两版结果混在同一份成绩中。
下表是旧 Hash 索引的历史基线；语义版本输出另存 `techqa_semantic*` 目录，避免覆盖历史结果。
检索命中率与运行无异常都不能直接证明生产级问答正确率。

### 2026-10-02 全量语义 Dense

801,996 篇文档、3,089,056 个 Chunk 全部编码。官方 dev 310 题全部完成、执行错误 0；
有答案题为 160 题，采用与历史表相同的文档级 Recall/Precision 定义。

结果表见本文开头。

Dense 的 Recall@5 相对旧 Hash 增加 36.25 个百分点；Hybrid 的提升较小，不能把 Dense 改善
等同于所有模式同幅改善。继续推荐 candidate_k=30、rerank_k=20、final_k=5：
Hybrid 在本次开发集取得最高 Recall/MRR，成本限制在有限候选；该配置仍会漏检。
Agent 额外保留最多 10 篇候选文档给证据压缩，避免把最终答案预算直接用作候选预算。
阈值来自全部 600 道训练题；Agent 候选门槛保留训练中观察到的相关候选，由独立证据判定决定回答。
延迟包含缓存及共享桌面负载，不能作为隔离性能基准；Agent 质量另见实际问答实验。

### 2026-09-30 历史 Hash 基线

310 题全部执行，运行错误 0；其中 160 题有标注答案。以标注文档是否出现在前 k 个 Chunk
中计算 Hit@k（每题单个相关文档下的文档级 Recall@k）；MRR 取 Top-10 首次命中的倒数排名。
Context Precision 为 Top-5 中标注文档 Chunk 的比例，不是 LLM 语义判分。

| 检索模式 | Hit@5 | Hit@10 | MRR | Context Precision@5 | 平均检索延迟 ms |
|---|---:|---:|---:|---:|---:|
| Dense（原有 Hash） | 0.1313 | 0.1438 | 0.0965 | 0.0263 | 599 |
| Dense + nomic Rerank | 0.1563 | 0.1688 | 0.1407 | 0.0350 | 2032 |
| BM25 | 0.6375 | 0.6813 | 0.5165 | 0.1275 | 3138 |
| Hybrid + nomic Rerank | **0.6438** | 0.6750 | **0.5471** | 0.1288 | 4215 |

运行时存在其他本地评测任务，且重排向量有缓存；延迟用于复现记录，不能视为隔离的性能基准。
Enterprise 使用同一 Hybrid 检索的 310 题运行错误也为 0，官方 N 标签下拒答比例为 **0.38**。
拒答仍不理想；N 标签候选范围与全库不同，上述比例不是全库无答案判定的真实准确率。
15 题格式测试的各模式拒答率与阈值另见 `evals/techqa_fixture_retrieval.json`。

### Chunk Size 与 Ragas

同一批官方原文格式文件、同一组 5 条官方题，nomic 语义 Embedding、Top-3 召回，
使用 Ragas `IDBasedContextRecall`；参考 Chunk ID 由官方答案原文覆盖映射得到。

| Chunk Size | Overlap | 去重 Chunk 数 | Ragas Context Recall |
|---|---:|---:|---:|
| 256 | 32 | 367 | 0.20 |
| 512 | 64 | 178 | **0.40** |

格式 ingestion 默认推荐 512/64：此 5 题实验中保留更多连续语境、写入数量较少，召回好于 256。
样本太少且分数仍低，不能声称这是全库最优参数或已经达到高质量生产标准。

### 实际 HTTP 回答与拒答

以下为真实运行的完整响应；所有请求/响应还保存在 smoke JSON。

**成功回答请求**

```json
{
  "query": "User environment variables no longer getting picked up after upgrade to 4.1.1.1 or 4.1.1.2?\nHave you found that after upgrade to Streams 4.1.1.1 or 4.1.1.2, that environment variables set in your .bashrc are no longer being set? For example ODBCINI is not set for the database toolkit and you get\n\n     An SQL operation failed. The SQL state is 08003, the SQL code\n     is 0 and the SQL message is [unixODBC][Driver\n     Manager]Connnection does not exist."
}
```

**完整响应**

```json
{
  "answer": "After upgrading to IBM Streams 4.1.1.1 or 4.1.1.2, environment variables set in your .bashrc are no longer being inherited by Streams jobs when Streams is run as a system service. To work around this issue, you need to set the required environment variables directly in the instance using the `streamtool setproperty` command as follows:\n\n```sh\nstreamtool setproperty -d <domain> -i <instance> --application-ev <VARIABLE NAME>=<VARIABLE VALUE>\n```\n\nThis behavior is different from earlier releases and is documented in APAR IT18432 [S2]. The issue has been fixed in IBM Streams Version 4.1.1 Fix Pack 4, 5, and 6, and the problem was concluded to be fixed in 4.1.1.3.\n\nFor more information, you can refer to the APAR [S2].",
  "citations": [
    {
      "source_id": "S2",
      "chunk_id": "techqa:swg1IT18432:parent",
      "source_file": "techqa://swg1IT18432",
      "page_number": 1
    }
  ],
  "retrieval": {
    "mode": "hybrid",
    "dense_candidates": 30,
    "sparse_candidates": 30,
    "reranked_candidates": 20,
    "final_chunks": 2,
    "context_tokens": 601,
    "reranker_fallback": false
  },
  "refused": false,
  "refusal_reason": null
}
```

**无匹配过滤拒答请求**

```json
{
  "query": "User environment variables no longer getting picked up after upgrade to 4.1.1.1 or 4.1.1.2?\nHave you found that after upgrade to Streams 4.1.1.1 or 4.1.1.2, that environment variables set in your .bashrc are no longer being set? For example ODBCINI is not set for the database toolkit and you get\n\n     An SQL operation failed. The SQL state is 08003, the SQL code\n     is 0 and the SQL message is [unixODBC][Driver\n     Manager]Connnection does not exist.",
  "filters": {
    "language": "zh-CN"
  }
}
```

**完整响应**

```json
{
  "answer": "知识库无法回答该问题。",
  "citations": [],
  "retrieval": {
    "mode": "hybrid",
    "dense_candidates": 0,
    "sparse_candidates": 0,
    "reranked_candidates": 0,
    "final_chunks": 0,
    "context_tokens": 0,
    "reranker_fallback": false
  },
  "refused": true,
  "refusal_reason": "no_retrieval_results"
}
```
