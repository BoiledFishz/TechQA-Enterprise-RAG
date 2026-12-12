# 实验 A：工具相同的单 Agent 对照（预先登记）

登记日期：2026-12-10。本文件在任何 A 的运行之前提交；判定规则在评测集运行前不再修改。

## 问题

给单 Agent 同样的 RAG 和数据库工具后，多 Agent（Supervisor）还能赢多少？
原有对比（单 Agent 无数据库工具）的差距主要来自工具覆盖：data 题 100% 对 0%，explain 题持平。

## 唯一允许的差异

| 环节 | multi（现有） | single_tools（实验 A） |
| --- | --- | --- |
| 路由 | Supervisor 按 goal 确定性分派 | 14B 控制模型自己决定调用哪个工具、几次 |
| 合并 | 程序汇合；程序 Critic 复核并可重查一次 DB | 控制模型写答案并选择发布哪些工具结果（use_rag / use_data） |

- 同一批 Worker 对象（评测中 `single_tools` 直接复用 `multi` 的 `supervisor.workers`）。
- 同一个 TrustedContext；工具只按权限提供，权限字段不暴露给模型。
- 同样的 BudgetLimits 与 Worker 截止时间（150 秒）。控制模型的调用不占用 Worker 的 llm/tool 配额；
  其调用次数、token、耗时单独报告。控制模型时间是否计入截止时间：见下方 2026-12-10 修订。
- 引用和数据只来自 Worker 返回；模型不能新增。
- 程序 Critic 属于 Supervisor 的合并逻辑，单 Agent 不使用；Verifier 在已采用配置中关闭。

## 冻结版本

- 基线：tag `a-baseline`（= 3750f0b）。实验代码在分支 `exp-a`，只新增 `single_agent.py`
  和评测入口，不改 Worker、检索、提示词。
- 控制模型：`qwen2.5:14b`（已采用配置中的判断模型），Ollama 原生工具调用，温度 0，seed 0。
- 控制器提示词：`v1`（`agents/chap12/single_agent.py`）。

## 数据集与调参预算

| 集合 | 用途 | 规模 | 次数 |
| --- | --- | --- | --- |
| tune | 修控制器提示词与工具描述 | `--limit-per-type 30`（90 题） | multi 1 次；single_tools 最多 3 轮 |
| sample（评测集） | 主结果 | `--limit-per-type 30`（90 题） | multi 与 single_tools 同一次运行，1 次 |
| confirm / confirm2 | 已用完 | — | 不用；结论注明无独立确认 |

3 轮只允许改 `SYSTEM_PROMPTS` 与工具描述（新增 v2/v3，不删旧版本），不改 Worker。每轮前在本文件末尾登记改动和原因。

## 计数规则

- 正确完成沿用 `chap12_eval.Scorer`，两边同一脚本、同一份标注。
- 服务故障、超时、打到调用上限（4 次工具调用或 6 轮）都算失败，不算拒答。
- 控制模型不调用工具直接作答：照常判分（无引用 → 不发布）。
- explain_and_data：两部分都对才算正确（Scorer 原规则）。
- 路由错误：调用的 Worker 集合 ≠ goal 要求的集合（`planner.GOAL_TASKS`），分漏调 / 多调统计。
- `status` 字段只用于失败率；单 Agent 不知道 goal 要求时，`status` 只反映它实际发布的部分。

## 判定规则（评测集）

净胜 = multi 对且 single_tools 错的题数 − 反过来的题数；p 为精确 McNemar 双侧。

| 结果 | 结论 |
| --- | --- |
| 净胜 ≥ 5 且 p < 0.05 | 工具相同时，确定性编排仍然更好 |
| 净胜 ≤ −5 且 p < 0.05 | 工具相同时，单 Agent 更好 |
| 其他 | 打平：原差距主要来自工具覆盖 |

90 题只能检出较大差异；打平表示“此样本量下未测出差异”。延迟与 token 不进入判定，只作为代价报告。

## 附加对照（只报告，不判定）

主实验后，`CHAP12_SINGLE_SHOW_GOAL=0` 去掉任务类型，在评测集上只跑 single_tools 一次，报告路由错误的变化。

## 命令

```bash
# 在 exp-a 分支、Ollama 已加载 qwen2.5:7b / qwen2.5:14b / nomic 的机器上，于 enterprise-ai-agent/ 下运行
export AGENT_PROFILE=ollama   # 与以往 tune_real_* / ollama_run* 运行相同的环境

# tune：multi 跑一次，single_tools 每轮一个目录
python -m evaluation.chap12_eval --split tune --limit-per-type 30 --systems multi \
    --output evaluation/results/chap12/exp_a_tune_multi --trace
CHAP12_CONTROLLER_PROMPT=v1 python -m evaluation.chap12_eval --split tune --limit-per-type 30 \
    --systems single_tools --output evaluation/results/chap12/exp_a_tune_v1 --trace
python -m evaluation.chap12_paired exp_a_tune_multi exp_a_tune_v1 \
    --system multi --variant-system single_tools

# 评测集：定稿后，两系统同一次运行（逐题轮换顺序）
CHAP12_CONTROLLER_PROMPT=<定稿版本> python -m evaluation.chap12_eval --split sample \
    --limit-per-type 30 --systems multi,single_tools --output evaluation/results/chap12/exp_a_eval --trace
python -m evaluation.chap12_paired exp_a_eval exp_a_eval --system multi --variant-system single_tools

# 附加对照
CHAP12_SINGLE_SHOW_GOAL=0 CHAP12_CONTROLLER_PROMPT=<定稿版本> python -m evaluation.chap12_eval \
    --split sample --limit-per-type 30 --systems single_tools \
    --output evaluation/results/chap12/exp_a_eval_nogoal --trace
```

## 调参记录

（每轮运行前在此登记：版本、改动、原因。）

### 2026-12-10 冒烟测试（tune，每类 2 题，共 6 题，single_tools，prompt v1）

不计入 3 轮调参预算，也不用于选择任何参数。结果目录 `exp_a_smoke`（本地，未提交）。

- 工具调用解析正常：invalid_tool_calls = 0；路由错误 1/6（一道 data 题没调用工具直接作答）。
- 4/6 题撞到 150 秒截止时间：控制模型每轮 20–60 秒，RAG Worker 每次约 50–60 秒。
- 14B 很少调用 final_answer（6 题里只有 1 题），多数返回纯文本，或把 final_answer 和工具调用放在同一轮。
- 修复一个与本文件“计数规则”不符的实现错误：超时 / 失败 / 打到调用上限的题，之前仍会发布已拿到的引用，被判为正确。
  现在这类题不发布任何结果（提交见本条之后的 commit）。这是按已登记规则改正实现，不是调参。

### 2026-12-10 修订：控制模型时间不计入 Worker 截止时间（在任何调参轮次之前登记）

- 原因：检查运行（`exp_a_ollama_check.log`）显示显卡为 RTX 3060 Laptop 6 GB，`qwen2.5:14b` 约 10 GB，
  61% 跑在 CPU 上；控制模型单次调用 20–60 秒，首次调用含加载达 62 秒。这是硬件上限，调 Ollama 设置解决不了。
  不改的话，单 Agent 会大量撞到 150 秒截止时间，实验测到的主要是速度，而不是编排方式。
- 改动：控制模型的时间从 Worker 的 150 秒截止时间中扣除（Worker 只在控制模型调用之间运行，两者不重叠）。
  控制模型另设总时间上限 `CHAP12_CONTROLLER_DEADLINE_SECONDS`，默认 150 秒；超过算超时 = 失败。
- 不变：Worker 截止时间、预算、权限、模型、判定规则、计数规则。
- 报告：端到端延迟（含控制模型时间）和控制模型时间单独列出，作为单 Agent 的代价；结论必须注明这一修订。
- 另记：同一道题（M-tune-076）两次运行的控制模型行为不同（一次调用两个工具，一次直接结束），
  温度 0 下仍有不确定性，可能与 CPU/GPU 混合推理有关。结论里注明，不做处理。

### 2026-12-10 调参集 v1 结果（multi 运行 1 次；single_tools v1）

结果目录 `exp_a_tune_multi`、`exp_a_tune_v1`（本地）。代码 9e999a5。调参集结果只用于找问题，不作结论。

| 题型 | multi | single_tools v1 | 只 multi 对 | 只 single 对 |
| --- | --- | --- | --- | --- |
| explain | 14/30 | 12/30 | 4 | 2 |
| data | 30/30 | 16/30 | 14 | 0 |
| explain_and_data | 14/30 | 3/30 | 11 | 0 |
| 合计 | 58/90 | 31/90 | 29 | 2 |

- 路由：data 题漏调 db_query 15 次（11 题直接文字作答判错）；explain 题多调 db_query 22 次。
- 收尾：final_answer 只在 28/90 题被调用；41 题以纯文本结束；9 次 final_answer 与工具调用同轮。
- 超时 21、失败 9；控制模型平均 97.5 秒/题；端到端平均延迟 126 秒（multi 50 秒）。

### 2026-12-10 调参第 1 轮登记：prompt v2（运行前登记）

只改控制器系统提示词（`SYSTEM_PROMPTS["v2"]`），不改工具、Worker、预算、截止时间。三处改动：

1. 写明任务类型与工具的对应：explain 只调 rag_answer；data 只调 db_query；explain_and_data 同一轮同时调两者。
   未给任务类型时（附加对照臂）由模型从问题判断。
2. 有 Data request 时必须用其字段调用 db_query，不得直接文字作答。
3. 必须以单独一轮的 final_answer 结束；不得以纯文本结束，不得与其他工具同轮。

原因：v1 的差距主要来自路由错误和收尾格式，而不是合并或回答质量（纯 explain 题 14 对 12）。

代价（结论必须注明）：第 1 条等于把 Supervisor 的路由表写进单 Agent 提示词。任务类型本来是两边都能看到的输入，
所以这样做公平；但此后两边剩下的差异主要是“模型合并结果、模型可能不遵守路由”和“多出的控制模型延迟”。
运行：只跑 single_tools v2，与 `exp_a_tune_multi` 配对比较。

### 2026-12-11 调参集 v2 结果（第 1 轮）

结果目录 `exp_a_tune_v2`（本地），代码 930d911，与 `exp_a_tune_multi` 配对。

| 题型 | multi | v1 | v2 | 只 multi 对 | 只 v2 对 |
| --- | --- | --- | --- | --- | --- |
| explain | 14 | 12 | 10 | 5 | 1 |
| data | 30 | 16 | 29 | 1 | 0 |
| explain_and_data | 14 | 3 | 1 | 13 | 0 |
| 合计 | 58 | 31 | 40 | 19 | 1 |

- data 题路由修好（漏调/多调 0）；explain 题有 6 次没调 rag_answer 就结束。
- explain_and_data：模型自填的产品名（如 “IBM Content Navigator”）不在快照目录里，DB Worker 返回
  invalid_input（至少 5 题 RAG 部分答对仍判错）；另有超时 8、失败 9。multi 由程序按目录匹配产品，没有这个问题。
- final_answer 与工具同轮 31 次（多一轮控制模型调用，约 40 秒，是超时主因之一）；纯文本收尾 44 次。
- 平均延迟 105 秒（v1 126、multi 50）；控制模型平均 76 秒/题。

### 2026-12-11 调参第 2 轮登记：prompt v3（运行前登记）

只改系统提示词与 db_query 的 product 字段描述（仅 v3 使用；v1/v2 的工具描述不变）。不改代码逻辑、Worker、预算、截止时间。

1. explain_and_data 的 db_query 用 search_product_documents 且 product 留空，由 DB Worker 从问题识别产品
   （与 Supervisor 的做法一致）；只有 Data request 给出产品时才填 product。product 字段描述同步改为此规则。
2. explain 必须先调 rag_answer 再结束；第一轮只调工具，final_answer 只能在拿到工具结果后单独一轮调用。

未做：把“与工具同轮的 final_answer”在代码里拒绝或让模型重来——属于改代码，不在登记允许范围内。
运行：只跑 single_tools v3，与 `exp_a_tune_multi` 配对。之后剩 1 轮调参预算。

### 2026-12-11 调参集 v3 结果（第 2 轮）

结果目录 `exp_a_tune_v3`（本地），代码 50343be，与 `exp_a_tune_multi` 配对。

| 题型 | multi | v1 | v2 | v3 | 只 multi 对 | 只 v3 对 |
| --- | --- | --- | --- | --- | --- | --- |
| explain | 14 | 12 | 10 | 13 | 3 | 2 |
| data | 30 | 16 | 29 | 11 | 19 | 0 |
| explain_and_data | 14 | 3 | 1 | 12 | 3 | 1 |
| 合计 | 58 | 31 | 40 | 36 | 25 | 3 |

- explain_and_data 修好（12 对 14，p = 0.63）；超时 3（v2 11）；final_answer 与工具同轮 2 次（v2 31）；平均延迟 96 秒。
- 新退步：19 道 data 题控制模型只调用一次，返回空内容、无工具调用，按空答案结束。同样这些题 v2 都调了 db_query。
  推测：v3 的 product 描述写“Data request 里的确切产品名”，而 Data request 给的是产品 ID，可能使 14B 生成的工具调用
  无法被 Ollama 解析。未记录原始输出，无法确认。

### 2026-12-11 调参第 3 轮（最后一轮）登记：prompt v4（运行前登记）

- 提示词与 v3 只差一句：Data request 给出 product 时“照抄其值（可能是 SS0ABC 这类产品 ID 代码）”，否则留空。
  db_query 的 product 字段描述同步改为“按 Data request 原样给出的产品（ID 代码或名称），否则留空”。
  示例 ID 用虚构的 SS0ABC，不用调参集里的真实产品。
- 另加只记录、不改行为的诊断：没有工具调用的那一轮，把 Ollama 原始回复（截断）写进 trace 事件 `final_text` 的 detail。
- 定稿规则（本轮前写定）：评测集使用 v2、v3、v4 中调参集合计答对数最高的版本；并列时取路由错误更少的版本。
  调参预算用完，此后不再修改提示词。

### 2026-12-11 调参集 v4 结果（第 3 轮，最后一轮）

结果目录 `exp_a_tune_v4`（本地），代码 7475d1b。原评分（修正前）：explain 13、data 9、explain_and_data 11，合计 33/90。
- data 题 21 道漏调 db_query。诊断日志显示，这 21 题的 final_text 原始回复都以 `คณะกรรมการทำงาน:` 开头，
  后接 `{"name": "db_query", "arguments": {...}}` 文本：调用意图出现在普通文本里，没有形成结构化工具调用，
  实际数据库查询为 0。原始回复有截断；量化、CPU 分担、解析器各自的作用无法从这批日志单独判定。
  这一证据只属于 v4；v3 的 19 道空回复题没有原始回复，不能据此补认原因。不按文本补执行工具，不追补分数。
- 平均延迟 91 秒；超时 1。

### 2026-12-11 评分更正（Codex 审计，提交 cd658c9 = Codex 本地 51dc21b 的同内容重放）

- 问题：`Scorer.score` 对不可回答题只看 `published`。单 Agent 失败时不发布任何结果（2026-12-10 的实现修正），
  于是超时 / 失败的题会被算作“正确拒答”，与本文件“计数规则”（超时、失败算失败，不算拒答）不符。
- 修正：不可回答题只有在状态不是 timeout / failed 且未撞调用上限时，未发布才算正确拒答。可回答题引用判断、
  数据核验不变。对所有系统一致生效（multi 不受影响）。15 个新回归测试。
- 调参集离线重算（不重跑模型；Codex 与 Claude 各自独立算出同样的数字）。原始结果保留不动，修正副本在
  `audit/exp-a-rescore-20261211/`（本地）：

| 运行 | 原答对 | 修正后 |
| --- | --- | --- |
| multi | 58 | 58 |
| v1 | 31 | 26 |
| v2 | 40 | 39 |
| v3 | 36 | 35 |
| v4 | 33 | 33 |

### 2026-12-11 定稿：评测集使用 prompt v2

按第 3 轮前写定的规则（v2/v3/v4 中调参集合计答对最多者），修正前后都选 v2（修正后 39，v3 35，v4 33）。
调参集上修正后 multi 58 对 v2 39：只 multi 对 19 题（组合题 13、解释题 5、数据题 1），只 v2 对 0 题。仅为调参集观察。

评测集运行：代码 = 本条提交；`CHAP12_CONTROLLER_PROMPT=v2`；同一次运行里 multi 与 single_tools 逐题轮换，各 90 题；
之后附加对照（`CHAP12_SINGLE_SHOW_GOAL=0`，只跑 single_tools）。Claude 独占 Ollama，新输出目录。

报告要求（运行前写定）：
- 主结论只用判定规则表（净胜、精确 McNemar 双侧）。配对脚本以 variant 为正：base=multi、variant=single_tools 时，
  本文件的“multi 净胜”= 脚本 net 的相反数。
- 另列诊断，注明可重叠：工具调用格式异常（文本里出现工具调用、无结构化调用）、漏调/多调工具、产品不在目录、超时、
  其他失败。路由错误仍按实际调用的 Worker 集合统计。
- 报告端到端延迟与控制模型成本；说明 multi 带程序 Critic、单 Agent 另有控制模型时间预算（2026-12-10 修订）。
- 结论范围限于本次模型（qwen2.5:14b 控制器，6 GB GPU 部分 CPU 推理）、工具协议、路由与合并方式；确认集已用完，无独立确认。

## 结果与结论（评测集，2026-12-12 定稿；Claude 与 Codex 各自独立分析后对照）

运行：代码 f07e2a8，prompt v2，`exp_a_eval`（multi 与 single_tools 同一次运行逐题轮换，各 90 题）与
`exp_a_eval_nogoal`（本地结果目录）。运行中断一次后以 --resume 续跑。

### 评分复核（第二处评分更正）

f07e2a8 的评分在一种情况下仍违反“失败不算拒答”：组合题里 DB 部分成功使运行状态为 partial，遮住了 RAG Worker 的失败。
M-sample-085（multi，RAG dependency_unavailable）与 M-sample-086（multi，RAG timeout）因此被判为正确拒答。
Codex 发现，Claude 核实。修正（与本节同一提交）：不可回答题若 RAG Worker 有错误，不算正确拒答。
对全部调参集与评测集记录离线重算，只有这两条改变；调参集结果、v2 选择不受影响。原始输出保留不动。

### 主结论（判定规则表；复核值，全部 90 对计入分母）

| 题型 | multi | single_tools v2 | 只 multi 对 | 只 single 对 | 精确 McNemar 双侧 p |
| --- | --- | --- | --- | --- | --- |
| explain | 8/30 | 7/30 | 2 | 1 | 1.00 |
| data | 30/30 | 30/30 | 0 | 0 | 1.00 |
| explain_and_data | 8/30 | 2/30 | 6 | 0 | 0.031 |
| 合计 | **46/90** | **39/90** | 8 | 1 | **0.039** |

multi 净胜 7，p = 0.039：满足“净胜 ≥ 5 且 p < 0.05”——**工具相同时，确定性编排仍然更好**。
披露：f07e2a8 评分的原始输出为 48 对 39（净胜 9，p = 0.0117）；复核值不是冻结代码的直接输出。

### 一段共享故障（敏感性说明，不改变主分析）

主运行中 M-sample-025–030、077–086 共 16 题出现连续调用故障：single_tools 的控制模型首次调用即失败
（每题约 2.6 秒）；同一窗口里 multi 也有 11 条记录出现 RAG dependency_unavailable / timeout。两边同一时段受影响，与共享的 Ollama 服务异常一致。
控制器调用失败时无法观察模型的路由决策。事后去掉这 16 对，剩余 74 对为 45 对 39（只 multi 对 7、只 single 对 1，净胜 6），p = 0.070，
未过 p < 0.05。主分析按规则保留全部 90 对；结论的统计强度依赖这段故障如何处理，必须同时报告。

### 错题诊断（可重叠；按实际记录）

- 组合题：DB Worker invalid_input（模型自填的产品不在快照目录）11 题；控制模型调用失败（上述故障）10 题；超时 4 题。
  原先把“漏调工具”算 11 题，其中 10 题是控制模型失败而没有调用任何工具，不是路由判断错误；非故障的漏调只有 1 题。
- 解释题：控制模型失败 6 题（故障窗口 025–030）、超时 4 题、文本中出现工具调用（格式异常）3 题；
  另有 5 题在没有调用 rag_answer 的情况下结束，其中 3 题有上述格式异常。19 道可回答题两边都错，其中 9 道单 Agent 未调用 RAG，不能把这 19 题都归因于 RAG。
- 数据题两边全对。

### 成本

| | multi | single_tools v2 | 隐藏任务类型 |
| --- | --- | --- | --- |
| 端到端延迟 平均 / P50 / P95（秒） | 24.1 / 12.1 / 54.9 | 75.0 / 41.9 / 198.0 | 96.7 / 86.4 / 197.8 |
| 控制模型平均调用 / 耗时（秒，90 题分摊） | — | 1.80 / 54.7 | 1.78 / 79.9 |
| 控制模型 token 提示 / 生成 | — | 90 题分摊 1338 / 208；有计数的 74 题 1627 / 253 | 1354 / 290（90 题分摊） |

### 附加对照：隐藏任务类型（只报告）

答对 36/90（explain 6、data 30、组合 0）。路由错误 22 → 37 题（探索性 p = 0.006），总分下降 3 题（p = 0.45）。
两次运行的故障情况不同，不能单凭此对照确定模型对提示词路由表的依赖程度。

### 结论范围

- 只适用于：qwen2.5:14b 控制器（6 GB GPU，约 61% CPU 推理）、Ollama 原生工具调用、prompt v2、本工具协议与权限设计。
- multi 带程序 Critic 并由程序按目录匹配产品；单 Agent 的控制模型时间不计入 Worker 截止时间（2026-12-10 修订）。
- 调参集方向一致（修正后 58 对 39）；确认集已用完，没有独立确认。90 题只能检出较大差异；解释题、数据题“打平”只表示未测出差异。

### 面试口径

在同一套 RAG 和数据库工具下，我用 90 对任务比较确定性编排和单 Agent。此前两者正确完成率为 0.511 和 0.089。
补齐工具后，数据题双方均为 30/30，解释题未检出显著差异，说明工具覆盖是理解历史差距的重要因素。复查 Worker 日志、剔除两条故障误得分后（全部任务仍计入分母），确定性编排 46 对 39，
净胜 7，p = 0.039，其中 6 题净优势来自组合任务，差异涉及数据库参数不匹配、控制器故障和超时。平均延迟 24 秒对 75 秒。
两个系统在同一时段出现故障。事后去掉这段的 16 对，p = 0.07，所以我把结论限定在这次本地配置和运行条件下。

### 结束（2026-12-12）

Codex 复查 6f7adff：评分改动与结论通过，Chap12 离线测试 277 项通过；指出合计行“只 multi 对”应为 8（2 + 0 + 6），
并建议若干措辞修正，已按其补丁并入本提交。实验 A 到此结束，不补跑。后续工作 C（数据库 Worker 包成 MCP Server）另开分支。
