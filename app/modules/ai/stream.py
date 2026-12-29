"""Sends an answer to the browser piece by piece, as server-sent events.

Each event is one line of JSON:
- {"type": "step", "steps": [...]}: what it's doing. Any text sent before this was only leading up to it.
- {"type": "text", "text": "..."}: the next piece of the answer.
- {"type": "done", "result": {...}}: the whole answer, always the last word on what it says.
- {"type": "error", "message": "..."}: it went wrong after it had started.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import anyio
from fastapi import HTTPException
from pydantic import BaseModel
from starlette.responses import StreamingResponse
from starlette.types import Send

logger = logging.getLogger(__name__)

Event = dict[str, Any]
Tell = Callable[[Event], None]


class EventStream(StreamingResponse):
    media_type = "text/event-stream"

    def __init__(self, events: AsyncIterator[Event]) -> None:
        # Asks everything on the way not to hold pieces back.
        headers = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}
        super().__init__(_as_lines(events), headers=headers)

    async def stream_response(self, send: Send) -> None:
        try:
            await super().stream_response(send)
        finally:
            # Also when the reader has gone, so the work stops with them.
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()


async def _as_lines(events: AsyncIterator[Event]) -> AsyncIterator[str]:
    try:
        async for event in events:
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
    finally:
        with anyio.CancelScope(shield=True):
            await events.aclose()


async def stream(work: Callable[[Tell], Awaitable[BaseModel]]) -> EventStream:
    """Run `work`, which tells us what happens along the way and returns the answer.

    A problem before the first event is raised, so it becomes a normal error response.
    """
    queue: asyncio.Queue[Event | None] = asyncio.Queue()

    async def run() -> None:
        try:
            result = await work(queue.put_nowait)
            queue.put_nowait({"type": "done", "result": result.model_dump(mode="json")})
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(run())
    try:
        first = await queue.get()
    except asyncio.CancelledError:
        await _stop(task)
        raise
    if first is None:
        await task
    return EventStream(_events(task, queue, first))


async def _events(
    task: asyncio.Task[None], queue: asyncio.Queue[Event | None], event: Event | None
) -> AsyncIterator[Event]:
    try:
        while event is not None:
            yield event
            event = await queue.get()
        try:
            await task
        except HTTPException as problem:
            yield {"type": "error", "message": problem.detail}
        except Exception as problem:
            # Not the message: it can quote what people typed.
            logger.error("A streamed answer failed: %s", type(problem).__name__)
            yield {"type": "error", "message": "Something went wrong on our side. Please try again."}
    finally:
        await _stop(task)


async def _stop(task: asyncio.Task[None]) -> None:
    """Waits for it to end, because it shares the request's database session."""
    task.cancel()
    with anyio.CancelScope(shield=True):
        await asyncio.wait([task])
    if not task.cancelled():
        # Read, so Python doesn't report it as forgotten.
        task.exception()
