# E10（调参集，112 道可回答题）

| 运行 | correct | gold_cited | gold_span_covered | answered | token_f1_answered | tasks_with_error | 配对 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| tune_real_e10_base | 47 | 50 | 44 | 72 | 0.376 | 0 |  |
| tune_real_e10_online | 40 | 43 | 39 | 64 | 0.383 | 25 | 62 vs 66，净 -4，丢失 14 |
| tune_real_e10_gptsel | 44 | 47 | 42 | 74 | 0.366 | 8 | 66 vs 66，净 0，丢失 10 |
| tune_real_e10_oracle_local | 71 | 78 | 60 | 78 | 0.425 | 0 |  |
| tune_real_e10_oracle_gpt | 53 | 58 | 43 | 58 | 0.465 | 9 |  |
