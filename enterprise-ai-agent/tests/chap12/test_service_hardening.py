"""Startup, configuration, withheld answers and Critic metering (architecture review 2026-12-21)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agents.chap12 import factory
from agents.chap12.budget import BudgetLimits
from agents.chap12.contracts import (
    AnalysisRequest,
    Citation,
    DataRequest,
    FinalResponse,
    RagPayload,
    WorkerResult,
)
from agents.chap12.db_worker import DatabaseQueryWorker
from agents.chap12.supervisor import Supervisor
from api.chap12_demo_credentials import demo_credentials
from api.chap12_main import create_app, load_credentials
from models.settings import Settings
from tests.chap12.conftest import context

SECRET = "WITHHELD ANSWER TEXT"


class Rag:
    name = "rag"

    def __init__(self, doc: str = "d1") -> None:
        self.doc = doc

    async def run(self, run_id: str, task_id: str, *_: Any) -> WorkerResult:
        return WorkerResult(run_id=run_id, task_id=task_id, worker="rag", status="completed",
                            payload=RagPayload(answer=SECRET, confidence=0.5,
                                               rag_status="answered", retrieved_doc_ids=[self.doc],
                                               citations=[Citation(source_id="S1", doc_id=self.doc,
                                                                   quote=SECRET)]))


def test_online_profile_refuses_to_start_without_the_adopted_configuration(
        sample_index: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(factory, "TUNED", tmp_path / "absent.json")
    monkeypatch.delenv("CHAP12_ALLOW_UNTUNED", raising=False)
    with pytest.raises(RuntimeError, match="adopted Chap12 configuration"):
        factory.build_supervisor(Settings(profile="ollama"), sample_index)
    factory.build_supervisor(Settings(profile="offline"), sample_index)  # needs no file
    monkeypatch.setenv("CHAP12_ALLOW_UNTUNED", "1")
    factory.build_supervisor(Settings(profile="ollama"), sample_index)


def test_configuration_fingerprint_follows_overrides_and_hides_credentials(
        monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(profile="ollama")
    monkeypatch.setenv("CHAP12_CREDENTIALS_JSON", "secret-table")
    before = factory.effective_config(settings)
    assert before == factory.effective_config(settings)
    assert "secret-table" not in json.dumps(before)
    monkeypatch.setenv("CHAP12_JUDGE_MODEL", "other:1b")
    assert factory.effective_config(settings)["fingerprint"] != before["fingerprint"]


def test_supervisor_is_built_once_at_startup_and_its_configuration_is_for_monitors() -> None:
    built: list[int] = []

    def make() -> Supervisor:
        built.append(1)
        supervisor = Supervisor({"rag": Rag()}, None)  # type: ignore[arg-type]
        supervisor.config = {"fingerprint": "abc"}
        return supervisor

    ctx = context()
    credentials = {hashlib.sha256(b"t").hexdigest(): ctx}
    app = create_app(make, credentials, monitors={(ctx.tenant_id, ctx.subject_id)})
    with TestClient(app) as client:
        assert built == [1]  # before any request
        headers = {"Authorization": "Bearer t"}
        assert client.post("/v1/chap12/analyze", json={"query": "q", "goal": "explain"},
                           headers=headers).status_code == 200
        assert client.get("/v1/chap12/stats", headers=headers).json()["config"] == {
            "fingerprint": "abc"}
    assert built == [1]


def test_demo_credentials_are_accepted_by_the_service() -> None:
    table = load_credentials(demo_credentials("demo"))
    ctx = table[hashlib.sha256(b"demo").hexdigest()]
    assert set(ctx.allowed_workers) == {
        "rag", "database"}


def test_startup_failure_stops_the_server() -> None:
    def broken() -> Supervisor:
        raise RuntimeError("no index")

    with pytest.raises(RuntimeError, match="no index"), TestClient(create_app(broken, {})):
        pass


def test_rejected_answer_is_absent_from_the_whole_response() -> None:
    class Rejects:
        async def answers(self, *_: Any) -> bool:
            return False

    supervisor = Supervisor({"rag": Rag()}, None, verifier=Rejects(),  # type: ignore[arg-type]
                            verify=True)
    result: FinalResponse = asyncio.run(supervisor.run(
        AnalysisRequest(query="q", goal="explain"), context()))
    assert result.status == "no_data" and SECRET not in result.model_dump_json()
    assert result.worker_results[0].payload.retrieved_doc_ids == ["d1"]  # type: ignore[union-attr]


def combined(index: Path, limits: BudgetLimits, critic: bool) -> FinalResponse:
    database = DatabaseQueryWorker(index)
    product = next(iter(database.catalog.by_id))
    supervisor = Supervisor({"rag": Rag("swg21996508"), "database": database}, database.catalog,
                            limits, critic=critic)
    return asyncio.run(supervisor.run(AnalysisRequest(
        query="zzzz", goal="explain_and_data",
        data_request=DataRequest(product=product)), context()))


def test_critic_sql_is_counted_and_capped(sample_index: Path) -> None:
    without = combined(sample_index, BudgetLimits(), critic=False).usage.sql_statements
    reviewed = combined(sample_index, BudgetLimits(), critic=True)
    assert reviewed.usage.sql_statements > without
    capped = combined(sample_index, BudgetLimits(max_sql_statements=without), critic=True)
    assert any(e.node == "critic" and e.event == "skipped" for e in capped.trace)
    assert capped.status == "completed"  # the Workers' results stand
