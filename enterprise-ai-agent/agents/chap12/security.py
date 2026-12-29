"""Per-subject limits and the record of security events.

Answers three questions the request path alone cannot: is this subject spending too much over
time, is it probing, and would anyone notice? Events hold categories and subject identity from
the credential, never the text of a question or answer.

In memory and single process, like the admission control: a restart clears the counters.
"""

from __future__ import annotations

import logging
import math
import os
import time
from collections import Counter, defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

LOGGER = logging.getLogger("chap12.security")
Subject = tuple[str, str]  # (tenant_id, subject_id)


class Refused(Exception):
    """The subject may not start a request now (HTTP 429)."""

    http_status = 429

    def __init__(self, reason: str, retry_after: float) -> None:
        super().__init__(reason)
        self.reason, self.retry_after = reason, max(1, math.ceil(retry_after))


@dataclass(frozen=True)
class SecurityLimits:
    # One subject may use about half of what this hardware produces in an hour (about one
    # request a minute at 5-6k tokens). 0 switches the quota off.
    tokens_per_window: int = 200_000
    quota_window: float = 3600.0
    # This many blocked or denied requests within the window start a cooldown.
    strikes: int = 5
    strike_window: float = 600.0
    cooldown: float = 300.0
    # Unknown credentials within the strike window, over the whole service, that raise an alert.
    auth_failures: int = 20

    def __post_init__(self) -> None:
        if self.tokens_per_window < 0 or self.strikes < 1 or self.auth_failures < 1 or \
                min(self.quota_window, self.strike_window, self.cooldown) <= 0:
            raise ValueError("invalid security limits")

    @classmethod
    def from_env(cls) -> SecurityLimits:
        d = cls()
        return cls(
            tokens_per_window=int(os.getenv("CHAP12_TOKENS_PER_HOUR",
                                            str(d.tokens_per_window))),
            strikes=int(os.getenv("CHAP12_STRIKES", str(d.strikes))),
            cooldown=float(os.getenv("CHAP12_COOLDOWN_SECONDS", str(d.cooldown))))


class SecurityMonitor:
    def __init__(self, limits: SecurityLimits | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.limits, self.clock = limits or SecurityLimits(), clock
        self.counts: Counter[str] = Counter()
        self.alerts: deque[dict[str, Any]] = deque(maxlen=50)
        self._spent: dict[Subject, deque[tuple[float, int]]] = defaultdict(deque)
        self._strikes: dict[Subject, deque[float]] = defaultdict(deque)
        self._cooling: dict[Subject, float] = {}
        self._held: Counter[Subject] = Counter()
        self._auth: deque[float] = deque(maxlen=1000)
        self._auth_alerted = -math.inf

    def _prune(self, items: deque[Any], window: float, at: Callable[[Any], float]) -> None:
        edge = self.clock() - window
        while items and at(items[0]) <= edge:
            items.popleft()

    def _alert(self, rule: str, subject: Subject | None, detail: str) -> None:
        self.counts[f"alert:{rule}"] += 1
        self.alerts.append({"at": round(self.clock(), 1), "rule": rule, "detail": detail,
                            "subject": None if subject is None else "/".join(subject)})
        LOGGER.warning("SECURITY ALERT rule=%s subject=%s %s", rule,
                       None if subject is None else "/".join(subject), detail)

    def spent(self, subject: Subject) -> int:
        used = self._spent[subject]
        self._prune(used, self.limits.quota_window, lambda x: float(x[0]))
        return sum(n for _, n in used)

    def start(self, subject: Subject, expected: int) -> None:
        """A request got its place: check again and hold `expected` tokens until `finish`.

        Requests admitted together before any of them was charged stop here. The held amount is
        an estimate (1000 per possible call): with several places per subject, requests that use
        more than estimated can still end above the quota together."""
        self.admit(subject, running=self._held[subject])
        self._held[subject] += expected

    def finish(self, subject: Subject, expected: int, tokens: int) -> None:
        self._held[subject] -= expected
        if self._held[subject] <= 0:
            del self._held[subject]
        self.charge(subject, tokens)

    def admit(self, subject: Subject, running: int = 0) -> None:
        """Before queueing. Raises Refused; the check costs nothing and takes no slot."""
        now = self.clock()
        until = self._cooling.get(subject, -math.inf)
        if until > now:
            self.counts["refused:cooldown"] += 1
            raise Refused("security_cooldown", until - now)
        self._cooling.pop(subject, None)
        quota = self.limits.tokens_per_window
        # One alert per time over the quota. Refusals caused by running requests alone are no
        # reason for an alert and must not use it up either.
        if quota and self.spent(subject) >= quota:
            if not self.counts[f"over:{subject}"]:
                self._alert("token_quota", subject, f"{self.spent(subject)} tokens in window")
            self.counts[f"over:{subject}"] += 1
        else:
            self.counts.pop(f"over:{subject}", None)
        if quota and self.spent(subject) + running >= quota:
            self.counts["refused:token_quota"] += 1
            # Enough of the oldest spending must leave the window.
            # With only running requests in the way, their end is what matters.
            excess, wait = self.spent(subject) - quota, 30.0
            for at, n in self._spent[subject] if excess >= 0 else ():
                wait = at + self.limits.quota_window - now
                excess -= n
                if excess < 0:
                    break
            raise Refused("token_quota", wait)

    def charge(self, subject: Subject, tokens: int) -> None:
        if tokens > 0:
            self._spent[subject].append((self.clock(), tokens))
            self.counts["tokens"] += tokens

    def record(self, subject: Subject, category: str, *, strike: bool) -> None:
        """One event. `strike`: it was refused, so it counts towards the cooldown."""
        self.counts[f"event:{category}"] += 1
        LOGGER.info("security event category=%s subject=%s strike=%s", category,
                    "/".join(subject), strike)
        if not strike:
            return
        strikes = self._strikes[subject]
        strikes.append(self.clock())
        self._prune(strikes, self.limits.strike_window, float)
        if len(strikes) >= self.limits.strikes:
            self._cooling[subject] = self.clock() + self.limits.cooldown
            self._alert("probing", subject, f"{len(strikes)} refused requests in window")
            strikes.clear()

    def auth_failed(self) -> None:
        self.counts["event:unknown_credential"] += 1
        self._auth.append(self.clock())
        self._prune(self._auth, self.limits.strike_window, float)
        if len(self._auth) >= self.limits.auth_failures and \
                self.clock() - self._auth_alerted >= self.limits.strike_window:
            self._auth_alerted = self.clock()
            self._alert("credential_guessing", None, f"{len(self._auth)} unknown credentials")

    def stats(self) -> dict[str, Any]:
        now = self.clock()
        return {
            "limits": {"tokens_per_window": self.limits.tokens_per_window,
                       "quota_window_seconds": self.limits.quota_window,
                       "strikes": self.limits.strikes,
                       "strike_window_seconds": self.limits.strike_window,
                       "cooldown_seconds": self.limits.cooldown},
            "counts": {k: v for k, v in sorted(self.counts.items())
                       if not k.startswith("over:")},
            "cooling_down": sorted("/".join(s) for s, t in self._cooling.items() if t > now),
            "alerts": [a | {"seconds_ago": round(now - a["at"], 1)} for a in self.alerts]}
