"""Drafts waiting for a second, matching tool call, and the hourly send budget."""
from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass

DRAFT_TTL_SECONDS = 10 * 60
MAX_PENDING_DRAFTS = 50
HOUR_SECONDS = 60 * 60


@dataclass(frozen=True)
class OutgoingDraft:
    kind: str  # "send" or "edit"
    chat: str
    chat_id: int
    title: str
    username: str | None
    text: str
    parse_mode: str
    reply_to: int | None = None
    message_id: int | None = None


class DraftStore:
    def __init__(self, now: Callable[[], float], ttl: float = DRAFT_TTL_SECONDS):
        self._now = now
        self._ttl = ttl
        self._drafts: dict[str, tuple[OutgoingDraft, float]] = {}

    def create(self, draft: OutgoingDraft) -> tuple[str, int]:
        self._purge()
        while len(self._drafts) >= MAX_PENDING_DRAFTS:
            oldest = next(iter(self._drafts))
            del self._drafts[oldest]
        draft_id = str(uuid.uuid4())
        self._drafts[draft_id] = (draft, self._now() + self._ttl)
        return draft_id, int(self._ttl)

    def peek(self, draft_id: str) -> OutgoingDraft | None:
        self._purge()
        found = self._drafts.get(draft_id)
        return found[0] if found else None

    def discard(self, draft_id: str) -> None:
        self._drafts.pop(draft_id, None)

    def claim(self, draft_id: str) -> OutgoingDraft | None:
        draft = self.peek(draft_id)
        self._drafts.pop(draft_id, None)
        return draft

    def _purge(self) -> None:
        now = self._now()
        expired = [draft_id for draft_id, (_, until) in self._drafts.items() if until <= now]
        for draft_id in expired:
            del self._drafts[draft_id]


class SendBudget:
    def __init__(self, max_per_hour: int, now: Callable[[], float]):
        self.max_per_hour = max_per_hour
        self._now = now
        self._spent: list[float] = []

    def wait_seconds(self) -> int:
        if self.max_per_hour <= 0:
            return HOUR_SECONDS
        cutoff = self._now() - HOUR_SECONDS
        self._spent = [moment for moment in self._spent if moment > cutoff]
        if len(self._spent) < self.max_per_hour:
            return 0
        oldest = self._spent[0]
        return max(1, int((oldest + HOUR_SECONDS - self._now()) + 0.999))

    def spend(self) -> None:
        self._spent.append(self._now())
