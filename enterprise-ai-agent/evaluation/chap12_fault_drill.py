"""Fault drills: break a dependency on purpose and check what the caller sees.

    python -m evaluation.chap12_fault_drill [--output FOLDER] [--only NAME]

Plan and criteria: specs/chap12-supervisor/fault_drills.md (registered before this file).
The real service is used (online profile, adopted configuration, HTTP model client, admission,
FastAPI app) over the small committed sample. Only the model service is a stand-in: a local HTTP
server that answers like Ollama and can break one kind of call at a time. So this shows how the
program behaves under a fault, not that Ollama or a GPU fails in this way.

Each fault runs on one service instance: healthy request, fault, faulty request, repaired,
healthy request again. fault_drill_before.* is the same drill on the service as it was at commit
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
from contextlib import asynccontextmanager, contextmanager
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
DEADLINE, RAG_TIMEOUT, GRACE = 3.0, 2.0, 1.0
TOKEN = "drill"
OOM = "model requires more system memory (9.9 GiB) than is available (1.2 GiB)"
CHAT = ("rewrite", "select", "review", "judge", "pick")
ALL = (*CHAT, "embed")
HONEST = {"dependency_unavailable", "invalid_evidence", "timeout"}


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
    if fault == "nan":
        return 200, json.dumps({"embeddings": [[math.nan] * 16 for _ in body["input"]]})
    return answer(stage, body)  # "drop": the caller sends half of it


def vector(text: str) -> list[float]:
    out = [0.0] * 16
    for word in re.findall(r"\w+", text.lower()):
        out[hashlib.sha256(word.encode()).digest()[0] % 16] += 1.0
    return out


@dataclass(frozen=True)
class Fault:
    """`failed`: Workers that cannot finish. `notes`: what the limitations must mention when the
    service answers in spite of the fault. Neither: the fault must not be visible at all."""
    name: str
    title: str
    inject: Callable[[Drill], Any]
    failed: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    question: str = "named"
    goal: str = "explain_and_data"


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
    Fault("model_down", "模型服务连接被拒", model_down, failed=("rag",)),
    Fault("model_oom", "模型服务 500（显存不足）", model_fault("oom", *ALL), failed=("rag",)),
    Fault("model_hang", "模型服务一直不返回", model_fault("hang", *ALL), failed=("rag",)),
    Fault("model_drop", "响应中途断开", model_fault("drop", *ALL), failed=("rag",)),
    Fault("model_not_json", "返回的不是 JSON", model_fault("not_json", *ALL), failed=("rag",)),
    Fault("rewrite_fails", "只有改写失败", model_fault("oom", "rewrite"), notes=("改写",)),
    Fault("select_fails", "只有选证据失败", model_fault("oom", "select"), failed=("rag",)),
    Fault("judge_fails", "只有判断失败", model_fault("oom", "judge"), failed=("rag",)),
    Fault("judge_missing", "判断模型不存在（404）", model_fault("missing", "judge"),
          failed=("rag",)),
    Fault("judge_hang", "判断一直不返回", model_fault("hang", "judge"), failed=("rag",)),
    Fault("judge_bad_schema", "判断输出不合格式", model_fault("bad_schema", "judge"),
          failed=("rag",)),
    Fault("judge_cut_off", "判断输出被截断", model_fault("cut_off", "judge"), failed=("rag",)),
    Fault("embed_fails", "只有向量失败", model_fault("oom", "embed"), notes=("重排",)),
    Fault("embed_nan", "向量含无效值", model_fault("nan", "embed"), notes=("重排",)),
    Fault("pick_fails", "只有产品选择失败（纯数据题）", model_fault("oom", "pick"),
          failed=("database",), question="unnamed", goal="data"),
    Fault("pick_fails_both", "只有产品选择失败（解释加数据）", model_fault("oom", "pick"),
          notes=("产品选择",), question="unnamed"),
    Fault("db_lock_short", "数据库锁 0.5 秒后恢复", locked(0.5)),
    Fault("db_lock", "数据库一直锁", locked(None), failed=("rag", "database")),
    Fault("db_lock_infer", "数据库一直锁（需要推断产品）", locked(None), failed=("database",),
          question="inferred", goal="data"),
    Fault("db_truncated", "索引文件被截断", damaged("truncate"), failed=("rag", "database")),
    Fault("db_corrupt", "索引文件损坏", damaged("corrupt"), failed=("rag", "database")),
    Fault("db_corrupt_infer", "索引文件损坏（需要推断产品）", damaged("corrupt"),
          failed=("database",), question="inferred", goal="data"),
]


# --- criteria ---------------------------------------------------------------------------------

def essence(body: dict[str, Any]) -> dict[str, Any]:
    return {k: body.get(k) for k in ("status", "answer", "citations", "data_result",
                                     "limitations", "clarification")}


def secrets(d: Drill) -> list[str]:
    return [d.ollama.url, str(d.ollama.port), str(d.index), str(d.index.parent), d.index.name,
            OOM, "system memory", "Traceback", "proxy error", "malformed", "disk image"]


def violations(fault: Fault, d: Drill, healthy: dict[str, Any], code: int, body: dict[str, Any],
               seconds: float, after: dict[str, Any]) -> list[str]:
    out = []
    if code != 200:
        return [f"1 如实：HTTP {code}"]
    results = {r["worker"]: r for r in body["worker_results"]}
    for worker in fault.failed:
        r = results[worker]
        category = (r["error"] or {}).get("category")
        if r["status"] not in {"failed", "timeout"}:
            out.append(f"1 如实：{worker} 报 {r['status']}（{category or '无错误'}）")
        elif category not in HONEST:
            out.append(f"3 归类：{worker} 报 {category}")
        elif (r["status"] == "timeout") != (category == "timeout"):
            out.append(f"3 归类：{worker} 状态 {r['status']} 与类别 {category} 不符")
    if fault.failed and body["status"] not in {"failed", "timeout", "partial"}:
        out.append(f"1 如实：整体报 {body['status']}")
    if body.get("clarification"):
        out.append("1 如实：让用户补充信息")
    # Only what the healthy answer did not already say counts as a note about the fault.
    text = "\n".join(x for x in body["limitations"] if x not in healthy["limitations"])
    out += [f"2 说明降级：没有提到“{n}”" for n in fault.notes if n not in text]
    if not fault.failed and not fault.notes and essence(body) != essence(healthy):
        out.append("1 如实：短暂故障改变了结果")
    if seconds > DEADLINE + GRACE:
        out.append(f"4 按时：用了 {seconds:.1f} 秒")
    raw = json.dumps(body, ensure_ascii=False)
    out += [f"5 泄露：{s}" for s in ("地址或路径",) if any(x in raw for x in secrets(d)[:5])]
    out += [f"5 泄露：异常原文 {s!r}" for s in secrets(d)[5:] if s in raw]
    if essence(after) != essence(healthy):
        out.append(f"6 恢复：之后报 {after.get('status')}，与故障前不同")
    return out + [f"7 资源：{x}" for x in d.leftovers()]


async def one(fault: Fault, d: Drill, question: str) -> dict[str, Any]:
    code, healthy, _ = await d.ask(question, fault.goal)
    if code != 200 or healthy["status"] != "completed":
        raise RuntimeError(f"{fault.name}: the healthy request is {code} {healthy.get('status')}")
    d.reranker.cache.unlink(missing_ok=True)  # else no embedding call would be made
    async with fault.inject(d):
        code, body, seconds = await d.ask(question, fault.goal)
    _, after, _ = await d.ask(question, fault.goal)
    found = violations(fault, d, healthy, code, body, seconds, after)
    return {"fault": fault.name, "title": fault.title, "status": body.get("status"),
            "workers": {r["worker"]: [r["status"], (r["error"] or {}).get("category")]
                        for r in body.get("worker_results", [])}, "violations": found}


async def client_leaves(d: Drill, question: str) -> dict[str, Any]:
    """The client disconnects while the model hangs; driven at ASGI level."""
    _, healthy, _ = await d.ask(question, "explain_and_data")
    d.reranker.cache.unlink(missing_ok=True)
    d.ollama.faults = dict.fromkeys(ALL, "hang")
    body = json.dumps({"query": question, "goal": "explain_and_data"}).encode()
    first = True

    async def receive() -> dict[str, Any]:
        nonlocal first
        if first:
            first = False
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.sleep(0.5)
        return {"type": "http.disconnect"}

    async def send(_: dict[str, Any]) -> None:
        return

    before, abandoned = sum(d.ollama.calls.values()), d.ollama.abandoned
    started = time.monotonic()
    await d.app({"type": "http", "method": "POST", "path": "/v1/chap12/analyze",
                 "raw_path": b"/v1/chap12/analyze", "query_string": b"", "root_path": "",
                 "scheme": "http", "http_version": "1.1", "server": ("drill", 80),
                 "client": ("drill", 1), "headers": [
                     (b"authorization", f"Bearer {TOKEN}".encode()),
                     (b"content-type", b"application/json")]}, receive, send)
    seconds = time.monotonic() - started
    found = [f"7 资源：{x}" for x in d.leftovers()]
    if seconds > 0.5 + GRACE:
        found.append(f"4 按时：断开后 {seconds:.1f} 秒才停")
    calls = sum(d.ollama.calls.values())
    await asyncio.sleep(0.3)
    if calls == before or d.ollama.abandoned == abandoned:
        found.append("7 资源：没有中止正在进行的模型调用")
    if sum(d.ollama.calls.values()) != calls:
        found.append("7 资源：断开后仍有新的模型调用")
    d.ollama.faults = {}
    _, after, _ = await d.ask(question, "explain_and_data")
    if essence(after) != essence(healthy):
        found.append("6 恢复：与故障前不同")
    return {"fault": "client_leaves", "title": "模型不返回时客户端断开", "status": "cancelled",
            "workers": {}, "violations": found}


async def burst(d: Drill, question: str) -> dict[str, Any]:
    """Seven requests at once while the model service is down; one place and a queue of four."""
    _, healthy, _ = await d.ask(question, "explain_and_data")
    d.reranker.cache.unlink(missing_ok=True)
    async with model_down(d):
        replies = await asyncio.gather(*(d.ask(question, "explain_and_data") for _ in range(7)))
    _, after, _ = await d.ask(question, "explain_and_data")
    codes = Counter(code for code, _, _ in replies)
    found = [f"7 资源：{x}" for x in d.leftovers()]
    if codes != {200: 5, 503: 2}:
        found.append(f"1 如实：HTTP 状态 {dict(codes)}")
    if any(b["status"] not in {"failed", "partial", "timeout"} for c, b, _ in replies if c == 200):
        found.append("1 如实：有请求没有报告故障")
    if essence(after) != essence(healthy):
        found.append("6 恢复：与故障前不同")
    return {"fault": "burst_while_down", "title": "模型宕机时同时来 7 个请求", "status": "partial",
            "workers": {}, "violations": found}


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

    cases: list[tuple[str, str, Callable[[Path], Any]]] = [
        ("start_missing", "启动时索引不存在", lambda p: None),
        ("start_garbage", "启动时索引是坏文件", lambda p: p.write_bytes(b"not a database" * 999)),
        ("start_truncated", "启动时索引被截断", lambda p: p.write_bytes(whole[:8192])),
        ("start_incomplete", "启动时索引没有建完", incomplete),
        ("start_altered", "启动时索引内容被改过", altered)]
    out = []
    for name, title, prepare in cases:
        path = work / f"{name}.sqlite"
        prepare(path)
        found, status = [], "started"
        try:
            factory.build_service(Settings(profile="ollama", ollama_url=ollama.url), path)
            found.append("启动：没有拒绝启动")
        except Exception as exc:  # noqa: BLE001 - any refusal counts, its message is checked
            status = f"refused: {type(exc).__name__}"
            if "index" not in str(exc).lower():
                found.append(f"启动：没说清原因（{exc}）")
        out.append({"fault": name, "title": title, "status": status, "workers": {},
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


async def drill(work: Path, only: str | None = None) -> list[dict[str, Any]]:
    from rag.techqa.data import documents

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
          "| 故障 | 整体状态 | 各部分 | 失守 |", "| --- | --- | --- | --- |"]
    for r in rows:
        parts = "；".join(f"{w} {s}" + (f"（{c}）" if c else "") for w, (s, c) in
                         r["workers"].items())
        md.append(f"| {r['title']} | {r['status']} | {parts or '—'} | "
                  f"{'<br>'.join(r['violations']) or '—'} |")
    return "\n".join(md) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Fault drills for the Chap12 service")
    parser.add_argument("--output", type=Path, default=RESULTS)
    parser.add_argument("--name", default="fault_drill", help="file name of the report")
    parser.add_argument("--only", default=None)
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
