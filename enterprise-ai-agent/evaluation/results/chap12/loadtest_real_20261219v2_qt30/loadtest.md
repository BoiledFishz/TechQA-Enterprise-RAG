# Chap12 API 压测（target）

```json
{
 "mode": "target",
 "levels": [
  1,
  2,
  4
 ],
 "duration_real_s": 900.0,
 "seed": 0,
 "target": "http://127.0.0.1:8765",
 "label": "qt30",
 "backoff_s": 30.0,
 "tasks": "evaluation\\chap12\\tune\\mixed_tasks.jsonl",
 "request_bodies": 90,
 "preflight": {
  "healthz": 200,
  "stats": {
   "limits": {
    "max_inflight": 1,
    "max_queue": 4,
    "queue_timeout_seconds": 30.0,
    "per_subject": 5
   },
   "inflight": 0,
   "queued": 0,
   "counts": {
    "admitted": 0,
    "finished": 0,
    "rejected_queue_full": 0,
    "rejected_subject": 0,
    "queue_timeouts": 0
   },
   "queue_wait_seconds_p95_recent": null
  },
  "warmup": [
   {
    "goal": "explain",
    "http": 200,
    "status": "completed",
    "llm_calls": 4,
    "seconds": 71.8
   },
   {
    "goal": "explain_and_data",
    "http": 200,
    "status": "partial",
    "llm_calls": 4,
    "seconds": 47.6
   },
   {
    "goal": "data",
    "http": 200,
    "status": "completed",
    "llm_calls": 0,
    "seconds": 0.0
   }
  ],
  "expect": {
   "max_inflight": 1.0,
   "max_queue": 4.0,
   "per_subject": 5.0,
   "queue_timeout_seconds": 30.0
  },
  "problems": []
 },
 "stats_after": {
  "limits": {
   "max_inflight": 1,
   "max_queue": 4,
   "queue_timeout_seconds": 30.0,
   "per_subject": 5
  },
  "inflight": 0,
  "queued": 0,
  "counts": {
   "admitted": 82,
   "finished": 82,
   "rejected_queue_full": 0,
   "rejected_subject": 0,
   "queue_timeouts": 58
  },
  "queue_wait_seconds_p95_recent": 24.906
 }
}
```

| 配置 | 并发客户端 | 发出 | 完整完成 | 超时降级 | 429 | 503 | 完成/分钟 | P50 秒 | P95 秒 | P99 秒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| qt30 | 1 | 26 | 17 | 9 | 0 | 0 | 1.1 | 54.8 | 60.6 | 60.6 |
| qt30 | 2 | 41 | 16 | 10 | 0 | 15 | 1.03 | 52.9 | 77.7 | 77.7 |
| qt30 | 4 | 70 | 16 | 11 | 0 | 43 | 1.01 | 49.7 | 85.6 | 85.6 |
