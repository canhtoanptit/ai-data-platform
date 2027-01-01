"""The execution budget of one request, counted as the request runs (02 §3.5, 05 §2.2).

`RequestContext.budget` is the limit; a `BudgetTracker` is the count. One tracker per request is held in a
context variable and entered by `RequestService` with `async with budget_scope(ctx.budget):` — later also by
each durable activity, seeded from the workflow's counters. Whoever makes a model or a tool call asks
`current_budget()` for it: there is no scope outside a request, and a call made without one is a bug, so the
accessor raises rather than returning a tracker nobody reads.

A limit is checked *before* a call (`before_model_call`, `before_tool_call`): the call that would pass it is
not made. What a call used is recorded after it (`record_model_call`, `record_tool_call`), and the tokens and
the cost are limits as well — a call is refused once either is reached, because what the next one costs is
not known until it has run.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from decimal import Decimal

from aep.common.errors import PlatformError
from aep.common.types import ExecutionBudget, UsageSummary

_MICRODOLLAR = Decimal("0.000001")


class BudgetTracker:
    def __init__(self, budget: ExecutionBudget, usage: UsageSummary | None = None) -> None:
        self.budget = budget
        # Seeded from a workflow's counters when a durable activity resumes the request.
        seed = usage or UsageSummary()
        self.model_calls = seed.model_calls
        self.tool_calls = seed.tool_calls
        self.input_tokens = seed.input_tokens
        self.output_tokens = seed.output_tokens
        self.cached_tokens = seed.cached_tokens
        self.cost_usd = seed.cost_usd

    @classmethod
    def system(cls, max_model_calls: int = 1000) -> "BudgetTracker":
        """A tracker for work the platform starts on its own account — building an example index (05 §3.6) —
        so that work is never charged to the request whose arrival happened to trigger it. Generous on every
        limit, because nobody's request is bounded by it; the count is still kept."""
        return cls(
            ExecutionBudget(
                max_model_calls=max_model_calls,
                max_tool_calls=0,
                max_tokens=2_000_000_000,
                max_cost_usd=Decimal("1000000"),
            )
        )

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def _exhausted(self, limit: str) -> PlatformError:
        return PlatformError("budget.exhausted", details={"limit": limit})

    def _check_spend(self) -> None:
        if self.tokens >= self.budget.max_tokens:
            raise self._exhausted("max_tokens")
        if self.cost_usd >= self.budget.max_cost_usd:
            raise self._exhausted("max_cost_usd")

    def before_model_call(self) -> None:
        """Raise `budget.exhausted` when another model call would pass a limit."""
        if self.model_calls >= self.budget.max_model_calls:
            raise self._exhausted("max_model_calls")
        self._check_spend()

    def before_tool_call(self) -> None:
        if self.tool_calls >= self.budget.max_tool_calls:
            raise self._exhausted("max_tool_calls")
        self._check_spend()

    def record_model_call(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cached_tokens: int = 0,
        cost_usd: Decimal = Decimal("0"),
    ) -> None:
        self.model_calls += 1
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cached_tokens += cached_tokens
        self.cost_usd += cost_usd

    def record_tool_call(self) -> None:
        self.tool_calls += 1

    def usage(self, *, latency_ms: int = 0) -> UsageSummary:
        """The request's `UsageSummary` (02 §3.9): what was counted, and how long the request took."""
        return UsageSummary(
            model_calls=self.model_calls,
            tool_calls=self.tool_calls,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            cached_tokens=self.cached_tokens,
            # Six decimal places, as the column holds them and 02 §3.9 shows them ("0.004120").
            cost_usd=self.cost_usd.quantize(_MICRODOLLAR),
            latency_ms=latency_ms,
        )


_current: ContextVar[BudgetTracker | None] = ContextVar("aep_budget", default=None)


def current_budget() -> BudgetTracker:
    tracker = _current.get()
    if tracker is None:
        raise RuntimeError("no budget scope is active: a model or tool call was made outside a request")
    return tracker


@asynccontextmanager
async def budget_scope(budget: ExecutionBudget | BudgetTracker) -> AsyncIterator[BudgetTracker]:
    """Make a tracker the current one for the code inside. Given an `ExecutionBudget`, a new tracker."""
    tracker = budget if isinstance(budget, BudgetTracker) else BudgetTracker(budget)
    token = _current.set(tracker)
    try:
        yield tracker
    finally:
        _current.reset(token)
