import logging

import httpx

from app.core.config import get_settings
from app.core.phone import to_wa_id

logger = logging.getLogger(__name__)


class WhatsAppSendError(Exception):
    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code


def _messages_url() -> str:
    s = get_settings()
    return f"https://graph.facebook.com/{s.wa_graph_version}/{s.wa_phone_number_id}/messages"


async def send_auth_otp(phone_e164: str, otp: str) -> str:
    """Send the approved authentication template. Returns the WhatsApp message id."""
    s = get_settings()
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": to_wa_id(phone_e164),
        "type": "template",
        "template": {
            "name": s.wa_template_name,
            "language": {"code": s.wa_template_lang},
            "components": [
                {"type": "body", "parameters": [{"type": "text", "text": otp}]},
                {
                    "type": "button",
                    "sub_type": "url",
                    "index": "0",
                    "parameters": [{"type": "text", "text": otp}],
                },
            ],
        },
    }
    try:
        async with httpx.AsyncClient(timeout=s.wa_timeout_seconds) as client:
            response = await client.post(
                _messages_url(),
                json=payload,
                headers={"Authorization": f"Bearer {s.wa_access_token}"},
            )
    except httpx.HTTPError as exc:
        raise WhatsAppSendError(f"WhatsApp request failed: {exc.__class__.__name__}") from exc

    if response.status_code >= 400:
        error = _error_from(response)
        logger.warning("WhatsApp send failed: %s %s", error.code, error)
        raise error

    try:
        return response.json()["messages"][0]["id"]
    except (ValueError, KeyError, IndexError) as exc:
        raise WhatsAppSendError("Unexpected WhatsApp response") from exc


def _error_from(response: httpx.Response) -> WhatsAppSendError:
    try:
        err = response.json().get("error", {})
        return WhatsAppSendError(err.get("message", "WhatsApp error"), str(err.get("code", "")) or None)
    except ValueError:
        return WhatsAppSendError(f"WhatsApp HTTP {response.status_code}")
