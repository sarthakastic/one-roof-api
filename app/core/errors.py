import logging

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)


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
        except Exception:
            if started:
                raise
            # The route template, not the real path: invite links carry a secret code.
            route = getattr(scope.get("route"), "path", "unknown route")
            logger.exception("Unhandled error in %s %s", scope["method"], route)
            response = JSONResponse(
                {"detail": "Something went wrong on our side. Please try again."}, status_code=500
            )
            await response(scope, receive, send)
