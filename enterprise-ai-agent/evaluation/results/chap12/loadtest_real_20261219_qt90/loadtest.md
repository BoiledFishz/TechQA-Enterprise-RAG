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
 "label": "qt90",
 "backoff_s": 30.0,
 "tasks": "evaluation\\chap12\\tune\\mixed_tasks.jsonl",
 "request_bodies": 90,
 "preflight": {
  "healthz": 200,
  "stats": {
   "limits": {
    "max_inflight": 1,
    "max_queue": 4,
    "queue_timeout_seconds": 90.0,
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
    "seconds": 81.2
   },
   {
    "goal": "explain_and_data",
    "http": 200,
    "status": "partial",
    "llm_calls": 4,
    "seconds": 54.7
   },
   {
    "goal": "data",
    "http": 200,
    "status": "completed",
    "llm_calls": 0,
    "seconds": 0.0
   }
  ],
  "problems": []
 },
 "stats_after": {
  "limits": {
   "max_inflight": 1,
   "max_queue": 4,
   "queue_timeout_seconds": 90.0,
   "per_subject": 5
  },
  "inflight": 0,
  "queued": 0,
  "counts": {
   "admitted": 91,
   "finished": 91,
   "rejected_queue_full": 0,
   "rejected_subject": 0,
   "queue_timeouts": 10
  },
  "queue_wait_seconds_p95_recent": 68.157
 }
}
```

| 配置 | 并发客户端 | 发出 | 完整完成 | 超时降级 | 429 | 503 | 完成/分钟 | P50 秒 | P95 秒 | P99 秒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| qt90 | 1 | 29 | 19 | 10 | 0 | 0 | 1.25 | 49.8 | 55.7 | 55.7 |
| qt90 | 2 | 29 | 19 | 10 | 0 | 0 | 1.19 | 54.4 | 114.1 | 114.1 |
| qt90 | 4 | 40 | 19 | 11 | 0 | 10 | 1.17 | 85.4 | 132.6 | 132.6 |
