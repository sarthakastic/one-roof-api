import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.service import display_name
from app.modules.notifications.service import notify
from app.modules.requests.models import ACTIVE_STATUSES, FavorRequest, RequestStatus
from app.modules.users.models import User
from app.modules.workspaces.models import Workspace


async def close_out_requests(
    db: AsyncSession, workspace: Workspace, user_id: uuid.UUID, actor: User, now: datetime
) -> tuple[list[str], list[str]]:
    """Take someone who is leaving out of every open request.

    What they asked for is cancelled. What they were asked for, or agreed to, is open to everyone
    again. Returns the titles of each.
    """
    cancelled, reopened = [], []
    leaver = display_name(await db.get_one(User, user_id))
    requests = await db.scalars(
        select(FavorRequest)
        .where(
            FavorRequest.workspace_id == workspace.id, FavorRequest.status.in_(ACTIVE_STATUSES)
        )
        .order_by(FavorRequest.created_at)
    )
    for request in requests:
        data = {
            "request_id": str(request.id),
            "title": request.title,
            "member_name": leaver,
        }
        if request.created_by == user_id:
            request.status, request.closed_at = RequestStatus.cancelled, now
            cancelled.append(request.title)
            notify(
                db,
                workspace=workspace,
                to=[request.helper_id or request.asked_id],
                actor=actor,
                action="request.closed_on_leaving",
                at=now,
                **data,
            )
        elif user_id in (request.helper_id, request.asked_id):
            was_helping = request.helper_id == user_id
            if request.asked_id == user_id:
                request.asked_id = None
            if was_helping:
                request.helper_id, request.status = None, RequestStatus.open
            if was_helping or request.status is RequestStatus.open:
                reopened.append(request.title)
                notify(
                    db,
                    workspace=workspace,
                    to=[request.created_by],
                    actor=actor,
                    action="request.reopened_on_leaving",
                    at=now,
                    **data,
                )
    return cancelled, reopened
