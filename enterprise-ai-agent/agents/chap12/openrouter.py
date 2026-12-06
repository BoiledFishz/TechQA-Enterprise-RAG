"""E8 (2026-11-05): selection / judge calls on a larger hosted model through OpenRouter.

Same interface as TokenMeteredOllamaModel (`generate(prompt, schema) -> str`), so it can stand in
for the 7B selection or the 14B judge without touching their prompts. Requests go to the
OpenAI-compatible endpoint https://openrouter.ai/api/v1/chat/completions with the JSON schema as
`response_format` and `provider.require_parameters = true`, so OpenRouter only routes to
providers that honour structured output. Temperature 0 except for OpenAI reasoning models
(openai/gpt-5*), which do not accept it. The API key is read from the OPENROUTER_API_KEY
environment variable and never written anywhere. Token usage is recorded like Ollama's.

A model is selected with an "openrouter:" prefix in CHAP12_SELECTOR_MODEL / CHAP12_JUDGE_MODEL /
CHAP12_SELECT_FALLBACK, e.g. "openrouter:qwen/qwen-2.5-72b-instruct".
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any

import httpx

from agents.chap12.budget import CURRENT
from models.errors import DependencyUnavailable

LOGGER = logging.getLogger(__name__)
PREFIX = "openrouter:"
URL = "https://openrouter.ai/api/v1/chat/completions"


def is_openrouter(name: str) -> bool:
    return name.startswith(PREFIX)


def object_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """E10b (2026-12-06): OpenAI-family providers on OpenRouter (e.g. Azure) reject a
    response_format schema whose top level is not `type: object` (HTTP 400
    invalid_json_schema). Project 1's `selection_schema` is a top-level `oneOf` of object
    branches, so E10 lost every selection call that OpenRouter routed to such a provider.
    Merge the branches into one object schema: the union of their properties (each property
    keeps its type and enum; `const` is dropped and array bounds are widened), required = the
    fields all branches require. The caller still validates the reply exactly as before (e.g.
    PassageSelection and the sufficient/ID consistency check), so only the request changes.
    Schemas that already have a top-level type are returned unchanged."""
    branches = schema.get("oneOf") or schema.get("anyOf")
    if "type" in schema or not branches or not all(
            isinstance(b, dict) and b.get("type") == "object" for b in branches):
        return schema
    properties: dict[str, Any] = {}
    for branch in branches:
        for name, spec in (branch.get("properties") or {}).items():
            spec = {k: v for k, v in spec.items() if k != "const"}
            if name in properties and spec.get("type") == "array":
                old = properties[name]
                spec["minItems"] = min(old.get("minItems", 0), spec.get("minItems", 0))
                spec["maxItems"] = max(old.get("maxItems", 0), spec.get("maxItems", 0))
            properties.setdefault(name, spec)
            if spec.get("type") == "array":
                properties[name].update({k: spec[k] for k in ("minItems", "maxItems")
                                         if k in spec})
    required = [name for name in (branches[0].get("required") or [])
                if all(name in (b.get("required") or []) for b in branches)]
    return {"type": "object", "additionalProperties": False,
            "properties": properties, "required": required}


class OpenRouterModel:
    def __init__(self, name: str, timeout: float | None = None,
                 transport: httpx.AsyncBaseTransport | None = None,
                 api_key: str | None = None, retries: int | None = None) -> None:
        self.model = name.removeprefix(PREFIX)
        self.timeout = timeout if timeout is not None else float(
            os.getenv("CHAP12_OPENROUTER_TIMEOUT", "180"))
        self.retries = retries if retries is not None else int(
            os.getenv("CHAP12_OPENROUTER_RETRIES", "0"))
        self.transport = transport
        self.api_key = api_key if api_key is not None else os.getenv("OPENROUTER_API_KEY", "")
        if not self.api_key:
            raise DependencyUnavailable("OPENROUTER_API_KEY is not set")

    def body(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "answer", "strict": False, "schema": object_schema(schema)}},
            "provider": {"require_parameters": True},
        }
        if not self.model.startswith("openai/gpt-5"):
            body["temperature"] = 0
        return body

    async def _post(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        """E9b (2026-11-07): retry transient failures (timeouts, connection errors, HTTP 429 and
        5xx) up to `retries` more times with a short back-off; anything else fails at once.
        One budgeted LLM call covers its retries."""
        delay = 2.0
        for attempt in range(self.retries + 1):
            try:
                async with httpx.AsyncClient(timeout=self.timeout,
                                             transport=self.transport) as client:
                    response = await client.post(URL, json=self.body(prompt, schema), headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "X-Title": "TechQA-Enterprise-RAG"})
                    response.raise_for_status()
                    data: dict[str, Any] = response.json()
                    if attempt:
                        LOGGER.info("OpenRouter %s ok after %d retries", self.model, attempt)
                    LOGGER.info("OpenRouter provider=%s", data.get("provider"))
                    return data
            except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                transient = status is None or status == 429 or status >= 500
                if not transient or attempt == self.retries:
                    raise
                LOGGER.warning("OpenRouter %s attempt %d failed (%s); retrying", self.model,
                               attempt + 1, status or type(exc).__name__)
                await asyncio.sleep(delay)
                delay *= 2.5
        raise RuntimeError("unreachable")

    def _record_failure(self, exc: BaseException, data: dict[str, Any] | None) -> None:
        """E10b (2026-12-06): diagnostic only, behaviour unchanged. E10 lost 25 tasks to
        `dependency_unavailable` without any detail; record why a call failed (HTTP status and the
        start of the error body, or the finish reason / content of a 200 reply) to the log and,
        when CHAP12_OPENROUTER_ERRLOG names a file, as one JSON line there. Never the API key."""
        info: dict[str, Any] = {"model": self.model, "exception": type(exc).__name__,
                                "message": str(exc)[:300]}
        response = getattr(exc, "response", None)
        if response is not None:
            info["status"] = response.status_code
            info["body"] = response.text[:500]
        if data is not None:
            choices = data.get("choices") or [{}]
            choice = choices[0] if isinstance(choices[0], dict) else {}
            message = choice.get("message") or {}
            content = message.get("content")
            info.update({
                "finish_reason": choice.get("finish_reason"),
                "native_finish_reason": choice.get("native_finish_reason"),
                "content_type": type(content).__name__,
                "content_head": content[:200] if isinstance(content, str) else None,
                "refusal": message.get("refusal"),
                "provider": data.get("provider"),
                "error": data.get("error"),
                "usage": data.get("usage")})
        LOGGER.warning("OpenRouter failure %s", json.dumps(info, ensure_ascii=False))
        path = os.getenv("CHAP12_OPENROUTER_ERRLOG")
        if path:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(info, ensure_ascii=False) + "\n")

    async def generate(self, prompt: str, schema: dict[str, Any]) -> str:
        data: dict[str, Any] | None = None
        try:
            data = await self._post(prompt, schema)
            usage = data.get("usage") or {}
            active = CURRENT.get()
            if active is not None:
                active[0].record_tokens(usage.get("prompt_tokens"),
                                        usage.get("completion_tokens"))
            choice = data["choices"][0]
            if choice.get("finish_reason") == "length":
                raise ValueError("structured generation exceeded its token budget")
            content = choice["message"]["content"]
            if not isinstance(content, str):
                raise ValueError("model content must be a string")
            return content.strip().removeprefix("```json").removesuffix("```").strip()
        except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError) as exc:
            self._record_failure(exc, data)
            raise DependencyUnavailable(f"OpenRouter generation failed ({self.model})") from exc
