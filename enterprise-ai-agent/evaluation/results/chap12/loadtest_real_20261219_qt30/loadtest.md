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
    "status": "timeout",
    "llm_calls": 3,
    "seconds": 195.6
   },
   {
    "goal": "explain_and_data",
    "http": 200,
    "status": "partial",
    "llm_calls": 4,
    "seconds": 102.8
   },
   {
    "goal": "data",
    "http": 200,
    "status": "completed",
    "llm_calls": 0,
    "seconds": 0.1
   }
  ],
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
   "admitted": 80,
   "finished": 80,
   "rejected_queue_full": 0,
   "rejected_subject": 0,
   "queue_timeouts": 57
  },
  "queue_wait_seconds_p95_recent": 16.906
 }
}
```

| 配置 | 并发客户端 | 发出 | 完整完成 | 超时降级 | 429 | 503 | 完成/分钟 | P50 秒 | P95 秒 | P99 秒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| qt30 | 1 | 25 | 16 | 9 | 0 | 0 | 1.06 | 54.3 | 63.1 | 63.1 |
| qt30 | 2 | 44 | 20 | 9 | 0 | 15 | 1.28 | 48.8 | 83.3 | 83.3 |
| qt30 | 4 | 65 | 12 | 11 | 0 | 42 | 0.8 | 59.5 | 80.9 | 80.9 |
