"""The one door to paid AI: open only while someone's request is being served.

Nothing scheduled and no page load may spend on Claude or Jev. A key is handed
out only inside `on_demand()`, which the endpoint behind a button press (or an
operator's own command) enters; anywhere else `key` is empty, and the code that
asked does the part of its work that needs no model. What the model says is
stored, so everyone sees the latest run.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

#: USD per million tokens: (input, output, cache read, cache write).
PRICES = {
    "claude-opus-5-6": (4.00, 20.00, 0.20, 5.00),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}
# Haiku charges five times as much for a prompt over 100K tokens, cached ones counted.
LONG_PROMPT = {"claude-haiku-5-5": (100_000, 5)}


class Spent:
    """What one press has cost so far. Jev's few cents per hundred calls are left out."""

    def __init__(self) -> None:
        self.usd = 0.0
        self.calls = 0
        self._lock = threading.Lock()

    def add(self, model: str, usage) -> None:
        inp, out, read, write = PRICES[model]
        fresh = usage.input_tokens or 0
        cached = getattr(usage, "cache_read_input_tokens", 0) or 0
        stored = getattr(usage, "cache_creation_input_tokens", 0) or 0
        usd = (fresh * inp + (usage.output_tokens or 0) * out + cached * read + stored * write) / 1e6
        limit, times = LONG_PROMPT.get(model, (0, 1))
        if fresh + cached + stored > limit:
            usd *= times
        with self._lock:
            self.usd += usd
            self.calls += 1


_pressed: ContextVar[Spent | None] = ContextVar("ai_pressed", default=None)


@contextmanager
def on_demand() -> Iterator[Spent]:
    """Open the door for the work one person asked for."""
    spent = Spent()
    token = _pressed.set(spent)
    try:
        yield spent
    finally:
        _pressed.reset(token)


def key(name: str) -> str:
    """The named key, or "" when nobody asked for AI. Read it before starting
    threads: they do not inherit the press."""
    return os.environ.get(name, "") if _pressed.get() is not None else ""


def claude():
    """An Anthropic client that adds each call to the press's cost, or None
    when nobody asked or no key is set."""
    spent, k = _pressed.get(), key("ANTHROPIC_API_KEY")
    if spent is None or not k:
        return None
    import anthropic

    api = anthropic.Anthropic(api_key=k)
    send = api.messages.create

    def create(**kw):
        r = send(**kw)
        spent.add(kw["model"], r.usage)
        return r

    api.messages.create = create
    return api
