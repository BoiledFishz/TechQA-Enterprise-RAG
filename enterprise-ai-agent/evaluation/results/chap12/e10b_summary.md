# E10b（调参集，112 道可回答题；配对为全部 150 题）

| 运行 | correct | gold_cited | gold_span_covered | answered | token_f1_answered | tasks_with_error | openrouter_failures_logged | 有效 | 配对 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| tune_real_e10_base | 47 | 50 | 44 | 72 | 0.376 | 0 |  |  |  |
| tune_real_e10b_online | 47 | 51 | 43 | 79 | 0.359 | 0 | 0 | True | 66 vs 66，净 0，丢失 9，p = 0.572，不会通过 |
| tune_real_e10b_gptsel | 44 | 47 | 42 | 74 | 0.353 | 0 | 1 | True | 65 vs 66，净 -1，丢失 11，p = 0.649，不会通过 |
| tune_real_e10b_oracle_gpt | 56 | 60 | 47 | 60 | 0.457 | 2 | 0 | True |  |
