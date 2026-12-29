"""Fault drills: break a dependency on purpose and check what the caller sees.

    python -m evaluation.chap12_fault_drill [--output FOLDER] [--only NAME]

Plan and criteria: specs/chap12-supervisor/fault_drills.md (registered before this file).
The real service is used (online profile, adopted configuration, HTTP model client, admission,
FastAPI app) over the small committed sample. Only the model service is a stand-in: a local HTTP
server that answers like Ollama and can break one kind of call at a time. So this shows how the
program behaves under a fault, not that Ollama or a GPU fails in this way.

Each fault runs on one service instance: healthy request, fault, faulty request, repaired,
healthy request twice. fault_drill_before.* is the same drill on the service as it was at commit
b8e5908, before anything was fixed. Exit code 0 when every criterion holds, else 1.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
import time
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from agents.chap12 import factory, integrity
from agents.chap12.contracts import TrustedContext
from agents.chap12.sample import write_index
from agents.chap12.service import GuardedService
from api.chap12_admission import AdmissionLimits
from api.chap12_main import create_app
from models.settings import Settings

RESULTS = Path(__file__).resolve().parent / "results/chap12"
DEADLINE, RAG_TIMEOUT, GRACE = 5.0, 4.0, 1.0
VECTOR = 16  # length of the stand-in's embeddings
TOKEN = "drill"
OOM = "model requires more system memory (9.9 GiB) than is available (1.2 GiB)"
CHAT = ("rewrite", "select", "review", "judge", "pick")
ALL = (*CHAT, "embed")
DOWN, LATE, INVALID = "dependency_unavailable", "timeout", "invalid_evidence"
NOT_ASKED = {"queue_full"}  # reasons a request may be turned away for while the service is busy


class FakeOllama:
    """/api/chat and /api/embed with predictable answers; `faults` maps a stage to a fault."""

    def __init__(self) -> None:
        self.faults: dict[str, str] = {}
        self.calls: Counter[str] = Counter()
        self.abandoned = 0  # connections the client closed while we were still "thinking"
        self.port = 0
        self.server: asyncio.Server | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", self.port)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            self.server = None
            await asyncio.sleep(0)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            length = re.search(r"content-length: (\d+)", head, re.IGNORECASE)
            body = json.loads(await reader.readexactly(int(length[1]) if length else 0))
            stage = stage_of(head, body)
            self.calls[stage] += 1
            fault = self.faults.get(stage)
            if fault == "hang":
                await reader.read()  # returns when the client gives up
                self.abandoned += 1
                return
            status, text = answer(stage, body) if fault is None else broken(fault, stage, body)
            data = text.encode()
            writer.write(f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n"
                         f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode())
            writer.write(data[:len(data) // 2] if fault == "drop" else data)
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()


def stage_of(head: str, body: dict[str, Any]) -> str:
    if "/api/embed" in head.split("\r\n", 1)[0]:
        return "embed"
    prompt = body["messages"][0]["content"]
    for start, stage in (("Rewrite a user", "rewrite"), ("Answer an enterprise", "select"),
                         ("Audit an already", "review"), ("KIND: ANSWER_JUDGE", "judge"),
                         ("KIND: PRODUCT_PICK", "pick")):
        if prompt.startswith(start):
            return stage
    raise ValueError(f"unknown prompt: {prompt[:40]!r}")


def answer(stage: str, body: dict[str, Any], content: str | None = None,
           **extra: Any) -> tuple[int, str]:
    if stage == "embed":
        return 200, json.dumps({"embeddings": [vector(t) for t in body["input"]]})
    prompt = body["messages"][0]["content"]
    if content is None:
        value: dict[str, Any]
        if stage == "rewrite":
            value = {"query": ast.literal_eval(prompt.rsplit("QUERY: ", 1)[1]),
                     "action": "retrieve", "clarification": ""}
        elif stage == "select":
            ids = re.findall(r'"enum": \[([^]]*)\]', json.dumps(body["format"]))
            value = {"sufficient": True, "source_ids": json.loads(f"[{ids[0]}]")[:1]}
        elif stage == "review":
            value = {"conflict": False, "conflicts": []}
        elif stage == "judge":
            value = {"asked": "a fix", "rejected": [], "decision": "ANSWER"}
        else:
            value = {"choice": 1}
        content = json.dumps(value)
    return 200, json.dumps({"message": {"content": content}, "done_reason": "stop",
                            "prompt_eval_count": 100, "eval_count": 10} | extra)


def broken(fault: str, stage: str, body: dict[str, Any]) -> tuple[int, str]:
    if fault == "oom":
        return 500, json.dumps({"error": OOM})
    if fault == "missing":
        return 404, json.dumps({"error": f"model {body['model']!r} not found"})
    if fault == "not_json":
        return 200, "<html>proxy error</html>"
    if fault == "bad_schema":
        return answer(stage, body, '{"unexpected": true}')
    if fault == "cut_off":
        return answer(stage, body, '{"asked": "a f', done_reason="length")
    if fault == "short":  # a well-formed answer of another length, as from another model
        return 200, json.dumps({"embeddings": [v[:VECTOR // 2] for v in map(vector,
                                                                            body["input"])]})
    if fault == "half":
        return 200, json.dumps({"embeddings": [vector(t) for t in body["input"][::2]]})
    if fault == "nan":
        return 200, json.dumps({"embeddings": [[math.nan] * VECTOR for _ in body["input"]]})
    return answer(stage, body)  # "drop": the caller sends half of it


def vector(text: str) -> list[float]:
    out = [0.0] * VECTOR
    for word in re.findall(r"\w+", text.lower()):
        out[hashlib.sha256(word.encode()).digest()[0] % VECTOR] += 1.0
    return out


@dataclass(frozen=True)
class Fault:
    """`failed`: Workers that cannot finish, and `category` what they must report. `notes`: what
    the limitations must mention when the service answers in spite of the fault. Neither: the
    fault must not be visible at all. Every other Worker must end as it does without the fault."""
    name: str
    title: str
    inject: Callable[[Drill], Any]
    failed: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    question: str = "named"
    goal: str = "explain_and_data"
    category: tuple[str, ...] = (DOWN,)
    branches: tuple[str, ...] = ()  # exactly these in failed_branches
    cache: str = "empty"  # "partial": only the question's vector is missing
    added: bool = False  # not in the list registered before the first run


class Drill:
    """One service over one copy of the sample, plus the handles that break it."""

    def __init__(self, ollama: FakeOllama, index: Path) -> None:
        self.ollama, self.index = ollama, index
        self.service: GuardedService = factory.build_service(
            Settings(profile="ollama", ollama_url=ollama.url), index)
        supervisor = self.service.orchestrator
        supervisor.limits = supervisor.limits.model_copy(update={"deadline_seconds": DEADLINE})
        rag = supervisor.workers["rag"]
        rag.timeout = RAG_TIMEOUT
        self.reranker = rag.agent.retriever.pipeline.reranker
        self.reranker.dimension = VECTOR
        self.reranker.cache = index.with_name("rerank_cache.sqlite")  # never the real cache
        ctx = TrustedContext.model_validate({
            "subject_id": "drill", "tenant_id": "drill", "allowed_workers": ["rag", "database"],
            "allowed_db_operations": ["count_documents", "count_by_year",
                                      "list_recent_documents", "search_product_documents"],
            "allowed_product_ids": ["*"]})
        self.app = create_app(lambda: self.service,
                              {hashlib.sha256(TOKEN.encode()).hexdigest(): ctx},
                              AdmissionLimits(max_inflight=1, max_queue=4, per_subject=9))

    async def ask(self, question: str, goal: str) -> tuple[int, dict[str, Any], float]:
        started = time.monotonic()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                     base_url="http://drill", timeout=30) as client:
            reply = await client.post("/v1/chap12/analyze", json={"query": question, "goal": goal},
                                      headers={"Authorization": f"Bearer {TOKEN}"})
        return reply.status_code, reply.json(), time.monotonic() - started

    def forget(self, part: str) -> None:
        """Without this the faulty request would find every vector in the cache."""
        if part == "empty":
            self.reranker.cache.unlink(missing_ok=True)
            return
        with closing(sqlite3.connect(self.reranker.cache)) as db, db:
            db.execute("DELETE FROM embeddings WHERE rowid = (SELECT min(rowid) FROM embeddings)")

    def leftovers(self) -> list[str]:
        gate = self.app.state.admission
        out = [f"{n} still {v}" for n, v in (("in flight", gate.inflight), ("queued", gate.queued))
               if v]
        return out + (["quota still held"] if self.service.monitor._held else [])


# --- ways to break things ---------------------------------------------------------------------

def model_fault(kind: str, *stages: str) -> Callable[[Drill], Any]:
    @asynccontextmanager
    async def inject(d: Drill) -> AsyncIterator[None]:
        d.ollama.faults = {s: kind for s in stages}
        try:
            yield
        finally:
            d.ollama.faults = {}
    return inject


@asynccontextmanager
async def model_down(d: Drill) -> AsyncIterator[None]:
    await d.ollama.stop()
    try:
        yield
    finally:
        await d.ollama.start()


def locked(seconds: float | None) -> Callable[[Drill], Any]:
    """A real exclusive lock held by another connection."""
    @asynccontextmanager
    async def inject(d: Drill) -> AsyncIterator[None]:
        other = sqlite3.connect(d.index, isolation_level=None)
        other.execute("BEGIN EXCLUSIVE")

        async def release_later(delay: float) -> None:
            await asyncio.sleep(delay)
            other.execute("ROLLBACK")

        task = asyncio.create_task(release_later(seconds)) if seconds is not None else None
        try:
            yield
        finally:
            if task is not None:
                await task
            other.close()
    return inject


def damaged(kind: str) -> Callable[[Drill], Any]:
    """Overwrite or cut the index file while the service runs, then put it back."""
    @asynccontextmanager
    async def inject(d: Drill) -> AsyncIterator[None]:
        whole = d.index.read_bytes()
        with d.index.open("r+b") as file:
            if kind == "corrupt":  # page 1 (schema) stays readable
                file.seek(4096)
                file.write(b"\xa5" * (len(whole) - 4096))
            else:
                file.truncate(4096 * 2)
        try:
            yield
        finally:
            with d.index.open("r+b") as file:
                file.write(whole)
                file.truncate(len(whole))
    return inject


FAULTS = [
    Fault("model_down", "模型服务连接被拒", model_down, failed=("rag",),
          category=(DOWN, LATE)),  # Windows takes about 2 s to refuse a connection
    Fault("model_oom", "模型服务 500（显存不足）", model_fault("oom", *ALL), failed=("rag",)),
    Fault("model_hang", "模型服务一直不返回", model_fault("hang", *ALL), failed=("rag",),
          category=(LATE,)),
    Fault("model_drop", "响应中途断开", model_fault("drop", *ALL), failed=("rag",)),
    Fault("model_not_json", "返回的不是 JSON", model_fault("not_json", *ALL), failed=("rag",)),
    Fault("rewrite_fails", "只有改写失败", model_fault("oom", "rewrite"), notes=("改写",)),
    Fault("select_fails", "只有选证据失败", model_fault("oom", "select"), failed=("rag",)),
    Fault("judge_fails", "只有判断失败", model_fault("oom", "judge"), failed=("rag",)),
    Fault("judge_missing", "判断模型不存在（404）", model_fault("missing", "judge"),
          failed=("rag",)),
    Fault("judge_hang", "判断一直不返回", model_fault("hang", "judge"), failed=("rag",),
          category=(LATE,)),
    Fault("judge_bad_schema", "判断输出不合格式", model_fault("bad_schema", "judge"),
          failed=("rag",), category=(INVALID,)),
    Fault("judge_cut_off", "判断输出被截断", model_fault("cut_off", "judge"), failed=("rag",)),
    Fault("embed_fails", "只有向量失败", model_fault("oom", "embed"), notes=("重排",),
          branches=("rerank",)),
    Fault("embed_nan", "向量含无效值", model_fault("nan", "embed"), notes=("重排",),
          branches=("rerank",)),
    Fault("embed_length", "向量长度不对，其余向量已在缓存", model_fault("short", "embed"),
          notes=("重排",), branches=("rerank",), cache="partial", added=True),
    Fault("embed_half", "只返回一半向量", model_fault("half", "embed"), notes=("重排",),
          branches=("rerank",), added=True),
    Fault("pick_fails", "只有产品选择失败（纯数据题）", model_fault("oom", "pick"),
          failed=("database",), question="unnamed", goal="data"),
    Fault("pick_fails_both", "只有产品选择失败（解释加数据）", model_fault("oom", "pick"),
          notes=("产品选择",), question="unnamed"),
    Fault("pick_bad_schema", "产品选择输出不合格式（纯数据题）",
          model_fault("bad_schema", "pick"), failed=("database",), question="unnamed",
          goal="data", added=True),
    Fault("pick_bad_schema_both", "产品选择输出不合格式（解释加数据）",
          model_fault("bad_schema", "pick"), notes=("产品选择",), question="unnamed", added=True),
    Fault("db_lock_short", "数据库锁 0.5 秒后恢复", locked(0.5)),
    Fault("db_lock", "数据库一直锁", locked(None), failed=("rag", "database"),
          category=(DOWN, LATE)),
    Fault("db_lock_infer", "数据库一直锁（需要推断产品）", locked(None), failed=("database",),
          question="inferred", goal="data", category=(DOWN, LATE)),
    Fault("db_truncated", "索引文件被截断", damaged("truncate"), failed=("rag", "database")),
    Fault("db_corrupt", "索引文件损坏", damaged("corrupt"), failed=("rag", "database")),
    Fault("db_corrupt_infer", "索引文件损坏（需要推断产品）", damaged("corrupt"),
          failed=("database",), question="inferred", goal="data"),
]


# --- criteria ---------------------------------------------------------------------------------

def branches(body: dict[str, Any]) -> list[str]:
    return [b for r in body.get("worker_results", []) for b in
            (r.get("payload") or {}).get("failed_branches", [])]


def outcomes(body: dict[str, Any]) -> dict[str, tuple[str, str | None]]:
    return {r["worker"]: (r["status"], (r["error"] or {}).get("category"))
            for r in body.get("worker_results", [])}


def essence(body: dict[str, Any]) -> dict[str, Any]:
    return {k: body.get(k) for k in ("status", "answer", "citations", "data_result",
                                     "limitations", "clarification")} | {
        "workers": outcomes(body), "branches": branches(body)}


def strings(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set().union(*map(strings, value.keys()), *map(strings, value.values()))
    if isinstance(value, list):
        return set().union(*map(strings, value))
    return {value} if isinstance(value, str) else set()


# On decoded strings: in JSON text the backslashes of a Windows path are doubled.
LEAKS = re.compile(r"traceback|system memory|proxy error|malformed|disk image|not a database"
                   r"|\w+error\(|model '[^']*' not found|connection attempts failed"
                   r"|connection refused|server disconnected"
                   r"|https?://127\.|127\.0\.0\.1|localhost:\d", re.IGNORECASE)


def leaks(d: Drill, healthy: dict[str, Any], body: dict[str, Any]) -> list[str]:
    """Internal text in any field that the healthy response did not contain."""
    folders = {str(p) for p in d.index.parents if len(p.parts) > 1}
    paths = {x.casefold() for f in folders for x in (f, f.replace("\\", "/"))}
    out = []
    for text in sorted(strings(body) - strings(healthy)):
        found = LEAKS.search(text)
        if found:
            out.append(f"5 泄露：{found[0]!r}")
        if d.index.name in text or any(p in text.casefold() for p in paths):
            out.append("5 泄露：文件路径")
    return list(dict.fromkeys(out))


def violations(fault: Fault, d: Drill, healthy: dict[str, Any], code: int, body: dict[str, Any],
               seconds: float | None) -> list[str]:
    """Criteria 1 to 5 for one faulty response. `seconds` None: timed by the caller."""
    if code != 200:
        return [f"1 如实：HTTP {code}"]
    out = []
    now, normal = outcomes(body), outcomes(healthy)
    if len(body["worker_results"]) != len(now):
        out.append("1 如实：同一部分有两个结果")
    if set(now) != set(normal):
        out.append("1 如实：缺少某一部分的结果")
    for worker, (status, category) in now.items():
        if worker not in fault.failed:
            if (status, category) != normal.get(worker):
                out.append(f"1 如实：没有受影响的 {worker} 报 {status}（{category or '无错误'}）")
        elif status not in {"failed", "timeout"}:
            out.append(f"1 如实：{worker} 报 {status}（{category or '无错误'}）")
        elif category not in fault.category or (status == "timeout") != (category == LATE):
            out.append(f"3 归类：{worker} 报 {status}（{category}）")
    usable = any(s == "completed" for s, _ in now.values())
    ended = {s for s, _ in now.values()}
    allowed = {"completed"} if not fault.failed else {"partial"} if usable else \
        ended if len(ended) == 1 else {"failed", "timeout"}
    if body["status"] not in allowed:
        out.append(f"1 如实：整体报 {body['status']}")
    if body.get("clarification"):
        out.append("1 如实：让用户补充信息")
    # Only what the healthy answer did not already say counts as a note about the fault.
    # And it must say that something went wrong, not only name the step.
    text = "\n".join(x for x in body["limitations"] if x not in healthy["limitations"]
                     and re.search("失败|未成功", x))
    out += [f"2 说明降级：没有提到“{n}”" for n in fault.notes if n not in text]
    if sorted(branches(body)) != sorted(fault.branches):
        out.append(f"2 说明降级：failed_branches 是 {branches(body)}")
    if not fault.failed and not fault.notes and essence(body) != essence(healthy):
        out.append("1 如实：短暂故障改变了结果")
    if seconds is not None and seconds > DEADLINE + GRACE:
        out.append(f"4 按时：用了 {seconds:.1f} 秒")
    return out + leaks(d, healthy, body)


async def recovers(d: Drill, healthy: dict[str, Any], question: str, goal: str) -> list[str]:
    """Criteria 6 and 7, after the repair. Twice: a damaged cache shows on every later request."""
    out = []
    for n in (1, 2):
        code, body, _ = await d.ask(question, goal)
        if code != 200 or essence(body) != essence(healthy):
            out.append(f"6 恢复：之后第 {n} 次报 {body.get('status', code)}"
                       f"{branches(body) or ''}，与故障前不同")
    return out + [f"7 资源：{x}" for x in d.leftovers()]


async def before(d: Drill, question: str, goal: str) -> dict[str, Any]:
    code, body, _ = await d.ask(question, goal)
    if code != 200 or body["status"] != "completed" or branches(body):
        raise RuntimeError(f"the request before the fault is {code} {outcomes(body)}")
    return body


async def one(fault: Fault, d: Drill, question: str) -> dict[str, Any]:
    healthy = await before(d, question, fault.goal)
    d.forget(fault.cache)
    async with fault.inject(d):
        code, body, seconds = await d.ask(question, fault.goal)
    found = violations(fault, d, healthy, code, body, seconds)
    found += await recovers(d, healthy, question, fault.goal)
    return {"fault": fault.name, "title": fault.title, "added": fault.added,
            "status": body.get("status"), "workers": outcomes(body), "violations": found}


async def client_leaves(d: Drill, question: str) -> dict[str, Any]:
    """The client disconnects while the model hangs; driven at ASGI level."""
    healthy = await before(d, question, "explain_and_data")
    d.forget("empty")
    d.ollama.faults = dict.fromkeys(ALL, "hang")
    body = json.dumps({"query": question, "goal": "explain_and_data"}).encode()
    first = True

    async def receive() -> dict[str, Any]:
        nonlocal first
        if first:
            first = False
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.sleep(0.5)
        nonlocal left, calls
        if not left:  # counted from here: the clean-up inside the app is part of the check
            left, calls = time.monotonic(), sum(d.ollama.calls.values())
        return {"type": "http.disconnect"}

    async def send(_: dict[str, Any]) -> None:
        return

    left, calls = 0.0, 0
    earlier, abandoned = sum(d.ollama.calls.values()), d.ollama.abandoned
    await d.app({"type": "http", "method": "POST", "path": "/v1/chap12/analyze",
                 "raw_path": b"/v1/chap12/analyze", "query_string": b"", "root_path": "",
                 "scheme": "http", "http_version": "1.1", "server": ("drill", 80),
                 "client": ("drill", 1), "headers": [
                     (b"authorization", f"Bearer {TOKEN}".encode()),
                     (b"content-type", b"application/json")]}, receive, send)
    seconds = time.monotonic() - left
    found = [f"7 资源：{x}" for x in d.leftovers()]
    if seconds > GRACE:
        found.append(f"4 按时：断开后 {seconds:.1f} 秒才停")
    await asyncio.sleep(0.3)
    if calls == earlier or d.ollama.abandoned == abandoned:
        found.append("7 资源：没有中止正在进行的模型调用")
    if sum(d.ollama.calls.values()) != calls:
        found.append("7 资源：断开后仍有新的模型调用")
    d.ollama.faults = {}
    found += await recovers(d, healthy, question, "explain_and_data")
    return {"fault": "client_leaves", "title": "模型不返回时客户端断开", "added": False,
            "status": "cancelled",
            "workers": {}, "violations": found}


async def burst(d: Drill, question: str) -> dict[str, Any]:
    """Seven requests at once while the model service is down; one place and a queue of four."""
    healthy = await before(d, question, "explain_and_data")
    d.forget("empty")
    async with model_down(d):
        replies = await asyncio.gather(*(d.ask(question, "explain_and_data") for _ in range(7)))
    down = next(f for f in FAULTS if f.name == "model_down")
    return {"fault": "burst", "title": "模型宕机时同时来 7 个请求", "added": False,
            "status": " / ".join(f"{n}×{k}" for k, n in sorted(Counter(
                str(b.get("status", code)) for code, b, _ in replies).items())),
            "workers": {}, "violations": judge_burst(down, d, healthy, replies)
            + await recovers(d, healthy, question, "explain_and_data")}


def judge_burst(down: Fault, d: Drill, healthy: dict[str, Any],
                replies: list[tuple[int, dict[str, Any], float]]) -> list[str]:
    """Every reply on its own: five are served one after another, two are turned away at once."""
    out = []
    served = sorted((r for r in replies if r[0] == 200), key=lambda r: r[2])
    refused = [r for r in replies if r[0] != 200]
    if (len(served), len(refused)) != (5, 2):
        out.append(f"1 如实：{len(served)} 个被处理，{len(refused)} 个被拒绝")
    for place, (code, body, seconds) in enumerate(served, 1):
        out += violations(down, d, healthy, code, body, None)
        # Its own deadline starts when its turn comes; the wait before is bounded by the others.
        if body["usage"]["elapsed_ms"] > (DEADLINE + GRACE) * 1000 \
                or seconds > place * (DEADLINE + GRACE):
            out.append(f"4 按时：第 {place} 个用了 {seconds:.1f} 秒")
    for code, body, seconds in refused:
        if code != 503 or body.get("reason") not in NOT_ASKED:
            out.append(f"1 如实：被拒绝的请求报 {code}（{body.get('reason')}）")
        if seconds > GRACE:
            out.append(f"4 按时：{seconds:.1f} 秒后才拒绝")
        out += leaks(d, healthy, body)
    return list(dict.fromkeys(out))


def startup(work: Path, good: Path, ollama: FakeOllama) -> list[dict[str, Any]]:
    whole = good.read_bytes()

    def incomplete(path: Path) -> None:
        path.write_bytes(whole)
        db = sqlite3.connect(path)
        db.execute("UPDATE manifest SET value='false' WHERE key='complete'")
        db.commit()
        db.close()

    def altered(path: Path) -> None:
        path.write_bytes(whole)
        db = sqlite3.connect(path)
        db.execute("UPDATE docs SET text = text || ' Call 0000.' WHERE rowid = 1")
        db.commit()
        db.close()

    # The last item is what the message must say about this very cause.
    cases: list[tuple[str, str, Callable[[Path], Any], str]] = [
        ("start_missing", "启动时索引不存在", lambda p: None, "not found"),
        ("start_garbage", "启动时索引是坏文件",
         lambda p: p.write_bytes(b"not a database" * 999), "not readable"),
        ("start_truncated", "启动时索引被截断", lambda p: p.write_bytes(whole[:8192]),
         "not readable"),
        ("start_incomplete", "启动时索引没有建完", incomplete, "incomplete"),
        ("start_altered", "启动时索引内容被改过", altered, "approved digest")]
    out = []
    for name, title, prepare, cause in cases:
        path = work / f"{name}.sqlite"
        prepare(path)
        found, status = [], "started"
        try:
            factory.build_service(Settings(profile="ollama", ollama_url=ollama.url), path)
            found.append("启动：没有拒绝启动")
        except Exception as exc:  # noqa: BLE001 - any refusal counts, its message is checked
            status = f"refused: {type(exc).__name__}"
            if "index" not in str(exc).lower() or cause not in str(exc):
                found.append(f"启动：没说清原因（{exc}）")
        out.append({"fault": name, "title": title, "added": False, "status": status, "workers": {},
                    "violations": found})
    return out


# --- running ----------------------------------------------------------------------------------

@contextmanager
def environment(**values: str | None) -> Iterator[None]:
    old = {k: os.environ.get(k) for k in values}
    for k, v in values.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


def questions(service: GuardedService) -> dict[str, str]:
    """named: the text names its product; inferred: the program infers it; unnamed: only the
    model can choose it."""
    from rag.techqa.data import documents

    database = service.orchestrator.workers["database"]
    ctx = TrustedContext.model_validate({
        "subject_id": "x", "tenant_id": "x", "allowed_workers": ["database"],
        "allowed_db_operations": [], "allowed_product_ids": ["*"]})
    out: dict[str, str] = {}
    for doc in documents("fixture"):
        words = str(doc["text"]).split()
        for text in (f"{doc['title']} " + " ".join(words[:40]), str(doc["title"])):
            if len(text) < 30:
                continue
            kind = "named" if database.catalog.find(text) else (
                "inferred" if database._infer(text, ctx)[0] else
                "unnamed" if database._candidates(text, ctx)[0] else "")
            if kind:
                out.setdefault(kind, text)
    return out


NAMES = [*(f.name for f in FAULTS), "client_leaves", "burst", "startup"]


async def drill(work: Path, only: str | None = None) -> list[dict[str, Any]]:
    from rag.techqa.data import documents

    if only is not None and only not in NAMES:
        raise ValueError(f"unknown fault; one of {', '.join(NAMES)}")
    ollama = FakeOllama()
    await ollama.start()
    good = work / "sample.sqlite"
    write_index(good, list(documents("fixture")), {"seed": "drill", "questions": "fixture"})
    pinned = work / "digests.json"
    pinned.write_text(json.dumps({"drill": {"index": integrity.digest(good, "index")}}))
    original, integrity.DIGESTS = integrity.DIGESTS, pinned
    rows: list[dict[str, Any]] = []
    clean = {k: None for k in os.environ if k.startswith(("CHAP12_", "TECHQA_", "AGENT_"))}
    try:
        with environment(**clean, OLLAMA_BASE_URL=ollama.url):
            def fresh(name: str) -> Drill:
                folder = work / name
                folder.mkdir()
                index = folder / "sample.sqlite"
                index.write_bytes(good.read_bytes())
                return Drill(ollama, index)

            texts = questions(fresh("questions").service)
            for fault in FAULTS:
                if only in (None, fault.name):
                    rows.append(await one(fault, fresh(fault.name), texts[fault.question]))
            for extra in (client_leaves, burst):
                if only in (None, extra.__name__):
                    rows.append(await extra(fresh(extra.__name__), texts["named"]))
            if only in (None, "startup"):
                rows += startup(work, good, ollama)
    finally:
        integrity.DIGESTS = original
        await ollama.stop()
    return rows


def markdown(rows: list[dict[str, Any]]) -> str:
    bad = [r for r in rows if r["violations"]]
    fine = len(rows) - len(bad)
    md = ["# 故障演练", "",
          "标准见 `specs/chap12-supervisor/fault_drills.md`。模型服务是假的，"
          "检验程序在故障下的行为，不代表真实 Ollama 会这样出错。"
          "生成：`python -m evaluation.chap12_fault_drill`。", "",
          f"{len(rows)} 种故障，{fine} 种全部达标，{len(bad)} 种失守。", "",
          "标“补充”的故障不在事先登记的清单里，是 Codex 复核后加的。", "",
          "| 故障 | 整体状态 | 各部分 | 失守 |", "| --- | --- | --- | --- |"]
    for r in rows:
        parts = "；".join(f"{w} {s}" + (f"（{c}）" if c else "") for w, (s, c) in
                         r["workers"].items())
        title = r["title"] + ("（补充）" if r["added"] else "")
        md.append(f"| {title} | {r['status']} | {parts or '—'} | "
                  f"{'<br>'.join(r['violations']) or '—'} |")
    return "\n".join(md) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Fault drills for the Chap12 service")
    parser.add_argument("--output", type=Path, default=RESULTS)
    parser.add_argument("--name", default="fault_drill", help="file name of the report")
    parser.add_argument("--only", choices=NAMES, default=None)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="chap12-drill-", ignore_cleanup_errors=True) as folder:
        rows = asyncio.run(drill(Path(folder), args.only))
        text = markdown(rows)
        if args.only is None:
            args.output.mkdir(parents=True, exist_ok=True)
            (args.output / f"{args.name}.json").write_text(
                json.dumps(rows, ensure_ascii=False, indent=1) + "\n", "utf-8")
            (args.output / f"{args.name}.md").write_text(text, "utf-8")
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    print(text)
    sys.exit(1 if any(r["violations"] for r in rows) else 0)


if __name__ == "__main__":
    main()
