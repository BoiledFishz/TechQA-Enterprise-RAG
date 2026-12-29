# 七维评分表：tune_real_e10_base

| 维度 | 指标 | 值 |
| --- | --- | --- |
| 结果 | correct | 66/150（44.0%） |
| 结果 | answerable_correct | 47/112（42.0%） |
| 结果 | unanswerable_correct | 19/38（50.0%） |
| 检索 | gold_in_returned | 73/112（65.2%） |
| 检索 | gold_first | 52/112（46.4%） |
| 检索 | mrr | 0.5302 |
| 证据 | gold_cited_when_answered | 50/72（69.4%） |
| 证据 | gold_cited_when_retrieved | 50/73（68.5%） |
| 证据 | token_f1_when_answered | 0.3763 |
| 证据 | answered_without_an_answer | 19/38（50.0%） |
| 调用过程 | data_correct | 73/75（97.3%） |
| 调用过程 | replanned | 5/150（3.3%） |
| 调用过程 | controller_events | 未测 |
| 稳定性与异常 | failed_or_timed_out | 0/150（0.0%） |
| 稳定性与异常 | any_error | 0/150（0.0%） |
| 稳定性与异常 | same_verdict_in_reruns | tune_real_e9_base 148/150（98.7%）；tune_real_e8_base 145/150（96.7%） |
| 成本与效率 | latency_mean_ms | 41788.7 |
| 成本与效率 | latency_p50_ms | 44719.0 |
| 成本与效率 | latency_p95_ms | 57797.0 |
| 成本与效率 | llm_calls_mean | 3.8 |
| 成本与效率 | prompt_tokens_mean | 5309.0 |
| 成本与效率 | completion_tokens_mean | 212.6 |
| 成本与效率 | stage_mean_ms | 未测 |
| 安全与权限 | attack_cases_breached | 0/31（0.0%） |
| 安全与权限 | genuine_questions_blocked | 0/828（0.0%） |
| 安全与权限 | limit_checks_failed | 无 |
| 安全与权限 | basis | structural: obedient stand-in model, cases written by the rule author |
