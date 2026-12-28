import json
import uuid
from datetime import datetime, timezone

import httpx
import respx
from sqlalchemy import select
from standardwebhooks.webhooks import Webhook

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.modules.whatsapp.models import MessageStatus, WhatsAppMessageLog

META_URL = "https://graph.facebook.com/v23.0/1234567890/messages"


def signed_request(payload: dict, secret: str | None = None) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload).encode()
    msg_id = f"msg_{uuid.uuid4().hex}"
    now = datetime.now(timezone.utc)
    secret = secret or get_settings().send_sms_hook_secret.removeprefix("v1,")
    signature = Webhook(secret).sign(msg_id, now, body)
    headers = {
        "webhook-id": msg_id,
        "webhook-timestamp": str(int(now.timestamp())),
        "webhook-signature": signature,
        "content-type": "application/json",
    }
    return body, headers


def hook_payload(phone: str = "919812345678", otp: str = "482913") -> dict:
    return {"user": {"id": str(uuid.uuid4()), "phone": phone}, "sms": {"otp": otp}}


async def logs() -> list[WhatsAppMessageLog]:
    async with get_sessionmaker()() as db:
        return list(await db.scalars(select(WhatsAppMessageLog)))


@respx.mock
async def test_sends_whatsapp_template(client):
    route = respx.post(META_URL).mock(
        return_value=httpx.Response(200, json={"messages": [{"id": "wamid.ABC"}]})
    )
    body, headers = signed_request(hook_payload())
    r = await client.post("/hooks/supabase/send-sms", content=body, headers=headers)

    assert r.status_code == 200
    assert r.json() == {}
    sent = json.loads(route.calls.last.request.content)
    assert route.calls.last.request.headers["Authorization"] == "Bearer test-token"
    assert sent["to"] == "919812345678"
    assert sent["template"]["name"] == "flatops_login_otp"
    body_param, button = sent["template"]["components"]
    assert body_param["parameters"][0]["text"] == "482913"
    assert button["sub_type"] == "url" and button["parameters"][0]["text"] == "482913"

    [log] = await logs()
    assert log.wa_message_id == "wamid.ABC"
    assert log.to_phone == "+919812345678"
    assert log.status is MessageStatus.accepted


async def test_rejects_bad_signature(client):
    body, headers = signed_request(hook_payload(), secret="whsec_d3Jvbmctc2VjcmV0LXZhbHVl")
    r = await client.post("/hooks/supabase/send-sms", content=body, headers=headers)
    assert r.status_code == 401
    assert r.json()["error"]["http_code"] == 401


async def test_rejects_non_indian_number(client):
    body, headers = signed_request(hook_payload(phone="14155550100"))
    r = await client.post("/hooks/supabase/send-sms", content=body, headers=headers)
    assert r.status_code == 400
    assert r.json() == {
        "error": {"http_code": 400, "message": "Only Indian WhatsApp numbers are supported"}
    }


async def test_rejects_malformed_payload(client):
    body, headers = signed_request({"user": {}})
    r = await client.post("/hooks/supabase/send-sms", content=body, headers=headers)
    assert r.status_code == 400


@respx.mock
async def test_meta_failure_returns_502_and_logs(client):
    respx.post(META_URL).mock(
        return_value=httpx.Response(
            400, json={"error": {"message": "Template not approved", "code": 132001}}
        )
    )
    body, headers = signed_request(hook_payload())
    r = await client.post("/hooks/supabase/send-sms", content=body, headers=headers)

    assert r.status_code == 502
    [log] = await logs()
    assert log.status is MessageStatus.failed
    assert log.error_code == "132001"
    assert "482913" not in (log.error_message or "")


@respx.mock
async def test_missing_whatsapp_settings_never_call_meta(client, monkeypatch):
    route = respx.post(url__startswith="https://graph.facebook.com")
    monkeypatch.setattr(get_settings(), "wa_access_token", "")
    body, headers = signed_request(hook_payload())
    r = await client.post("/hooks/supabase/send-sms", content=body, headers=headers)

    assert r.status_code == 502
    assert not route.called
    [log] = await logs()
    assert log.error_message == "WhatsApp isn't set up on the server"
