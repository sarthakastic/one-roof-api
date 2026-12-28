import hashlib
import hmac
import json
import logging

from fastapi import APIRouter, HTTPException, Query, Request, Response, status

from app.core.config import get_settings
from app.core.deps import DbSession
from app.modules.whatsapp.service import apply_status_updates

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks/whatsapp", tags=["whatsapp"])


@router.get("")
async def verify_webhook(
    mode: str = Query(alias="hub.mode"),
    token: str = Query(alias="hub.verify_token"),
    challenge: str = Query(alias="hub.challenge"),
) -> Response:
    expected = get_settings().wa_verify_token
    if mode != "subscribe" or not expected or not hmac.compare_digest(token.encode(), expected.encode()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Verification failed")
    return Response(content=challenge, media_type="text/plain")


@router.post("")
async def receive_webhook(request: Request, db: DbSession) -> dict[str, str]:
    body = await request.body()
    if not _valid_signature(body, request.headers.get("x-hub-signature-256", "")):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid signature")

    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid JSON")

    # Inbound messages (Phase 4) are ignored for now; only delivery statuses are tracked.
    updated = await apply_status_updates(db, payload)
    logger.debug("WhatsApp webhook applied %d status updates", updated)
    return {"status": "ok"}


def _valid_signature(body: bytes, header: str) -> bool:
    secret = get_settings().wa_app_secret
    if not secret or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header.removeprefix("sha256=").encode(), expected.encode())
