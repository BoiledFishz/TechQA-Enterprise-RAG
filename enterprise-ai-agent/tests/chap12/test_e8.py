"""E8: OpenRouter adapter, judge prompt v2 (answerable examples, reasons), refusal reasons."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from agents.chap12 import factory, tracing
from agents.chap12.judged_selector import PROMPT_V2, JudgedSelector, schema_for
from agents.chap12.openrouter import OpenRouterModel
from models.errors import DependencyUnavailable
from tests.chap12.test_judged_selector import EVIDENCE, Model


def transport(seen: list[dict[str, Any]], content: str) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"body": json.loads(request.content), "auth": request.headers["authorization"]})
        return httpx.Response(200, json={"choices": [{"message": {"content": content},
                                                      "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 3}})
    return httpx.MockTransport(handler)


def test_openrouter_request_shape() -> None:
    seen: list[dict[str, Any]] = []
    m = OpenRouterModel("openrouter:qwen/qwen-2.5-72b-instruct", api_key="k",
                        transport=transport(seen, '```json\n{"a": 1}\n```'))
    assert asyncio.run(m.generate("p", {"type": "object"})) == '{"a": 1}'
    body = seen[0]["body"]
    assert body["model"] == "qwen/qwen-2.5-72b-instruct" and body["temperature"] == 0
    assert body["provider"] == {"require_parameters": True}
    assert body["response_format"]["type"] == "json_schema"
    assert seen[0]["auth"] == "Bearer k"
    gpt = OpenRouterModel("openrouter:openai/gpt-5.6-luna", api_key="k")
    assert "temperature" not in gpt.body("p", {})


def test_openrouter_needs_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(DependencyUnavailable):
        OpenRouterModel("openrouter:x/y")


def test_chat_model_routes_by_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    settings = factory.Settings.from_env()
    assert isinstance(factory.chat_model(settings, "openrouter:x/y"), OpenRouterModel)
    assert not isinstance(factory.chat_model(settings, "qwen2.5:14b"), OpenRouterModel)


def test_judge_v2_keeps_reasons_in_the_trace() -> None:
    assert "ANSWERABLE cases" in PROMPT_V2 and "{query!r}" in PROMPT_V2
    assert "reason" in json.dumps(schema_for(["S1"], "v2"))
    verdict = {"asked": "a fix for X", "decision": "ABSTAIN",
               "rejected": [{"source_id": "S1", "rule": "J2", "reason": "error Y, not X"}]}
    model = Model(["S1"], verdict)
    with tracing.recording() as data:
        draft = asyncio.run(JudgedSelector(model, prompt_version="v2").select("Fix X?", EVIDENCE))
    assert draft.quotes == []
    assert data["selector"]["judge"]["rejected"][0]["reason"] == "error Y, not X"
    assert data["selector"]["judge_prompt"] == "v2"


class Explaining(Model):
    async def generate(self, prompt: str, schema: dict[str, Any]) -> str:
        if prompt.startswith("KIND: REFUSAL_REASON\n"):
            self.kinds.append("explain")
            return json.dumps({"reason": "sources cover product B, not A"})
        return await super().generate(prompt, schema)


def test_refusal_reason_is_recorded_and_changes_nothing() -> None:
    model = Explaining([], {"asked": "", "decision": "ANSWER", "rejected": []})
    with tracing.recording() as data:
        draft = asyncio.run(JudgedSelector(model, explain_refusal=True).select("Q?", EVIDENCE))
    assert draft.quotes == [] and "explain" in model.kinds
    assert data["selector"]["refusal_reason"] == "sources cover product B, not A"


def test_openrouter_retries_transient_errors_only(monkeypatch: pytest.MonkeyPatch) -> None:
    import agents.chap12.openrouter as orm

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(orm.asyncio, "sleep", no_sleep)
    calls: list[int] = []

    def flaky(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(503, json={"error": "busy"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"},
                                                      "finish_reason": "stop"}]})

    m = OpenRouterModel("openrouter:x/y", api_key="k", retries=2,
                        transport=httpx.MockTransport(flaky))
    assert asyncio.run(m.generate("p", {})) == "{}" and len(calls) == 3

    calls.clear()

    def bad_request(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(400, json={"error": "bad"})

    m = OpenRouterModel("openrouter:x/y", api_key="k", retries=2,
                        transport=httpx.MockTransport(bad_request))
    with pytest.raises(DependencyUnavailable):
        asyncio.run(m.generate("p", {}))
    assert len(calls) == 1


def test_openrouter_failures_are_logged_with_their_cause(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    log = tmp_path / "err.jsonl"
    monkeypatch.setenv("CHAP12_OPENROUTER_ERRLOG", str(log))

    def bad_request(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "schema rejected"}})

    def empty(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"provider": "OpenAI", "choices": [
            {"message": {"content": None}, "finish_reason": "length"}]})

    for handler in (bad_request, empty):
        m = OpenRouterModel("openrouter:x/y", api_key="secret-key",
                            transport=httpx.MockTransport(handler))
        with pytest.raises(DependencyUnavailable):
            asyncio.run(m.generate("p", {}))
    rows = [json.loads(x) for x in log.read_text("utf-8").splitlines()]
    assert rows[0]["status"] == 400 and "schema rejected" in rows[0]["body"]
    assert rows[1]["finish_reason"] == "length" and rows[1]["provider"] == "OpenAI"
    assert "secret-key" not in log.read_text("utf-8")


def test_top_level_one_of_is_sent_as_an_object_schema() -> None:
    from rag.techqa.evidence import selection_schema

    from agents.chap12.openrouter import object_schema

    original = selection_schema("source_ids", ["a", "b"])
    flat = object_schema(original)
    assert flat["type"] == "object" and flat["required"] == ["sufficient", "source_ids"]
    assert flat["properties"]["sufficient"] == {"type": "boolean"}
    ids = flat["properties"]["source_ids"]
    assert ids["items"]["enum"] == ["a", "b"] and ids["minItems"] == 0 and ids["maxItems"] == 2
    assert object_schema(flat) is flat  # already an object: unchanged
    body = OpenRouterModel("openrouter:x/y", api_key="k").body("p", original)
    assert body["response_format"]["json_schema"]["schema"]["type"] == "object"
    assert "oneOf" in original  # the caller's schema is not mutated
