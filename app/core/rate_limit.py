import logging
import time
from collections import Counter

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 60
# Supabase and Meta call these from shared addresses, and every call is signed.
UNLIMITED_PREFIXES = ("/hooks/", "/webhooks/")


class RateLimitMiddleware:
    """Cap requests per address per minute.

    Counts live in this process, which is enough while the API runs as a single one. With
    several, each would allow the full limit.
    """

    def __init__(self, app: ASGIApp, *, per_minute: int, ip_header: str = "") -> None:
        self.app = app
        self.per_minute = per_minute
        self.ip_header = ip_header
        self.window = 0
        self.counts: Counter[str] = Counter()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"].startswith(UNLIMITED_PREFIXES):
            await self.app(scope, receive, send)
            return

        now = time.monotonic()
        window = int(now // WINDOW_SECONDS)
        if window != self.window:
            # Starting over each minute also keeps the table small.
            self.window, self.counts = window, Counter()
        address = self._address(scope)
        self.counts[address] += 1
        if self.counts[address] <= self.per_minute:
            await self.app(scope, receive, send)
            return

        if self.counts[address] == self.per_minute + 1:
            logger.warning("Request limit reached for one address")
        response = JSONResponse(
            {"detail": "Too many requests. Please wait a minute and try again."},
            status_code=429,
            headers={"Retry-After": str(WINDOW_SECONDS - int(now % WINDOW_SECONDS))},
        )
        await response(scope, receive, send)

    def _address(self, scope: Scope) -> str:
        if self.ip_header:
            forwarded = Headers(scope=scope).get(self.ip_header)
            if forwarded:
                return forwarded
        client = scope.get("client")
        return client[0] if client else "unknown"
