"""Wiring for the Chap12 Supervisor; no clients are created at import time."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from rag.techqa.data import ROOT

from agents.chap12.budget import BudgetedModel, BudgetLimits
from agents.chap12.compression import BreadthFirstCompressor
from agents.chap12.db_worker import DatabaseQueryWorker
from agents.chap12.integrity import require_approved
from agents.chap12.judged_selector import JudgedSelector
from agents.chap12.lenient import SelectPromptV2, select_prompt_version
from agents.chap12.loop_agent import LoopAgent
from agents.chap12.ollama_tokens import TokenMeteredOllamaModel
from agents.chap12.openrouter import OpenRouterModel, is_openrouter
from agents.chap12.product_pick import ProductPicker, pick_mode
from agents.chap12.rag_worker import RagWorker
from agents.chap12.security import SecurityLimits, SecurityMonitor
from agents.chap12.service import GuardedService
from agents.chap12.single_agent import OllamaToolChat, SingleAgent
from agents.chap12.snapshot import (
    JUDGE_PROMPTS,
    RERANK_PRIORS,
    RERANKERS,
    describe,
    describe_loop,
)
from agents.chap12.strict_selector import StrictSelector, selector_mode
from agents.chap12.supervisor import Supervisor
from agents.chap12.verifier import AnswerVerifier
from agents.rag_agent.compression import ContextCompressor
from agents.rag_agent.generation import EvidenceSelector, ExtractiveSelector, LLMSelector
from agents.rag_agent.rewrite import LLMRewriter, QueryRewriter, RuleRewriter
from agents.rag_agent.service import RAGAgent
from models.settings import Settings

DEFAULT_INDEX = ROOT / ".rag_data/chap12_sample.sqlite"
# Online-profile settings chosen on the tune split with the real model
# (evaluation/chap12_tune_decide.py). Absent file: apply_tuned keeps the Project 1 defaults, but
# build_supervisor refuses to start the online profile (see require_tuned).
TUNED = Path(__file__).resolve().parents[2] / "evaluation/chap12/tune/real_config.json"
ENV_KEYS = {"top_k": "AGENT_TOP_K", "max_context_tokens": "AGENT_MAX_CONTEXT_TOKENS",
            "model": "AGENT_MODEL"}  # model: round 5 (adopted only if 14b passes its rule)


def chat_model(settings: Settings, name: str) -> Any:
    """E8: an "openrouter:<id>" name runs on OpenRouter, anything else on local Ollama."""
    if is_openrouter(name):
        return OpenRouterModel(name)
    return TokenMeteredOllamaModel(settings.ollama_url, name, settings.llm_timeout)


def judge_prompt_version() -> str:
    """E8: "v1" (round 8 judge, default) or "v2" (answerable examples, a reason per veto);
    E11: "v3" (v1 with J4 narrowed)."""
    return os.getenv("CHAP12_JUDGE_PROMPT") or str(tuned_config().get("judge_prompt") or "v1")


def explain_refusal() -> bool:
    """E8 diagnostic: when the selection picks nothing, ask the same model why (trace only)."""
    return os.getenv("CHAP12_EXPLAIN_REFUSAL", "") == "1"


def evidence_order(tuned: bool) -> str:
    """E7: "breadth" (one passage per document first) or "depth" (Project 1, default)."""
    return os.getenv("CHAP12_EVIDENCE_ORDER") or (
        str(tuned_config().get("evidence_order") or "depth") if tuned else "depth")


def tuned_config() -> dict[str, Any]:
    if not TUNED.is_file():
        return {}
    data: dict[str, Any] = json.loads(TUNED.read_text(encoding="utf-8")).get("adopted", {})
    return data


def require_tuned(settings: Settings) -> None:
    """Online, a missing file would silently drop the 14B judge and the Critic: refuse instead."""
    if settings.profile == "offline" or tuned_config() or \
            os.getenv("CHAP12_ALLOW_UNTUNED") == "1":
        return
    raise RuntimeError(f"adopted Chap12 configuration not found or empty: {TUNED}. Restore it, or "
                       "set CHAP12_ALLOW_UNTUNED=1 to run with the Project 1 defaults.")


# Settings with a fixed set of values: (environment variable, key in the adopted file, values).
CHOICES: tuple[tuple[str, str | None, tuple[str, ...]], ...] = (
    ("CHAP12_RERANKER", "reranker", RERANKERS),
    ("CHAP12_RERANK_PRIOR", "rerank_prior", RERANK_PRIORS),
    ("CHAP12_SELECTOR", "selector", ("project1", "strict", "judged")),
    ("CHAP12_JUDGE_PROMPT", "judge_prompt", JUDGE_PROMPTS),
    ("CHAP12_SELECT_PROMPT", "select_prompt", ("v1", "v2")),
    ("CHAP12_EVIDENCE_ORDER", "evidence_order", ("depth", "breadth")),
    ("CHAP12_CRITIC", None, ("on", "off")),
    ("CHAP12_VERIFIER", None, ("on", "off", "graded")),
    ("CHAP12_PRODUCT_PICK", None, ("off", "fallback", "first")),
    ("CHAP12_ORCHESTRATOR", None, ("supervisor", "loop")),
    ("CHAP12_GUARD", None, ("on", "off")),
    ("TECHQA_GENERATION", None, ("extractive", "controlled")),
    ("TECHQA_RERANKER", None, ("nomic", "lexical")),
)


def check_choices(settings: Settings) -> None:
    """Refuse an unknown value instead of silently using a default.

    The message names the setting and the allowed values, never the value itself: it may be a
    misplaced credential. Unset or empty means "not configured"."""
    adopted = {} if settings.profile == "offline" else tuned_config()
    for variable, key, allowed in CHOICES:
        for source, value in ((variable, os.getenv(variable)),
                              (f"adopted.{key}", adopted.get(key) if key else None)):
            if value not in (None, "") and value not in allowed:
                raise ValueError(f"{source} has an unknown value; allowed: {', '.join(allowed)}")


def apply_tuned(settings: Settings) -> Settings:
    """Online profile only; an explicit environment variable always wins."""
    if settings.profile == "offline":
        return settings
    update = {k: v for k, v in tuned_config().items()
              if k in ENV_KEYS and os.getenv(ENV_KEYS[k]) is None}
    return settings.model_copy(update=update) if update else settings


def index_path() -> Path:
    return Path(os.getenv("CHAP12_INDEX_PATH", str(DEFAULT_INDEX)))


def budget_limits() -> BudgetLimits:
    return BudgetLimits(
        deadline_seconds=float(os.getenv("CHAP12_DEADLINE_SECONDS", "150")),
        max_llm_calls=int(os.getenv("CHAP12_MAX_LLM_CALLS", "8")),
        max_embedding_calls=int(os.getenv("CHAP12_MAX_EMBEDDING_CALLS", "4")),
        max_db_queries=int(os.getenv("CHAP12_MAX_DB_QUERIES", "4")),
        max_tool_calls=int(os.getenv("CHAP12_MAX_TOOL_CALLS", "4")),
        max_sql_statements=int(os.getenv("CHAP12_MAX_SQL_STATEMENTS", "400")),
        max_local_compute=int(os.getenv("CHAP12_MAX_LOCAL_COMPUTE", "16")),
    )


def build_rag_agent(settings: Settings, path: Path, override: Any | None = None,
                    tuned: bool = True) -> RAGAgent:
    """The Project 1 agent, unchanged, over the sample retriever, with metered model calls.

    tuned=False keeps the Project 1 settings (used for the p1_single baseline)."""
    if tuned:
        settings = apply_tuned(settings)
    from tools.sample_retriever import SampleRetrieverTool

    rewriter: QueryRewriter
    selector: EvidenceSelector
    if settings.profile == "offline":
        rewriter, selector = RuleRewriter(), ExtractiveSelector()
        # No model service offline: MiniLM rerank over stored vectors when the sidecar exists.
        offline = "minilm" if path.with_suffix(".dense.sqlite").is_file() else "lexical"
        retriever = override or SampleRetrieverTool(
            path, rerank=os.getenv("CHAP12_RERANKER", offline))
    else:
        model = BudgetedModel(
            chat_model(settings, settings.model))
        rewriter = LLMRewriter(model)
        controlled = os.getenv("TECHQA_GENERATION", "extractive") == "controlled"
        # Round 7: strict answerability selector (Project 2 subclass), only when chosen on
        # the tune split or forced by CHAP12_SELECTOR; tuned=False keeps Project 1's selector.
        mode = selector_mode(tuned_config().get("selector") if tuned else None)
        if tuned and mode == "strict":
            selector = StrictSelector(model, controlled=controlled)
        elif tuned and mode == "judged":  # round 8: select, then a separate judge call
            judge_name = os.getenv("CHAP12_JUDGE_MODEL") or str(
                tuned_config().get("judge_model") or settings.model)
            judge = model if judge_name == settings.model else BudgetedModel(
                chat_model(settings, judge_name))
            # Round 12: the selection call (Project 1 prompt + its conflict review) may also use
            # another model; the query rewrite keeps the agent model.
            select_name = os.getenv("CHAP12_SELECTOR_MODEL") or str(
                tuned_config().get("selector_model") or settings.model)
            chooser = model if select_name == settings.model else (
                judge if select_name == judge_name
                else BudgetedModel(chat_model(settings, select_name)))
            # E6: when the selection picks nothing, retry it once with this model.
            fallback_name = os.getenv("CHAP12_SELECT_FALLBACK") or str(
                tuned_config().get("select_fallback") or "")
            fallback = None if not fallback_name else (
                judge if fallback_name == judge_name else model if fallback_name ==
                settings.model else BudgetedModel(chat_model(settings, fallback_name)))
            if select_prompt_version() == "v2":  # E11: amended Project 1 selection prompt
                chooser = SelectPromptV2(chooser)
                fallback = SelectPromptV2(fallback) if fallback is not None else None
            selector = JudgedSelector(chooser, judge_model=judge, judge_name=judge_name,
                                      fallback_model=fallback, fallback_name=fallback_name,
                                      prompt_version=judge_prompt_version(),
                                      explain_refusal=explain_refusal(),
                                      controlled=controlled)
            selector.select_name = select_name  # type: ignore[attr-defined]
        else:
            selector = LLMSelector(model, controlled=controlled)
        # Reranker chosen on the tune split (round 3); CHAP12_RERANKER always wins.
        chosen = tuned_config().get("reranker") if tuned and \
            os.getenv("CHAP12_RERANKER") is None else None
        if override is None and os.getenv("CHAP12_ORACLE") == "1":  # E10: evaluation only
            from agents.chap12.oracle import OracleRetrieverTool

            override = OracleRetrieverTool(path, rerank="lexical")
        retriever = override or SampleRetrieverTool(
            path, rerank=None if chosen in (None, "nomic") else str(chosen),
            # Round 10 settings chosen on the tune split; env vars win inside the tool.
            rerank_prior=tuned_config().get("rerank_prior") if tuned else None,
            candidate_k=tuned_config().get("candidate_k") if tuned else None)
    return RAGAgent(
        rewriter=rewriter, selector=selector, retriever=retriever,
        compressor=(BreadthFirstCompressor if evidence_order(tuned) == "breadth"
                    else ContextCompressor)(settings.max_context_tokens, settings.max_sources,
                                     settings.min_relevance,
                                     model_selects_evidence=settings.profile == "ollama"),
        top_k=settings.top_k,
    )


def build_workers(settings: Settings, path: Path,
                  limits: BudgetLimits) -> tuple[RagWorker, DatabaseQueryWorker]:
    """The two Workers exactly as the Supervisor uses them (shared with experiment A)."""
    check_choices(settings)
    picker = None
    mode = pick_mode()
    if settings.profile != "offline" and mode != "off":
        # Same model as the RAG Worker, metered against the same request budget.
        picker = ProductPicker(BudgetedModel(
            chat_model(settings, settings.model)))
    try:
        database = DatabaseQueryWorker(path, statement_timeout=float(
            os.getenv("CHAP12_DB_STATEMENT_TIMEOUT", "10")), picker=picker, pick_mode=mode)
        rag = RagWorker(build_rag_agent(settings, path), timeout=limits.deadline_seconds - 5)
    except sqlite3.DatabaseError as exc:
        raise RuntimeError(f"the index {path} or its .dense.sqlite file is not readable ({exc}); "
                           "rebuild it with evaluation.chap12_rebuild_indices") from exc
    return rag, database


def build_supervisor(settings: Settings | None = None, path: Path | None = None) -> Supervisor:
    settings = settings or Settings.from_env()
    require_tuned(settings)
    path = path or index_path()
    limits = budget_limits()
    rag, database = build_workers(settings, path, limits)
    critic = tuned_config().get("critic") if settings.profile != "offline" else None
    verifier = verify = verify_min = None
    if settings.profile != "offline":
        # Same model as the RAG Worker, metered against the same request budget (round 5).
        verifier = AnswerVerifier(BudgetedModel(
            chat_model(settings, settings.model)))
        verify = tuned_config().get("verifier")
        verify_min = tuned_config().get("verifier_min_score")  # graded (round 6)
    supervisor = Supervisor({"rag": rag, "database": database}, database.catalog, limits,
                            critic=critic, verifier=verifier, verify=verify,
                            verify_min=verify_min)
    supervisor.config = describe(supervisor, settings.profile)
    return supervisor


def controller_model_name() -> str:
    """Experiment A controller: the existing 14B judge model unless CHAP12_CONTROLLER_MODEL."""
    return os.getenv("CHAP12_CONTROLLER_MODEL") or str(
        tuned_config().get("judge_model") or "qwen2.5:14b")


def build_loop_agent(supervisor: Supervisor, settings: Settings,
                     controller: Any | None = None) -> LoopAgent:
    """The Supervisor's own Workers, routed by the controller model."""
    if controller is None:
        if settings.profile == "offline":
            raise RuntimeError("the loop orchestrator needs a model; unset CHAP12_ORCHESTRATOR "
                               "or leave the offline profile")
        name = controller_model_name()
        if is_openrouter(name):
            raise ValueError("the loop controller runs on local Ollama only")
        controller = OllamaToolChat(settings.ollama_url, name)
    agent = LoopAgent(supervisor.workers, controller, supervisor.limits,
                      max_turns=int(os.getenv("CHAP12_LOOP_MAX_TURNS", "6")))
    agent.config = describe_loop(supervisor.config, agent)
    return agent


def build_service(settings: Settings | None = None, path: Path | None = None,
                  controller: Any | None = None) -> GuardedService:
    """What the API runs: the chosen orchestrator behind the safety checks."""
    settings = settings or Settings.from_env()
    path = path or index_path()
    supervisor = build_supervisor(settings, path)
    if settings.profile != "offline":
        require_approved(path)
    orchestrator = build_loop_agent(supervisor, settings, controller) if \
        os.getenv("CHAP12_ORCHESTRATOR") == "loop" else supervisor
    return GuardedService(orchestrator, SecurityMonitor(SecurityLimits.from_env()))


def build_single_agent(settings: Settings | None = None, path: Path | None = None,
                       controller: Any | None = None,
                       workers: dict[str, Any] | None = None) -> SingleAgent:
    """Experiment A: the same Workers, limits and deadline, routed by a tool-calling model.

    Pass the Supervisor's `workers` to share the very same Worker objects (evaluation)."""
    settings = settings or Settings.from_env()
    path = path or index_path()
    limits = budget_limits()
    if workers is None:
        rag, database = build_workers(settings, path, limits)
        workers = {"rag": rag, "database": database}
    if controller is None:
        name = controller_model_name()
        if is_openrouter(name):
            raise ValueError("experiment A controller runs on local Ollama only")
        controller = OllamaToolChat(settings.ollama_url, name)
    return SingleAgent(workers, controller, limits,
                       max_tool_calls=int(os.getenv("CHAP12_SINGLE_MAX_TOOL_CALLS", "4")))
