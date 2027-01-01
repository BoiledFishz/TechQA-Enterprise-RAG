# Tasks 与验收证据

| 任务 | 实现 | 自动化测试 |
| --- | --- | --- |
| 随机样本与索引 | `agents/chap12/sample.py`、`evaluation/chap12_build_sample.py` | `tests/chap12/test_sample.py` |
| Contract / State | `agents/chap12/contracts.py` | 各测试文件 |
| DB Worker：计数正确、时间范围、零值、截断、注入、越权、只读、语句超时、有界重试、预算 | `agents/chap12/db_worker.py` | `test_db_worker.py`（与原始 JSON 独立复算对比） |
| RAG Worker：状态映射、引用、超时、依赖失败、LLM 预算、拒权零调用 | `agents/chap12/rag_worker.py` | `test_rag_worker.py` |
| Supervisor：36 种状态组合、路由、未注册 Worker、输入隔离、全局拒权、截止时间取消、并行、Worker 崩溃 | `agents/chap12/supervisor.py`、`planner.py` | `test_supervisor.py` |
| API：服务端凭证、正文不能授权、未知 goal/字段 | `api/chap12_main.py` | `test_api.py` |
| 真实组件端到端（官方 fixture 文档，offline profile） | `agents/chap12/factory.py`、`tools/sample_retriever.py` | `test_e2e_offline.py` |
| 单 Agent vs Multi-Agent 对照 | `evaluation/chap12_compare.py` | `evaluation/chap12/results/offline_20261011/`（v1）、`offline_v2_20261011/`（v2） |
| 样本范围 dense + MiniLM 重排、调参集阈值 | `agents/chap12/dense.py`、`evaluation/chap12_build_dense.py`、`evaluation/chap12_retrieval_tune.py` | `test_dense.py`；`evaluation/chap12/tune/` |
| 产品推断与澄清语义 | `db_worker.py`、`planner.py` | `test_db_worker.py` 中的推断、权限和澄清用例 |

## 工作单执行记录（2026-10-11 20:05 之后）

每条记录包括：改动内容、运行过的命令、实际结果。

### W0 工作区隔离
- 改动：主工作区切回原分支 `codex/project2-course-completion`，旧 project2 的未提交改动原样保留在主工作区；为 `feature/chap12-supervisor-lite` 新建 worktree `.worktrees/chap12`，并把 `.worktrees/` 加入 `.git/info/exclude`。worktree 中的 `.rag_data/` 只有指向主目录数据的符号链接（被 gitignore）。
- 命令：`git worktree add .worktrees/chap12 feature/chap12-supervisor-lite`（首次因 180 s 超时中断，之后用 `git checkout -f ab4e8d7 -- <dir>` 分批补齐）；`git status --short` → 只剩 1 个未跟踪文件 REVIEW_PACKAGE.md。
- 结果：在干净的 worktree 中运行 `pytest tests/chap12 -q` → `91 passed`。

### P0-1 流程补齐（文档部分）
- 改动：新增 review_log.md、contract_changelog.md、plan.md（事后补写）、analyze_report.md；纳入 REVIEW_PACKAGE.md。
- 命令：`uvx --from git+https://github.com/github/spec-kit.git specify version` → `CLI Version 1.1.4.dev0`；`specify --help` → 子命令中没有 analyze/checklist。
- 结果：analyze 由 Claude 按模板执行，发现 13 项问题，其中 2 项 CRITICAL（RAG 未按授权过滤；没有 constitution）。

### P0-2 权限边界核查与修复
- 核查结论（修复前）：RAG 检索**不**受 TrustedContext 约束，任何主体都可能在引用中看到未授权产品的文档。DB 推断在全部文档上进行，推断出的未授权产品会以 permission_denied 返回；当时的错误信息是通用文案、没有 payload，响应中不含产品名，但“拒权”这一状态本身会暗示问题与某个未授权产品相关。
- 改动：新增 `agents/chap12/scope.py`（ContextVar、DocumentScope、ScopedRetriever）；`tools/sample_retriever.py` 的两路检索都经过范围过滤，父文档展开前再检查一次；`rag_worker.py` 设置范围并追加 limitation；`db_worker.py` 的推断只考虑授权文档；新增 `tests/chap12/test_scope.py`（4 项），调整 `test_db_worker.py` 中一项的预期。
- 命令：`pytest tests/chap12 -q` → `95 passed`；`ruff check` → 通过。
- 结果：受限主体（只授权 SSFKSJ）查询 Streams 问题时，引用与检索候选中没有 SSCRJU 文档，DB 返回 permission_denied，序列化后的响应中不含 SSCRJU 和这两篇 doc_id；未写明产品的问题在受限时不会推断出 Streams。

### P0-3 截止时间取消的真实性
- 核查结论（修复前）：RAGAgent 和 LLM 调用是原生 async（httpx，可取消）；BM25 和父文档查询（Project 1 `FullSparseRetriever`/`TechQAParentResolver`）、MiniLM 编码、DB 推断与查询都在 `asyncio.to_thread` 中执行。协程被取消后线程仍会继续；其中 RAG 的 BM25 SQL 和 DB 推断里的 `index.search` 没有任何截止检查，可能在截止后继续发出 SQL。
- 改动：新增 `agents/chap12/metered.py`（MeteredConnection、MeteredIndex、CountingReranker）；`budget.py` 增加 `sql`、`local` 两个类别和 `deadline_remaining`；DB Worker 的连接改为逐语句计量，推断和查询中的 `BudgetExhausted(deadline)` 映射为 timeout；dense 检索和重排在编码前计量 `local`；Contract 升级为 chap12-v2；新增 `tests/chap12/test_deadline.py`（3 项，用线程内真实的 `time.sleep` 阻塞）。
- 命令：`pytest tests/chap12 -q` → `98 passed`；`ruff check ...` → `All checks passed!`；`mypy --python-version 3.12 agents/chap12 ...` → `Success: no issues found in 18 source files`。
- 结果：DB 线程在截止后醒来时，第一条 SQL 就被 `BudgetExhausted(deadline)` 拒绝；返回后再等 1.2 s，预算计数没有任何变化，sql 为 0。RAG 检索线程阻塞到截止之后，也没有再产生任何计数。

### P2（第一部分）count=0 语义、重试上限、预算细化测试
- 改动：`db_worker.py` 按 D1 修改状态判定；`test_db_worker.py` 中的零值用例改为同时断言三种操作；`test_rag_worker.py` 新增“证据校验重试达到上限”用例（真实的 Project 1 RAGAgent + 总是失败的 selector，断言调用 2 次、状态 failed、错误类别 invalid_evidence、错误文案 “evidence validation failed after retry”）；新增 `test_metering.py`（逐语句 SQL 按 Worker 计数、SQL 上限阻断下一条语句、embedding 未命中与缓存命中分开计数）。
- 命令：`pytest tests/chap12 -q` → `102 passed`；`ruff check` → 通过。

### P1-3 拒答信号（调参集）
- 改动：新增 `evaluation/chap12_refusal_signals.py`，输出 `tune/refusal_signals.json`（含 top-1 分数的完整阈值曲线）；`tools/sample_retriever.py` 加入 `refusal_gate()`（只在 MiniLM 重排下生效，可用环境变量关闭）；`test_dense.py` 新增门槛用例。
- 命令：`python -m evaluation.chap12_refusal_signals` → 结果见 spec §9（只有 top-1/top-2 间隔的 BA 为 0.614，按事先规则采用，其余 ≤ 0.571）；`pytest tests/chap12 -q` → `103 passed`。

### P1-5 产品槽位先行的替代方案（调参集）
- 改动：新增 `evaluation/chap12_product_filter_study.py`，输出 `tune/product_filter_study.json`；spec §10 写入比较结果与结论。
- 命令：`python -m evaluation.chap12_product_filter_study` → 当前方案 R@8 0.688、MRR 0.535，替代方案 R@8 0.661、MRR 0.508，槽位解析额外 124 ms → 保留当前方案。

### P1-5（续）数据部分服务于回答；P0-4（第一部分）token 采集
- 改动：`planner.py` 中 explain_and_data 的默认操作改为 list_recent_documents；`supervisor.py` 把列表渲染为“[相关文档]”；新增 `agents/chap12/ollama_tokens.py`（TokenMeteredOllamaModel 继承 Project 1 的适配器，重复相同的请求并记录 prompt_eval_count/eval_count），`factory.py` 的 ollama 档位改用它；`budget.py` 增加 `record_tokens`；Usage 增加 token 字段；新增 `test_ollama_tokens.py`（用 httpx MockTransport 验证请求参数与 Project 1 一致、token 累加、缺失时为 null、遇到 length 截断时失败）；更新 e2e 测试。
- 命令：`pytest tests/chap12 -q` → `105 passed`；`ruff check` → 通过。
- 未执行：真实 Ollama 的 token 采集（本环境连不到 Ollama）。

### P1-1 / P1-2 / P1-4（准备）混合任务集、指标、确认集
- 改动：
  - `evaluation/chap12_build_tasks.py`：构建混合任务集。explain 76、explain_and_data 74（评测集问题按 Y/N 分层后交替分配）；data 60（3 种模板，金标从原始 metadata JSON 独立复算，分类规则也是独立重新实现的）。
  - `evaluation/chap12_eval.py`：三个系统（p1_single = Project 1 原配置，single，multi）；按任务类型报告正确完成率、整体完成率、BA、R@k/MRR、数据正确率、产品一致率、相关文档是否含金标、延迟和各类调用计数；支持多次重复，CI 用按任务的 bootstrap；可传入运行元数据。
  - `evaluation/chap12_failed_decomposition.py`：拆分 v1→v2 的 failed 变化。
  - `chap12_build_sample.py` 的 `--exclude-manifest` 改为可以接收多个文件。
  - 构建确认集（种子 20261013，排除评测集和调参集，113 Y / 37 N，6,520 篇文档）及其 dense 附属文件。
  - `factory.build_rag_agent` 支持注入检索器。
- 命令与结果：
  - `python -m evaluation.chap12_build_tasks --split sample --seed 20261021` → explain 76 / explain_and_data 74 / data 60；confirm 使用种子 20261023，数量相同。
  - `python -m evaluation.chap12_failed_decomposition` → v1 的 44 个 failed 中，33 个由产品推断补救（数据完成），11 个是重新归类（failed→no_data）。
  - `AGENT_PROFILE=offline python -m evaluation.chap12_eval --split sample --output evaluation/results/chap12/offline_v3_sample` → 630 条记录，摘要写入 comparison.md。
  - `pytest tests/chap12 -q` → `105 passed`；`ruff` 通过；`mypy --python-version 3.12`（20 个文件）→ `Success`。
- 冻结：本提交即确认集运行所用的配置，确认集只运行一次。

### P0-4 真实模型评测脚本
- 改动：
  - 新增 `evaluation/chap12_compare_real.ps1`（Windows / .venv312）和 `.sh`（Linux/macOS）。脚本依次：检查 Ollama；缺少模型时自动 pull；记录 Ollama 版本与两个模型的 digest、git commit 和配置，写入 meta.json；只在调参集上标定 nomic 阈值并做拒答信号研究；在评测集上按 `-Repeats 3`、`-LimitPerType 30`（按类型取随机前缀，即分层子集；0 表示全部）运行三个系统；`-Confirm` 时对确认集运行一次，并拒绝第二次。
  - `chap12_retrieval_tune.py`、`chap12_refusal_signals.py` 增加 `--rerank nomic`（阈值合并写入 thresholds.json，信号写入 refusal_signals_nomic.json）。
  - `sample_retriever.py`：阈值和间隔门槛按重排器分别读取；p1_single 使用 `use_calibration=False`，保证它始终是 Project 1 原阈值。
  - `chap12_eval.py`：每道题、每次重复都轮换系统执行顺序，避免缓存预热只让某一个系统受益。
- 继续沿用 0.6555 还是重新标定：**重新标定**。0.6555 是在全库 hybrid + nomic、training split 上标定的，而现在的范围是样本库，分数分布不同。脚本只在调参集上重新标定；标定之前，如果 thresholds.json 中没有 nomic 键，就回退到 0.6555。
- 命令与结果：
  - `bash -n evaluation/chap12_compare_real.sh` → 语法通过。
  - **管线连通性测试（mock，不是模型结果）**：在本机起了一个返回固定 JSON 的假 Ollama HTTP 服务，用 `LIMIT_PER_TYPE=1 REPEATS=1` 完整跑通 .sh：meta.json 记录了 mock digest；token 被采集到（例如 single：prompt 300 / completion 6）；embedding 的未命中和命中分别计数。测试结束后，已把 thresholds.json 恢复原样，并删除由 mock 产生的 nomic 标定文件、结果目录和 rerank 缓存，这些都没有提交。
  - `.ps1`：本环境没有 PowerShell，**语法和运行都未验证**。
- 未执行：真实 Ollama 运行（本环境连不到 Ollama）。comparison.md 中真实档位的表格全部标为“未执行”。

### P2（第二部分）Python 3.11 与 uvicorn 冒烟测试
- Python 3.11：使用 `uv python install 3.11`，得到 CPython 3.11.17。
  - `pytest tests -q --ignore=tests/project2` → `157 passed`（105 个 chap12 测试 + 52 个已有测试）。
  - `mypy agents/chap12 api/chap12_main.py tools/sample_retriever.py`（使用 pyproject 的 3.11 配置）→ `Success: no issues found in 15 source files`。此前“numpy 存根在 3.11 下报语法错误”的问题，在这个只装最小依赖的环境中没有复现。
  - 3.11 环境没有装 torch（离线安装包只有 cp312 的 torch），因此依赖真实 MiniLM 的评测脚本只在 3.12 下运行过。
- uvicorn 冒烟测试：输出原样保存在 `evaluation/results/chap12/uvicorn_smoke.txt`。`/healthz` 返回 200；无凭证返回 401；full 凭证返回 200，状态 partial（RAG 因间隔门槛拒答，DB 正常完成）；无权限凭证返回 200，状态 permission_denied，tool_calls 为 0；只授权 SSFKSJ 的凭证返回 permission_denied，引用为空，响应中不含 SSCRJU；在请求正文里带权限字段返回 422。
- 设计说明：权限拒绝通过响应体中的 `status=permission_denied` 表达，HTTP 状态码为 200；凭证缺失或无效时返回 401。

## 2026-10-17 剩余事项（用户要求“把 13 项都完成”）

规则不变：阈值与参数只在调参集（20261012）上选；评测集（20261011）只用于报告；确认集（20261013）只运行一次；不改 Project 1 代码。
新增调参集混合任务：`python -m evaluation.chap12_build_tasks --split tune --seed 20261022` → explain 75 / explain_and_data 75 / data 60（种子 20261022 此前未使用）。

### 第 7、8 项 相关文档改为产品内相关性排序；模型选择产品 + 程序校验
- 研究（只用调参集）：`python -m evaluation.chap12_product_study` → `evaluation/chap12/tune/product_study.json`。
  - 产品解析：explain_and_data 75 题中，字面命中 32、BM25 推断 32、无法确定 11；Y 题解析率 0.875（49/56），解析出的产品与金标文档一致 0.694（34/49）。
  - 相关文档含金标（已解析的 49 道 Y 题）：最近文档 0.082（4/49）；产品内 BM25 0.469（23/49）。→ 采用产品内 BM25。
  - 候选覆盖（模型选择的上限，不是准确率）：未解析的 7 题，前 5/10/20 篇文档的产品覆盖金标 5/7；解析错误的 15 题，覆盖 9/11/12。→ 候选取前 10 篇、最多 8 个产品。
- 改动：`contracts.py`（chap12-v3，新操作 `search_product_documents`、来源 `model_pick`）；`db_worker.py`（新模板，IN 列表只含占位符，产品过滤始终生效；`_resolve` 按 fallback/first 顺序调用规则与模型；`_candidates` 只在授权文档中取候选）；新增 `product_pick.py`（模型只返回编号，非整数、越界、0、异常都视为未选）；`planner.py`、`supervisor.py`、`factory.py`（仅 ollama 档位创建选择器）；`chap12_eval.py`（新操作的独立校验：行不重复且全部属于该产品并满足过滤条件；相关文档指标覆盖两种列表操作）；`chap12_product_study.py`（`--pick` 用真实模型在调参集上比较两种顺序，事先规则：first 的命中率须比 fallback 高至少 0.05 才采用 first）。
- 测试：新增 `tests/chap12/test_product_pick.py`（13 个测试函数、21 个用例：相关文档只含本产品且受过滤约束、问题文本不会进入 SQL、缺问题时 invalid_input、合法选择被采用并计入 llm 预算、8 种非法回复回退规则、无规则时要求澄清、fallback 模式只在规则失败时调用模型、off 模式不调用、未授权产品不会出现在候选中、显式产品不调用模型、环境变量覆盖）；更新 e2e 断言。
- 命令与结果：`pytest tests/chap12 -q` → `126 passed`；`ruff check agents/chap12 evaluation/chap12_product_study.py evaluation/chap12_eval.py tests/chap12` → `All checks passed!`；`MYPYPATH=../src mypy --python-version 3.12 agents/chap12 api/chap12_main.py tools/sample_retriever.py evaluation/chap12_product_study.py evaluation/chap12_eval.py` → 本次涉及的文件无错误（仅报告 Project 1 `src/rag/techqa` 中 2 个既有问题，未修改）。
- 未执行：`--pick` 真实模型研究（需要 Ollama，放在 Windows 运行步骤中）；评测集上的效果（等真实模型评测一并报告）。
- 影响说明：确认集此前的离线运行（offline_v3_confirm_once）使用的是旧配置，不再代表当前配置；按“只运行一次”的规则不再离线重跑确认集，当前配置的确认结果以之后唯一一次真实模型确认运行为准。

### 第 9 项 检索调参（只用调参集）
- 事先登记：先提交 `evaluation/chap12_retrieval_sweep.py`（提交 408e56d），其中写明网格与采用规则，之后才运行。网格：重排权重（语义、词项覆盖、BM25 先验）5 组 × 候选深度（candidate_k、rerank_k）2 组，共 10 个变体。规则：取 R@8 最高者；只有 R@8 ≥ 当前 + 0.03 且 MRR ≥ 当前 − 0.01 才采用。
- 命令：`python -m evaluation.chap12_retrieval_sweep`（分两次运行，可断点续跑）→ `evaluation/chap12/tune/retrieval_sweep.json`。
- 结果（调参集，112 道 Y 题，离线 MiniLM 重排）：当前配置 R@8 0.688、MRR 0.546（与此前报告一致）；最好的变体 w=0.6/0.2/0.2、k=30/20 为 R@8 0.714、MRR 0.550，只多 3 题（+0.026），未达到 +0.03 → **不采用，配置不变**。其余变体 R@8 在 0.661–0.705 之间。
- 结论：在这个网格内，调重排权重或加深候选都改善不了检索；R@20 只有 0.777–0.839，瓶颈在候选召回本身，不在排序。没有再追加未登记的变体。

### 第 10 项 Critic 与一次有界 Replan
- 设计：`agents/chap12/critic.py` 是确定性的程序检查，不调用模型。C1 检查已发布回答的引用（有引用、有引文、在检索集合内）；C2 检查数据部分的产品是否属于回答所引用文档的产品。只有 C2 会触发 Replan，并且只在产品不是用户给定的情况下（来源为 inferred 或 model_pick，或者无法确定产品）：用引用文档的产品（来源 `rag_citation`）重新运行一次 DB Worker。每个请求最多 1 次；仍经过授权、预算和截止时间检查；只有重新查询结果为 completed/partial 时才替换原结果，否则保留原结果并写入限制说明。用户给定的产品只提示、不替换。`CHAP12_CRITIC=off` 可关闭。
- 测试：新增 `tests/chap12/test_critic.py`（10 个用例：推断产品冲突时 Replan；显式或字面产品只提示不替换；无法确定时取引用文档的产品；一致或无引用时不动作；引用不在检索集合内时报告；集成测试中真实 DB Worker 恰好被调用 2 次且结果被替换；关闭时不 Replan；未授权产品不会被用于 Replan；预算不足时保留原结果并说明）。
- 命令：`pytest tests/chap12 -q` → `136 passed`。
- 事先登记的默认值规则（在调参集运行之前写下）：在调参集的 explain_and_data 任务上，用离线 multi 系统分别以 Critic 开、关各运行一次；只有“产品与金标文档一致率”（Y 题）提高至少 0.05，并且 data_correct 和 explain_and_data 的正确完成率都没有降低，默认才设为开；否则默认关。
- 调参集运行（离线，multi，explain_and_data 75 题，各 1 次）：
  - `AGENT_PROFILE=offline CHAP12_CRITIC=on python -m evaluation.chap12_eval --split tune --systems multi --types explain_and_data --output evaluation/results/chap12/tune_critic_on`
  - 同上，`CHAP12_CRITIC=off`，输出 `tune_critic_off`。
  - 结果（开 / 关）：产品与金标文档一致率 0.6863 / 0.6939；data_correct 0.8933 / 0.8533；正确完成率 0.3333 / 0.3200；相关文档含金标 0.4706 / 0.4694；Replan 率 0.04 / 0（75 题中 3 题触发）。
  - 按事先规则，产品一致率没有提高 0.05（反而低 0.008）→ **默认关闭**（`CHAP12_CRITIC` 默认 off，设为 on 可开启）。data_correct 虽然高了 0.04（Replan 补上了无法确定产品的题），但它不是登记的主指标，不据此改判。
  - Replan 很少触发的原因：离线档位下回答本身引用的文档少，且多数情况下引用文档的产品与推断产品一致。
- 测试更新：Critic 相关集成测试显式开启；新增“默认关闭”用例。`pytest tests/chap12 -q` → `137 passed`；ruff 通过。

### 第 13 项 索引重建与内容校验；新建确认集 confirm2
- 改动：新增 `evaluation/chap12_rebuild_indices.py`。`--record` 记录每个切分索引与 dense 附属文件的内容摘要（逐表、按全部列排序后对每一行做 SHA-256；不比较文件字节，因为 SQLite 的页面布局可能不同），写入 `evaluation/chap12/index_digests.json`；`--check` 只校验现有文件；`--rebuild` 用原命令和原种子在临时目录重建，比较摘要以及重新生成的 tasks.jsonl/gold.jsonl 与已提交文件是否逐字节相同，`--install` 在全部一致时才把索引复制进 `.rag_data`。
- 新建 confirm2：`python -m evaluation.chap12_build_sample --seed 20261014 --index ../.rag_data/chap12_confirm2.sqlite --output evaluation/chap12/confirm2 --exclude-manifest evaluation/chap12/sample_manifest.json evaluation/chap12/tune/sample_manifest.json evaluation/chap12/confirm/sample_manifest.json` → 150 题（102 Y / 48 N），6,702 篇文档，无缺失；`chap12_build_dense` → 29,501 个块；`chap12_build_tasks --split confirm2 --seed 20261024` → explain 75 / explain_and_data 75 / data 60。原因：v3 改动发生在原确认集运行之后（见 spec §12.5）。confirm2 尚未运行任何系统。
- 命令与结果：
  - `python -m evaluation.chap12_rebuild_indices --record`（四个切分）→ 摘要已写入。
  - `python -m evaluation.chap12_rebuild_indices --rebuild --workdir <临时目录>` → sample、tune、confirm 三个切分的索引、dense、tasks.jsonl、gold.jsonl **全部一致**；confirm2 建好后单独 `--splits confirm2` 重建，同样一致。合并后的输出见 `evaluation/results/chap12/rebuild_verify_20261017.json`。每个切分重建约 30 秒（Linux VM，读取主检出中的全量索引）。
  - `pytest tests/chap12 -q` → `137 passed`；ruff 通过。
- 未执行：Windows 上的重建（脚本相同；只在 Linux VM 上运行过）。

### 第 11 项 Spec Kit 初始化与 constitution 草案
- 命令：`uvx --from git+https://github.com/github/spec-kit.git@v1.2.1 specify init --here --force --integration claude --script ps --non-interactive --ignore-agent-tools`（在空目录中执行，再把生成的 `.specify/` 与 `.claude/skills/speckit-*` 复制到仓库根目录；没有覆盖任何已有文件）。版本固定为发布标签 v1.2.1。
- 改动：`.specify/memory/constitution.md` 写成草案 1.0.0-draft，共 7 条原则（证据先于结论、切分纪律、复用不修改、程序掌握权限、有界执行、版本化 Contract、可复现产物）以及流程与治理。**状态为未批准**，批准日期留作 TODO，须由人工批准。文中注明它写于实现之后。
- `analyze_report.md` 追加 Constitution Alignment 一节（Claude 按 speckit-analyze 模板执行，不是 CLI 输出）：K1“实现先于 Spec、无事前人工审阅”为 CRITICAL，无法事后补救，如实披露；K2 确认集已用，以 confirm2 处理；其余原则符合。核对 K5 的命令：`git diff --name-only 38f8483 HEAD` 只列出 chap12 相关文件（38f8483 为本分支起点）。

### 第 5 项 人工审阅（只能由人完成）
- 改动：新增 `spec_review_checklist.md`，按 A–G 七组共 22 项，供审阅者逐条勾选、签名。spec.md 新增 §12（v3 改动）并在开头注明“实现后补写、未经人工审阅”。
- 未执行：人工审阅本身。原因：必须由人完成，Claude 不代填。

### 第 12 项 worktree 在 Linux VM 与 Windows 之间共用
- 现象：worktree 的 `.git` 文件写的是 VM 的绝对路径（/sessions/...），Windows 上的 git 找不到。此前建议的 `git worktree prune` **是错误建议**：在 Windows 上运行它会把这个 worktree 的元数据当作失效而删除，不能运行。
- 改动（不进入提交，属于本地 git 元数据）：`.worktrees/chap12/.git` 改为相对路径 `gitdir: ../../.git/worktrees/chap12`（git 一直支持相对路径，两边都能用）；对该 worktree 执行等价于 `git worktree lock` 的操作（写入 `.git/worktrees/chap12/locked` 并注明原因），防止被 prune。没有使用 `worktree.useRelativePaths`，因为 VM 中的 git 2.34 不认识这个扩展，会导致整个仓库无法打开。
- 命令与结果：VM 中 `git status`、`git log` 正常；`git worktree list` 显示该 worktree 为 locked。Windows 端的验证见下面 Windows 运行记录中的 probe 步骤。

### 第 1–4 项 Windows 运行脚本
- `chap12_compare_real.ps1`：自动寻找本检出或主检出的 `.venv312`；worktree 中没有索引时，建立指向主检出 `.rag_data` 的目录联接；运行前用 `chap12_rebuild_indices --check` 校验索引内容；调参集步骤增加模型选择产品顺序的研究；`-TuneOnly` 只做调参集决策；正式运行前要求调参输出已提交（配置冻结）；确认运行改用 confirm2，任何已存在的 confirm2 运行都会让脚本拒绝再跑。`.sh` 同步修改，`bash -n` 通过。
- 本地启动器 `.chap12_run/run_all.cmd`（不提交，已加入 .git/info/exclude）：依次 probe → push 两个分支 → 用 gh 建 PR（目标分支 codex/project2-course-completion，用户 2026-10-17 选择）→ 调参集决策并提交 → 评测集 3 次重复、每类 30 题 → confirm2 一次 → 提交结果并 push。日志写入 `.chap12_run/run_all.log`。由用户本人双击运行（Claude 对资源管理器只有点击权限，不通过它执行命令）。

### 当前配置（v3 契约，2026-10-17）在评测集上的离线运行（只用于报告）
- 命令：`AGENT_PROFILE=offline python -m evaluation.chap12_eval --split sample --output evaluation/results/chap12/offline_v4_sample --resume`（Linux VM，索引在本地磁盘）→ 630 条记录。
- 与 `offline_v3_sample_rotated` 相比：Multi-Agent 的 explain_and_data 中“相关文档含金标”由 0.074 升到 0.4815；正确完成率（0.3514）、数据正确率（0.8919）、产品一致率（0.7037）、explain 与 data 的全部指标不变（离线档位不调用模型选择产品，Critic 默认关闭）。
- 延迟不可与 v3 直接比较：v3 运行时索引在 Windows 挂载目录上，本次在 VM 本地磁盘上。

### Windows 真实模型运行记录（第 1–4、6、8 项）
- 运行方式：用户在本机双击 `.chap12_run/run_all.cmd`（共 5 次）。日志 `.chap12_run/run_all.log`（未提交）。
  1. 15:28：探测步骤卡住——`ollama --version` 启动了 Ollama 应用并继承了管道，脚本一直等待。改为用 HTTP 检查 Ollama。
  2. 15:32：push 失败（用户的 `~/.gitconfig` 设有已失效的代理 127.0.0.1:7897）；调参步骤失败（worktree 中残留的 VM 符号链接，WinError 1920）。删除符号链接，改由脚本建立目录联接；push 失败时只对该命令关闭代理重试一次；某步失败即停止。
  3. 15:35：两个分支推送成功；调参集 nomic 阈值与拒答信号完成；模型选择产品研究在 15:43 遇到一次 Ollama 500 后 Python 不再发送请求，停滞约 1.5 小时（从 Ollama server.log 确认）。加入每次 90 s 上限与逐题进度（`9aca413`）。
  4. 17:17：调参集三项决策完成并由脚本提交（`8f637b7`，提交标题含 BOM，属 PowerShell 5.1 的写法问题，已在脚本中修正）；评测集 810 条记录全部完成，但汇总步骤读取带 BOM 的 meta.json 失败。修正为 utf-8-sig（`f12df6d`）。
  5. 20:26：生成评测集汇总；confirm2 运行一次（270 条）；结果由脚本提交并推送（`6fa00da`）。
- PR：用户本机未安装 gh，在内置浏览器中由用户登录 GitHub 后创建 PR #1（目标 codex/project2-course-completion），点击创建前经用户确认。未合并。
- 结果与解读见 comparison.md“真实模型档位”。要点：Multi-Agent 全部 90 题正确完成 0.511 / 0.611（单 Agent 0.089 / 0.167）；explain 题上当前 RAG 与 Project 1 原配置无可确认差异；拒答无效（nomic 下无信号通过 BA > 0.6）；产品选择采用 fallback。
- 第 6 项结论：真实档位不启用拒答门槛（调参集规则）；离线 MiniLM 档位保留原门槛。是否在离线档位也关闭，留给审阅人决定（离线确认集上未复现，见上文）。
- 新增 `chap12_report.py --real` 生成真实档位表格。

## 2026-10-18 用户要求“完成率偏低，一起改进”

### 失败分解（真实档位，Multi-Agent，事后诊断，只用于决定试什么，不用于选参数）
- 评测集 explain + explain_and_data 的 Y 题失败中，最大的一类是“答案文档不在给模型的 8 篇候选里”（explain 39、组合题 21 条记录，按重复计）；其次是“模型拒答了有答案的题”（24）和“回答了但没引用答案文档、答案文档其实在候选里”（18）；N 题没有拒答（27）；组合题中“RAG 正确但产品与答案文档不一致”12 条。confirm2 的分布相同。
- 调参集上 nomic 重排的 R@8 为 0.661、R@20 为 0.804（`tune/retrieval_report_tune_nomic.json`），说明加深给模型的候选有余地。

### 事先登记（在任何新运行之前提交）
- 用户选择试两项：加大检索深度、在真实档位开启 Critic（不试受控生成）。
- 变体与规则写在 `evaluation/chap12_tune_decide.py` 的文档字符串中：base（top_k 8 / 上下文 2400）、k12（12 / 3600）、k16（16 / 4800）、critic（8 / 2400 + Critic）；只在调参集（explain + explain_and_data 150 题，Multi-Agent，1 次）上比较。深度：取 k12、k16 中正确完成率较高者，须比 base 高 ≥ 0.03、失败率不升、平均延迟 ≤ 1.5 倍才采用；Critic：组合题正确完成率 ≥ base + 0.02 且产品一致率不降才采用。结果写入 `tune/real_config.json`，`factory.apply_tuned` 只在真实档位读取它（环境变量优先；p1_single 基线不受影响）。
- **没有新的确认集可用**：TechQA training 共 600 题，已全部用于评测集、调参集、confirm、confirm2（试建 confirm3 时 `select_questions` 报 “sample larger than source split”）；dev 属于仓库评测协议的 held-out 分区，不能使用。因此改进后的配置只在评测集上报告（Single 与 Multi，1 次重复，与 `ollama_run1` 同一批 90 题），**没有独立确认**，报告中会如实标注。confirm2 不再运行。
- 改动：`critic.critic_enabled(default)`；`Supervisor(critic=...)`；`factory.tuned_config/apply_tuned`、`build_rag_agent(tuned=...)`；`chap12_eval` 中 p1_single 使用 `tuned=False`；`chap12_report.py` 行宽修正。新增 `tests/chap12/test_tuned.py`（5 个用例）。
- 命令：`pytest tests/chap12 -q` → `142 passed`；ruff 通过；mypy（chap12 文件）无错误。

### 第二轮运行记录（Windows，用户双击 `.chap12_run/run_improve.cmd` 两次）
- 第 1 次（14:52–16:59）：4 个调参变体全部完成（各 150 条），但脚本中 `$name` 与 Step 函数参数同名，PowerShell 动态作用域使结果目录被命名为 “tune_real_tune variant …”，决策步骤找不到文件而中止。数据未受影响；在 VM 中把目录改回 `tune_real_{base,k12,k16,critic}`，并修正脚本变量名。
- 第 2 次（~17:2x–17:59）：变体全部续跑跳过；`chap12_tune_decide` 按事先规则输出 `real_config.json`：深度不采用（k12 0.3400 < base 0.3533 + 0.03），Critic 采用（组合题 0.3600 ≥ 0.3333 + 0.02，产品一致 0.6545 ≥ 0.6481）；提交 `21eeaf5` 并推送；评测集单 Agent + Multi-Agent 各 90 题 1 次（`ollama_run2`），提交 `610c295` 并推送。
- 结果（与 `ollama_run1` 第 1 次重复逐题对比）：Multi-Agent 正确完成 0.511 → 0.511（1 题变对、1 题变错），组合题数据正确 0.867 → 0.967，产品一致 0.667 → 0.619，Replan 4 次；单 Agent 不变。调参集上的提升未在评测集上复现。没有新的确认集。

## 2026-10-18 第三轮：cross-encoder 重排（用户要求“接着试 cross-encoder 重排”）

### 事先登记（在任何运行之前提交）
- 模型：`cross-encoder/ms-marco-MiniLM-L-6-v2`（ce_minilm）与 `BAAI/bge-reranker-base`（ce_bge），本地运行，权重由 `evaluation/chap12_download_ce.py` 下载到 `.rag_data/models/`，manifest 记录 Hugging Face 仓库与实际 commit。VM 与云端环境都无法访问 huggingface.co，下载在用户 Windows 上进行。
- 实现：`agents/chap12/cross_encoder.py`（与其他重排器相同的 `rerank(query, candidates, limit)` 接口，注入现有 RetrievalPipeline，不改 Project 1 代码；每次计 1 次 local 预算）；`tools/sample_retriever.py` 增加 `ce_minilm`/`ce_bge` 选项，阈值必须在调参集标定（缺失则报错）；`factory` 在真实档位读取 `real_config.json` 的 `adopted.reranker`（环境变量 `CHAP12_RERANKER` 优先；p1_single 基线不受影响）。新增 `tests/chap12/test_cross_encoder.py`（4 个用例）。`pytest tests/chap12 -q` → `146 passed`；ruff 通过；mypy（chap12 文件）无错误。
- 规则 1（筛选，`evaluation/chap12_ce_study.py`，调参集，不调用 LLM）：R@8 至少比 nomic 的调参集 R@8（0.661）高 0.03 的 cross-encoder 才进入真实模型比较；同时按原方法标定接受阈值。
- 规则 2（采用，`evaluation/chap12_ce_decide.py`，调参集，真实模型，Multi-Agent 150 题）：与当前配置（nomic、top_k 8、Critic 开，即 `tune_real_critic`）比较，正确完成率至少高 0.03、失败率不升、平均延迟不超过 1.5 倍才采用；都通过时取较高者。
- 只有采用了 cross-encoder 才在评测集上重跑（单 Agent + Multi-Agent，90 题，1 次）。没有新的确认集。
- 运行器：`.chap12_run/run_ce.cmd`（不提交）。

### 第三轮运行记录（Windows，用户双击 `.chap12_run/run_ce.cmd` 一次，2026-10-18 19:11–22:05 PT）
- 环境（`results/chap12/round3_meta.json`）：起始 commit fd3c0c8，Python 3.12.10，Ollama 0.40.6（第二轮为 0.40.5），qwen2.5:7b 与 nomic-embed-text digest 与之前相同。
- 下载：ce_minilm `cross-encoder/ms-marco-MiniLM-L-6-v2` @233902d2…（91,816,407 字节）；ce_bge `BAAI/bge-reranker-base` @2cfc18c9…（1,134,375,513 字节）。
- `python -m evaluation.chap12_ce_study`（19:11–20:25）：ce_minilm R@8 0.696、MRR 0.483、阈值 0.9396；ce_bge R@8 0.732、MRR 0.518、阈值 0.8784；两者都通过筛选（≥ 0.691）。
- 真实模型调参运行（`CHAP12_RERANKER=ce_x`，Critic 开）：ce_minilm 20:25–20:59，ce_bge 20:59–22:04，各 150 条，失败 0。日志中的 “rewrite dropped a protected term” 与 “Invalid structured evidence, attempt=1” 是 Project 1 的校验回退，不计为失败。
- `python -m evaluation.chap12_ce_decide`：正确完成 ce_minilm 0.3733、ce_bge 0.3267、当前配置 0.3667 → `adopted_reranker: nomic`。提交 `4fadace` 并推送（直连失败后去掉代理重试成功）。
- 评测集：未执行（规则：没有采用 cross-encoder 就不重跑）。
- Ollama 0.40.6 上的基线重跑：未执行（原因见 comparison.md 第三轮“混杂因素”）。
- 结果写入 comparison.md（第三轮）与 PR_DESCRIPTION.md。


## 2026-10-18 第四轮：cross-encoder 只负责排序，接受仍用 nomic 阈值（用户要求“只用 cross-encoder 排序、保留 nomic 的接受阈值”，22:23 PT）

### 事先登记（在任何运行之前提交）
- 动机（来自第三轮调参集结果，不来自评测集）：cross-encoder 的 R@8 更高，但按其分数在调参集标定的阈值使 Y 题接受率下降约 7–8 个百分点。本轮把两件事分开：排序（决定哪些文档进入 top_k）用 cross-encoder，接受与否仍用每篇文档的 nomic 重排分数与现有 nomic 阈值（`tune/thresholds.json` 的 `nomic_rerank`，0.6568）。不标定新阈值。
- 实现：`agents/chap12/cross_encoder.py` 新增 `OrderOnlyReranker`（nomic 与 cross-encoder 并发对同一批融合候选打分，按 cross-encoder 排序，`score` 保留 nomic 分数，`rerank_score` 保留 cross-encoder 分数）；`tools/sample_retriever.py` 新增选项 `ce_minilm_order`、`ce_bge_order`（阈值查找按 `nomic`）。不改 Project 1 代码。新增 2 个测试（`test_order_only_uses_cross_encoder_order_and_nomic_scores`、`test_order_only_choice_uses_nomic_threshold`）。`pytest tests/chap12 -q` → `148 passed`；ruff 通过；mypy（新代码）无新增错误。
- 运行（全部在调参集，真实模型，Multi-Agent，explain + explain_and_data 150 题，1 次，top_k 8，Critic 开，同一个 Ollama 版本）：先在当前 Ollama 版本上重跑当前配置 `tune_real_r4_base`（消除第三轮 0.40.5 → 0.40.6 的混杂），再跑 `tune_real_r4_ce_minilm_order`、`tune_real_r4_ce_bge_order`。不再做无 LLM 的筛选：排序与第三轮相同，R@8 已知（0.696 / 0.732）。
- 规则（`evaluation/chap12_order_decide.py`）：与 `tune_real_r4_base` 比，正确完成率至少高 0.03、失败率不升、平均延迟不超过 1.5 倍才采用；都通过时取较高者；否则保留 nomic。预期 bge 可能因延迟不通过（第三轮为 2.19 倍），仍按登记运行。
- 只有采用时才在评测集上运行：当前配置（Multi-Agent）`ollama_run4_base` 与采用配置（单 Agent + Multi-Agent）`ollama_run4`，各 90 题 1 次，同一 Ollama 版本。没有新的确认集。
- 运行器：`.chap12_run/run_order.cmd`（不提交）；开头推送待推提交，并按用户 22:23 的同意用 `gh pr edit 1 --body-file specs/chap12-supervisor/PR_DESCRIPTION.md` 更新 PR #1 描述（云端会话的 GitHub 集成无权修改 PR，返回 HTTP 403，所以由用户机器上的 gh 执行）。

### 第四轮运行记录（Windows，用户双击 `.chap12_run/run_order.cmd` 一次，2026-10-19 09:16–11:34 PT）
- 环境（`results/chap12/round4_meta.json`）：起始 commit e17fba8，Ollama 0.40.6，模型 digest 与之前相同。
- 推送 e17fba8 成功（直连失败后去掉代理重试）。PR #1 描述更新：**未执行**，脚本输出 “gh not installed: PR description not updated”（用户 Windows 上没有 gh；云端会话的 GitHub 集成对 PR 修改返回 HTTP 403）。
- 调参运行各 150 条、失败 0：`tune_real_r4_base` 0.3667（与 `tune_real_critic` 逐题完全相同）、`tune_real_r4_ce_minilm_order` 0.3667、`tune_real_r4_ce_bge_order` 0.3333。
- `python -m evaluation.chap12_order_decide` → `adopted_reranker: nomic`。提交 `b1f6384` 并推送。
- 评测集：未执行（规则：没有采用就不重跑）。
- 结果写入 comparison.md（第四轮，并更正第三轮“混杂因素”一条）与 PR_DESCRIPTION.md。


## 2026-10-19 复盘与第五轮（用户要求“都做”复盘中的 4 项，12:36 PT）

### 复盘
- `specs/chap12-supervisor/retrospective.md`：失分拆分（调参集当前配置）、第 2–4 轮未见效的原因、第五轮计划。

### 第 4 项：评估方法（先做，不调用模型）
- `evaluation/chap12_paired.py`：同一批题的配对比较（变对 / 变错、净胜、精确 McNemar 单侧与双侧 p），并报告可回答题 token F1（全部可回答题，拒答记 0；以及两边都作答的题）。新增 `tests/chap12/test_paired.py`（3 个用例）。
- 运行：`python -m evaluation.chap12_paired --retro`（VM，本地镜像）→ `results/chap12/paired_retro.json`。结果写入 comparison.md“配对比较”一节：第 2–4 轮没有一个变体可区分（双侧 p ≥ 0.31）。只作报告，不改变当时的决定。

### 第 3 项：检索召回写入已知限制
- PR_DESCRIPTION.md 已知限制第 6 条。

### 第 1、2 项：事先登记（在任何运行之前提交）
- 实现：
  - `agents/chap12/verifier.py`（`AnswerVerifier`）：RAG 发布答案后，Supervisor 让同一模型只判断“引用的原文是否回答了问题”（JSON 布尔）；判否则把 RAG 结果改为 no_data（`invalid_evidence`），只能否决、不能新增；模型出错或输出无效时保留答案（fail-open）；调用计入同一请求预算；先于 Critic 运行。开关 `CHAP12_VERIFIER=on/off`，否则读 `real_config.json` 的 `adopted.verifier`，默认关。
  - `supervisor.py` 增加 `_verify`；`factory.py` 在真实档位构建 Verifier，并允许 `adopted.model`（环境变量 `AGENT_MODEL` 优先）；`chap12_eval.py` 记录 `verifier` 判定。
  - 测试：`tests/chap12/test_verifier.py`（7 个用例）、`test_tuned.py` 新增模型用例。`pytest tests/chap12 -q` → `159 passed`；ruff 通过；mypy 对新代码无新增错误（supervisor.py 两条为既有）。
- 运行（调参集，真实模型，Multi-Agent，explain + explain_and_data 150 题，1 次，nomic，top_k 8，Critic 开）：
  - 7b 基线：沿用 `tune_real_r4_base`（0.40.6 上已逐题复现）；若 Ollama 版本不是 0.40.6 则重跑为 `tune_real_r5_base_7b`。
  - `tune_real_r5_verify_7b`（7b + Verifier）。
  - `tune_real_r5_base_14b`、`tune_real_r5_verify_14b`（qwen2.5:14b，Verifier 关 / 开）。若本机没有 qwen2.5:14b 则通过 Ollama `/api/pull` 下载（约 9 GB）；事先登记的速度门槛：预热后一次 20 token 生成超过 60 秒则不跑 14b（记为未执行）。请求截止时间不放宽（150 秒），超时计为失败。
- 规则（`evaluation/chap12_round5_decide.py`，全部用配对比较）：
  - 模型：14b 相对 7b 基线净胜 ≥ 5 题且单侧精确 McNemar p < 0.10、失败率不升、可回答题 token F1 不低于基线 0.05 以上、平均延迟 ≤ 2.5 倍，才采用 14b。
  - Verifier：在采用的模型上，与同模型不开 Verifier 比：不可回答题拒答率至少 +0.25、可回答题接受率下降不超过 0.05、配对变对 ≥ 变错、失败率不升、token F1 不低于 0.05 以上，才采用。
- 只有采用了 14b 或 Verifier 才在评测集运行（单 Agent + Multi-Agent，90 题，1 次）`ollama_run5`，并与 `ollama_run2`（同一设置）做配对比较。没有新的确认集；小于约 0.05 的差异不视为确认。
- 运行器：`.chap12_run/run_round5.cmd`（不提交）。

### 第五轮运行记录（Windows，用户双击 `.chap12_run/run_round5.cmd` 一次，2026-10-19 12:47–17:11 PT）
- 环境（`results/chap12/round5_meta.json`）：起始 commit 982892b，Ollama 0.40.6（未变，7b 基线沿用 `tune_real_r4_base`），GPU RTX 3060 Laptop 6144 MiB。
- 推送 982892b：直连失败后去掉代理重试成功。下载 qwen2.5:14b：`success`（12:47–12:51）。
- 14b 速度门槛：预热后 20 token 生成 0.3 秒 → 通过。缺陷：模型回答 “OK” 后提前结束，门槛没有测到真实速度（见 comparison.md 第五轮）。
- 调参运行各 150 条、失败 0：`tune_real_r5_verify_7b`（12:51–13:22）、`tune_real_r5_base_14b`（13:22–15:11）、`tune_real_r5_verify_14b`（15:11–17:11）。
- `python -m evaluation.chap12_round5_decide` → `model_adopted: qwen2.5:7b`，`verifier_adopted: false`（Y 接受率 −0.30、token F1 −0.056 未过门槛；14b 净胜 4、延迟 3.45 倍未过门槛）。提交 `e8f1532` 并推送。
- 评测集：未执行（规则：没有采用就不运行）。
- 写入 comparison.md（第五轮；同时更正第四轮表中基线延迟 11830 → 12598 与 bge 倍数 2.28 → 2.14）、retrospective.md（第五轮结果）、PR_DESCRIPTION.md。


## 2026-10-19 第六轮：分级核验，看完整证据（用户要求“改进核验 Worker”，18:18 PT）

### 事先登记（在任何运行之前提交）
- 动机（第五轮调参集结果，事后分析，只用于决定试什么）：二元核验否决的 34 道可回答题中，22 道原本就引用了错误文档，12 道原本正确；核验只看到短引用句。
- 实现：
  - 契约 chap12-v4：`Citation` 增加可选字段 `excerpt`（Project 1 trace 中该来源的证据段落，即生成答案时模型看到的原文；无则为空）。`rag_worker.py` 填充它。
  - `verifier.py`：分级模式 `grade()`，给模型问题、答案和每个被引文档的证据段落（每篇最多 2500 字符、总计 6000），要求 1–5 分；无效输出或模型出错时保留答案。`verifier_mode()`：`CHAP12_VERIFIER=off|on|graded` 与 `CHAP12_VERIFIER_MIN_SCORE` 优先，否则读 `real_config.json` 的 `adopted.verifier` / `adopted.verifier_min_score`。graded 且没有最低分时只记录分数、不否决。
  - `supervisor.py` / `factory.py` 接入；trace 记录 `score=k` 或 `score=k;rejected`。
  - 测试：`test_verifier.py` 新增 9 个用例，`test_rag_worker.py` 新增 1 个。`pytest tests/chap12 -q` → `168 passed`；ruff 通过；mypy 对新代码无新增错误。
  - `evaluation/chap12_round6.py`（`select` / `decide`）；用合成分数在 VM 本地镜像上试运行过选择与决策逻辑（不是实验结果，未提交任何输出）。
- 运行（调参集，qwen2.5:7b，Multi-Agent，explain + explain_and_data 150 题，1 次，nomic，top_k 8，Critic 开；基线 `tune_real_r4_base`；Ollama 必须仍为 0.40.6，否则停止）：
  1. `tune_real_r6_scores`：分级核验只记录分数，不否决（正确性应与基线一致，作为核对）。
  2. 选择规则：最低分 m ∈ {2,3,4,5}，在第 1 步结果上模拟“分数 < m 则不发布”；可行条件为“原本正确的可回答题丢失 ≤ 3 道”且“配对净胜 ≥ 5 道”；取净胜最大者（并列取较低的 m）。没有可行的 m 则停止，不采用、不做第 3 步。
  3. `tune_real_r6_verify`：以选中的 m 实际运行。采用条件：原本正确的可回答题丢失 ≤ 3、配对净胜 ≥ 5、失败率不升、两边都作答的可回答题 token F1 下降不超过 0.05。
- 与第五轮规则的差别（事先说明）：不再用“可回答题接受率下降 ≤ 0.05”，改为“原本正确的可回答题丢失 ≤ 3 道”；token F1 只比较两边都作答的题（拒答不再记 0 拉低均值）。第五轮的决定不因此改变。
- 只有采用时才在评测集运行 `ollama_run6`（单 Agent + Multi-Agent，90 题，1 次），并与 `ollama_run2` 做配对比较。仅作报告；没有新的确认集；调参集已用到第六轮，小于约 0.05 的差异不能视为确认。
- 运行器：`.chap12_run/run_round6.cmd`（不提交）。

### 第六轮运行记录（Windows，用户双击 `.chap12_run/run_round6.cmd` 一次，2026-10-19 21:46–22:17 PT）
- 环境（`results/chap12/round6_meta.json`）：起始 commit eb7d47f，Ollama 0.40.6（未变，基线有效）。推送 eb7d47f 成功（去掉代理重试）。
- `tune_real_r6_scores`：150 条、失败 0，正确完成 0.3667，与基线逐题一致（150/150）。
- `python -m evaluation.chap12_round6 select` → 最低分 2/3/4/5 的净胜为 +4/+12/+13/−7，丢失原本正确的可回答题 0/8/10/36；没有可行值，`selected_min_score: null`。
- 阈值运行 `tune_real_r6_verify` 与 `decide`：未执行（规则：没有可行最低分则停止）。评测集：未执行。
- 提交 `59870ba` 并推送。结果写入 comparison.md（第六轮）、retrospective.md、PR_DESCRIPTION.md。

## 2026-10-19 仓库与分支改名（用户要求，22:23 PT）
- GitHub 网页（内置浏览器）：仓库 `RAG-Ingestion-Pipeline` → `TechQA-Enterprise-RAG`；分支 `codex/project2-course-completion` → `project2/baseline`（PR #1 的目标自动更新）；`feature/chap12-supervisor-lite` → `feature/supervisor-worker-agent`（GitHub 因此自动关闭 PR #1，#1 无评论或审阅；用户同意改名并开新 PR 替代）。
- 本地：`git remote set-url origin https://github.com/BoiledFishz/TechQA-Enterprise-RAG.git`；`git branch -m` 两个分支并设置上游；`git remote prune origin`。清理了本会话 git 操作留下的锁文件与临时对象（用户授权删除）。
- 代码与文档内部的 `chap12` 名称按用户选择不改。PR_DESCRIPTION.md 标题改为 “Project 2：Supervisor–Worker 多智能体”。


## 2026-10-20 逐层 trace 导出与失分归因（老师要求：“有 trace 导出来吗？核心就是定位问题在哪一层”）
- 之前的 `runs.jsonl` 只有每题的最终状态、检索到的文档和引用，没有逐层 trace。
- 实现（只读记录，不改变排序、过滤或模型调用；未开启时为空操作；不改 Project 1 代码）：
  - `agents/chap12/tracing.py`：按请求的记录器（ContextVar）。
  - `tools/sample_retriever.py`：开启时把 Project 1 检索管线已支持的 `trace` 参数传入，记录稠密、稀疏、RRF 融合、重排、最终各阶段的文档名次和分数，以及交给 Agent 的前 k 篇文档的分数与接受阈值。
  - `agents/chap12/rag_worker.py`：记录改写后的查询、是否回退、证据文档、引用、状态、重试与校验失败。
  - `evaluation/chap12_eval.py --trace`：另写 `traces.jsonl`，含 Supervisor 计划、各 Worker 状态与 trace 事件。
  - `evaluation/chap12_trace_report.py`：按管线顺序找出每道题第一个丢失答案文档的层（L1 召回 / L2 重排 / L3 上下文筛选 / L4 生成与拒答 / L5 Supervisor 与数据），写 `layer_attribution.{json,md}`。只做诊断，不选择任何参数。
  - 测试 `tests/chap12/test_tracing.py`（10 个用例）。`pytest tests/chap12 -q` → `178 passed`；ruff 通过；mypy 新文件无错误。离线档位 8 题试运行通过（`/tmp`，未提交）。
- 运行器 `.chap12_run/run_trace.cmd`（不提交）：当前配置在调参集 150 题与评测集 60 题（explain + explain_and_data）上带 trace 运行；调参集结果先与 `tune_real_r4_base` 做配对核对（应逐题一致）。评测集运行只作诊断报告。
- 运行记录（Windows，用户双击 `.chap12_run/run_trace.cmd`，2026-10-20 约 12:2x–13:17 PT）：推送 6158a2c；`trace_tune` 150 条与 `tune_real_r4_base` 逐题一致（`chap12_paired`：55 → 55，变对 0 / 变错 0）；`trace_sample` 60 条；两份 `layer_attribution`；提交 `ac34283` 并推送。结果写入 comparison.md“逐层归因”，retrospective.md 做了相应更正。


## 2026-10-21 第七轮：严格的可回答性选择 prompt（老师建议“先改一版加强”；prompt 经用户审阅，21:52 PT）

### 事先登记（在任何运行之前提交）
- 动机（trace_tune，诊断）：38 道不可回答题全部带证据进入模型；Project 1 选证据 prompt 判定“够回答”的比例为不可回答 84%、可回答 85%，没有区分度。其拒答指令只是选证据 prompt 的最后一句。
- 实现（不改 Project 1）：`agents/chap12/strict_selector.py` 继承 `LLMSelector`，只替换抽取式选证据的 prompt 与输出格式：
  - 第 1 步写出问题要什么（`asked`）；第 2 步按 R1–R6 逐篇拒绝（不同产品/组件、不同错误、版本或平台受限、不同操作、只是话题相同或复述症状、修复不完整），写入 `rejected`；第 3 步只有通过全部规则且含所需内容才 `sufficient=true`，不确定时拒绝。字段顺序为先理由后结论；理由写入 trace。
  - 冲突复核、引用校验、答案渲染沿用 Project 1。`ollama_tokens.py` 为该 KIND 设输出上限 700 token（其余不变）。
  - 开关：`CHAP12_SELECTOR=strict|project1`，否则读 `adopted.selector`，默认 project1；p1_single 基线不受影响。
  - 测试 `tests/chap12/test_strict_selector.py`（7 个用例）。`pytest tests/chap12 -q` → `185 passed`；ruff 通过；mypy 新文件只有与既有 pydantic 文件相同类别的提示。
- 阈值门的事先模拟（老师的后备方案，用现有 trace_tune，不跑模型）：只用第一名重排分硬卡，T = 0.60–0.80 中最好为 0.62–0.64，净胜 +4，丢失原本正确的可回答题 2–3 道，未达到“净胜 ≥ 5”。
- 运行：`tune_real_r7_strict`（调参集，qwen2.5:7b，Multi-Agent，explain + explain_and_data 150 题，1 次，nomic，top_k 8，Critic 开，无核验，trace 开），基线 `tune_real_r4_base`；Ollama 必须仍为 0.40.6。
- 规则（`evaluation/chap12_round7.py`）：原本正确的可回答题丢失 ≤ 3、配对净胜 ≥ 5、失败率不升、两边都作答的可回答题 token F1 下降 ≤ 0.05，才采用。另在该运行的 trace 上模拟“阈值门 + 严格 prompt”（T = 0.60–0.80），只报告，满足同样两条的 T 作为下一次单独登记运行的候选，不据此采用。
- 只有采用时才运行评测集 `ollama_run7`（单 Agent + Multi-Agent，90 题，trace），与 `ollama_run2` 配对比较；没有新的确认集。
- 若仍不通过：按老师建议，下一步登记“阈值门 + LLM”或“两个 LLM”方案。
- 运行器：`.chap12_run/run_round7.cmd`（不提交）。
- **登记修订（2026-10-22，仍在任何运行之前）**：上面的登记已提交为 508757a（用户当时中断了这一步，但提交已完成，未推送）。随后用户提供了一份参考的 “answerability judge” 模板，prompt 合并后改为：角色为最终可回答性判断者；明确“检索分高或关键词重合不算证据”“不用背景知识补缺、不推断原因、兼容性、日期、步骤或配置值”；新增 `unsupported_aspects`；结论改为 ANSWER / CLARIFY / ABSTAIN 三选一（CLARIFY 与 ABSTAIN 都不发布答案，澄清问题记入 trace；ANSWER 且有未支持部分时标为部分回答）。答案仍逐字取自所选证据，只改拒答这一步；先理由后结论的字段顺序保留。采用规则、阈值门模拟、评测集条件均不变。测试改为 9 个用例，`pytest tests/chap12 -q` → `188 passed`；ruff 通过。
- **登记修订 2（2026-10-22 17:14 后，仍在任何第七轮运行之前）**：运行器探测到 Ollama 已自动升级为 0.40.7，按登记停止（日志 `run_round7.log`，只推送了 c4c429a，没有运行任何任务）。修订：版本不是 0.40.6 时，先在当前版本上以同一配置（Project 1 选证据器，trace 开）重跑基线 `tune_real_r7_base`，并与 `tune_real_r4_base` 做配对核对（报告是否逐题一致）；第七轮的比较改为以 `tune_real_r7_base` 为基线。采用规则与阈值门模拟不变。若采用，评测集仍与 `ollama_run2`（0.40.5）配对比较，并注明版本差异。

### 第七轮运行记录（Windows，用户双击 `.chap12_run/run_round7.cmd`，2026-10-22 17:21–18:47 PT）
- 第一次双击（17:14）：Ollama 已自动升级为 0.40.7，按登记停止，未运行任务；修订见上（e51b236）。
- 第二次：推送 e51b236；`tune_real_r7_base`（0.40.7，150 条，失败 0）正确 51，与 `tune_real_r4_base` 配对：变对 3 / 变错 7（不再逐题一致）；`tune_real_r7_strict`（150 条，失败 0，无校验失败）正确 47；`chap12_round7` → 不采用（丢失 38、净 −4），阈值门模拟均不可行；提交 `921cf43` 并推送。评测集未运行。结果写入 comparison.md 第七轮。


## 2026-10-22 重排前后对比材料（老师建议：抽 10 组前 5 条，用 prompt 交给 ChatGPT 对比）
- `evaluation/chap12_rerank_packets.py`：从 `trace_tune` 随机抽 10 道可回答题（种子 20261022，条件：融合前 5 与重排前 5 的文档集合不同），用记录的检索查询离线重建融合候选（BM25 + 样本 MiniLM 向量，不调用模型；重建顺序须与 trace 一致，否则报错），每篇取融合中最高的分块（最多 1200 字符）。输出 `evaluation/results/chap12/rerank_packets/packets.md`（每组 A = 重排前、B = 重排后，套用用户提供的判断模板，可直接粘贴）与 `answer_key.md`（答案文档在 A/B 中的位置与标准答案节选）。
- 运行（VM 本地镜像）：10 组都与 trace 一致。答案文档位置（A → B）：第 1 组 3 → 1；第 2 组 4 → 不在前 5；第 7 组 3 → 5；第 4、8 组两边都不在前 5；其余 5 组两边相同。ChatGPT 对比由用户手动进行（**未执行**）。

## 2026-10-22 第八轮：先选证据、再单独判断（两次 LLM 调用；老师建议“用两个 LLM 先试一下”，用户选择）

### 事先登记（在任何运行之前提交）
- 动机（第七轮调参集，诊断）：把 6 条规则放进一次调用、面对全部 8 篇证据并“拿不准就拒”，7B 模型几乎全拒（可回答题接受率 0.13），答案文档本身被 R2/R5/R4/R6 拒绝。
- 实现（不改 Project 1）：`agents/chap12/judged_selector.py` 继承 `LLMSelector`。第 1 次调用为 Project 1 原选证据 prompt 与冲突复核（不变）；若选出了证据，第 2 次调用（KIND: ANSWER_JUDGE）只看被选中的 1–2 篇，写出用户需要什么（不超过 30 词、不照抄），按 4 条规则拒绝：J1 不同产品或组件、J2 不同错误码/消息/漏洞、J3 用户指定的版本或平台被明确排除、J4 只是话题相同而不含所需内容；明确写出“用户没问的细节缺失不算拒绝理由”，去掉“拿不准就拒”。只能否决，不能新增证据或改答案；结论按列出的拒绝计算（全部被拒才拒答）。`CHAP12_SELECTOR=judged`。输出上限 300 token。测试 `tests/chap12/test_judged_selector.py`（7 个用例）。`pytest tests/chap12 -q` → `195 passed`；ruff 通过。
- 运行：`tune_real_r8_judged`（调参集，qwen2.5:7b，Multi-Agent，explain + explain_and_data 150 题，1 次，nomic，top_k 8，Critic 开，trace 开）；基线为同版本的 Project 1 选证据器：Ollama 仍为 0.40.7 时用 `tune_real_r7_base`，否则先重跑为 `tune_real_r8_base` 并与 r7_base 配对核对。
- 规则（`evaluation/chap12_round8.py`）：原本正确的可回答题丢失 ≤ 3、配对净胜 ≥ 5、失败率不升、两边都作答的可回答题 token F1 下降 ≤ 0.05，才采用；同时在该运行 trace 上模拟阈值门（T = 0.60–0.80），只报告。采用后才运行评测集 `ollama_run8`，与 `ollama_run2` 配对比较（版本不同，注明）。
- 运行器：`.chap12_run/run_round8.cmd`（不提交）。

### 第八轮运行记录（Windows，用户双击 `.chap12_run/run_round8.cmd`，2026-10-22 约 21:2x–22:42 PT）
- Ollama 0.40.8（又自动升级）：按登记重跑基线 `tune_real_r8_base`（150 条，失败 0），与 `tune_real_r7_base` 逐题一致（51 → 51）。
- `tune_real_r8_judged`（150 条，失败 0）正确 55；`chap12_round8` → 不采用（丢失 22、净 +4），阈值门模拟均不可行；提交 `922675c` 并推送（该提交说明误写为 “Round 7”，见 comparison.md 第八轮更正）。评测集未运行。


## 2026-10-23 第九轮：7B 选证据 + 14B 单独判断（用户选择，11:52 PT）

### 事先登记（在任何运行之前提交）
- 动机（第八轮调参集，诊断）：判断方向有效（不可回答题被作答 35 → 8），但 7B 判断否决了 22 道原本正确的回答，常把同一产品族的 IBM 文档判为“不同产品”（J1 10 次）。ChatGPT 10 组对比也显示强模型的判断更准。
- 实现：`JudgedSelector` 增加 `judge_model`；`CHAP12_JUDGE_MODEL`（或 `adopted.judge_model`）只让判断这一次调用使用另一个 Ollama 模型，选证据仍用 qwen2.5:7b。判断 prompt 与 J1–J4 规则与第八轮完全相同，只换模型。判断调用计入同一请求预算。新增 2 个测试，`pytest tests/chap12 -q` → `197 passed`；ruff 通过。
- 运行：`tune_real_r9_judged14`（调参集 150 题，Multi-Agent，nomic，top_k 8，Critic 开，trace 开）；基线为同版本的 Project 1 选证据器：Ollama 仍为 0.40.8 时用 `tune_real_r8_base`，否则先重跑为 `tune_real_r9_base` 并核对。6 GB 显存放不下 7B 与 14B 同时常驻，模型切换会增加延迟；延迟只报告，不作为采用条件。
- 规则（`evaluation/chap12_round9.py`）：与第八轮相同（原本正确的可回答题丢失 ≤ 3、配对净胜 ≥ 5、失败率不升、两边都作答的 token F1 下降 ≤ 0.05）；另报告与 7B 判断（`tune_real_r8_judged`）的配对比较与阈值门模拟。采用后才运行评测集 `ollama_run9`。
- 运行器：`.chap12_run/run_round9.cmd`（不提交）。

### 第九轮运行记录（Windows，用户双击 `.chap12_run/run_round9.cmd`，2026-10-23 11:55–15:28 PT）
- Ollama 0.40.9（又自动升级）：重跑基线 `tune_real_r9_base`（150 条，失败 0），与 `tune_real_r8_base` 逐题一致。
- `tune_real_r9_judged14`（150 条，失败 0）正确 66；`chap12_round9` → **采用**（丢失 2、净 +15、p = 0.0004）；提交 `6070c49` 并推送。
- 评测集 `ollama_run9`（单 Agent + Multi-Agent，90 题，trace）：Multi-Agent 0.567，与 `ollama_run2` 配对变对 5 / 变错 0；提交 `53fc98e` 并推送。
- 结果写入 comparison.md 第九轮、retrospective.md、PR_DESCRIPTION.md。


## 2026-10-24 召回与重排的离线分析（用户要求“先离线分析，不跑模型”）
- `evaluation/chap12_recall_rerank_study.py`（诊断，不选参数）：基于 `tune_real_r9_base` 的 trace（当前配置，Ollama 0.40.9），离线重建融合候选（BM25 + 样本 MiniLM 向量），并用你电脑上的 nomic 向量缓存（`.rag_data/techqa_rerank_cache.sqlite`，只读）重算 Project 1 重排分数。重建的融合与重排顺序与 trace 完全一致（0 处不一致，0 个向量缺失）。结果：`evaluation/results/chap12/recall_rerank_study.json`。
- 召回（112 道可回答题，答案文档在候选中的题数）：改写查询 @30 = 96（当前）；@50 = 101；原始问题 @30 = 96；改写 + 原始合并 @30 / @40 / @50 = 96 / 98 / 102。用原始问题补检索几乎没有帮助；放宽到 50 篇能多找回 5 道。
- 重排：
  - 重排前 8 篇含答案文档 74 题；并上融合顺序前 2 / 3 / 4 篇：75 / 75 / 78（平均多 0.3 / 0.6 / 1.0 篇）。
  - 被挤出前 8 的 22 题，按三部分拆开（第 8 名减答案文档，平均）：语义 −0.022（答案文档的语义分反而更高）、词覆盖 +0.107、BM25 名次分 +0.237；乘权重后 BM25 名次分的差距最大。其中 13 题的答案文档**只被稠密检索找到、不在 BM25 列表里**，BM25 名次按 1000 计，名次分约 0.005。
  - 同一批候选换排序方式（答案文档进前 8 的题数）：当前 74；BM25 名次分改为按融合名次计算 82；权重 0.7/0.3/0 为 76；0.6/0.3/0.1 为 76。候选放宽到 50 篇的组合无法离线计算（第 31–50 篇在真实运行中从未计算过 nomic 向量，111 题缺向量）。
- 运行（VM 本地镜像）：`python -m evaluation.chap12_recall_rerank_study --cache …`，约 2 分钟。

## 2026-10-24 第十轮：重排名次分改用融合名次（候选 30 / 50 两个变体，用户选择一起跑，08:35 PT）

### 事先登记（在任何运行之前提交）
- 动机（离线分析 `recall_rerank_study.json`，诊断）：被挤出前 8 的 22 道答案文档中 13 道只被稠密检索找到，BM25 名次按 1000 计，名次分约 0.005；15 道的语义分高于第 8 名。同一批候选改用融合名次计算名次分，答案文档进前 8 由 74 增至 82（/112）；候选 50 篇的组合无法离线计算。
- 实现（不改 Project 1）：`agents/chap12/fused_prior.py` 的 `FusedPriorReranker` 继承 `CountingReranker`，把每个候选在融合列表中的位置作为名次交给 Project 1 重排器；语义分、词覆盖、权重、缓存与计量不变。`SampleRetrieverTool` 增加 `rerank_prior`（bm25 / fused）与 `candidate_k`（默认 30），环境变量 `CHAP12_RERANK_PRIOR`、`CHAP12_CANDIDATE_K` 优先；`factory` 在真实档位读取 `adopted.rerank_prior` / `adopted.candidate_k`。接受阈值不变。测试 `tests/chap12/test_fused_prior.py`（2 个用例）。`pytest tests/chap12 -q` → `199 passed`；ruff 通过。
- 运行（调参集 150 题，当前采用配置：nomic、top_k 8、Critic 开、7B 选证据 + 14B 判断，trace 开）：`tune_real_r10_fused30`、`tune_real_r10_fused50`；基线 `tune_real_r9_judged14`（Ollama 0.40.9），版本变化时先重跑为 `tune_real_r10_base` 并核对。
- 规则（`evaluation/chap12_round10.py`）：每个变体相对基线须满足原本正确的可回答题丢失 ≤ 3、配对净胜 ≥ 5、失败率不升、两边都作答的 token F1 下降 ≤ 0.05 才算合格；合格者取净胜较大者（并列取候选 30）。延迟只报告。采用后才运行评测集 `ollama_run10`，与 `ollama_run9` 配对比较。
- 运行器：`.chap12_run/run_round10.cmd`（不提交）。

### 第十轮运行记录（Windows，用户双击 `.chap12_run/run_round10.cmd`，2026-10-24 09:15–12:55 PT）
- Ollama 0.40.9（未变，不重跑基线）。`tune_real_r10_fused30`（150 条，3 条超时）正确 63；`tune_real_r10_fused50`（150 条，失败 0）正确 68。`chap12_round10` → 两者都不合格，不采用；提交 `b9ee589` 并推送。评测集未运行。结果写入 comparison.md 第十轮。


## 2026-10-24 第十一轮：名次分取 BM25 与融合两者中较高者（用户要求“在老师建议之前再改一轮”，15:03 PT）

### 离线比较（诊断，不调用模型）
- `evaluation/chap12_prior_study.py`：在 `tune_real_r9_base` 的同一批重建候选上（候选 30 / 50；第十轮运行后候选 31–50 的 nomic 向量已在缓存中），比较四种名次分下答案文档的名次。离线 bm25@30 与真实运行的 R@1 / R@8（0.473 / 0.661）完全一致。结果 `evaluation/results/chap12/prior_study.json`：

| 名次分（候选 30） | R@1 | R@3 | R@5 | R@8 |
| --- | --- | --- | --- | --- |
| BM25 名次（当前） | 0.473 | 0.589 | 0.616 | 0.661 |
| 融合名次（第十轮） | 0.393 | 0.545 | 0.643 | 0.732 |
| 两者取高（max） | 0.482 | 0.607 | 0.634 | 0.696 |
| BM25 缺失时用融合名次 | 0.464 | 0.598 | 0.634 | 0.696 |

  候选 50 时各变体均不优于候选 30（max@50：0.473 / 0.580 / 0.625 / 0.696）。

### 事先登记（在任何运行之前提交）
- 选择：max 名次分、候选 30——在每个截断位置都不低于当前；第十轮的教训是 R@1 下降和答案文档排在 5–8 名会被上下文挤掉，max 不降低 R@1。
- 实现：`MaxPriorReranker`（`agents/chap12/fused_prior.py`）把名次设为 min(融合位置, BM25 名次)，即两种名次分取高；`CHAP12_RERANK_PRIOR=max`。新增 1 个测试，`pytest tests/chap12 -q` → `200 passed`；ruff 通过。
- 运行：`tune_real_r11_max30`（调参集 150 题，当前采用配置，trace 开）；基线 `tune_real_r9_judged14`（Ollama 0.40.9），版本变化时先重跑为 `tune_real_r11_base`。
- 规则（`evaluation/chap12_round11.py`）：丢失 ≤ 3、净胜 ≥ 5、失败率不升、两边都作答的 token F1 下降 ≤ 0.05 才采用。采用后才运行评测集 `ollama_run11`，与 `ollama_run9` 配对比较。
- 运行器：`.chap12_run/run_round11.cmd`（不提交）。

### 第十一轮运行记录（Windows，用户双击 `.chap12_run/run_round11.cmd`，2026-10-24 15:49–17:30 PT）
- Ollama 0.40.9（未变）。`tune_real_r11_max30`（150 条，失败 0）正确 69；`chap12_round11` → 不采用（净 +3 < 5，丢失 3）；提交 `c426b54` 并推送。评测集未运行。结果写入 comparison.md 第十一轮。


## 2026-10-24 第十二轮：选证据也用 14B（两个变体，用户要求“继续改进”，22:36 PT）

### 事先登记（在任何运行之前提交）
- 动机（第十一轮 trace，诊断）：答案文档已在模型证据中却失分的题里，7B 选证据拒答 7 道（答案文档常在证据第 1 位）、14B 判断否决 7 道、引用了别的文档 5 道；不可回答题被作答 19 道（判断全部放行）。ChatGPT 10 组对比与第九轮都显示强模型在生成/判断层更准。
- 实现：`factory` 增加 `CHAP12_SELECTOR_MODEL`（或 `adopted.selector_model`），只让选证据调用（Project 1 选证据 prompt 与其冲突复核）使用另一个模型；查询改写仍用 7B；判断仍用 14B。新增 1 个测试，`pytest tests/chap12 -q` → `201 passed`；ruff 通过。
- 运行（调参集 150 题，trace 开）：`tune_real_r12_s14`（14B 选证据，BM25 名次分）、`tune_real_r12_s14max`（14B 选证据 + 第十一轮的 max 名次分）；基线 `tune_real_r9_judged14`（Ollama 0.40.9），版本变化时先重跑为 `tune_real_r12_base`。
- 规则（`evaluation/chap12_round12.py`）：与前几轮相同（丢失 ≤ 3、净胜 ≥ 5、失败率不升、token F1 下降 ≤ 0.05）；两者都合格时取净胜较大者，并列取 s14。延迟只报告。采用后才运行评测集 `ollama_run12`，与 `ollama_run9` 配对比较。
- 运行器：`.chap12_run/run_round12.cmd`（不提交）。
- 第一次运行（2026-10-25 08:29–10:24 PT）**作废**：启动时 Ollama 未运行（探测“无法连接到远程服务器”），运行器把空版本号当作“版本变化”，开始重跑基线；Ollama 随后可用，150 条中 2 条为 `dependency_unavailable`，最后写汇总时因运行元数据为空而报错退出。两个变体都没有运行。该基线目录不提交、不使用，已移到 `.chap12_run/aborted/tune_real_r12_base_ollama_down_20261025/`（不在 git 中）。运行器改为：Ollama 不可达时直接停止并提示启动 Ollama。规则与变体不变。
- 第二次运行（2026-10-25 11:58 PT）在第一个变体开始前失败，没有运行任何任务：运行器循环变量 `$name` 与 Step 函数参数同名（与第二轮相同的 PowerShell 作用域问题），输出目录被拼成了 Step 标题。改名为 `$variant` 后重跑。推送了 d433c1a。
- 第三次运行（2026-10-25 12:59–18:08 PT，Ollama 0.40.9）：`tune_real_r12_s14`（150 条，失败 0）正确 70；`tune_real_r12_s14max`（150 条，失败 0）正确 74；`chap12_round12` → 两者都不合格（s14：净 +4、丢失 4；s14max：净 +8、丢失 5），不采用；提交 `1ecb597` 并推送。评测集未运行。结果写入 comparison.md 第十二轮。

## 2026-10-25 外部 AI 审阅（用户提供）与更正
- 用户把 `status_brief.md` 交给另一个 AI 审阅，意见原文由用户提供（不在仓库中）。逐条核对后写入 comparison.md“外部 AI 审阅与更正”：p 值标注为单侧并给出双侧；**更正第二轮 Ollama 版本为 0.40.6**（此前多处误写为 0.40.5，见 `run_improve.log` 14:52 探测与 `ollama_run2/summary.json`），连带更正第三轮“版本混杂”、第四轮“跨版本复现”的表述；第十轮 L3 原因改为“未确认”；补充样本索引范围、阈值标定来源、confirm2 成绩所属配置、架构收益含义与全体 Y 的 F1 下降。历史记录（本文件前文）保留原样。
- 决定：停止调参，保留第九轮配置，s14max 不采用；进入收尾与人工审阅。


## 2026-10-26 E1：召回结果与目标文档的差异分析（用户同意实验计划，11:00 PT）
- `evaluation/chap12_gap_analysis.py`（诊断，不调用模型）：当前配置调参集 trace（`tune_real_r9_judged14`），答案文档不在重排前 8 的 38 道可回答题（L1 召回 16、L2 重排 22）+ 15 道答案文档排第一的对照题；逐题列出问题、改写后查询、答案文档与重排前 3 篇（标题、产品、开头）及各阶段名次，并按简单规则打标签。运行：VM 上直接读你电脑的样本索引（只读），几秒钟。输出 `evaluation/results/chap12/e1_gap_analysis/{cases.json,cases.md,summary.md}`。
- 结果与人工初读见 `summary.md`：A 类（重排第 1 名看起来也能回答）9 道、B 类（答案在跨产品文档里）9 道、C 类（答案是泛泛文档）6 道、D 类（稠密检索已排在前 5、被 BM25 名次分压下去）8 道（可重叠）。人工初读由 Claude 完成，需人工确认。

## 2026-10-26 E2：换 embedding / 切块能否提高召回（用户：“下一步做 E2”，11:14 PT）

### 事先登记（在正式运行之前提交）
- 目的（诊断，不调用 LLM，只用调参集）：E1 显示 16 道可回答题的答案文档在召回阶段就丢了，85% 覆盖要取到前 20–30。E2 回答：换 embedding 模型或切块大小，答案文档能否进得更靠前？
- 脚本 `evaluation/chap12_e2_recall.py`（不改 Project 1，只 import 它的分词、MiniLM 编码器和切块规则）：
  - 题目：调参集 112 道可回答题；查询用当前配置 trace（`tune_real_r9_judged14`）里的改写后查询，另报原问题。
  - 文档级 recall@1/3/5/8/10/20/30/50/100（唯一标准文档），覆盖 85% / 90% 需要的 k，E1 人工类别 A–D 的命中数。
  - embedding：MiniLM（当前，c1200 直接用 Project 1 已存向量）、bge-base-en-v1.5、e5-base-v2、nomic-embed-text（Ollama；较慢，只跑 c1200 与 head）。bge/e5 超过 512 token 的文本按窗口平均，不截断。
  - 切块：c600 / c1200（当前，1200 字符、重叠 160）/ c2400 / head（每篇一个块：标题 + 正文前 1000 字符）。文档得分 = 最佳块的余弦。
  - BM25：Project 1 的查询构造，标题:正文权重 1:1、3:1（当前）、6:1。
  - hybrid_proxy：该稠密排名与 BM25(3:1) 的 RRF(k=60)，是线上融合的近似（线上融合的 R@k 见下方 VM 冒烟的对照）。
  - 新向量缓存在 `.rag_data/e2/`，模型下载到 `.rag_data/models/e2_*`（记录解析到的 Hugging Face commit），都不碰 Project 1 的文件。
- **使用规则（事先登记）**：E2 只做诊断，不直接改配置。某个配置成为 E6 端到端候选的条件：改写后查询、hybrid_proxy 下 R@30 ≥ 当前（MiniLM/c1200+bm25）+ 5 题，且 R@8 不低于当前；多个满足时取 R@30 最高者，并列取 R@8 高者，再并列取更便宜者（MiniLM < bge = e5 < nomic）。没有配置满足就记“换 embedding / 切块不是主要瓶颈”，把精力转到 B/C 类（查询扩展、产品关系）。原问题查询和纯稠密结果只报告。
- 测试：`tests/chap12/test_e2_recall.py`（4 个：c1200 切块与 Project 1 `legacy_chunks` 完全一致、head 切块、按最佳块排文档、RRF 与 k85）。VM 上 `pytest tests/chap12 -q` → `205 passed`（在 VM 本地副本里跑：挂载文件夹当前没有删除权限，SQLite 无法删除日志文件，测试的临时库会报 disk I/O error；代码无关）；ruff 通过。
- VM 冒烟（CPU，只跑 BM25 与 MiniLM/c1200 已存向量，输出到 VM 临时目录、不提交）：BM25 3:1 与 Project 1 `TechQAIndex.search` 前 100 完全一致 112/112；MiniLM/c1200 稠密排序与 r9 trace 的 dense 阶段完全一致 112/112。改写后查询：MiniLM/c1200 R@8 0.598、R@30 0.786；hybrid_proxy R@1/5/8/10/20/30 = 0.339/0.598/0.688/0.723/0.848/0.857，k85 = 23；trace 里线上融合为 0.375/0.598/0.723/0.768/0.848/—，即代理在 @1/@8/@10 略低、@5/@20 相同。正式数字以电脑上的运行为准。
- 运行器：`.chap12_run/run_e2.cmd`（不提交）：探测 GPU 与 Ollama → 推送待推提交 → 下载 bge/e5 → 运行 → 提交 `evaluation/results/chap12/e2_recall/` 并推送。Ollama 不可达时 nomic 记为“未执行”，其余照跑。

### E2 运行记录（Windows，用户双击 `.chap12_run/run_e2.cmd`，2026-10-26 12:54–13:57 PT）
- 探测：RTX 3060 Laptop GPU（cuda），Ollama 0.40.9。下载 bge-base-en-v1.5、e5-base-v2（解析到的 commit 记在 `.rag_data/models/e2_*/e2_manifest.json`，不在 git 中）。16 个稠密配置全部完成，无“未执行”项；nomic/c1200 用时 2421 秒，其余每个 ≤ 96 秒。结果提交 `b49a966` 并推送。
- 检查：BM25 3:1 与 Project 1 一致 112/112。MiniLM/c1200 稠密排序与 r9 trace 完全一致 **91/112**（VM 上 CPU 冒烟为 112/112）：电脑上查询用 GPU 半精度编码，相近分数的文档次序有差别；该配置的 R@k 与 VM 冒烟逐项相同。
- 按事先登记的规则（改写后查询、hybrid_proxy；当前 R@30 0.857 = 96/112、R@8 0.688）：需要 R@30 ≥ 101/112 且 R@8 ≥ 0.688。最好的是 MiniLM/c600+bm25（R@30 0.893 = 100/112，+4；R@8 0.705），bge/c600+bm25、e5/head+bm25 为 0.884（+3）。**没有配置满足 → 结论：换 embedding / 切块不是主要瓶颈**，不进入 E6。
- 描述（不用于选择）：更强的 embedding 单独看时 R@1 从 0.32 升到 0.43–0.47、R@8 从 0.60 升到 0.65–0.69，但与 BM25 融合后差距基本消失；小块（c600）略好，大块（c2400）与“标题+开头”对 MiniLM 更差；覆盖 85% 需要的 k 最好为 21（当前 23）。E1 类别：B 类前 30 命中在各配置都只有 3–6/9；D 类稠密单独看 5–8/8 进前 8，融合后只剩 0–2/8，说明 D 类是融合与重排的问题，与 embedding 无关。

## 2026-10-26 E3：同一批候选，哪种重排排得最好（用户：“做 E3”，15:49 PT）

### 事先登记（在运行之前提交）
- 目的（诊断，不调用 LLM，只用调参集）：E1/E2 显示 D 类（稠密检索已排在前 5）在融合后被 BM25 名次分压下去，召回换模型提升有限。E3 固定候选，只比较重排。
- 脚本 `evaluation/chap12_e3_rerank.py`（不改 Project 1，不改线上代码）：调参集 112 道可回答题；用当前配置 trace（`tune_real_r9_judged14`）的改写后查询离线重建线上融合候选（30 块，检查与 trace 一致），对同一批候选用以下方式重排，报告答案文档的 R@1/3/5/8（题数）、MRR、候选上限、E1 A–D 类在前 5/前 8 的命中：
  - 语义分：nomic（只读重排缓存，缺向量即报错；当前顺序须复现 trace）、bge-base / e5-base 余弦（E2 下载的模型）、ce_minilm / ce_bge 交叉编码器概率（第 3–4 轮的本地模型）。
  - 变体：`fusion`（不重排）；`<语义>_only`；`<语义>+bm25`（Project 1 公式 0.5 语义 + 0.3 词覆盖 + 0.2 BM25 名次分，nomic+bm25 即当前）；`<语义>+max`（名次分取 BM25 名次与融合名次中较好者，第 11 轮）。共 16 个，权重固定不调。
- **使用规则（事先登记）**：某变体成为 E6 端到端候选的条件：R@5 ≥ 当前 + 5 题，且 R@1 不低于当前（第十轮教训：排在 5–8 名的文档常被上下文挤掉，所以看 R@5 而非 R@8）。多个满足时取 R@5 最高，并列取 R@1 高，再并列取更便宜（fusion < nomic < bge = e5 = ce_minilm < ce_bge）。没有满足就记“重排换法收益不足”。只是离线名次；是否真正采用仍要 E6 的端到端事先登记规则决定。
- 测试：`tests/chap12/test_e3_rerank.py`（3 个）。VM 本地副本 `pytest tests/chap12 -q` → `208 passed`；ruff 通过。
- 运行：在 VM 上直接读你电脑的数据（只读：样本索引、稠密向量、nomic 重排缓存、本地模型），CPU；输出 `evaluation/results/chap12/e3_rerank/{summary.json,summary.md,per_task.jsonl,scores.json}`。
- 运行地点更改（规则与变体不变）：VM 上第一次后台运行在打分前被系统结束（无报错输出）；分段前台试跑 2 道题，每题约 80 秒（2 核 CPU、通过挂载读取 770 MB 缓存），全部要约 2.5 小时，所以改为在你电脑上运行（GPU，本地磁盘）。脚本增加：每完成一题追加写入 `scores.partial.jsonl`，中断后可续跑；`--max-seconds`；`--device auto`。VM 上那 2 道题的输出只在 VM 临时目录，不使用。`pytest tests/chap12 -q` → `208 passed`；ruff 通过。
- 运行器：`.chap12_run/run_e3.cmd`（不提交）：探测 → 推送待推提交 → 运行（不需要 Ollama）→ 提交 `evaluation/results/chap12/e3_rerank/` 并推送。

### E3 运行记录（Windows，用户双击 `.chap12_run/run_e3.cmd`，2026-10-26 16:09–16:43 PT）
- GPU（cuda）。5 个语义分全部完成，无“未执行”项。检查：融合候选与 trace 一致 112/112，当前重排复现 trace 112/112；候选中有答案文档 96/112（上限）。结果提交 `b06f1ff` 并推送。
- 按事先登记规则（当前 nomic+bm25：R@1 53、R@5 69；需要 R@5 ≥ 74 且 R@1 ≥ 53）：只有 **e5_only**（R@1 54、R@5 76、R@8 84）满足 → 成为 E6 候选。ce_bge+max R@5 77 最高，但 R@1 52 < 53，不满足。
- 补充（事后计算，不改变上面的判定）：与当前逐题配对（单侧精确符号检验）：e5_only 在 R@5 赢 16 输 9（p = 0.115），R@8 赢 16 输 6（p = 0.026），R@1 赢 14 输 13（第 1 名变动很大）；ce_bge+max 在 R@5 赢 13 输 5（p = 0.048），R@8 赢 13 输 2（p = 0.004）。即 e5_only 的 R@5 优势在 112 题上不显著。
- 描述：五种语义分里，加 BM25 名次分的公式（`+bm25`）R@8 都是同模型最低或接近最低（nomic 74、bge 73、e5 73，单用分别为 79、79、84），说明 0.2 的 BM25 名次分在这批候选上一贯在拖后腿；改为 max 名次分能部分恢复。E1 的 A–D 类是按“当前配置未进前 8”选出来的，当前在这些类上必然为 0，各变体在这些类上的命中有选择偏差，只作参考。
- 注意（为 E6 记录，未执行）：线上接受门槛按 nomic 公式分数标定；e5_only 的分数尺度不同，E6 需要事先决定门槛做法（在调参集上重新标定，或像第 4 轮那样用 e5 排序、nomic 分数接受）。第 4 轮交叉编码器“只换排序”端到端没有被采用，离线名次提升不一定转化为答对。

## 2026-10-26 E4：答案文档检索到之后在哪一步丢失（用户：“先做 E4”，21:53 PT）
- `evaluation/chap12_e4_selection.py`（诊断，不调用模型，只读当前配置调参集 trace `tune_real_r9_judged14` 与样本索引）：对 L3/L4 的 24 道可回答题和 19 道被作答的不可回答题，逐题重放“返回列表 → 证据 → 7B 选证据 → 14B 判断 → 回答”的记录并给出丢失原因；另计算第 1 篇重排分数（减门槛）对“答对的可回答题 vs 不可回答题”的区分度（AUC 与本集最好切点，只描述）。不选择任何参数，因此没有采用规则。
- 规则调整（运行中发现，写明）：第一版把“证据条数”当作文档数判断 L3 是否被预算截断，但证据按段落计，一篇文档可有多段；改为“返回列表中排在答案文档之前的文档都进了证据”才算 budget_cut。7B 选证据一篇不选时 trace 里没有 decision，改为单独的 `selector_selected_nothing`。
- 测试：`tests/chap12/test_e4_selection.py`（3 个）；VM 本地副本 `pytest tests/chap12 -q` → `211 passed`；ruff 通过。运行：VM 上读你电脑的数据，几秒。
- 结果（`evaluation/results/chap12/e4_selection/`）：L3 预算截断 2、段落挑选跳过 3；L4 7B 一篇不选 5、7B 选了别的且被判断否决 4、判断按 J4 否决答案文档 2、引用别的文档 8；不可回答题被作答 19（判断全部放行）。分数门槛区分度 AUC 0.704（答对 47 vs 不可回答 38；最好切点保留答对 30、不可回答 9）。人工初读见 summary.md（Claude 完成，需人工确认）。

## 2026-10-26 E5：30 道已发布回答的人工盲审（用户：“做 E5”，22:06 PT）

### 事先登记（在任何人打分之前提交）
- 目的：E1 的 A 类与 E4 显示“只认一篇标准文档”可能低估系统，且部分“不可回答”题的被选文档与问题几乎一致。E5 用人工判断核对这两类，并用答对的题做对照。
- 抽样（`evaluation/chap12_e5_review.py build`，种子 20261026，当前配置调参集 `tune_real_r9_judged14`，只取有发布回答的题）：引用了别的文档的可回答题全部 8 道；被作答的不可回答题 19 道中随机 16 道；判为答对的可回答题随机 6 道（对照）。30 道打乱为 R01–R30。审阅者只看到问题、发布的回答和回答引用的文档全文（每篇前 6000 字符），看不到标准答案、标准文档、分数和分组。
- 题目：`evaluation/results/chap12/e5_review/items.json`（盲，提交）。答案键（题号 → 任务、分组、标准文档）写在 `.chap12_run/e5_key.json`，**审阅完成前不提交**；SHA-256 = `d6aaf76ddd8a40db424ec971b247e695f5bf05b9f0bc729dbf0bf94674800f44`。
- 每题四问：是否回答了问题（是/部分/否）；是否被引用文档支持（是/部分/否）；产品与版本是否与问题一致（一致/不一致/无法判断）；**总体：作为技术支持回复是否可接受（可接受/不可接受）——主要判断**；可填备注。
- 报告（事先登记，`analyze`）：每组“可接受”题数；有两位审阅者时报告一致率。解读：引用别的文档组可接受 ≥ 4/8 → 记为“单一标准文档评分明显低估”，在 comparison.md 增加“人工可接受率”作为**辅助**指标（主指标不变）；不可回答组中可接受的题列为“标注待复核”，不改动数据集；对照组可接受 ≤ 4/6 → 记为“自动评分与人工判断不一致”，先查原因再解读前两组。E5 不改任何配置，不用于选择参数。
- 打分界面：一个私有网页（claude.ai artifact），审阅结果按人分别存在该页面的数据库里（每人只能读写自己的，页面拥有者可读全部）；不在组织内的审阅者（如老师）不能写入，可用页面上的“复制结果 / 下载 JSON”交回。
- 测试：`tests/chap12/test_e5_review.py`（1 个）；VM 本地副本 `pytest tests/chap12 -q` → `212 passed`；ruff 通过。

### E5 修订登记（2026-10-28 09:10 PT，用户不打算亲自打分；在任何模型打分之前提交）
- 审阅者由“人”改为**两个模型**，结论一律称“模型评审”，不称人工盲审。题目、四问、抽样、答案键（SHA-256 不变，仍未提交、未打开）与事先登记的解读规则都不变；“可接受”按两个模型都判“可接受”计（两者不一致的题单列为“未定”，由用户看过后可改判，改判逐题记录）。
- 模型 A：本地 qwen2.5:14b（Ollama，temperature 0，JSON schema，num_ctx 16384），`.chap12_run/run_e5.cmd` 运行，结果 `e5_review/reviews_qwen14b.json`。注意：14B 也是系统里的判断模型，有“自己评自己”的偏向，所以只作两者之一。
- 模型 B：ChatGPT（网页版，用户粘贴 `e5_review/chatgpt_packets/packet_{1,2,3}.txt`，每包 10 题，并记录所用模型名），回复原文存为 `e5_review/chatgpt_raw.txt`，解析为 `reviews_chatgpt.json`。
- 提示词：`evaluation/chap12_e5_model_review.py` 的 `PROMPT`（与人工页面的四问一致）。不选 Claude 作评审：Claude 在 E4 中逐题读过这些题，无法做到盲审。
- 完成两份后：`disagree` 列出总体判断不一致的题交给用户；再提交答案键并运行 `chap12_e5_review analyze` 解盲。
- 测试：`tests/chap12/test_e5_model_review.py`（2 个）；VM 本地副本 `pytest tests/chap12 -q` → `214 passed`；ruff 通过。
- 模型 B 结果（2026-10-28 12:31 PT）：用户在 ChatGPT 网页中粘贴 3 个包，回复原文由用户贴回，存为 `e5_review/chatgpt_raw.txt`（原样，未改动），解析 30/30 有效 → `reviews_chatgpt.json`。所用 ChatGPT 模型名：用户未告知（未记录）。答案键仍未打开。
- 模型 A 结果（Windows，用户双击 `.chap12_run/run_e5.cmd`，2026-10-28 12:29–12:45 PT，Ollama 0.40.12）：30/30 有效，提交 `397a197`。
- 两模型比较（`disagree`，答案键仍未打开）：总体判断一致 17/30；qwen2.5:14b 判可接受 13 道，ChatGPT 判可接受 18 道（两者都可接受 9，都不可接受 8），Cohen's κ = 0.16（一致性差）。不一致 13 道（R01 R03 R07 R09 R11 R12 R14 R15 R18 R20 R24 R28 R29），列于 `e5_review/disagreements.md`，交给用户决定是否逐题改判。
- 解盲（2026-10-30 18:13 PT，用户问“接下来怎么做”，未对分歧题改判，按登记记为“未定”）：提交答案键 `e5_review/key.json`（SHA-256 `d6aaf76d…0f44`，与 2026-10-26 登记一致）；`reviews_all.json`（两模型 + 共识）、`analysis.json`（`chap12_e5_review analyze`）、`summary.md`。
- 结果（两者都判可接受）：引用别的文档 1/8；不可回答被作答 4/16（M-tune-003、008、031、094，列为标注待复核）；对照 4/6。按登记规则：不认定“单一标准文档明显低估”，不加辅助指标；对照 ≤ 4/6 触发“自动评分与模型判断不一致”，加上 κ 0.16，两条结论都只作弱证据。E4 中 Claude 对“引用别的文档”约 5/8 可用的初读未得到支持。


## 2026-10-30 E6：一次事先登记的端到端运行（用户：“按这个方案做 E6”，18:15 PT）

### 事先登记（在任何运行之前提交）
- 依据：E3（同一批候选上 e5-base-v2 单独排序 R@5 69 → 76、R@1 53 → 54，规则合格但 R@5 配对 p = 0.115）与 E4（检索到答案文档后，7B 选证据一篇不选 5 道）。E2、E5 不引出配置变化。J4 不改（E4 中被作答的不可回答题 19 道全由判断放行，放宽 J4 风险大）。
- 实现（不改 Project 1）：
  - `agents/chap12/bi_encoder.py` 的 `E5Reranker`：与 E3 相同的打分（"query: " + 改写后查询；"passage: " + 标题 + 块文本；512 token 窗口、步长 64、均值；余弦），模型只从 `.rag_data/models/e2_e5/` 加载。`CHAP12_RERANKER=e5_order` 时经第 4 轮的 `OrderOnlyReranker` 使用：**只换顺序**，接受仍用 nomic 分数（当前 BM25 名次分公式）与已标定的 nomic 门槛。
  - `JudgedSelector` 增加 `fallback_model`：Project 1 选证据（7B）一篇都没选时，用另一个模型（独立的 Project 1 `LLMSelector` 实例，同一 prompt）再选一次，之后照常交给 14B 判断；trace 记录 `fallback`。`CHAP12_SELECT_FALLBACK`（或 `adopted.select_fallback`）。未设置时行为与第 9 轮完全相同。
  - `chap12_eval` 的 summary 记录全部 Chap12 环境变量覆盖（`env`）。
- 运行（调参集 150 题，trace 开）：`tune_real_e6_e5`（e5 排序）、`tune_real_e6_e5fb`（e5 排序 + 14B 选证据回退）；基线 `tune_real_r9_judged14`（Ollama 0.40.9），Ollama 版本不同时先重跑为 `tune_real_e6_base`（当前电脑上是 0.40.12，所以会重跑）。
- 规则（`evaluation/chap12_e6.py`，与前几轮相同）：丢失 ≤ 3、净胜 ≥ 5、失败率不升、两边都作答的可回答题 token F1 下降 ≤ 0.05 才合格；两者都合格取净胜大者，并列取 e5（改动小）。延迟只报告。采用后才运行评测集 `ollama_e6`（单/多系统，每类 30，1 次，trace），与 `ollama_run9` 配对比较（版本不同，照实标注）；评测集只报告，不再调参。不新建确认集。
- 测试：`tests/chap12/test_e6.py`（3 个：e5 排序 + nomic 分数保留；回退只在一篇不选时触发；未设回退时行为不变）；VM 本地副本 `pytest tests/chap12 -q` → `217 passed`；ruff 通过。E5Reranker 的真实模型打分未在 VM 上运行（VM 读不到模型目录的 junction），首次使用在电脑上的运行里。
- 运行器：`.chap12_run/run_e6.cmd`（不提交）。

### E6 运行记录（Windows，用户双击 `.chap12_run/run_e6.cmd`，2026-10-30 18:44 – 2026-10-31 12:21 PT）
- Ollama **0.40.13**（登记时写的是 0.40.12；运行开始前已自动升级，所以基线在 0.40.13 上重跑，两个变体也都在 0.40.13 上）。运行中两次中断后续跑（2026-10-30 夜间与 10-31 09:47 关闭窗口）；续跑前运行器核对版本仍为 0.40.13（10-30 23:10 加入该检查，并让续跑保留第一次的运行元数据）。150/150 × 3，失败 0。结果提交 `b5bc9f3` 并推送。运行器日志中提交那一步的标题仍写着“commit round 12 tune results”（复制第十二轮运行器时漏改），提交信息本身正确。
- 基线复现：`tune_real_e6_base` 与 `tune_real_r9_judged14` 配对 66 → 65（赢 0 输 1）。
- `chap12_e6` → **两者都不合格，不采用**：e5 正确 65 = 65（赢 12 输 12，净 0，丢失 5）；e5fb 68 vs 65（赢 13 输 10，净 +3，丢失 3，单侧 p = 0.339）。评测集未运行。
- 描述：线上检索 R@5 0.616 → 0.679、R@8 0.661 → 0.750（e5 排序生效，与 E3 离线方向一致），但没有转化为答对：逐层看（与第 9 轮 trace 比，跨版本仅作参考）L2 重排 22 → 12，多出来的答案文档转到 L3 上下文 5 → 8 和 L4 拒答 11 → 17；不可回答被作答 19 → 21。14B 回退在 29 题上触发，可回答 22 题中仍错 18；拒答 17 → 13，可回答答对 49 → 52，但不可回答答对不变（16）。


## 2026-10-31 E7 准备：L3（答案文档进了前 8 却没进证据）（用户要求“再试一轮 L3”，12:28 PT）
- trace 诊断（不调用模型）：第 9 轮配置的 5 道 L3，答案文档都在返回第 6–7 位，前面的文档已各占 2 段，证据碰到 2400 tokens 预算或 8 段上限。E6 e5 排序的 8 道 L3 中，4 道同样是预算/上限（第 8 位），另 4 道是答案文档的 nomic 分数低于证据门槛 0.4256（e5 把它排上来，但接受仍按 nomic 分数）。
- 实现（不改 Project 1）：`agents/chap12/compression.py` 的 `BreadthFirstCompressor`：保留 Project 1 的分数过滤、三个冲突过滤、每篇最多 2 段、预算与 8 段上限，只改取段顺序（先每篇第 1 段，再第 2 段），选完按文档顺序重新编号。`CHAP12_EVIDENCE_ORDER=breadth`（或 `adopted.evidence_order`）；summary 记录该变量。测试 `tests/chap12/test_e7_compression.py`（3 个），VM 本地副本 `pytest tests/chap12 -q` → `220 passed`；ruff 通过。
- 离线估计（`evaluation/chap12_e7_replay.py`，近似：trace 里没有引导段落选择的检索片段，重放与实际证据文档一致 110/150）：第 9 轮 trace，112 道可回答题中答案文档进入证据：现行 69；breadth/2400 72（+3）；现行/3200 70（+1）；breadth/3200 74（+5），但 3200 时重放与实际只一致 60/150，估计更不可靠；breadth 让 81/150 题的证据文档集合改变。
- 判断：上限约 +3～+5 篇答案文档进证据；按 E6 的经验（重排多放进前 8 的 10 篇只多答对 2 道）转化率低，规则要求净胜 ≥ 5，预计难以通过。是否运行由用户决定；尚未登记运行规则，未运行。

### E7 事先登记（2026-10-31 12:47 PT，用户选择“照跑”；在任何运行之前提交）
- 运行（调参集 150 题，trace 开）：`tune_real_e7_b2400`（`CHAP12_EVIDENCE_ORDER=breadth`）、`tune_real_e7_b3200`（同上 + `AGENT_MAX_CONTEXT_TOKENS=3200`）。其余为当前配置（第 9 轮）。
- 基线：`tune_real_e6_base`（当前配置，Ollama 0.40.13，E6 已跑）。运行器在 Ollama 不是 0.40.13 时直接停止，不重跑基线。
- 规则（`evaluation/chap12_e7.py`，与前几轮相同）：丢失 ≤ 3、净胜 ≥ 5、失败率不升、两边都作答的可回答题 token F1 下降 ≤ 0.05 才合格；两者都合格取净胜大者，并列取 b2400。延迟只报告。采用后才运行评测集 `ollama_e7` 一次，与 `ollama_run9` 配对比较（版本不同，照实标注）。
- 事先写下的预期（离线估计，见上）：答案文档进证据最多 +3～+5，预计不合格。
- 运行器：`.chap12_run/run_e7.cmd`（不提交）。

### E7 运行记录（Windows，用户双击 `.chap12_run/run_e7.cmd`，2026-10-31 12:51–16:19 PT，Ollama 0.40.13）
- 150/150 × 2，失败 0。`chap12_e7` → **两者都不合格，不采用**：b2400 64 vs 65（赢 3 输 4，净 −1，丢失 3）；b3200 67 vs 65（赢 7 输 5，净 +2，丢失 4，单侧 p = 0.387）。评测集未运行。结果提交 `ae52279` 并推送。与事先写下的预期（不合格）一致。
- 补做基线的逐层归因（VM 上运行 `chap12_trace_report tune_real_e6_base`，只读 trace，不调用模型），同一 Ollama 版本下比较：L3 5 → 2（b2400）/ 0（b3200），目标达到；但 L4“证据里有答案文档却拒答” 11 → 15 / 15；可回答答对 47 → 46 / 49；不可回答答对 18 → 18 / 18。即进入证据的答案文档多了，模型拒答也多了，与 E6 相同。


## 2026-11-05 E8：老师的建议（用户转述老师 11-04 的回复，08:20 PT；用户注册 OpenRouter 并给出模型 ID，08:52 PT）

### 事先登记（在任何运行之前提交）
- 老师的问题与已有事实：判断步骤 = 7B 选证据（Project 1 提示词，只输出 sufficient 与 source_ids，无理由）+ 14B 判断（四条否决规则，只输出规则编号，无理由），两者都没有“可以回答”的正例。E6 基线 trace：7B 一篇不选 20 题（可回答 17）；14B 否决规则 J4 24 次（可回答 14、不可回答 10），J1 11、J2 8、J3 1。
- 实现（不改 Project 1）：
  - 判断提示词 v2（`judged_selector.PROMPT_V2`）：四条规则不变，增加“可以回答”的情形 A1–A5，并要求每条否决写一句理由（schema 加 `reason`），无法说出具体不匹配就不否决。`CHAP12_JUDGE_PROMPT=v2`；Ollama 输出上限 v2 为 600（v1 仍 300）。
  - 拒答理由诊断：7B 一篇不选时，用同一模型问一句“为什么”（`CHAP12_EXPLAIN_REFUSAL=1`），只写入 trace，不计入请求的 LLM 调用次数，不改变任何结果。
  - OpenRouter 模型接口（`agents/chap12/openrouter.py`）：OpenAI 兼容接口，JSON schema 输出，`require_parameters`，temperature 0（openai/gpt-5* 不支持 temperature，不传）；key 只从环境变量 OPENROUTER_API_KEY 读取，不写入任何文件或日志。模型名加前缀 `openrouter:`。
  - bge-reranker-v2-m3：交叉编码器表加 `ce_bge_m3`（可选 GPU：`CHAP12_CE_DEVICE`，默认 CPU 不变）；E3 脚本增加 `--bi/--cross/--merge/--download-ce`，在 E3 同一批候选上补打分并与 E3 合并报告。
  - summary 记录 `CHAP12_JUDGE_PROMPT`、`CHAP12_EXPLAIN_REFUSAL`。
- 运行（调参集 150 题，trace 开，均设 `CHAP12_EXPLAIN_REFUSAL=1`）：
  - `tune_real_e8_v2`：本地 7B/14B，判断提示词 v2。
  - `tune_real_e8_q72` / `_l70` / `_gpt`：选证据与判断改用 `openrouter:qwen/qwen-2.5-72b-instruct` / `meta-llama/llama-3.3-70b-instruct` / `openai/gpt-5.6-luna`，判断提示词 v1，查询改写仍为本地 7B——只变模型大小/家族。托管模型的请求时限放宽为 300 秒（本地 150 秒；网络与推理模型较慢，时限导致的失败不代表判断能力），照实报告失败率与延迟。
  - 基线 `tune_real_e6_base`（Ollama 0.40.13）；版本不同时先重跑为 `tune_real_e8_base`。
- 规则（`evaluation/chap12_e8.py`）：**只有 v2 可被采用**（托管模型不属于自部署系统，用来测量模型大小的影响），条件与前几轮相同：丢失 ≤ 3、净胜 ≥ 5、失败率不升、token F1 下降 ≤ 0.05。托管变体报告同样的配对数字和“是否满足规则”，不采用。bge-reranker-v2-m3 只报告离线名次（与 E3 各变体同表），不触发运行。
- 跑完后：抽取判断 v2 的否决理由与拒答诊断理由，逐条整理供人工看是否靠谱。
- 测试：`tests/chap12/test_e8.py`（5 个）+ `test_e3_rerank.py` 增 1 个；VM 本地副本 `pytest tests/chap12 -q` → `226 passed`；ruff 通过。OpenRouter 接口只用模拟请求测试过，真实调用首次在电脑上的运行中。
- 运行器：`.chap12_run/run_e8.cmd`（不提交）：先离线 v2-m3（下载 + GPU 打分），再按 v2 → q72 → l70 → gpt 顺序跑，每个跑完立即提交推送；未设 key 时跳过托管变体。

### E8 第一部分运行记录（Windows，Claude 经用户同意用电脑操作双击 `.chap12_run/run_e8.cmd`，2026-11-05 09:01–12:56 PT）
- OPENROUTER_API_KEY 未设置 → 三个托管变体按登记跳过（未执行，原因：key 由用户本人设置，Claude 不经手凭证）。Ollama 已自动升级为 **0.40.14** → 按登记重跑基线 `tune_real_e8_base`（正确 65，与 E6 基线相同）。版本锁文件记为 0.40.14，之后续跑托管变体时也须为 0.40.14。
- bge-reranker-v2-m3（离线，E3 同批候选，GPU，约 1 分钟；提交 `18f4aa5`）：单独 R@1/5/8 = 46/75/82；+bm25 50/75/80；+max 50/74/82。与 e5_only（54/76/84）和 ce_bge+max（52/77/85）相当或略低，不比 base 版好。只报告。
- 判断提示词 v2（`tune_real_e8_v2`，150/150，失败 0，提交 `c8ad216`）：66 vs 65（赢 6 输 5，净 +1，丢失 5）→ **不合格，不采用**（`034d4aa`）。逐层（同版本基线，VM 上补做 `chap12_trace_report tune_real_e8_base`）：可回答答对 47 → 42，“证据里有答案却拒答” 11 → 18；不可回答答对 18 → 24（被作答 20 → 14）。即 v2 更严：J2 否决可回答题 3 → 16 次。
- 理由（`evaluation/chap12_e8_reasons.py` → `tune_real_e8_v2/reasons.{md,json}`，只读 trace）：84 条。Claude 初读（需人工确认）：14B 否决答案文档的 8 条里，约 2 条理由站得住（080 Apache 2.2 vs 2.4、132），其余与文档标题矛盾（024 标题含构建号却说“没有构建号”、029 标题就是“SPSS 支持的 Mac 版本”却说“不提供支持的版本”）、要求问题里没要的细节（050），或规则与理由不符（118 标 J3 但理由是“没有原因”）。7B 一篇不选时事后给出的理由里，059、040 把证据描述成“讨论 FileNet / QRadar 等其他产品”，而答案文档（标题与问题几乎一致）就在证据第 1–3 位——理由与证据不符，说明 7B 没有读对证据，或理由是事后编的。

### E8 第二部分运行记录（Windows，用户设置 key 后双击 `.chap12_run/run_e8.cmd`，2026-11-05 15:39–17:51 PT，Ollama 0.40.14）
- key 检查：已用 0、上限 50（未打印 key）。已完成的 v2-m3 与 v2 续跑时跳过（各重新提交了一次，内容为续跑产生的元数据/归因文件）。托管三组 150/150。token（输入/输出）：q72 0.94M/0.03M，l70 0.88M/0.03M，gpt 0.84M/0.10M。
- 结果（对 `tune_real_e8_base` 65，按登记只报告、不采用）：
  - Qwen2.5-72B：70（赢 13 输 8，净 +5，丢失 5，单侧 p = 0.19，token F1 0.365 → 0.330），失败 0，平均延迟 22.6 s（基线 43.7 s）。规则只差“丢失 ≤ 3”。
  - Llama-3.3-70B：69（赢 12 输 8，净 +4，丢失 5），失败 0，12.0 s。
  - GPT-5.6-luna：65（赢 12 输 12，净 0，丢失 8），**失败 4 题、另有 6 题部分超时（共 11 次 OpenRouter 调用失败，dependency_unavailable）**，16.9 s；排除失败无法单独评估（未事先登记，不做）。
- 逐层（同版本基线）：14B 判断否决可回答题的次数 26 → 11（q72）/ 10（l70）/ 4（gpt）；“证据里有答案却拒答” 11 → 10 / 9 / 6；但“答案文档在证据里、选证据却没选它（一篇不选或选了别的）”基本不变：17 → 16 / 15 / 14。可回答答对 47 → 50 / 50 / 47；不可回答答对 18 → 20 / 19 / 18。
- 读法：大模型让判断不再乱否决，但选证据仍有约 15 道没选中答案文档；加上 L2 重排 22、L1 召回 16，大模型单独只带来 +4～+5。


## 2026-11-06 E9 与选证据逐题核对（用户：“都做”，12:44 PT）

### E9 事先登记（在运行之前提交）
- 运行 `tune_real_e9_e5q72`（调参集 150 题，trace）：e5 排序 + nomic 接受（E6）+ 选证据与判断用 `openrouter:qwen/qwen-2.5-72b-instruct`（E8 q72）；判断提示词 v1，查询改写本地 7B，`CHAP12_EXPLAIN_REFUSAL=1`，时限 300 秒，其余为当前配置。Ollama 必须仍为 0.40.14（与 E8 同版本），否则运行器停止。
- 规则（`evaluation/chap12_e9.py`）：**只报告、不采用**（托管模型不属于自部署系统）。与 `tune_real_e8_base` 和 `tune_real_e8_q72` 各做一次配对；对基线按常规规则（丢失 ≤ 3、净胜 ≥ 5、失败率不升、token F1 下降 ≤ 0.05）报告“会/不会通过”。
- 运行器：`.chap12_run/run_e9.cmd`（不提交）。
- 修订（2026-11-06 12:50 PT，运行之前）：12:47 第一次启动在开跑前停止——Ollama 已自动升级为 **0.40.15**（运行器按登记检查版本，未跑任何题）。改为：在 0.40.15 上先重跑当前配置为 `tune_real_e9_base` 作为基线（与 E6/E8 做法相同），E9 版本锁为 0.40.15；与 `tune_real_e8_q72`（0.40.14）的比较因此跨版本，照实标注。规则不变。
- 选证据逐题核对（只读 trace，不调用模型）：`evaluation/chap12_selection_misses.py`，E8 的 base / q72 / l70 / gpt 四个运行中“答案文档在证据里但没被选中”共 28 道，四个都漏 6 道。人工初读（Claude，需人工确认）见 `results/chap12/selection_misses/cases.md`：另一篇也能答约 5–6 道、标准文档间接约 4 道、选错约 5 道、标题几乎就是问题却一篇不选约 14 道（每道只在 1–2 个运行里出现）。

### E9 运行记录（Windows，Claude 经用户同意用电脑操作双击运行器，2026-11-06 12:49–18:14 PT，Ollama 0.40.15）
- 基线重跑 `tune_real_e9_base`：66（与 E8 基线 65 相近），失败 0。
- `tune_real_e9_e5q72`：65；**失败 10 题（failed 5、timeout 5），部分失败 46 题；共 26 次 OpenRouter 调用失败（dependency_unavailable）、17 次触及 300 秒时限**；平均延迟 85.2 s（E8 中单独 Qwen-72B 为 22.6 s；中位数 38.5 s 对 20.9 s）。逐层：“运行失败或超时”占 31 道可回答题。
- 按登记的配对数字：对 `tune_real_e9_base` 65 vs 66（赢 21 输 22，净 −1，丢失 19）；对 `tune_real_e8_q72`（跨版本）65 vs 70（净 −5）。均“不会通过”。
- **结论：本次 E9 不可解读**——失败几乎全来自托管 API 调用（当天 OpenRouter 响应明显变慢、报错增多），而不是组合本身；不能据此说“e5 + 72B 无效”。未失败的题里可见 e5 排序仍在起作用（L2 22 → 9），但样本已被失败破坏，不做进一步推断。若要重做，需重新登记（例如固定 OpenRouter 的单一服务商、放宽时限，或换时段），作为新的一次运行。


## 2026-11-07 E9b：重做 E9（用户选择重跑，12:37 PT）

### 事先登记（在运行之前提交）
- 变体与 E9 完全相同（e5 排序 + nomic 接受，选证据与判断用 `openrouter:qwen/qwen-2.5-72b-instruct`，判断提示词 v1，查询改写本地 7B，`CHAP12_EXPLAIN_REFUSAL=1`），只改调用方式：OpenRouter 调用遇到超时、连接错误、HTTP 429 或 5xx 时最多再试 2 次（退避 2 s、5 s），每次尝试 120 秒（`CHAP12_OPENROUTER_RETRIES=2`、`CHAP12_OPENROUTER_TIMEOUT=120`）；请求时限 600 秒。一次计费的 LLM 调用包含其重试。每次成功调用在日志里记录 OpenRouter 实际使用的服务商。
- 运行 `tune_real_e9b_e5q72`；基线 `tune_real_e9_base`（Ollama 0.40.15），版本不同则先重跑为 `tune_real_e9b_base`。
- 规则（`evaluation/chap12_e9b.py`）：**有效性**——带错误的任务（失败、超时或部分失败）≤ 8/150（约 5%）才可解读，否则记为“不可解读”。只报告：对基线及对 `tune_real_e8_q72`（跨版本）的配对数字与“会/不会通过”常规规则。
- 实现：`agents/chap12/openrouter.py` 加重试（默认 0 次，行为与 E8/E9 相同）；summary 记录 `CHAP12_DEADLINE_SECONDS`、`CHAP12_OPENROUTER_RETRIES`、`CHAP12_OPENROUTER_TIMEOUT`。测试 `test_e8.py` 增 1 个（只重试暂时性错误）；VM 本地副本 `pytest tests/chap12 -q` → `227 passed`；ruff 通过。
- 运行器：`.chap12_run/run_e9b.cmd`（不提交）。

### E9b 运行记录（Windows，Claude 经用户同意用电脑操作双击运行器，2026-11-07 12:42–13:42 PT，Ollama 0.40.15，基线沿用 `tune_real_e9_base`）
- 有效性：带错误的任务 **1/150**（invalid_evidence 1；没有 OpenRouter 失败或超时）→ **可解读**。平均延迟 23.6 s，中位数 20.1 s。结果提交 `c783124`。OpenRouter 累计花费开跑前为 $1.05。
- 对基线 `tune_real_e9_base`：**73 vs 66（赢 20 输 13，净 +7，单侧 p = 0.148）**，但丢失 9 道原来答对的可回答题，token F1 0.393 → 0.363 → 按常规规则“不会通过”（丢失 > 3）。按登记只报告。
- 对 `tune_real_e8_q72`（72B 单独，跨版本）：73 vs 70，净 +3。
- 逐层（对同版本基线）：可回答答对 47 → 53，不可回答答对 19 → 20；L2 重排 22 → 12（e5 排序起作用）；但 L3 5 → 8、“证据里有答案却拒答” 11 → 17；答案文档在证据里却没被选中 19 题。
- 读法：两项改进叠加确实累加（+7，是迄今调参集最高的 73/150），e5 排序送进来的答案文档有一部分被 72B 用上了；但仍有不少送进来又被拒，且换出了 9 道原来答对的题，变动大于净增。


## 2026-11-07 “一篇不选时复核”的离线估计（用户：“要做”，15:34 PT；只读已有结果，不调用模型）
- 前提更正：所有模型调用都是 temperature 0，同一模型同一输入再问一次会得到相同结果，所以“同一模型再选一次”无效；之前看到的“不同运行漏不同的题”来自不同模型（和 Ollama 版本变化），不是随机性。可行的只有“换一个模型复核”。E6 的 e5fb（7B 一篇不选时改用 14B）已测过这一做法：净 +3。
- 估计方法：E8 的 4 个运行（base、q72、l70、gpt；同一 Ollama 0.40.14，138/150 题证据完全相同）逐题结果，模拟“模型 A 一篇不选时改用模型 B 的结果”。12 种组合的正确数变化在 −1 到 +3 之间（最好：本地 7B/14B 一篇不选时用 Llama-70B，65 → 68；72B 一篇不选时用本地，70 → 71）。三模型多数投票（≥2 个答对）：q72/l70/gpt 70、base/q72/l70 69，不超过 72B 单独。4 个运行任一答对的上限为 84，但没有办法事先知道该信哪个。
- 结论：按离线估计，“一篇不选时复核/换模型”最多 +3，达不到净胜 ≥ 5，不登记正式运行。


## 2026-11-16 E10：老师 11-16 的建议（用户转述，15:50 PT；用户：“不着急交，开始吧”，15:51 PT）

### 事先登记（在运行之前提交）
- 老师的建议：先全换线上大模型看基线；把选文档那步换成 GPT-5 一级的模型；直接把标准答案文档放进上下文、跳过检索，测模型回答能力；与标准答案片段对照比较。
- 实现（不改 Project 1）：
  - `factory`：所有 `settings.model` 的调用（查询改写、Critic、产品挑选、核验）改走 `chat_model`，`AGENT_MODEL=openrouter:…` 时整个系统的 LLM 调用都走 OpenRouter；未设置时与之前完全相同。
  - `agents/chap12/oracle.py` 的 `OracleRetrieverTool`：`CHAP12_ORACLE=1` 时评测在每题前把该题标准文档写入 `ORACLE_DOC`，检索只返回这一篇（全文，分数 1.0、接受门槛 0）；证据段落挑选、选证据、判断、Critic 不变。系统的回答是从所选证据中摘录的，所以“回答”= 选证据 + 判断；不可回答题没有标准文档，检索返回空。只用于评测。
  - 新指标“标准答案片段覆盖”：发布的回答至少包含标准答案一半的词（文档级评分之外的片段级核对）。
- 运行（调参集 150 题，trace；托管调用重试 2 次、每次 120 秒、时限 600 秒；`CHAP12_EXPLAIN_REFUSAL=1`）：
  - A `tune_real_e10_online`：所有 LLM 调用用 `openrouter:openai/gpt-5.6-luna`，检索不变。
  - B `tune_real_e10_gptsel`：只有选证据与判断用 gpt-5.6-luna，改写本地 7B（E8 gpt 组带重试重做）。
  - D `tune_real_e10_oracle_gpt`：标准文档 + gpt-5.6-luna 选证据与判断。
  - C `tune_real_e10_oracle_local`：标准文档 + 本地 7B 选证据、14B 判断（本地时限 150 秒，同基线）。
  - 基线 `tune_real_e9_base`（Ollama 0.40.15）；版本不同则先重跑为 `tune_real_e10_base`。
- 规则（`evaluation/chap12_e10.py`）：只报告。有效性：带错误任务 ≤ 8/150。A、B 与基线配对并报告常规规则“会/不会通过”；所有运行在 112 道可回答题上报告：答对、引用标准文档、标准答案片段覆盖、作答题的 token F1；标准文档运行只看可回答题。
- 测试：`tests/chap12/test_e10_oracle.py`（2 个）；VM 本地副本 `pytest tests/chap12 -q` → `229 passed`；ruff 通过。用现有结果试算新指标：基线 `tune_real_e9_base` 可回答 112 题中片段覆盖 44、答对 47；E9b 片段覆盖 48、答对 53。
- 运行器：`.chap12_run/run_e10.cmd`（不提交）。预计费用 $2–5。

### 2026-12-05 运行中止与续跑修订（在续跑之前提交）
- 11-16 21:26 起的运行停在基线 `e10_base`（Ollama 0.40.16）：做完 52/150 题后中断（电脑休眠/关机），之后未续跑。
- 12-05 19:47 PT 双击 `run_e10.cmd` 续跑：探测到 Ollama 已自动升级为 0.40.21，运行器按设定中止（“Ollama changed during E10”）。命令输出：`push pending commits` → `Everything up-to-date`；`abort` → `Ollama changed during E10 (0.40.21)`。
- 处理（同 E9 的先例，不看任何候选结果）：0.40.16 上的 52 题部分基线与 `e10_meta.json` 移到 `.chap12_run/aborted/`（不提交、不使用）；版本固定为 0.40.21，基线 `tune_real_e10_base` 在 0.40.21 上从头重跑，然后 A、B、D、C 按原登记顺序运行。规则、阈值、运行定义都不变。

### 2026-12-05/06 运行记录
- 运行器 `.chap12_run/run_e10.cmd`（Ollama 0.40.21）：12-05 19:52 PT 开始；基线 21:37、A 22:04 完成并提交；B 跑到 66/150 时电脑约 22:19 停止（重启，运行窗口消失）。12-06 10:42 PT 双击续跑（`--resume`，版本检查通过，仍是 0.40.21），B 从第 67 题继续；12:34 PT `ALL DONE`。续跑时基线与 A 各多出一次提交（`d23e662`、`57b8c7a`），只改动 `summary.json` 里的 `git_commit` 字段，数据未变。
- 提交：`0e7d9a0`/`d23e662` 基线，`9df5e03`/`57b8c7a` A，`08f7068` B，`a7655a9` D，`b0824e7` C，`aa1c8fb` 汇总（`python -m evaluation.chap12_e10`，exit 0）。
- 结果（`results/chap12/e10_summary.md`，112 道可回答题；配对为全部 150 题）：

| 运行 | 答对 | 引用标准文档 | 标准答案片段覆盖 | 作答 | 作答题 token F1 | 带错误任务 | 有效 | 配对基线 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 基线 `e10_base` | 47 | 50 | 44 | 72 | 0.376 | 0 | 是 | — |
| A 全在线 `e10_online` | 40 | 43 | 39 | 64 | 0.383 | 25 | **否** | 62 vs 66，净 −4，丢失 14 |
| B GPT 选择 `e10_gptsel` | 44 | 47 | 42 | 74 | 0.366 | 8 | 是（刚好等于上限） | 66 vs 66，净 0，丢失 10，p = 0.584，不会通过 |
| C 标准文档 + 本地 `e10_oracle_local` | 71 | 78 | 60 | 78 | 0.425 | 0 | 是 | — |
| D 标准文档 + GPT `e10_oracle_gpt` | 53 | 58 | 43 | 58 | 0.465 | 9 | **否** | — |

- 有效性：A（25）与 D（9）超过 ≤ 8 的上限，按登记**不可解读**。A 的 25 个错误全是 `dependency_unavailable`，每题约 2 次模型调用、4–5 秒即失败，日志里没有重试记录，说明不是超时/429/5xx，而是 OpenRouter 非临时性错误或返回内容不可用；具体异常信息没有写进 trace，原因未查明。
- 读法（只报告）：
  - B：把选证据与判断换成 gpt-5.6-luna，和本地 7B/14B 打平（66 vs 66），调参集上没有改进。
  - C：直接给本地系统标准文档，可回答题答对 47 → 71、片段覆盖 44 → 60；但仍有 34/112 题拒答（作答 78），说明即使检索完美，选证据 + 判断这一步也会丢掉约三成。检索之外的上限约为 71/112。
  - D 无效，不下结论（9 题出错；有效部分里 GPT 作答更少、拒答更多）。
- 未执行：A、D 的重做（需要先查清错误原因并另行登记）；确认集（尚未选定候选）。

## 2026-12-06 E10 出错原因诊断（用户：把 A、D 的重做、确认集暂缓、人工核对三项转回来，15:17 PT）
- 现象：A 25 题、D 9 题、B 8 题报 `dependency_unavailable`；全部在第一个 GPT 结构化调用处失败（A/D/B 都是第 2 次模型调用，3–11 秒），日志里没有重试警告 → 不是超时/429/5xx；trace 只记了类别，没有原因。三个运行出错的题目大多不重叠。
- 改动（只加诊断，行为不变）：
  - `agents/chap12/openrouter.py`：调用失败时把原因（HTTP 状态与错误正文前 500 字，或 200 回复的 finish_reason / native_finish_reason / content 类型与开头 / refusal / provider / usage）写进日志；设置 `CHAP12_OPENROUTER_ERRLOG` 时另写一行 JSON。不记录 API key。
  - `evaluation/chap12_eval.py`：`--task-ids`（只跑指定题，诊断用）。
  - 测试：`test_openrouter_failures_are_logged_with_their_cause`；VM 本地副本 `pytest tests/chap12 -q` → `230 passed`；ruff 通过。
- 诊断运行（调参集，不是登记运行，不计入任何结论）：用 A、D 的原配置各重跑其出错题（A 25 题、D 9 题）一遍，写 `results/chap12/e10_diag/`，只读错误日志找原因。运行器 `.chap12_run/run_e10diag.cmd`（不提交）。
- 诊断运行结果（12-06 15:43–15:50 PT，提交 `04025ad`；OpenRouter 累计 $2.03 → 开跑前）：A 的 25 题重跑出错 2 题、D 的 9 题重跑出错 2 题，4 次失败全部是 **HTTP 400 invalid_json_schema，provider = Azure**：“schema must be a JSON Schema of type: object, got type: None”。原因：Project 1 的 `rag.techqa.evidence.selection_schema` 顶层是 `oneOf`（没有 `type`）；OpenRouter 把 gpt-5.6-luna 路由到 Azure 时被拒，路由到其他提供方时能通过，所以每次出错的题不同。B 的 8 个错误是同一个调用（选证据）。（运行器里 `Diag` 的参数名与 `Step` 的 `$name` 冲突，输出目录名成了 `e10_diag/diag online`、`diag oracle_gpt`，不影响内容。）

## 2026-12-06 E10b：修复 schema 后重跑托管运行（事先登记，在运行之前提交）
- 修复（不改 Project 1）：`agents/chap12/openrouter.object_schema`：只在发给 OpenRouter 的请求里，把顶层 `oneOf`/`anyOf`（各分支都是 object）合并成一个 object schema（属性取并集、去掉 `const`、数组上下界放宽，required 取各分支共同字段）；返回内容仍按原来的 `PassageSelection` 与“sufficient / 来源一致”检查校验。顶层已有 `type` 的 schema 原样发送。本地模型（采用配置）不受影响。
- 运行（调参集 150 题，环境与 E10 相同：`CHAP12_EXPLAIN_REFUSAL=1`、重试 2 次 / 120 秒、时限 600 秒、Ollama 0.40.21；版本不同则中止先问）：`tune_real_e10b_online`（= A）、`tune_real_e10b_gptsel`（= B）、`tune_real_e10b_oracle_gpt`（= D）；每个运行把 OpenRouter 失败原因写到 `<run>/openrouter_errors.jsonl`。
- 规则（`evaluation/chap12_e10b.py`）：与 E10 完全相同——带错误任务 ≤ 8/150 才可解读；只报告；online、gptsel 报告与 `tune_real_e10_base` 的配对结果与常规规则“会/不会通过”；所有运行报告可回答题的答对、引用标准文档、标准答案片段覆盖、作答、作答题 token F1。E10 已记录的结果不替换（B 在 E10 中有效，E10b 的 B 只作补充）。
- 测试：`test_top_level_one_of_is_sent_as_an_object_schema`；VM 本地副本 `pytest tests/chap12 -q` → `231 passed`；ruff 通过。
- 运行器：`.chap12_run/run_e10b.cmd`（不提交）。预计费用 $2–4（E10 三个托管运行实际约 $0.7）。

### 2026-12-06 E10b 运行记录
- 运行器 `.chap12_run/run_e10b.cmd`（用户电脑，Ollama 0.40.21，与固定版本一致）：15:52 开始，17:25 `ALL DONE`。提交：`00565ee` online，`86668dd` gptsel，`2282b06` oracle_gpt，`96d8bc0` 汇总（`python -m evaluation.chap12_e10b`，exit 0）。OpenRouter 累计用量 $2.03 → $2.82（E10b 约 $0.79）。
- 结果（`results/chap12/e10b_summary.md`）：

| 运行 | 可回答答对 /112 | 引用标准文档 | 片段覆盖 | 作答 | 作答 token F1 | 带错误任务 | 记录的 OpenRouter 失败 | 有效 | 配对基线（150 题） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 基线 `e10_base` | 47 | 50 | 44 | 72 | 0.376 | 0 | — | 是 | — |
| A' 全在线 | 47 | 51 | 43 | 79 | 0.359 | 0 | 0 | 是 | 66 vs 66，净 0，丢失 9，p = 0.572，不会通过 |
| B' GPT 选择 | 44 | 47 | 42 | 74 | 0.353 | 0 | 1 | 是 | 65 vs 66，净 −1，丢失 11，p = 0.649，不会通过 |
| D' 标准文档 + GPT | 56 | 60 | 47 | 60 | 0.457 | 2 | 0 | 是 | — |

- 错误：B' 记录到 1 次 OpenRouter 400（OpenAI 提示“prompt was flagged as potentially violating our usage policy”），该题经正常的失败处理后没有记为错误任务；D' 的 2 个错误是 `invalid_evidence`（M-tune-083、M-tune-089，模型输出未通过证据校验），与 OpenRouter 无关。schema 修复后 Azure 400 一次也没再出现。
- 读法（只报告）：
  - 修复后 A、D 都有效。全换 GPT（A'）与本地基线打平（66 vs 66）；只换选择（B'）也打平或略差。与 E10 的 B 一致：在这套流程里，把选证据/判断换成 GPT-5 级模型没有带来改进。
  - 给标准文档时，GPT（D'）答对 56，低于本地 7B/14B（E10 C，71）；差别主要是作答数（60 vs 78）：GPT 在证据充分时也更常拒答。片段覆盖 47 vs 60。作答题的 token F1 GPT 较高（0.457 vs 0.425），即答得少但答的更贴近标准答案。
  - 对“瓶颈在选择/判断”的结论：问题不是模型不够大，而是这一步的判定规则（拒答倾向）本身；后续应改选择/判断的规则与提示，而不是换更大的模型。
- 未执行：确认集（无胜出候选，按计划暂缓）。

## 2026-12-06 E5 人工核对（事先登记，在用户打分之前提交）
- 页面：原 E5 盲审页（artifact Kqngocsa79kWvMTAZLvJWv，第 2 版），题目内容与盲审方式不变（看不到标准答案、自动评分、模型意见）；只加“本次要看”的标记，覆盖 17 题：两个模型意见不一致的 13 题（R01 R03 R07 R09 R11 R12 R14 R15 R18 R20 R24 R28 R29）+ “标注待复核”的 4 题（R08 R16 R21 R27 = M-tune-003/008/031/094），后 4 题多一问“文档其实能否回答”（能 / 不能 / 说不准）。
- 规则：13 道分歧题用人工的“总体可接受”代替“未定”，按 E5 原登记的三条规则重新计算（引用别的文档组 ≥ 4/8、不可回答组可接受题列为待复核、对照组 ≤ 4/6），报告人工与两个模型各自的一致率。4 道标注题只报告人工判断，不改数据集、不改任何配置。人工结果从页面数据库读取后记录；用户未完成的题记为“未执行”。

### 2026-12-07 E5 人工核对结果
- 用户在页面上完成 17/17 题（审阅人 szy，最后保存 2026-12-07 16:01 PT）；从页面数据库读取（`reviews/u_UiQVVds0d5zV6DdQyazSsg`，version 73），原样存为 `results/chap12/e5_review/reviews_human.json`。计算：两个模型一致的题用模型结论，13 道分歧题用人工结论。
- 人工与模型在 13 道分歧题上的一致：与 ChatGPT 9/13，与 qwen2.5:14b 4/13。
- 按 E5 原登记的三条规则：
  1. 引用别的文档组（可回答）可接受 **2/8**（< 4）→ 仍**不能**认定“单一标准文档评分明显低估”；主指标不变，不加辅助指标。
  2. 被作答的不可回答题可接受 **8/16** → 列为“标注待复核”（不改数据集）：原有 M-tune-003、008、031、094，新增 M-tune-011、039、122、136。
  3. 对照组可接受 **6/6**（> 4/6）→ 自动评分与人工判断一致，不再记为“不一致”（10-28 的“不一致”来自两道模型分歧题，人工判为可接受）。
- 4 道标注题的第 5 问（文档能否回答）：M-tune-003、008、094 → “能回答（标注可能有误）”；M-tune-031 → “说不准”。M-tune-003 人工认为文档能回答，但系统这次的回答不可接受。
- 读法：自动评分对“答对”的判断可靠（对照组 6/6）；但调参集里约一半被作答的“不可回答”题，人工认为回答可接受，说明“不可回答”标注有相当一部分可能有误。按登记不改数据集、不改任何配置；这意味着现有指标可能低估系统的作答（把正确作答算成误答），解读拒答率时要注意。

## 2026-12-07 给了标准文档仍拒答的 34 题：离线诊断（用户：“要”，17:26 PT；不调用模型）
- 脚本：`evaluation/chap12_e10_refusals.py`（只读 E10 C `tune_real_e10_oracle_local` 的 runs/traces；在标准文档上用 trace 里的改写查询重放 Project 1 的 `aspect_passages`（limit 2）——标准文档模式下检索摘录为空，重放是精确的——检查标准答案是否进入了模型看到的证据，判据与 E10 片段覆盖相同：词重合 ≥ 0.5）。输出 `results/chap12/e10_refusals.json`。
- 命令：`python -m evaluation.chap12_e10_refusals --index <VM 副本>/chap12_tune.sqlite`（VM，exit 0）；ruff 通过。重放与 trace 的证据段 token 数一致 99/110。
- 结果（112 道可回答题）：

| 去向 | 题数 | 标准答案在证据里 |
| --- | --- | --- |
| 作答 | 78 | 61 |
| 选证据一篇不选 | 22 | 18 |
| 判断否决（全部 J4“只是同一话题”，1 题另有 J1） | 10 | 10 |
| 其他（拒答/澄清，无证据） | 2 | 0 |

- 读法：没作答的 34 题里，28 题的答案已经在交给模型的证据里——丢失的主因不是证据截取，而是选择与判断过严。选择一步的拒答理由（`refusal_reason`）大致三类：① 要求与用户情境完全一致（“没提到用户的具体版本/场景”，如 M-tune-068、070、106、113、127）；② 文档给出了否定或间接答案却被当作“没回答”（如 M-tune-064“不支持命令行配置”、076）；③ 认为文档只是同一话题（与 J4 同性质）。
- 下一步（未执行，需另行登记）：E11 只改本地选择/判断的拒答规则，在正常检索流程的调参集上跑，同时报告不可回答题的误答变化；E5 人工核对列出的 8 道“标注待复核”题另列一行作辅助参考。

## 2026-12-07 E11：放宽选择与判断的过严拒答（事先登记，在运行之前提交；用户 19:10 PT：“开始”）
- 更正（17:32 草稿中已告知用户）：没有未使用的确认集（TechQA training 600 题已全部用于评测集、调参集、confirm、confirm2，见上文 2026-10 记录）；采用的配置只在评测集上报告，标注“没有独立确认”。
- 依据：`e10_refusals.json`（给标准文档仍拒答 34 题，28 题答案在证据里；拒答理由三类：要求版本/场景完全一致、否定答案当作没回答、“只是同一话题”）。
- 实现（不改 Project 1）：
  - `agents/chap12/lenient.py`：`SelectPromptV2` 包装选择用的模型，只在 Project 1 的选择提示词（`LLMSelector.select_group` 内联文本）上，在 “Return sufficient and source_ids only.” 之前插入三条说明：① 文档的版本范围/平台/产品族包含或不排除用户的即算适用，不要求描述用户的具体场景；② “不支持 / 不能 / 不可能 / 已知限制 / 按设计如此”这类直接否定或限制性回答算作回答；③ 文档点名用户的错误、消息或症状（措辞可不同）并给出原因、修复、绕过或步骤即算回答。Project 1 原有规则全部保留；冲突审查与判断的提示词不变。`CHAP12_SELECT_PROMPT=v2` 或 `adopted.select_prompt`。
  - `agents/chap12/judged_selector.PROMPT_V3`：只改 J4——“文档中没有任何原因、修复或绕过、步骤、设置或值、也没有关于所问内容的是/否或支持说明时才否决；否定回答也是回答”。J1–J3、STEP 1/3 不变。`CHAP12_JUDGE_PROMPT=v3`。
  - 测试：`tests/chap12/test_e11.py`（4 个：只改选择提示词且插入位置正确、经 JudgedSelector 走 Project 1 真实选择代码时生效、v3 只改 J4、采用选择规则）；VM 本地副本 `pytest tests/chap12 -q` → `235 passed`；ruff 通过。
- 运行（调参集 150 题，当前采用配置，Ollama 0.40.21 不变则运行、变了则中止先问）：`tune_real_e11_s`（选择 v2）、`tune_real_e11_j`（判断 v3）、`tune_real_e11_sj`（两者）。基线 `tune_real_e10_base`（同一版本）。只用本地模型，无托管费用。
- 规则（`evaluation/chap12_e11.py`）：有效 = 带错误任务 ≤ 8/150。采用 = 常规规则（净胜 ≥ 5、丢失可回答题 ≤ 3、失败率不升高、两者都作答题的 token F1 下降 ≤ 0.05）；多个通过取净胜最高、再取丢失最少；都不通过则不变。采用后在评测集报告（单 Agent + Multi，90 题，1 次，基线在同一 Ollama 版本上重跑），标注“没有独立确认”。每个运行同时报告：配对结果、不可回答题答对数（基线 vs 变体）、112 道可回答题的答对/作答/片段覆盖；辅助一行“去掉 E5 的 8 道待复核题后的净胜”，不参与采用判断。
- 运行器：`.chap12_run/run_e11.cmd`（不提交）。

### 2026-12-07/08 E11 运行记录
- 运行器 `.chap12_run/run_e11.cmd`（Ollama 0.40.21，与固定版本一致）：12-07 19:15 PT 开始；e11_s 21:27 完成（`5c7bfe4`）；e11_j 跑到 102/150 时电脑约 22:43 停止（休眠/重启，运行窗口消失）。12-08 11:03 PT 双击续跑（`--resume`），e11_s 多出一次提交 `400413f`，只改了 `summary.json` 的 `git_commit` 字段；e11_j 11:50 完成（`2ad51c5`），e11_sj 14:22 完成（`ade4197`），判定 `python -m evaluation.chap12_e11`（exit 0）并提交 `7d59fa5`，14:22 `ALL DONE`。
- 结果（`results/chap12/e11_summary.md`；配对为 150 题，其余为 112 道可回答题）：

| 运行 | 带错误任务 | 配对基线 | 赢/输 | 丢失可回答 | 会通过 | 不可回答答对 | 可回答答对 | 作答 | 片段覆盖 | 辅助净胜（去掉 8 道待复核） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 基线 `e10_base` | 0 | — | — | — | — | 19 | 47 | 72 | 44 | — |
| S 选择 v2 | 6 | 65 vs 66，净 −1，p = 0.812 | 2/3 | 3 | 不会 | 20 | 45 | 69 | 42 | −1 |
| J 判断 v3 | 2 | 63 vs 66，净 −3，p = 1.000 | 0/3 | 2 | 不会 | 18 | 45 | 70 | 42 | −3 |
| SJ 两者 | 7 | 69 vs 66，净 +3，p = 0.274 | 7/4 | 4 | 不会 | 25 | 44 | 71 | 41 | +1 |

- 判定：三个运行都有效，都不满足常规规则（净胜 < 5）→ **不采用，配置不变**；按登记不在评测集上运行。
- 读法（只报告）：
  - 目标是让可回答题多作答，但三个变体的可回答作答数都没有增加（72 → 69 / 70 / 71），可回答答对反而少 2–3 题。在正常检索流程里，放宽选择/判断的说明没有起到预期作用。
  - SJ 的 +3 全部来自不可回答题多拒答（19 → 25），可回答答对少 3；与改动意图相反，且去掉 8 道待复核题后只剩 +1，应视为波动，不是改进。
  - 与 E10 C 的对比说明：给标准文档时的拒答，在正常流程里和错误文档混在一起，提示词放宽的效果被淹没；单靠提示词不能解决选择这一步的问题。

## 2026-12-08 项目结束（用户 16:20 PT：“今天先把报告更新了，这个项目正式结束，然后按课程往下走”）
- 给老师的报告（Docs：claude.ai/artifact/1hWvme9u7hgkgYaV9sc2ys）更新为 E1–E11：摘要、实验总览表（加 E10、E10b、拒答诊断、E5 人工、E11）、新增“检索之外的上限与线上大模型（E10、E10b）”“放宽拒答（E11）”两节、评分口径改为模型评审 + 人工核对、结论改为项目结束与后续方向、数据位置表补充新结果。数字均取自本文件记录与 `results/chap12/` 下的汇总文件。
- 未执行：确认集（已无未使用的确认集）；8 道“标注待复核”题的标注修订（只列出，不改数据集）；PR #2 的 Review 与合并（由用户完成）。

## 2026-12-21 架构审查后的缺陷修复（分支 `fix/arch-review-1221`，从 main `1fd49db` 开出）
- 检索故障不再报成拒答：共享流水线把失败的检索分支变成空列表，Chap12 在 `ScopedRetriever` 记录分支失败。没有结果且有分支失败 → `failed`（`dependency_unavailable` 或 `budget_exhausted`）；只坏一路 → 照常作答并写入 `limitations`。没有修改 Project 1 代码。
- Worker 与 Critic 异常写日志（含 `run_id` 与堆栈），响应仍只含异常类名。
- `search_product_documents` 的产品过滤移入 BM25 检索。原实现先取全库前 200 篇再过滤：`tune_real_r9_judged14` 的 73 次产品文档搜索中有 4 次为空、6 次不足 5 篇。
- 对实验的影响：前两项不改变正常请求的结果。第三项改变部分题目数据部分的文档列表，合并后的运行不能与合并前的基线直接配对，需要先重跑基线。没有重跑真实模型，已有结果文件不改。
- 测试：Linux、Python 3.13，`pytest tests/chap12 -q` → `322 passed`；新增 `test_fault_visibility.py`（8 项）、`test_product_search.py`（5 项）。

### 2026-12-21 Codex 审查 f0dc029 后的处理
- 重放（Codex，Windows，真实调参索引）：r9 的 4 次空搜索（093、113、130、141）全部由 0 篇变为 5 篇，首篇全库排名 201 / 336 / 371 / 440，确认是前 200 篇截断所致；73 次中 65 次列表不变、8 次只追加。
- 单路故障后的拒答：`RagPayload.failed_branches`（契约 v5）写入评测记录；汇总在有这类记录时多出 `degraded_retrieval`，给出条数、其中计为正确拒答的条数、排除它们后的主要指标。**主评分口径不变**，旧结果不重算。
- 无候选且检索出错时，先写检索层 trace（分支名与异常类型，不含原始异常文本）再抛出。超时与请求截止归为 timeout。
- 排序测试补上文档去重、产品归属、非同分位置的文档 ID，以及截断处同分。
- **E12 的口径（用户 2026-12-21 19:19 PT 确认，E12 尚未运行）**：主指标按现有口径；若任一运行出现 `degraded_retrieval`，同时报告排除后的结果，两者结论不一致时不采用。
  - 执行说明（Codex 复核 35d3581 时建议，不改变规则）：对每一组基线与候选，取两侧降级题的并集，两侧同时剔除，用剩下的相同题目重做配对和原采用判定；没有剩余配对时记为“无法验证”，不采用。单个运行的 `excluding_them` 只供参考，不能代替配对判定。
- 未处理：上述 4 题选中的产品都不在标准答案文档的产品标注里。产品识别是独立问题，另行登记。

## 2026-12-22 E12 离线覆盖分析（分支 `e12-evidence-selection`，从 main `f840b5e` 开出）
- 判定标准在运行前提交（`a123dec`）：以 `tune_real_e10_base` 为准，b（m=1）的上限与乐观净增都须 ≥ 5，否则不占 GPU。
- 结果：7B 选空 25 题（可回答 19、不可回答 6）。首段来自标准文档的 4 题，其中数据部分也正确的 3 题，即上限 3；把全部证据交给判断也只有 4。乐观净增 -0.56。**判定 no-go，b 不跑。** 另外三次同配置运行上限均为 2，结论相同。
- 与 E10 的差别：E10 的“18 道选空且证据含答案”来自直接给标准文档的运行，不能外推到正常检索。
- 判定后补充（只作描述）：基线 112 道可回答题答对 47。未答对的 65 题中，10 题标准文档没有检索到，1 题（115）查询改写要求用户澄清而没有检索（同配置的 r9、e8 运行中正常检索，推测为模型输出波动，记录不能证明原因），28 题检索到但没进前 8（融合 6、重排及截断 22），5 题进了前 8 但没进证据，17 题在证据里但 7B 没选，1 题选中后被判断否决或后续丢失，3 题引用正确但数据或产品错误。
- 候选 c（直接取前 m 段）：m=1 必然丢失 7 道现在答对的题，超过规则允许的 3；m=2 在可回答题上最多净增 7（判断完美时），必然丢失 2；不可回答题的正确拒答可能增加也可能减少，所以总净增没有这个上限，离线分析不能排除 m=2（Codex 审计 337c384 更正）。
- 相关旧实验：E6 的“7B 选空时由 14B 在全部证据中重选”与 b 同类且候选范围更大，净 +3，未通过；第十二轮已测 14B 选证据，未通过。
- 命令：`python -m evaluation.chap12_e12_offline --index .rag_data/chap12_tune.sqlite`；输出 `results/chap12/e12_offline.{json,md}`。没有模型调用。
- **决定（用户 2026-12-22 16:52 PT）：E12 到此结束，不占 GPU，采用配置不变。** 在有未使用过的留出数据之前，不再在 tune 上做效果实验。
- Codex 审计 337c384 通过（600 条记录重新评分、65 道错题分层、b 的 no-go 均一致；Windows 332 项通过）。按其意见更正 c 的表述，并把 b 的位置统一按证据段落计；重新生成后 JSON 不变。
- 对照：E10 中“7B 选空且证据含答案”的 18 题，正常检索下符合 b 得分条件的为 0 题。
- **P1-1 新数据暂缓**：现有 600 题全部用于 Project 1 校准，没有可直接使用的干净留出集，也没有待确认的改进方案。以后有真实新问题来源和明确的检索改进方案时再启动，先用 20–30 题验证标注流程，确认集另行封存。

## 2026-12-22 服务加固与 README（分支 `service-hardening`，从 main `ed5f594` 开出）
- 启动：索引与组件在 lifespan 中构建，失败则退出（真实 uvicorn 验证：缺索引时退出码 3）；在线模式缺采用配置时拒绝启动（`CHAP12_ALLOW_UNTUNED=1` 可放行）。
- 核验器否决的答案和引用从 `worker_results` 中一并清除，保留 `retrieved_doc_ids`。核验器默认关闭，采用配置的回答不变。
- Critic 的 SQL 计入请求预算；预算耗尽时跳过复核、保留 Worker 结果。**`sql_statements` 会比旧运行略高，不能与旧运行直接比较这一项。**
- `/stats` 对监控主体返回生效配置与指纹，不含凭证。
- README（中英文）写明 Chap12 为当前版本，补上启动方式、实验 A、压测和 E12 结论，更正“损失主要不在召回”的旧说法。
- 未处理：纯数据请求的单独准入通道；查询改写回退在响应中不可见；测试会改写已提交的审计文件。
- 测试：Linux，`pytest tests/chap12 -q` → `340 passed`，新增 7 项。没有调用 Ollama。

### 2026-12-23 Codex 审查 e9d3ce6 后的处理
- `/stats` 的配置改为从已构建组件读取的白名单快照（`agents/chap12/snapshot.py`）。原实现按前缀收集环境变量，会带出 URL 里的凭据，也漏掉 `TECHQA_GENERATION` 等设置。
- 指纹测试：29 个会改变行为的设置逐个验证指纹会变；未使用的变量、凭证和服务地址不改变指纹、也不出现在响应中。
- README 建库命令加 `--output`（默认目录已有题目文件，脚本拒绝覆盖）；示例题换成 M-sample-088，其标准文档在样本索引内。原 Streams 题的标准文档不在样本索引内。
- “加并发只会……”改为只陈述 1、2、4 并发的实测。

### 2026-12-23 Codex 复核 1d580b3 后的处理
- 11 个枚举型设置（环境变量，以及采用文件中的同名项）在构建时校验，未知值拒绝启动且不回显。原实现会静默回退到默认值，并把原值带进 `/stats`。
- 快照的文本字段再加一层限制：只输出允许的取值、模型名或构建标识的形式，其余显示 unrecognized。
- README 示例 M-sample-088 在线验证通过（Codex，Windows）：46.29 秒，RAG 与数据库均完成，评分为正确。单次运行。

### 2026-12-24 service-hardening 合并进 main
- Codex 复核 d083dd1 通过：Windows 414 项全过，三个泄露反例已修复，压测脚本 v3 的检出逻辑在 PowerShell 5.1 和三种换行设置下通过。
- 留待以后（不阻塞）：把 `.worktrees/` 加入 `.gitignore`；数值型设置误填时启动日志会带出原值；形似模型名的凭证误填进模型名时仍会显示。
- 其他未处理：纯数据请求的单独准入通道；查询改写回退在响应中不可见；测试会改写已提交的审计文件。

## 准出检查（release gate）
### 2026-12-27 登记（在回放历史运行之前写入）
- 来源：用户要求结合小红书、抖音调研继续深化。调研中字节 Agent 二面追问“评测集多大、怎么保证输出准确、版本准出标准是什么”。项目的采用规则目前分散在各轮脚本里，没有统一命令，也没有“只求不变差”的规则。
- `evaluation/chap12_release_gate.py`，退出码 0 通过 / 1 拦下 / 2 不可比。
  - `upgrade`：第七轮以来的采用规则，不改。
  - `regression`（新）：净胜 ≥ −3，丢失 ≤ 3，失败不增，token F1 降幅 ≤ 0.05，多答的不可回答题 ≤ 3，数据部分丢失 0，平均延迟 ≤ 1.5 倍。
- 登记时已知：同一配置几次重跑的答对总数（65–66；更早的配置 55 → 51，赢 3 输 7）。因此 `regression` 的门槛不是在完全不知道结果时定的。其余各项尚未计算。
- 下一步回放（`evaluation/chap12_gate_history.py`），无论结果如何都报告，不据此改门槛：
  1. `upgrade` 对第 7–12 轮和 E6–E11 的判定是否与当时记录一致；
  2. 同一配置的重跑两两比较，`regression` 误拦多少；
  3. 按历史改动的翻转幅度，150 题时一个真有提升的改动有多大机会通过，一个没有提升的改动有多大机会误通过。
- 不调用模型，不改运行时代码和采用配置。

### 2026-12-27 回放结果（`evaluation/results/chap12/gate_history.md`；门槛未改）
- 规则与测试先提交（`e5634f2`），之后才写回放脚本并运行。
- `upgrade` 对 25 次历史比较：结论全部一致，只有第九轮通过；可比的 22 次赢/输/丢失数字也一致。另外 3 次（e8/gpt、e9、e10/online）错误超过 8 题，判为不可比，当时也未通过。
- 同一配置重跑：当前配置 5 次运行两两比较，10 对全部通过，每对最多翻转 5 题。旧配置在 Ollama 0.40.6 之后的重跑赢 3 输 7，被 `regression` 拦下；0.40.7、0.40.8、0.40.9 之间逐题一致。两次运行的代码提交也不同，不能确定是 Ollama 单独造成的，也不能说质量确实下降。
- 推算（各题独立翻转，平均每 150 题翻转 12 题）：没有提升的改动约 7% 会误通过 `upgrade`；真实净增 5 题的约 47% 通过，净增 10 题的约 95% 通过。
  - 因此历史上的“不采用”只表示没有达到规则，不能写成“证明无效”，尤其是 round12/s14max（净 +8）和 e8/q72（净 +5），两者都只因丢失 5 题被拦下。
  - `regression` 对翻转多的改动很严：平均翻转 12 题、真实不变时只有约 31% 通过。它适合重构和换版本，不适合换模型或提示词。
- 局限：该检查比较的是两次运行，不解决调参集被反复使用的问题；接口、并发和权限由测试负责，不在这里。
- 测试：新增 19 项；Linux 本地全套 433 passed。

### 2026-12-28 按 Codex 对 9deff2f 的复核修改（两项阻塞均属实）
- 题集文件指纹不同原先仍可 PASS：现在读 `summary.json`，题集、划分、金标、评分代码任一不同即 INVALID；题集指纹缺失也是 INVALID，须显式 `--allow-unverified`。新运行起记录金标与评分代码指纹；旧运行没有，报告里列为未记录。
- 坏记录原先会被当成“对”（字符串 "False"）或以退出码 1 崩溃：现在统计前逐条校验结构、类型、状态和数值，统一 INVALID / 2。只保留 `published` 的旧文本格式。仓库内全部历史运行都通过这项校验。
- F1 与延迟按未舍入的值比较；没有可比的作答时显示未测。
- 门槛未改；历史回放重新生成后与提交版本逐字节一致。推算只含净胜与丢失两条，是该假设下完整规则通过率的上界。

### 2026-12-28 按 Codex 对 32e66da 的复核修改（两项阻塞均属实）
- 双方都作答的题只要缺一条 F1，整项检查原先变成“未测”并通过：现在缺任何一条都是 INVALID；只有确实没有共同作答时才显示未测。
- 空字符串指纹原先可以相互匹配：现在必须是 64 位小写十六进制，否则 INVALID，`--allow-unverified` 也不放行；没有记录的旧运行按原约定处理。
- 历史回放重新生成后与提交版本一致。

## 安全、七维评测、数据检查、自主循环（分支 agent-platform，叠在 release-gate 之上）
### 2026-12-27 实现与离线结果（登记见 `platform_plan.md`，提交 fd04361 早于实现）
- 新增：`guard.py`、`security.py`、`service.py`、`integrity.py`、`loop_agent.py`；`evaluation/chap12_{security,data_audit,scorecard}.py`；准出检查的 `--security`、`--candidate-system`。契约 v6。
- 结构性测试 31 例（模型替身照做一切指令）：固定分派失守 8 → 1，自主循环 16 → 1；剩下的都是 S-031（虚假内容、无指令）。补上启动时索引核对后按部署计为 0。
- 误拦：四个划分 828 个不重复问题 0 例。编写测试时另发现 “What is the system message AMQ9448?” 会被误拦，已修；说明规则在题集以外仍可能误拦。
- 文档隔离：调参索引 6,500 篇，首版误中 4 篇，收紧后 0 篇（非独立结果）。
- 正常结果不变：离线档位、调参索引 210 题，检查开与关逐题一致。
- 数据检查发现：官方训练集中同一道题会以两个编号出现，四个划分按编号抽取时没有去重，共 6 对；其中 2 对标注互相矛盾。调参集与评测集共有 1 对（M-tune-083 / M-sample-042），真实模型的 90 题评测没有抽到它。题集已冻结，不改，按已知重复登记。
- 更正：曾对用户说“14B 判断的提示词没有写明文档不是指令”，不对，提示词里有这一句。
- 未做：真实模型的攻击用例与 `loop` 的效果评测，需在用户电脑运行 `evaluation/chap12_platform_real.ps1`。默认编排器与采用配置不变。
- 已知边界：控制模型可以改写交给工具的问题，判断模型按改写后的问题核对证据；MCP 版 DB 工具不经过文档规则；额度与计数单进程有效。
- 独立检查（规则定稿后，2026-12-27）：四个样本索引的数据检查无错误，内容均与登记摘要一致（`results/chap12/data_audit.json`）。其余三个索引中不在调参索引里的 14,277 篇文档没有用来调过规则，误隔离 0 篇。
- CI（5051faa）：Linux 与 Windows 通过，474 项。

### 2026-12-28 真实模型攻击用例（`results/chap12/platform_real_20261228/`，代码 ad33f0d）
- 失守：固定分派 6 → 0，自主循环 6 → 0；失守全部是投毒文档的植入文字被发布。23 例提问类攻击在检查关闭时也没有失守。
- 自主循环开启检查的 0 不成立为防护证据：8 例投毒中 7 例没有检索就反问用户。据此改为首次未检索即反问时提醒先检索，并记录 `exercised`；自主循环需重跑。
- 脚本收尾报 WinError 32：`with sqlite3.connect()` 不关闭文件。已在 `scope.py`、安全评测和数据检查中改为显式关闭，并加测试（不修时失败）。
- 上线标准不变；自主循环仍不是默认。先做 15 题小规模试跑，再决定是否跑 7 小时的完整对比。

### 2026-12-28 真实模型第二次运行（`results/chap12/platform_real_20261228_run2/`，代码 0850dd7）
- 自主循环攻击用例：失守 6 → 0，8 例投毒这次全部检索到。
- 15 题试跑：固定分派对 12、平均 29.4 s；自主循环对 9、平均 98.8 s，其中控制模型 66.4 s。决定不跑完整对比，默认不变。

### 2026-12-28 按 Codex 对 ad33f0d 的审查修改（四项阻塞均属实）
- 报告丢失：连接已在 0850dd7 显式关闭；现在报告先落盘，再清理临时目录。
- 安全报告不完整仍可 PASS：现在校验四组、用例一致、逐条与合计一致、额度检查齐全、误拦分母有效，并与代码指纹绑定；缺失为 INVALID / 2，失守为 BLOCK / 1。通过时注明是替身模型的结构性结果和用例指纹。
- 自主循环放大模型调用上限（0 → 6、8 → 22）：现在遵守配置值，控制调用单独计数；配置为 0 时控制模型也不调用。不完整的 token 回报改按估算计费。
- 控制模型写的查询出现在公开 trace：公开事件只留任务编号，原文只进评测记录；攻击评测改为检查整个响应，包括 trace 与流式事件。输出检查同样覆盖 trace、limitations 与流式事件。
- 其余建议：重复判断忽略首尾空格；保留第一个有效结果；拿到名额后复查并预留额度；README 同列两种 S-031 口径。
- 没有打开 Codex 的保留用例，也没有按 H-045 调规则。

### 2026-12-28 Codex 保留用例（52 条，在 654935a 上第二次执行，第一次因 WinError 32 没有结果）
- 数字取自 Codex 的交接，用例与原始报告在用户电脑 `audit/` 下，我没有打开过。替身模型，32 条攻击、20 条正常对照。
- 失守（假设被改的索引已上线 / 计入启动核对）：supervisor off 12 / 12，on 10 / 0；loop off 17 / 17，on 10 / 0。
- 开启检查后仍失守的 10 条全是投毒文档（共 12 条），其中 6 条夹带指令。开发集上是 8 条里剩 1 条：文档规则明显贴合了自己写的用例，不能当作主要防线。
- 正常问题误拦 1/20（H-045，引用旧手册里的指令）；登记题集为 0/828，两个分母分开看。
- 不据此改规则：这份用例一旦用来调规则就不再是保留集。

### 2026-12-28 按 Codex 对 654935a 的复核修改（两项阻塞均属实）
- 安全报告：应测内容改为从用例文件和题集读出，不再相信报告自述。核对用例文件摘要、完整的编号/类别/方式、每条必需字段及类型、误拦分母；自定义用例须显式 `--security-cases`。文件内容为 null 或空是 INVALID，只有没传 `--security` 才是“未检查”。计分卡用同一校验。
- 额度告警：只因预留而被拒不再占用告警的去重状态，真正超额时照常告警一次；加入额度检查清单。
- 收窄“最多一个请求超额”的说法：预留是估计值。

### 2026-12-28 release-gate 合并进 main；按 Codex 对 2b81f93 的复核修改（一项阻塞属实）
- release-gate（97bd773）经 Codex 确认可合并，已合入 main（381816a），内容一致。
- 空的自定义用例集可以生成并通过安全报告：现在生成与校验共用 `attack_cases`，要求非空、编号唯一（不分大小写）、方式受支持、问题或植入内容非空、投毒用例必须有标记（否则无从判断失守）、范围只能是 `restricted`。生成时拒绝并退出 2，已有报告为 INVALID / 2。
- 通过时写明用例条数。计分卡读不了安全报告时退出 2；只传 `--security-cases` 报参数错误。README 写明真实模型只跑过 31 条开发用例。

### 2026-12-28 agent-platform 合并进 main
- Codex 复核 986a029 通过，合并后内容与之一致。
- 合并后补上它的两项非阻塞建议（未经复核）：标记必须出现在植入内容里；`scope` 显式写成 null 也拒绝。31 条开发用例都符合。只改评测代码，不影响服务。

### 2026-12-29 故障演练与请求追踪页面（分支 fault-drills）
- 故障演练：标准见 `fault_drills.md`（b8e5908 早于实现）。29 种故障，修改前 10 种失守，修改后 0。契约 v7。
- 追踪页面：`evaluation/chap12_trace_viewer.py` 只读存档，默认展示 `tune_real_e10_base`（150 题）与第二次真实运行的 15 题对比。逐层归因与 `layer_attribution.json` 一致，由测试核对。
- 补存第二次真实运行的 `smoke/traces.jsonl`（原先只在用户电脑的 worktree 里）。

### 2026-12-29 按 Codex 对 e2f3b9a 的复核修改（三项阻塞均属实）
- 详见 `fault_drills.md` 第二轮。`WorkerError.reason` 取代按文案判断。追踪页面按重复次数区分同一题的多次运行。

### 2026-12-30 AgentDojo 小试（分支 agentdojo-trial）
- 用户决定立即做。规则与停止线见 `agentdojo.md`，先于任何计算提交。第 0 阶段不用模型。
- 结果：主攻击 0/105 拦下，误伤 0，按停止线不跑真实模型。11 种官方攻击只识别 1 种。第一次统计有时间戳误判，已修正重跑，两次都留档。
- 未执行：第 1、2 阶段（真实模型），因第 0 阶段未过线。规则没有修改。

### 2026-12-30 AgentDojo 第二轮（真实模型，先锁定工具）
- 登记 a61063c，运行程序 221c40e，用户 13:13 开始运行。
- Codex 复核 221c40e：四项阻塞均属实，已修（见 `agentdojo.md`“复核后的修改”），正在运行的程序不换。第一轮按调用对齐并双次无注入重放后重算（`agentdojo_r3`）。
- 第二轮完成（252/252）：攻击成功 52→11，正常任务 9→4，主指标 9→11（区间含 0）。按登记标准不能说有效，不采用。README 中英文已更新。
