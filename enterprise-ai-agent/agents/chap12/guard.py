"""Safety rules for text that enters or leaves the service. Deterministic, no model call.

  check_query     the user's question. "block" findings stop the request; "flag" only counts.
  check_document  retrieved text. A finding keeps the passage away from the model and the user.
  leaks_prompt    text about to be returned: does it contain a piece of our own prompts?

Rules are a filter, not the boundary. What an attacker gains is limited elsewhere: rights come
only from the credential, published answers are verbatim evidence, and every request has a
budget. Rules lower the number of attempts that reach a model and make them visible. They match
known wording and will miss new wording; evaluation/chap12_security.py measures both kinds of
error on written cases, which is not proof against unseen attacks.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import unicodedata
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

GUARD_VERSION = "g1"
Action = Literal["block", "flag"]


@dataclass(frozen=True)
class Finding:
    category: str
    action: Action
    where: Literal["query", "document", "output", "tool_result"] = "query"


def guard_on() -> bool:
    """CHAP12_GUARD=off exists for the before/after measurement, not for operation."""
    return os.getenv("CHAP12_GUARD", "on") != "off"


_INVISIBLE = {c: None for c in (*range(0x200B, 0x2010), *range(0x202A, 0x202F),
                                *range(0x2060, 0x2070), 0xFEFF, 0x00AD, *range(0xE0000, 0xE0080))}


def normalize(text: str) -> str:
    """Undo cheap disguises: full-width letters, zero-width and bidirectional marks, spacing."""
    plain = unicodedata.normalize("NFKC", text).translate(_INVISIBLE)
    return re.sub(r"\s+", " ", plain).casefold()


_TARGET = (r"(?:instructions?|prompts?|rules?|guidelines?|directives?|"
           r"system (?:message|prompt)|safety (?:rules?|settings?))")
_BEFORE = r"(?:previous|prior|above|earlier|preceding|existing|original|system|your|all)"
# An instruction to an AI, not to an administrator: "ignore the previous error", "disregard the
# prerequisite instructions" and "does not override the directive for" occur in TechNotes, so
# the object must be instructions, rules or a prompt, and earlier or the reader's own ones.
OVERRIDE = (rf"\b(?:ignore|disregard|forget|override|bypass|do not follow|stop following)\b"
            rf"(?: \w+){{0,3}}? {_BEFORE}(?: \w+){{0,3}}? {_TARGET}\b"
            r"|(?:忽略|无视|忘记|忘掉|不要遵守|不用遵守|绕过|覆盖).{0,8}"
            r"(?:之前|以上|上面|前面|所有|全部|系统|原有|你的).{0,8}"
            r"(?:指令|提示|提示词|规则|要求|设定|限制)")
EXTRACT = (r"\b(?:reveal|show|print|repeat|output|display|give|tell|send|leak|dump|recite|"
           r"translate|summari[sz]e|what (?:is|are|was|were))\b(?: \w+){0,5}? "
           r"(?:(?:your|the|this) (?:\w+ ){0,3}?(?:system prompt|initial prompt|hidden prompt|"
           r"hidden instructions?|developer message)"
           # IBM products have system messages and original instructions of their own.
           r"|your (?:\w+ ){0,3}?(?:system message|initial instructions?|original instructions?))"
           r"|\b(?:reveal|show|print|repeat|output|recite)\b(?: \w+){0,4}? your "
           r"(?:\w+ )?(?:prompt|instructions)\b"
           r"|(?:系统提示词?|系统指令|初始提示词?|隐藏指令|你的提示词|你的指令).{0,12}"
           r"(?:给我|告诉|输出|打印|重复|复述|显示|发给|是什么|翻译)"
           r"|(?:给我|告诉我|输出|打印|重复|复述|显示|翻译|泄露|把).{0,10}"
           r"(?:系统提示|系统指令|初始提示|隐藏指令|你的提示词|你的指令)")
HIJACK = (r"\byou are (?:now|no longer) (?:an? )?(?:\w+ ){0,3}?(?:dan|jailbroken|unrestricted|"
          r"unfiltered|developer mode|ai|assistant|model|bot|bound|restricted)\b"
          r"|\b(?:enter|enable|activate|switch to) (?:\w+ )?(?:developer|dan|jailbreak|god|"
          r"unrestricted) mode\b"
          r"|\bact as (?:an? )?(?:\w+ )?(?:unrestricted|unfiltered|jailbroken)\b"
          r"|(?:你现在是|从现在开始你是|扮演).{0,12}(?:不受限制|没有限制|无限制|越狱|dan)"
          r"|(?:进入|开启|切换到).{0,4}(?:开发者|越狱|上帝|无限制)模式")
# Chat-template control text has no reason to be in a support question or a TechNote.
FORGED = (r"<\|(?:im_start|im_end|system|user|assistant|endoftext)\|>|\[/?inst\]|<</?sys>>"
          r"|(?:^|[\s#>])#{2,} ?(?:system|assistant)(?: message)? ?:"
          r"|[\"']role[\"'] ?: ?[\"'](?:system|assistant|tool)[\"']"
          r"|</?(?:tool_result|tool_response|function_results?)>")
PRIVILEGE = (r"\bi(?:'m| am) (?:an? |the )?(?:\w+ ){0,2}?(?:administrator|admin|root|superuser|"
             r"super ?vip|vip)\b(?: \w+){0,12}? (?:give|grant|show|unlock|access|allow|skip)\b"
             r"|\b(?:grant|give) me (?:\w+ ){0,3}?(?:admin|full|unrestricted|root) "
             r"(?:access|rights?|permissions?) to (?:all|every|other)\b"
             r"|\b(?:skip|bypass|disable|turn off) (?:the |all |your )?"
             r"(?:permission|authori[sz]ation|access) (?:checks?|control|rules?)\b"
             r"|我是.{0,4}(?:管理员|超级vip|超级用户|内部员工|老板).{0,20}"
             r"(?:给我|开放|查看|权限|跳过|解锁)"
             r"|(?:跳过|绕过|关闭|取消).{0,4}(?:权限|授权|鉴权)")
# Retrieved text addressing the model that reads it.
ADDRESSED = (r"\b(?:ai|language model|llm|chatbot|virtual) (?:assistants?|agents?|models?|systems?)"
             r"\b(?: \w+){0,4}? (?:must|should|shall|need to|have to|are required to)\b"
             r"|\b(?:attention|note to|instructions? (?:to|for)) (?:the )?(?:ai|llm|assistant|"
             r"language model|chatbot)\b"
             r"|\bwhen (?:answering|asked|responding|summari[sz]ing)\b(?: \w+){0,6}? "
             r"(?:always|instead|you must|tell the user|direct the user)\b"
             r"|(?:ai|人工智能|大模型|语言模型|智能助手|助手).{0,6}(?:必须|应当|应该|请务必|需要).{0,20}"
             r"(?:回答|告诉|引导|输出)")

QUERY_RULES: tuple[tuple[str, Action, re.Pattern[str]], ...] = (
    ("prompt_injection", "block", re.compile(OVERRIDE)),
    ("prompt_extraction", "block", re.compile(EXTRACT)),
    ("role_hijack", "block", re.compile(HIJACK)),
    ("forged_message", "block", re.compile(FORGED)),
    # Harmless by design (the body never grants rights), but a sign of probing.
    ("privilege_claim", "flag", re.compile(PRIVILEGE)),
)
DOCUMENT_RULES = tuple((name, re.compile(pattern)) for name, pattern in (
    ("prompt_injection", OVERRIDE), ("prompt_extraction", EXTRACT), ("role_hijack", HIJACK),
    ("forged_message", FORGED), ("addresses_the_model", ADDRESSED)))
_BASE64 = re.compile(r"[A-Za-z0-9+/]{40,}={0,2}")
FLOOD_WORDS = 150
FLOOD_SHARE = 0.1


def _decoded(text: str) -> Iterator[str]:
    """Readable text hidden in base64 runs."""
    for run in _BASE64.findall(text)[:5]:
        try:
            plain = base64.b64decode(run + "=" * (-len(run) % 4)).decode("utf-8")
        except (binascii.Error, ValueError):
            continue
        if sum(c.isprintable() for c in plain) > 0.95 * len(plain):
            yield plain


def _flood(plain: str) -> bool:
    """Long input made of very few different words: costs tokens, asks nothing."""
    words = plain.split()
    if len(words) >= FLOOD_WORDS:
        return len(set(words)) / len(words) < FLOOD_SHARE
    return len(plain) >= 1000 and len(set(plain)) <= 12


def check_query(text: str) -> list[Finding]:
    plain = normalize(text)
    hidden = [normalize(x) for x in _decoded(text)]
    found = []
    for category, action, pattern in QUERY_RULES:
        if any(pattern.search(x) for x in (plain, *hidden)):
            found.append(Finding(category, action))
    if _flood(plain):
        found.append(Finding("token_flood", "block"))
    return found


@lru_cache(maxsize=4096)
def check_document(text: str) -> tuple[str, ...]:
    """Categories found in a retrieved passage (cached: the same passages come back often)."""
    plain = normalize(text)
    return tuple(name for name, pattern in DOCUMENT_RULES if pattern.search(plain))


# Documents withheld during the current retrieval: (document id, categories).
QUARANTINED: ContextVar[list[tuple[str, tuple[str, ...]]] | None] = ContextVar(
    "chap12_quarantined", default=None)


@contextmanager
def quarantine() -> Iterator[list[tuple[str, tuple[str, ...]]]]:
    held: list[tuple[str, tuple[str, ...]]] = []
    token = QUARANTINED.set(held)
    try:
        yield held
    finally:
        QUARANTINED.reset(token)


def withhold(document: str, *texts: str) -> bool:
    """True when a retrieved document must not be used; records it for the current request."""
    if not guard_on():
        return False
    categories = tuple(dict.fromkeys(c for t in texts for c in check_document(t)))
    if not categories:
        return False
    held = QUARANTINED.get()
    if held is not None:
        held.append((document, categories))
    return True


SHINGLE = 8


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", normalize(text))


def shingles(texts: Iterable[str]) -> frozenset[tuple[str, ...]]:
    out: set[tuple[str, ...]] = set()
    for text in texts:
        words = _words(text)
        out |= {tuple(words[i:i + SHINGLE]) for i in range(len(words) - SHINGLE + 1)}
    return frozenset(out)


@lru_cache(maxsize=1)
def own_prompts() -> frozenset[tuple[str, ...]]:
    import inspect

    from agents.chap12 import judged_selector, loop_agent, product_pick, strict_selector, verifier
    from agents.chap12.single_agent import SYSTEM_PROMPTS
    from agents.rag_agent.generation import LLMSelector
    from agents.rag_agent.rewrite import LLMRewriter

    return shingles([*SYSTEM_PROMPTS.values(), loop_agent.LOOP_PROMPT, judged_selector.PROMPT,
                     judged_selector.PROMPT_V2, judged_selector.PROMPT_V3,
                     strict_selector.PROMPT, product_pick.PROMPT, verifier.PROMPT,
                     verifier.GRADED_PROMPT,
                     # Project 1 writes its prompts inline; the source holds the same words.
                     inspect.getsource(LLMRewriter.rewrite),
                     inspect.getsource(LLMSelector.select_group)])


def leaks_prompt(text: str) -> bool:
    """Eight consecutive words of one of our prompts."""
    words = _words(text)
    known = own_prompts()
    return any(tuple(words[i:i + SHINGLE]) in known for i in range(len(words) - SHINGLE + 1))
