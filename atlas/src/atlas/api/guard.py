"""Keeping a sick dependency's trouble to itself (lesson 7.9).

    guard = Guard("embeddings")
    vectors = await guard.run(embedder.embed, ["early stopping"], "query")

A guard gives one dependency its own few threads, so when it hangs, only its own callers
wait. After several failures in a row it stops calling for a while: callers get an error at
once and can fall back, and the dependency gets a chance to recover (a circuit breaker).
"""

import logging
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from functools import partial

import anyio
from anyio.to_thread import run_sync

from atlas.api.telemetry import DEPENDENCY_CALLS
from atlas.llm import LLMError

logger = logging.getLogger("atlas.api")

_END = object()


class Guard:
    """Everything here runs on the event loop, so its counters need no lock."""

    def __init__(
        self,
        name: str,
        max_calls: int = 8,
        max_wait: float = 1.0,
        max_failures: int = 5,
        pause_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.max_wait = max_wait
        self.max_failures = max_failures
        self.pause_seconds = pause_seconds
        self.clock = clock
        self.slots = anyio.Semaphore(max_calls)
        # Not the 40 threads that the whole application shares (lesson 4.17).
        self.threads = anyio.CapacityLimiter(max_calls)
        self.failures_in_a_row = 0
        self.paused_until = 0.0
        for outcome in ("ok", "failed", "refused"):
            DEPENDENCY_CALLS.labels(name, outcome)  # starts at 0 (lesson 7.8)

    async def run[**P, T](self, call: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        """Run a blocking call in one of this guard's threads; LLMError if it's refused."""
        async with self._slot():
            return await run_sync(partial(call, *args, **kwargs), limiter=self.threads)

    async def stream[T](self, items: Iterator[T]) -> AsyncGenerator[T]:
        """The items of a blocking iterator, holding one slot until the last one."""
        async with self._slot():
            while True:
                item = await run_sync(next, items, _END, limiter=self.threads)
                if item is _END:
                    return
                yield item  # type: ignore[misc]  # not _END, so it's a T

    @asynccontextmanager
    async def _slot(self) -> AsyncIterator[None]:
        if self._is_paused():
            raise self._refuse("is paused after repeated failures")
        try:
            with anyio.fail_after(self.max_wait):
                await self.slots.acquire()
        except TimeoutError:
            raise self._refuse("is busy") from None
        try:
            yield
        except LLMError:
            self._note_failure()
            raise
        else:
            self.failures_in_a_row = 0
            DEPENDENCY_CALLS.labels(self.name, "ok").inc()
        finally:
            self.slots.release()

    def _is_paused(self) -> bool:
        if self.failures_in_a_row < self.max_failures:
            return False
        if self.clock() < self.paused_until:
            return True
        # The pause is over: this one call may try. Everyone else stays paused until it has
        # succeeded, or a crowd would knock the dependency over again.
        self.paused_until = self.clock() + self.pause_seconds
        return False

    def _note_failure(self) -> None:
        DEPENDENCY_CALLS.labels(self.name, "failed").inc()
        self.failures_in_a_row += 1
        if self.failures_in_a_row >= self.max_failures:
            self.paused_until = self.clock() + self.pause_seconds
        # Once per outage, not once per call that was still waiting or per failed trial.
        if self.failures_in_a_row == self.max_failures:
            logger.warning(
                "dependency paused",
                extra={"dependency": self.name, "seconds": self.pause_seconds},
            )

    def _refuse(self, reason: str) -> LLMError:
        DEPENDENCY_CALLS.labels(self.name, "refused").inc()
        return LLMError(f"{self.name} {reason}")
