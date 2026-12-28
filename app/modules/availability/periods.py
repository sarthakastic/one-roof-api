"""Looks up who is away. Shared with other modules, so it must not import their services."""

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.availability.models import AwayPeriod


async def away_between(
    db: AsyncSession, workspace_id: uuid.UUID, start: date, end: date | None = None
) -> list[AwayPeriod]:
    """Periods that touch these dates, or any later than `start` without an end."""
    query = select(AwayPeriod).where(
        AwayPeriod.workspace_id == workspace_id,
        AwayPeriod.cancelled_at.is_(None),
        AwayPeriod.ends_on >= start,
    )
    if end is not None:
        query = query.where(AwayPeriod.starts_on <= end)
    return list(
        await db.scalars(
            query.order_by(AwayPeriod.starts_on).execution_options(populate_existing=True)
        )
    )


async def away_on(db: AsyncSession, workspace_id: uuid.UUID, day: date) -> set[uuid.UUID]:
    return {p.user_id for p in await away_between(db, workspace_id, day, day)}
