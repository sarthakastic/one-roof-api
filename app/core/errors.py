import logging
import traceback

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import DBAPIError
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)


async def invalid_input(_: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's own answer repeats the input, which may not even be sendable."""
    detail = [{key: error[key] for key in ("type", "loc", "msg")} for error in exc.errors()]
    return JSONResponse({"detail": detail}, status_code=422)


def _log_crash(scope: Scope, exc: Exception) -> None:
    # The route template, not the real path: invite links carry a secret code.
    where = f"{scope['method']} {getattr(scope.get('route'), 'path', 'unknown route')}"
    if isinstance(exc, DBAPIError):
        # Database messages quote what people typed, so log what went wrong and where without them.
        code = getattr(exc.orig, "sqlstate", None)
        frames = "".join(traceback.format_tb(exc.__traceback__))
        logger.error("Database error in %s: %s, code %s\n%s", where, type(exc).__name__, code, frames)
    else:
        logger.error("Unhandled error in %s", where, exc_info=exc)


class UnhandledErrorMiddleware:
    """Turn crashes into a normal 500 response.

    Must sit inside CORSMiddleware. Starlette's own 500 is sent outside it, without CORS
    headers, so browsers report a misleading "CORS error" and hide the real failure.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = False

        async def tracked_send(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, receive, tracked_send)
        except Exception as exc:
            if started:
                raise
            _log_crash(scope, exc)
            response = JSONResponse(
                {"detail": "Something went wrong on our side. Please try again."}, status_code=500
            )
            await response(scope, receive, send)
