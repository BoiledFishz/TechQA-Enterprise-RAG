# E12 离线覆盖分析：b（m=1，仅在 7B 选空时补入第一段证据）

在已多轮使用的 tune 上的探索性分析，没有模型调用，不是 b 的实测效果。

| 运行 | 选空：可回答 / 不可回答 | 首段来自标准文档 | 上限（m=1 / 2 / 3 / 全部） | 14B 对不可回答题放行 | 乐观净增 |
| --- | --- | --- | --- | --- | --- |
| tune_real_e10_base | 19 / 6 | 4 | 3 / 4 / 4 / 4 | 19/32 | -0.56 |
| tune_real_r9_judged14 | 17 / 4 | 3 | 2 / 3 / 4 / 4 | 19/34 | -0.24 |
| tune_real_e8_base | 17 / 3 | 3 | 2 / 3 / 4 / 4 | 20/35 | 0.29 |
| tune_real_e9_base | 20 / 5 | 3 | 2 / 3 / 4 / 5 | 19/33 | -0.88 |

判定（以 tune_real_e10_base 为准，上限与乐观净增都须 ≥ 5）：**no-go**

## 以下在判定之后补充，只作描述

tune_real_e10_base 的可回答题在哪一步丢失：

| 步骤 | 题数 |
| --- | --- |
| 0 correct | 47 |
| 1 gold not retrieved | 10 |
| 1 rewrite asked for clarification, no retrieval | 1 |
| 2 gold retrieved, lost in fusion / rerank / top 8 | 28 |
| 3 gold returned, not in the evidence | 5 |
| 4 gold in evidence, 7B chose nothing | 5 |
| 4 gold in evidence, 7B chose other sources | 12 |
| 5 gold chosen, judge vetoed or later step | 1 |
| 6 gold cited, data part or product wrong | 3 |

候选 c（直接取前 m 段证据，不调用 7B）在可回答题上的算术界限（不可回答题可能变好也可能变差，不在其中）：

| m | 现在答对 | 判断完美时最多答对 | 现在答对而必然丢失（规则允许 3） |
| --- | --- | --- | --- |
| 1 | 47 | 47 | 7 |
| 2 | 47 | 54 | 2 |
