"""E11: selection prompt v2 wrapper and judge prompt v3."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from agents.chap12.judged_selector import PROMPT, PROMPT_V3, JudgedSelector
from agents.chap12.lenient import (
    ANCHOR,
    SELECT_V2_ADDITION,
    SELECTION_HEAD,
    SelectPromptV2,
    amend_selection_prompt,
)
from evaluation.chap12_e11 import decide
from tests.chap12.test_judged_selector import EVIDENCE, Model


class Recorder(Model):
    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.prompts: list[str] = []
        self.inner = "raw"

    async def generate(self, prompt: str, schema: dict[str, Any]) -> str:
        self.prompts.append(prompt)
        return await super().generate(prompt, schema)


def test_only_the_selection_prompt_is_amended() -> None:
    selection = f"{SELECTION_HEAD} relevant evidence. rules. {ANCHOR} Select at most two."
    amended = amend_selection_prompt(selection)
    assert amended.replace(SELECT_V2_ADDITION, "") == selection
    assert amended.index(SELECT_V2_ADDITION) < amended.index(ANCHOR)
    for other in ("KIND: ANSWER_JUDGE\n" + ANCHOR, "Audit an already-selected answer " + ANCHOR):
        assert amend_selection_prompt(other) == other


def test_wrapper_amends_project1_selection_and_keeps_inner() -> None:
    inner = Recorder(["S1"], {"asked": "x", "rejected": [], "decision": "ANSWER"})
    selector = JudgedSelector(SelectPromptV2(inner), judge_model=inner, prompt_version="v3")
    draft = asyncio.run(selector.select_group("q", EVIDENCE))
    assert [q.source_id for q in draft.quotes] == ["S1"]
    select_prompt = next(p for p in inner.prompts if p.startswith(SELECTION_HEAD))
    assert SELECT_V2_ADDITION in select_prompt
    judge_prompt = next(p for p in inner.prompts if p.startswith("KIND: ANSWER_JUDGE"))
    assert judge_prompt.startswith(PROMPT_V3.split("{query")[0])
    assert SelectPromptV2(inner).inner == "raw"


def test_judge_v3_changes_only_j4() -> None:
    assert PROMPT_V3 != PROMPT and "IS an answer" in PROMPT_V3
    for rule in ("J1 It is about", "J2 It is about", "J3 The user named"):
        assert rule in PROMPT_V3
    assert PROMPT_V3.split("J4")[0] == PROMPT.split("J4")[0]
    assert PROMPT_V3.split("STEP 3")[1] == PROMPT.split("STEP 3")[1]


def test_decide_prefers_net_then_fewer_lost() -> None:
    def v(net: int, lost: int, ok: bool = True) -> dict[str, Any]:
        return {"valid": True, "paired_vs_base": {"would_pass": ok, "net": net,
                                                  "correct_answerable_lost": lost}}
    assert decide({"a": v(5, 3), "b": v(6, 3), "c": v(9, 1, ok=False)}) == "b"
    assert decide({"a": v(6, 3), "b": v(6, 1)}) == "b"
    assert decide({"a": v(9, 9, ok=False)}) is None
    assert json.dumps(decide({})) == "null"
