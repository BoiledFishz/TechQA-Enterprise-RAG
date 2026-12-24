"""Configuration snapshot: follows what was built, ignores the rest, never carries secrets."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agents.chap12 import factory, snapshot
from api.chap12_main import create_app
from models.settings import Settings
from tests.chap12.conftest import context

MARK = "S3CRET-MARK"


@pytest.fixture(autouse=True)
def clean(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for key in list(os.environ):
        if key.startswith(("CHAP12_", "AGENT_", "TECHQA_", "OLLAMA_", "OPENROUTER_")):
            monkeypatch.delenv(key)


def config(index: Path, profile: str = "ollama") -> dict[str, Any]:
    settings = Settings.from_env() if profile == "ollama" else Settings(profile="offline")
    return factory.build_supervisor(settings, index).config


CHANGES = [
    ("TECHQA_GENERATION", "controlled"), ("TECHQA_RERANK_WEIGHTS", "0.4,0.4,0.2"),
    ("TECHQA_FALLBACK_THRESHOLD", "0.123"), ("TECHQA_RERANKER_TIMEOUT", "7"),
    ("CHAP12_RERANKER", "lexical"), ("CHAP12_RERANK_PRIOR", "fused"),
    ("CHAP12_CANDIDATE_K", "50"), ("CHAP12_NOMIC_THRESHOLD", "0.321"),
    ("CHAP12_SELECTOR", "strict"), ("CHAP12_SELECTOR_MODEL", "other:1b"),
    ("CHAP12_SELECT_PROMPT", "v2"), ("CHAP12_SELECT_FALLBACK", "qwen2.5:14b"),
    ("CHAP12_JUDGE_MODEL", "other:1b"), ("CHAP12_JUDGE_PROMPT", "v2"),
    ("CHAP12_EXPLAIN_REFUSAL", "1"), ("CHAP12_EVIDENCE_ORDER", "breadth"),
    ("CHAP12_PRODUCT_PICK", "off"), ("CHAP12_CRITIC", "off"), ("CHAP12_VERIFIER", "on"),
    ("CHAP12_DEADLINE_SECONDS", "60"), ("CHAP12_MAX_LLM_CALLS", "5"),
    ("CHAP12_DB_STATEMENT_TIMEOUT", "3"), ("CHAP12_ORACLE", "1"),
    ("AGENT_MODEL", "other:7b"), ("AGENT_TOP_K", "5"), ("AGENT_MAX_CONTEXT_TOKENS", "1000"),
    ("AGENT_MAX_SOURCES", "4"), ("AGENT_MIN_RELEVANCE", "0.3"), ("AGENT_LLM_TIMEOUT", "30"),
]


@pytest.mark.parametrize(("name", "value"), CHANGES)
def test_settings_that_change_behaviour_change_the_fingerprint(
        sample_index: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> None:
    before = config(sample_index)["fingerprint"]
    monkeypatch.setenv(name, value)
    assert config(sample_index)["fingerprint"] != before


@pytest.mark.parametrize(("name", "value"), [
    ("CHAP12_UNKNOWN", "x"), ("AGENT_QDRANT_URL", f"http://u:{MARK}@h/?k={MARK}"),
    ("AGENT_COLLECTION", "unused"),
    ("TECHQA_RELEVANCE_THRESHOLD", "0.123"),  # the calibrated nomic threshold applies
    ("CHAP12_CREDENTIALS_JSON", json.dumps({"k": MARK})),
    ("OPENROUTER_API_KEY", MARK), ("CHAP12_MCP_TOKEN", MARK),
    ("AGENT_OLLAMA_URL", f"http://u:{MARK}@h:1/?k={MARK}"),
    ("OLLAMA_BASE_URL", f"http://u:{MARK}@h:1"),
    ("CHAP12_CONTROLLER_MODEL", "single-agent-only:1b")])
def test_unused_variables_and_secrets_change_nothing(
        sample_index: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> None:
    before = config(sample_index)
    monkeypatch.setenv(name, value)
    assert config(sample_index) == before


def test_general_threshold_counts_when_no_calibrated_one_applies(
        sample_index: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHAP12_RERANKER", "lexical")
    before = config(sample_index)["fingerprint"]
    monkeypatch.setenv("TECHQA_RELEVANCE_THRESHOLD", "0.123")
    assert config(sample_index)["fingerprint"] != before


URL = f"https://u:{MARK}@h/x?k={MARK}"
ENUMERATED = [name for name, _, _ in factory.CHOICES]
FREE_TEXT = ["AGENT_MODEL", "CHAP12_JUDGE_MODEL", "CHAP12_SELECTOR_MODEL",
             "CHAP12_SELECT_FALLBACK", "AGENT_EMBEDDING_MODEL", "AGENT_COLLECTION"]


@pytest.mark.parametrize("name", ENUMERATED)
def test_unknown_choice_is_refused_without_repeating_it(
        sample_index: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv(name, URL)
    with pytest.raises(ValueError, match=name) as raised:
        config(sample_index)
    assert MARK not in str(raised.value)
    monkeypatch.setenv(name, "")  # empty means not configured
    config(sample_index)


@pytest.mark.parametrize("key", [key for _, key, _ in factory.CHOICES if key])
def test_unknown_choice_in_the_adopted_file_is_refused(
        sample_index: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    adopted = json.loads(factory.TUNED.read_text("utf-8"))["adopted"]
    path = tmp_path / "real_config.json"
    path.write_text(json.dumps({"adopted": adopted | {key: URL}}))
    monkeypatch.setattr(factory, "TUNED", path)
    with pytest.raises(ValueError, match=f"adopted.{key}") as raised:
        config(sample_index)
    assert MARK not in str(raised.value)


@pytest.mark.parametrize("name", FREE_TEXT)
def test_url_in_a_free_text_setting_is_not_shown(
        sample_index: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv(name, URL)
    assert MARK not in json.dumps(config(sample_index))


def test_snapshot_filters_text_even_if_the_startup_check_is_bypassed(
        sample_index: Path) -> None:
    supervisor = factory.build_supervisor(Settings.from_env(), sample_index)
    agent = supervisor.workers["rag"].agent  # type: ignore[attr-defined]
    agent.retriever.choice = agent.retriever.rerank_prior = URL
    agent.selector.prompt_version = URL
    supervisor.workers["database"].index.manifest = {  # type: ignore[attr-defined]
        "scope": URL, "seed": URL, "document_count": URL, "source_sha256": URL}
    assert MARK not in json.dumps(snapshot.describe(supervisor, "ollama"))


def test_every_choice_lists_the_adopted_value() -> None:
    adopted = factory.tuned_config()
    for _, key, allowed in factory.CHOICES:
        assert key is None or adopted.get(key) in (None, *allowed)


def test_adopted_file_is_not_passed_through(sample_index: Path, tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "real_config.json"
    adopted = json.loads(factory.TUNED.read_text("utf-8"))["adopted"]
    monkeypatch.setattr(factory, "TUNED", path)
    path.write_text(json.dumps({"adopted": adopted}))
    before = config(sample_index)
    path.write_text(json.dumps({"adopted": adopted | {
        "note": MARK, "nested": {"url": f"http://h/?k={MARK}"}}}))
    assert config(sample_index) == before
    path.write_text(json.dumps({"adopted": adopted | {"judge_model": f"http://h/{MARK}"}}))
    assert MARK not in json.dumps(config(sample_index))


@pytest.mark.parametrize(("value", "shown"), [
    ("qwen2.5:14b", "qwen2.5:14b"), ("openrouter:qwen/qwen-2.5-72b-instruct",
                                     "openrouter:qwen/qwen-2.5-72b-instruct"),
    ("http://user:pw@host/x", "unrecognized"), ("host/x?token=1", "unrecognized"),
    ("C:\\models\\x", "unrecognized"), ("", None), (None, None)])
def test_only_model_names_are_shown(value: Any, shown: str | None) -> None:
    assert snapshot.model_name(value) == shown


def test_dense_sidecar_is_visible_offline(sample_index: Path, tmp_path: Path) -> None:
    """With the sidecar the offline service reranks with MiniLM, without it lexically."""
    import shutil

    plain = config(sample_index, "offline")
    index = tmp_path / "with_dense.sqlite"
    shutil.copy(sample_index, index)
    with sqlite3.connect(index.with_suffix(".dense.sqlite")) as db:
        db.execute("CREATE TABLE manifest (key TEXT PRIMARY KEY, value TEXT)")
        db.execute("CREATE TABLE chunks (text TEXT, metadata TEXT, vector BLOB)")
        db.executemany("INSERT INTO manifest VALUES (?,?)", [
            ("complete", "true"), ("embedding_id", "e1"), ("documents", "1"), ("chunks", "1")])
        db.execute("INSERT INTO chunks VALUES ('t', '{}', ?)", (bytes(384 * 4),))
    db.close()
    dense = config_with_fake_encoder(index)
    assert plain["settings"]["rag"]["retrieval"]["mode"] == "sparse"
    assert dense["settings"]["rag"]["retrieval"]["mode"] == "hybrid"
    assert dense["fingerprint"] != plain["fingerprint"]


def config_with_fake_encoder(index: Path) -> dict[str, Any]:
    from types import SimpleNamespace

    from agents.chap12.dense import SampleDenseRetriever, VectorReranker
    from tools.sample_retriever import SampleRetrieverTool

    dense = SampleDenseRetriever(index.with_suffix(".dense.sqlite"),
                                 encoder=SimpleNamespace(identity="e1"))
    supervisor = factory.build_supervisor(Settings(profile="offline"), _without_sidecar(index))
    tool = SampleRetrieverTool(index, dense=dense, rerank="minilm")
    assert isinstance(tool.pipeline.reranker, VectorReranker)
    supervisor.workers["rag"].agent.retriever = tool  # type: ignore[attr-defined]
    return snapshot.describe(supervisor, "offline")


def _without_sidecar(index: Path) -> Path:
    import shutil

    copy = index.with_name("plain.sqlite")
    shutil.copy(index, copy)
    return copy


def test_stats_shows_no_secret_and_only_to_monitors(sample_index: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("AGENT_QDRANT_URL", "AGENT_OLLAMA_URL", "CHAP12_WHATEVER"):
        monkeypatch.setenv(name, f"http://u:{MARK}@h/?k={MARK}")
    ctx = context()
    credentials = {hashlib.sha256(b"m").hexdigest(): ctx,
                   hashlib.sha256(b"u").hexdigest(): ctx.model_copy(
                       update={"subject_id": "ordinary"})}
    app = create_app(lambda: factory.build_supervisor(Settings.from_env(), sample_index),
                     credentials, monitors={(ctx.tenant_id, ctx.subject_id)})
    with TestClient(app) as client:
        def get(token: str | None) -> Any:
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            return client.get("/v1/chap12/stats", headers=headers)

        assert (get(None).status_code, get("u").status_code) == (401, 403)
        response = get("m")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert MARK not in response.text and str(sample_index) not in response.text
    settings = response.json()["config"]["settings"]
    assert settings["rag"]["judge_model"]["name"] == "qwen2.5:14b" and settings["critic"]
