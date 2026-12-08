"""E11 (2026-12-07): ease the over-strict refusals found by the oracle diagnosis.

With the gold document in hand the local system still refused 34 of 112 answerable questions,
28 of them with the answer in the evidence (results/chap12/e10_refusals.json). The selection
refusal reasons fell into three groups: demanding an exact match of the user's version or
scenario, treating a negative answer ("not supported") as no answer, and "only the same topic".

Selection prompt v2 (CHAP12_SELECT_PROMPT=v2): Project 1's selection prompt is inline in
LLMSelector.select_group and is not modified; the selector's model is wrapped so that, on that
one prompt only, three clarifications are inserted before "Return sufficient and source_ids
only." Every Project 1 rule stays. Other prompts (the conflict review, the judge) pass through
unchanged. The wrapper keeps budget metering (it wraps the BudgetedModel) and exposes `inner`.

Judge prompt v3 (CHAP12_JUDGE_PROMPT=v3) is in judged_selector.PROMPT_V3.
"""

from __future__ import annotations

from typing import Any

SELECTION_HEAD = "Answer an enterprise technical-support question by selecting"
ANCHOR = "Return sufficient and source_ids only."
SELECT_V2_ADDITION = (
    "Clarifications: (1) A source applies when its stated version range, platform list or "
    "product family includes the user's, or does not exclude it; do not require the source "
    "to describe the user's exact scenario or environment. (2) A direct negative or limiting "
    "answer - 'not supported', 'cannot', 'not possible', 'known limitation', 'by design' - "
    "answers the question. (3) A source that names the user's error, message or symptom (in "
    "any wording) and gives its cause, a fix, a workaround or steps answers the question. "
)


def amend_selection_prompt(prompt: str) -> str:
    if prompt.startswith(SELECTION_HEAD) and ANCHOR in prompt:
        return prompt.replace(ANCHOR, SELECT_V2_ADDITION + ANCHOR, 1)
    return prompt


class SelectPromptV2:
    """Model wrapper: amends Project 1's selection prompt, passes everything else through."""

    def __init__(self, model: Any) -> None:
        self.model = model

    @property
    def inner(self) -> Any:
        return getattr(self.model, "inner", self.model)

    async def generate(self, prompt: str, schema: dict[str, Any]) -> str:
        result: str = await self.model.generate(amend_selection_prompt(prompt), schema)
        return result

    def __getattr__(self, name: str) -> Any:
        return getattr(self.model, name)


def select_prompt_version() -> str:
    """CHAP12_SELECT_PROMPT wins; otherwise `adopted.select_prompt` (E11), default "v1"."""
    import os

    from agents.chap12.factory import tuned_config

    return os.getenv("CHAP12_SELECT_PROMPT") or str(tuned_config().get("select_prompt") or "v1")
