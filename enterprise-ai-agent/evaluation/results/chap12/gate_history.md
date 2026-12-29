# 准出检查的历史回放

不调用模型，只读已有运行记录。生成：`python -m evaluation.chap12_gate_history`。

## 1. 升级规则与当时记录的结论

| 比较 | 赢/输 | 丢失可回答题 | 当时 | 现在 | 拦下的原因 |
| --- | --- | --- | --- | --- | --- |
| round7 | 34/38 | 38 | 不通过 | BLOCK | net paired wins; correct answerable answers lost |
| round8 | 26/22 | 22 | 不通过 | BLOCK | net paired wins; correct answerable answers lost |
| round9 | 17/2 | 2 | 通过 | PASS | — |
| round10/fused30 | 8/11 | 8 | 不通过 | BLOCK | net paired wins; correct answerable answers lost; failed or timed out |
| round10/fused50 | 10/8 | 7 | 不通过 | BLOCK | net paired wins; correct answerable answers lost |
| round11/max30 | 7/4 | 3 | 不通过 | BLOCK | net paired wins |
| round12/s14 | 11/7 | 4 | 不通过 | BLOCK | net paired wins; correct answerable answers lost |
| round12/s14max | 16/8 | 5 | 不通过 | BLOCK | correct answerable answers lost |
| e6/e5 | 12/12 | 5 | 不通过 | BLOCK | net paired wins; correct answerable answers lost |
| e6/e5fb | 13/10 | 3 | 不通过 | BLOCK | net paired wins |
| e7/b2400 | 3/4 | 3 | 不通过 | BLOCK | net paired wins |
| e7/b3200 | 7/5 | 4 | 不通过 | BLOCK | net paired wins; correct answerable answers lost |
| e8/v2 | 6/5 | 5 | 不通过 | BLOCK | net paired wins; correct answerable answers lost |
| e8/q72 | 13/8 | 5 | 不通过 | BLOCK | correct answerable answers lost |
| e8/l70 | 12/8 | 5 | 不通过 | BLOCK | net paired wins; correct answerable answers lost |
| e8/gpt | 12/12 | 8 | 不通过 | INVALID | candidate: 12 of 150 tasks carry an error |
| e9 | 21/22 | 19 | 不通过 | INVALID | candidate: 44 of 150 tasks carry an error |
| e9b | 20/13 | 9 | 不通过 | BLOCK | correct answerable answers lost; failed or timed out |
| e10/online | 14/18 | 14 | 不通过 | INVALID | candidate: 25 of 150 tasks carry an error |
| e10/gptsel | 11/11 | 10 | 不通过 | BLOCK | net paired wins; correct answerable answers lost; failed or timed out |
| e10b/online | 15/15 | 9 | 不通过 | BLOCK | net paired wins; correct answerable answers lost |
| e10b/gptsel | 13/14 | 11 | 不通过 | BLOCK | net paired wins; correct answerable answers lost |
| e11/s | 2/3 | 3 | 不通过 | BLOCK | net paired wins; failed or timed out |
| e11/j | 0/3 | 2 | 不通过 | BLOCK | net paired wins |
| e11/sj | 7/4 | 4 | 不通过 | BLOCK | net paired wins; correct answerable answers lost; failed or timed out |

结论一致 25/25；可比的比较中数字一致 22/22。INVALID 的几次当时也没有通过：“错误超过 8 题不可比”是 E9b 才加的，这里一并套用。

## 2. 同一配置重跑

### adopted (7B selects, 14B judges)

| 基线 → 候选 | Ollama | 赢/输 | 丢失 | 判定 | 原因 |
| --- | --- | --- | --- | --- | --- |
| tune_real_r9_judged14 → tune_real_e6_base | 0.40.9 → 0.40.13 | 0/1 | 0 | PASS | — |
| tune_real_r9_judged14 → tune_real_e8_base | 0.40.9 → 0.40.14 | 0/1 | 0 | PASS | — |
| tune_real_r9_judged14 → tune_real_e9_base | 0.40.9 → 0.40.15 | 2/2 | 2 | PASS | — |
| tune_real_r9_judged14 → tune_real_e10_base | 0.40.9 → 0.40.21 | 2/2 | 2 | PASS | — |
| tune_real_e6_base → tune_real_e8_base | 0.40.13 → 0.40.14 | 0/0 | 0 | PASS | — |
| tune_real_e6_base → tune_real_e9_base | 0.40.13 → 0.40.15 | 3/2 | 2 | PASS | — |
| tune_real_e6_base → tune_real_e10_base | 0.40.13 → 0.40.21 | 3/2 | 2 | PASS | — |
| tune_real_e8_base → tune_real_e9_base | 0.40.14 → 0.40.15 | 3/2 | 2 | PASS | — |
| tune_real_e8_base → tune_real_e10_base | 0.40.14 → 0.40.21 | 3/2 | 2 | PASS | — |
| tune_real_e9_base → tune_real_e10_base | 0.40.15 → 0.40.21 | 1/1 | 1 | PASS | — |

### previous (7B only)

| 基线 → 候选 | Ollama | 赢/输 | 丢失 | 判定 | 原因 |
| --- | --- | --- | --- | --- | --- |
| tune_real_critic → tune_real_r4_base | 0.40.6 → 0.40.6 | 0/0 | 0 | PASS | — |
| tune_real_critic → tune_real_r7_base | 0.40.6 → 0.40.7 | 3/7 | 2 | BLOCK | net paired wins |
| tune_real_critic → tune_real_r8_base | 0.40.6 → 0.40.8 | 3/7 | 2 | BLOCK | net paired wins |
| tune_real_critic → tune_real_r9_base | 0.40.6 → 0.40.9 | 3/7 | 2 | BLOCK | net paired wins |
| tune_real_r4_base → tune_real_r7_base | 0.40.6 → 0.40.7 | 3/7 | 2 | BLOCK | net paired wins |
| tune_real_r4_base → tune_real_r8_base | 0.40.6 → 0.40.8 | 3/7 | 2 | BLOCK | net paired wins |
| tune_real_r4_base → tune_real_r9_base | 0.40.6 → 0.40.9 | 3/7 | 2 | BLOCK | net paired wins |
| tune_real_r7_base → tune_real_r8_base | 0.40.7 → 0.40.8 | 0/0 | 0 | PASS | — |
| tune_real_r7_base → tune_real_r9_base | 0.40.7 → 0.40.9 | 0/0 | 0 | PASS | — |
| tune_real_r8_base → tune_real_r9_base | 0.40.8 → 0.40.9 | 0/0 | 0 | PASS | — |

两两比较共用同一批运行，不是独立样本，不能当成误报率。

## 3. 150 题能分辨多大的差别

模型假设：各题独立翻转；输的题里可回答题占 78%（历史比较合计）。只算净胜和丢失两条规则，其他条款只会让通过率更低。

| 平均翻转题数 | 真实净增（题/150） | 升级规则通过 | 不变差规则通过 |
| --- | --- | --- | --- |
| 6 | -5 | 0.0% | 24.1% |
| 6 | +0 | 3.2% | 77.8% |
| 6 | +5 | 56.2% | 99.9% |
| 12 | -10 | 0.0% | 1.0% |
| 12 | -5 | 0.2% | 8.5% |
| 12 | +0 | 7.0% | 30.6% |
| 12 | +5 | 46.7% | 70.9% |
| 12 | +10 | 95.0% | 99.2% |
| 20 | -10 | 0.0% | 0.2% |
| 20 | -5 | 0.3% | 1.0% |
| 20 | +0 | 2.7% | 4.5% |
| 20 | +5 | 13.9% | 16.0% |
| 20 | +10 | 44.0% | 45.2% |
| 20 | +15 | 86.6% | 86.8% |

升级规则换更大的题集（平均每 150 题翻转 12 题，两个门槛按比例放大）：

| 题数 | 门槛（净胜/丢失） | 真实净增 0 | +5/150 | +10/150 |
| --- | --- | --- | --- | --- |
| 150 | ≥5 / ≤3 | 7.0% | 46.7% | 95.0% |
| 300 | ≥10 / ≤6 | 1.7% | 44.8% | 98.9% |
| 600 | ≥20 / ≤12 | 0.2% | 44.2% | 99.9% |
