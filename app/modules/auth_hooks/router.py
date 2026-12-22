import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from standardwebhooks.webhooks import Webhook, WebhookVerificationError

from app.core.config import get_settings
from app.core.deps import DbSession
from app.core.phone import is_allowed_number, normalize_e164
from app.modules.whatsapp.client import WhatsAppSendError, send_auth_otp
from app.modules.whatsapp.models import MessagePurpose
from app.modules.whatsapp.service import log_outbound

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/hooks/supabase", tags=["auth-hooks"])


def _hook_error(http_code: int, message: str) -> JSONResponse:
    # Shape Supabase Auth expects from a failing hook; the message reaches the client.
    return JSONResponse(
        status_code=http_code, content={"error": {"http_code": http_code, "message": message}}
    )


def _webhook() -> Webhook:
    # Supabase shows the secret as "v1,whsec_<base64>".
    secret = get_settings().send_sms_hook_secret.removeprefix("v1,")
    return Webhook(secret)


@router.post("/send-sms")
async def send_sms_hook(request: Request, db: DbSession) -> JSONResponse:
    body = await request.body()
    try:
        payload = _webhook().verify(body, dict(request.headers))
    except WebhookVerificationError:
        return _hook_error(401, "Invalid hook signature")

    try:
        phone = normalize_e164(payload["user"]["phone"])
        otp = str(payload["sms"]["otp"])
    except (KeyError, TypeError, ValueError):
        return _hook_error(400, "Malformed hook payload")

    if not is_allowed_number(phone, get_settings().allowed_country_codes):
        return _hook_error(400, "Only Indian WhatsApp numbers are supported")

    try:
        message_id = await send_auth_otp(phone, otp)
    except WhatsAppSendError as exc:
        await log_outbound(
            db,
            to_phone=phone,
            purpose=MessagePurpose.auth_otp,
            error_code=exc.code,
            error_message=str(exc),
        )
        return _hook_error(502, "Couldn't send the code on WhatsApp. Please try again.")

    await log_outbound(db, to_phone=phone, purpose=MessagePurpose.auth_otp, wa_message_id=message_id)
    return JSONResponse(status_code=200, content={})
