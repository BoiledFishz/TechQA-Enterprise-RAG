"""What a running Supervisor is configured to do, read from the built components.

Used by GET /v1/chap12/stats (monitoring subjects) to tell whether two runs used the same
settings. Every field below is named explicitly: environment variables, URLs, file paths and
the adopted file are never copied, and an unused variable cannot change the fingerprint. Text
fields are limited to known values or to the form of a model name or build identifier; anything
else, such as a URL, shows as "unrecognized". (A bare token configured as a model name has the
form of a model name and would show.)

The fingerprint covers these settings only. It does not cover the code version, model weights
behind a model name, service addresses, the full content of the index (its build identity is
included) or the admission limits, which /stats reports separately.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from rag.techqa.settings import acceptance_score, relevance_threshold

from agents.chap12.critic import critic_enabled
from agents.chap12.guard import GUARD_VERSION, guard_on
from agents.chap12.lenient import SelectPromptV2
from agents.chap12.verifier import verifier_mode

MODEL_NAME = re.compile(r"(openrouter:)?[A-Za-z0-9][\w.\-]*(/[\w.\-]+)?(:[\w.\-]+)?")
PLAIN = re.compile(r"[\w.\-]{1,100}")
RERANKERS = ("nomic", "lexical", "minilm", "ce_minilm", "ce_bge", "ce_minilm_order",
             "ce_bge_order", "e5_order")
RERANK_PRIORS = ("bm25", "fused", "max")
JUDGE_PROMPTS = ("v1", "v2", "v3")
INDEX_FIELDS = ("scope", "seed", "document_count", "source_sha256")
DENSE_FIELDS = ("embedding_id", "documents", "chunks")


def model_name(value: Any) -> str | None:
    """A model name, or "unrecognized" for anything that does not look like one (e.g. a URL)."""
    if value is None or value == "":
        return None
    text = str(value)
    return text if len(text) <= 100 and MODEL_NAME.fullmatch(text) else "unrecognized"


def _choice(value: Any, allowed: tuple[str, ...]) -> str | None:
    """Second line of defence: factory.check_choices already refuses unknown values."""
    return None if value is None else value if value in allowed else "unrecognized"


def _plain(value: Any) -> str | None:
    """Build identity fields (scope, seed, hash, count) read from an index manifest."""
    return None if value is None else (
        str(value) if PLAIN.fullmatch(str(value)) else "unrecognized")


def _model(proxy: Any) -> dict[str, Any] | None:
    """BudgetedModel / SelectPromptV2 wrappers around an Ollama or OpenRouter adapter."""
    if proxy is None:
        return None
    prompt = "v2" if isinstance(proxy, SelectPromptV2) else "v1"
    inner = proxy.model if isinstance(proxy, SelectPromptV2) else proxy
    inner = getattr(inner, "inner", inner)
    return {"name": model_name(getattr(inner, "model", None)), "adapter": type(inner).__name__,
            "timeout_seconds": getattr(inner, "timeout", None), "select_prompt": prompt}


def _retrieval(tool: Any) -> dict[str, Any]:
    from tools.sample_retriever import (
        THRESHOLD_ENV,
        SampleRetrieverTool,
        minilm_threshold,
        refusal_gate,
        rerank_threshold,
    )

    out: dict[str, Any] = {"tool": type(tool).__name__}
    if not isinstance(tool, SampleRetrieverTool):
        return out
    config, reranker = tool.pipeline.config, tool.pipeline.reranker
    ranker = getattr(reranker, "nomic", reranker)  # OrderOnlyReranker: nomic decides acceptance
    order = getattr(reranker, "cross", reranker)
    weights = getattr(ranker, "weights", None)
    if weights is not None:
        weights = list(weights) if isinstance(weights, tuple) else [
            weights.semantic, weights.lexical, weights.prior]
    embedder = getattr(ranker, "embedder", None)
    # The same decision as SampleRetrieverTool.invoke.
    calibrated = rerank_threshold(tool.choice) if tool.choice in THRESHOLD_ENV else None
    if tool.minilm and calibrated is None and tool.choice == "minilm":
        calibrated = minilm_threshold()
    dense = getattr(tool.pipeline.dense.inner, "manifest", None)
    return out | {
        "mode": tool.mode, "reranker": type(reranker).__name__,
        "calibration": _choice(tool.choice, (*RERANKERS, "project1")),
        "order": type(order).__name__,
        "order_model": _choice(getattr(order, "choice", None), RERANKERS),
        "embedding_model": model_name(getattr(embedder, "model", None)),
        "semantic": getattr(ranker, "semantic", None),
        "weights": weights,
        "prior": _choice(tool.rerank_prior, RERANK_PRIORS), "candidate_k": config.candidate_k,
        "rerank_k": config.rerank_k, "final_k": config.final_k, "rrf": config.rrf_rank_constant,
        "reranker_timeout_seconds": config.reranker_timeout_seconds,
        "threshold": relevance_threshold() if calibrated is None else calibrated,
        "fallback_threshold": acceptance_score("", "", 0.0, fallback=True)[1],
        "gap_gate": refusal_gate(tool.choice) if calibrated is not None else None,
        "dense_index": None if not dense else {k: _plain(dense.get(k)) for k in DENSE_FIELDS},
    }


def _rag(worker: Any) -> dict[str, Any]:
    agent = worker.agent
    selector, compressor = agent.selector, agent.compressor
    judge = getattr(selector, "judge_model", None)
    fallback = getattr(selector, "fallback", None)
    return {
        "timeout_seconds": worker.timeout, "top_k": agent.top_k,
        "rewriter": type(agent.rewriter).__name__,
        "rewrite_model": _model(getattr(agent.rewriter, "model", None)),
        "selector": type(selector).__name__,
        "select_model": _model(getattr(selector, "model", None)),
        "controlled": getattr(selector, "controlled", None),
        "judge_model": _model(judge),
        "judge_prompt": _choice(getattr(selector, "prompt_version", None), JUDGE_PROMPTS),
        "fallback_model": _model(getattr(fallback, "model", None)),
        "explain_refusal": getattr(selector, "explain_refusal", None),
        "compressor": type(compressor).__name__, "max_context_tokens": compressor.max_tokens,
        "max_sources": compressor.max_sources, "min_relevance": compressor.min_relevance,
        "model_selects_evidence": compressor.model_selects_evidence,
        "retrieval": _retrieval(agent.retriever),
    }


def fingerprinted(settings: dict[str, Any]) -> dict[str, Any]:
    body = json.dumps(settings, sort_keys=True, ensure_ascii=False)
    return {"fingerprint": hashlib.sha256(body.encode()).hexdigest()[:12], "settings": settings}


def describe_loop(supervisor_config: dict[str, Any], agent: Any) -> dict[str, Any]:
    """The Supervisor's Worker settings plus what differs in the loop orchestrator."""
    controller = agent.controller
    settings = supervisor_config["settings"] | {
        "orchestrator": "loop", "limits": agent.limits.model_dump(),
        "critic": False, "verifier": {"mode": "off", "minimum": None, "model": None},
        "controller": {"name": model_name(getattr(controller, "name", None)),
                       "adapter": type(controller).__name__, "max_turns": agent.max_turns,
                       "context_tokens": agent.context_tokens}}
    return fingerprinted(settings)


def describe(supervisor: Any, profile: str) -> dict[str, Any]:
    database = supervisor.workers["database"]
    picker = database.picker
    mode, minimum = verifier_mode(supervisor.verify, supervisor.verify_min)
    active = supervisor.verifier is not None and mode != "off"
    settings = {
        "profile": profile, "orchestrator": "supervisor",
        "guard": GUARD_VERSION if guard_on() else "off",
        "limits": supervisor.limits.model_dump(),
        "critic": critic_enabled(supervisor.critic),
        "verifier": {"mode": mode if active else "off", "minimum": minimum if active else None,
                     "model": _model(supervisor.verifier.model) if active else None},
        "rag": _rag(supervisor.workers["rag"]),
        "database": {
            "index": {k: _plain(database.index.manifest.get(k)) for k in INDEX_FIELDS},
            "statement_timeout_seconds": database.statement_timeout,
            "max_retries": database.max_retries,
            "product_pick": database.pick_mode if picker is not None else "off",
            "product_model": _model(picker.model) if picker is not None else None},
    }
    return fingerprinted(settings)
