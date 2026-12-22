import hashlib
import hmac
import json

from sqlalchemy import select

from app.core.db import get_sessionmaker
from app.modules.whatsapp.models import MessagePurpose, MessageStatus, WhatsAppMessageLog


def meta_signed(payload: dict, secret: str = "test-app-secret") -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload).encode()
    sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return body, {"x-hub-signature-256": f"sha256={sig}", "content-type": "application/json"}


def status_payload(*statuses: dict) -> dict:
    return {"entry": [{"changes": [{"value": {"statuses": list(statuses)}}]}]}


async def seed_log(wa_id: str = "wamid.ABC") -> None:
    async with get_sessionmaker()() as db:
        db.add(
            WhatsAppMessageLog(
                wa_message_id=wa_id,
                to_phone="+919812345678",
                purpose=MessagePurpose.auth_otp,
                status=MessageStatus.accepted,
            )
        )
        await db.commit()


async def current_log() -> WhatsAppMessageLog:
    async with get_sessionmaker()() as db:
        return await db.scalar(select(WhatsAppMessageLog))


async def test_verify_handshake(client):
    params = {"hub.mode": "subscribe", "hub.verify_token": "test-verify-token", "hub.challenge": "42"}
    r = await client.get("/webhooks/whatsapp", params=params)
    assert r.status_code == 200 and r.text == "42"

    params["hub.verify_token"] = "wrong"
    r = await client.get("/webhooks/whatsapp", params=params)
    assert r.status_code == 403


async def test_rejects_bad_hmac(client):
    body, headers = meta_signed(status_payload(), secret="wrong-secret")
    r = await client.post("/webhooks/whatsapp", content=body, headers=headers)
    assert r.status_code == 401


async def test_status_updates_move_forward_only(client):
    await seed_log()
    body, headers = meta_signed(status_payload({"id": "wamid.ABC", "status": "delivered"}))
    r = await client.post("/webhooks/whatsapp", content=body, headers=headers)
    assert r.status_code == 200
    assert (await current_log()).status is MessageStatus.delivered

    # A late "sent" callback must not move it backwards.
    body, headers = meta_signed(status_payload({"id": "wamid.ABC", "status": "sent"}))
    await client.post("/webhooks/whatsapp", content=body, headers=headers)
    assert (await current_log()).status is MessageStatus.delivered


async def test_failed_status_records_error(client):
    await seed_log()
    failed = {
        "id": "wamid.ABC",
        "status": "failed",
        "errors": [{"code": 131026, "title": "Message undeliverable"}],
    }
    body, headers = meta_signed(status_payload(failed))
    await client.post("/webhooks/whatsapp", content=body, headers=headers)
    log = await current_log()
    assert log.status is MessageStatus.failed
    assert log.error_code == "131026"
    assert log.error_message == "Message undeliverable"
