"""Background loop that runs publish cycles until asked to stop."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path

from bot.services.publishing.publisher import Publisher

logger = logging.getLogger(__name__)


class PublisherRunner:
    def __init__(
        self,
        publisher: Publisher,
        *,
        interval_seconds: float,
        heartbeat_path: str | None = None,
    ) -> None:
        self._publisher = publisher
        self._interval = interval_seconds
        self._heartbeat = Path(heartbeat_path) if heartbeat_path else None
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="publisher")

    async def stop(self, grace_seconds: float = 45) -> None:
        """Let a send in flight complete and be recorded, then stop (the cycle
        checks the stop flag before each claim). Cancel only if that takes longer
        than `grace_seconds`; an interrupted send is later reported as `unknown`,
        never re-sent."""
        self._stop.set()
        if self._task is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(self._task), grace_seconds)
        except TimeoutError:
            logger.warning("publisher did not stop within %ss; cancelling", grace_seconds)
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        logger.info("publisher started (interval %ss)", self._interval)
        while not self._stop.is_set():
            try:
                await self._publisher.run_cycle(stopping=self._stop.is_set, progress=self._beat)
            except Exception:  # keep the loop alive; the next cycle retries
                logger.exception("publish cycle failed")
            else:
                self._beat()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), self._interval)
        logger.info("publisher stopped")

    def _beat(self) -> None:
        if self._heartbeat is None:
            return
        try:
            self._heartbeat.touch()
        except OSError:
            logger.warning("cannot write heartbeat file %s", self._heartbeat)
