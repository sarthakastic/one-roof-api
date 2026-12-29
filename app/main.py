import logging

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.core.config import get_settings
from app.core.deps import DbSession
from app.core.errors import UnhandledErrorMiddleware, invalid_input
from app.core.rate_limit import RateLimitMiddleware
from app.modules.ai.router import router as ai_router
from app.modules.auth_hooks.router import router as auth_hooks_router
from app.modules.availability.router import router as availability_router
from app.modules.calendar.router import router as calendar_router
from app.modules.chores.router import router as chores_router
from app.modules.demo.router import router as demo_router
from app.modules.invites.router import router as invites_router
from app.modules.notifications.router import router as notifications_router
from app.modules.requests.router import router as requests_router
from app.modules.telegram.outbox import DeliverToTelegram
from app.modules.telegram.router import router as telegram_router
from app.modules.users.router import router as users_router
from app.modules.whatsapp.router import router as whatsapp_router
from app.modules.workspaces.router import router as workspaces_router

logging.basicConfig(level=logging.INFO)
# It logs every address it calls, and Telegram puts the bot's token in the address.
logging.getLogger("httpx").setLevel(logging.WARNING)


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="One Roof API",
        version="0.1.0",
        # Without the schema, /docs and /redoc are off too.
        openapi_url="/openapi.json" if settings.show_api_docs else None,
    )
    app.add_exception_handler(RequestValidationError, invalid_input)
    # The last one added runs outermost, so CORS headers also reach error responses.
    app.add_middleware(DeliverToTelegram)
    app.add_middleware(UnhandledErrorMiddleware)
    app.add_middleware(
        RateLimitMiddleware,
        per_minute=settings.requests_per_minute,
        ip_header=settings.client_ip_header,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health", tags=["meta"])
    async def health(db: DbSession) -> dict[str, str]:
        await db.execute(text("select 1"))
        return {"status": "ok"}

    app.include_router(users_router)
    app.include_router(demo_router)
    app.include_router(workspaces_router)
    app.include_router(chores_router)
    app.include_router(availability_router)
    app.include_router(calendar_router)
    app.include_router(requests_router)
    app.include_router(ai_router)
    app.include_router(notifications_router)
    app.include_router(invites_router)
    app.include_router(auth_hooks_router)
    app.include_router(whatsapp_router)
    app.include_router(telegram_router)
    return app


app = create_app()
