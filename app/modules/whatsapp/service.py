from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.whatsapp.models import MessagePurpose, MessageStatus, WhatsAppMessageLog

# Meta may deliver status callbacks out of order; never move a message backwards.
_STATUS_RANK = {
    MessageStatus.accepted: 0,
    MessageStatus.sent: 1,
    MessageStatus.delivered: 2,
    MessageStatus.read: 3,
    MessageStatus.failed: 4,
}


async def log_outbound(
    db: AsyncSession,
    *,
    to_phone: str,
    purpose: MessagePurpose,
    wa_message_id: str | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> WhatsAppMessageLog:
    log = WhatsAppMessageLog(
        to_phone=to_phone,
        purpose=purpose,
        wa_message_id=wa_message_id,
        status=MessageStatus.failed if error_message else MessageStatus.accepted,
        error_code=error_code,
        error_message=error_message,
    )
    db.add(log)
    await db.commit()
    return log


async def apply_status_updates(db: AsyncSession, payload: dict[str, Any]) -> int:
    """Apply `statuses[]` from a Meta webhook payload. Returns rows updated."""
    updated = 0
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for item in change.get("value", {}).get("statuses", []):
                if await _apply_status(db, item):
                    updated += 1
    await db.commit()
    return updated


async def _apply_status(db: AsyncSession, item: dict[str, Any]) -> bool:
    try:
        new_status = MessageStatus(item.get("status"))
    except ValueError:
        return False
    log = await db.scalar(
        select(WhatsAppMessageLog).where(WhatsAppMessageLog.wa_message_id == item.get("id"))
    )
    if log is None or _STATUS_RANK[new_status] <= _STATUS_RANK[log.status]:
        return False

    log.status = new_status
    if new_status is MessageStatus.failed and item.get("errors"):
        error = item["errors"][0]
        log.error_code = str(error.get("code", "")) or None
        log.error_message = error.get("title") or error.get("message")
    return True
