import uuid
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.service import display_name, list_activity, log_activity
from app.modules.availability.models import AwayPeriod, Presence
from app.modules.chores.turns import hand_over_chores, local_date
from app.modules.invites.links import cancel_active_invite
from app.modules.notifications.service import notify
from app.modules.requests.leaving import close_out_requests
from app.modules.users.models import User
from app.modules.workspaces.models import LeftReason, MemberRole, Workspace, WorkspaceMember
from app.modules.workspaces.schemas import (
    CurrentWorkspace,
    HistoryItem,
    HistoryPage,
    MemberResponse,
    PastWorkspace,
    WorkspaceCreate,
    WorkspaceDetail,
    WorkspaceList,
    WorkspaceUpdate,
)


# Far more than anyone needs. They stop one account from filling the database.
MAX_FLATS = 10
MAX_PEOPLE = 50


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "Flat not found")


# --- Access -----------------------------------------------------------------


async def latest_stay(
    db: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID
) -> WorkspaceMember | None:
    """The person's active stay, or their most recent past one."""
    return await db.scalar(
        select(WorkspaceMember)
        .where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user_id)
        .order_by(WorkspaceMember.left_at.desc().nulls_first())
        .limit(1)
        .execution_options(populate_existing=True)
    )


async def require_member(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, *, admin: bool = False
) -> WorkspaceMember:
    stay = await latest_stay(db, workspace_id, user.id)
    if stay is None:
        # Same answer as a flat that doesn't exist.
        raise _not_found()
    if stay.left_at is not None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You're no longer in this flat")
    if admin and stay.role is not MemberRole.admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only an admin can do that")
    return stay


async def lock_workspace(db: AsyncSession, workspace_id: uuid.UUID) -> Workspace:
    """Serialise changes to a flat, so checks like "is there another admin" stay true."""
    workspace = await db.scalar(
        select(Workspace)
        .where(Workspace.id == workspace_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if workspace is None:
        raise _not_found()
    return workspace


async def _active_stays(db: AsyncSession, workspace_id: uuid.UUID) -> list[WorkspaceMember]:
    return list(
        await db.scalars(
            select(WorkspaceMember)
            .where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.left_at.is_(None))
            .execution_options(populate_existing=True)
        )
    )


# --- Flats ------------------------------------------------------------------


async def create_workspace(db: AsyncSession, user: User, data: WorkspaceCreate) -> WorkspaceDetail:
    # One at a time, so several requests at once can't slip past the limit.
    await db.execute(select(User.id).where(User.id == user.id).with_for_update())
    flats = await db.scalar(
        select(func.count()).where(
            WorkspaceMember.user_id == user.id, WorkspaceMember.left_at.is_(None)
        )
    )
    if flats >= MAX_FLATS:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"You can be in up to {MAX_FLATS} flats. Leave one first."
        )
    now = datetime.now(timezone.utc)
    workspace = Workspace(**data.model_dump(), created_by=user.id)
    db.add(workspace)
    await db.flush()
    stay = WorkspaceMember(
        workspace_id=workspace.id, user_id=user.id, role=MemberRole.admin, joined_at=now
    )
    db.add(stay)
    log_activity(
        db,
        workspace_id=workspace.id,
        actor=user,
        action="workspace.created",
        at=now,
        workspace_name=workspace.name,
    )
    await db.commit()
    return _to_detail(workspace, stay)


async def list_workspaces(db: AsyncSession, user: User) -> WorkspaceList:
    member_count = (
        select(func.count())
        .where(WorkspaceMember.workspace_id == Workspace.id, WorkspaceMember.left_at.is_(None))
        .correlate(Workspace)
        .scalar_subquery()
    )
    rows = await db.execute(
        select(WorkspaceMember, Workspace, member_count)
        .join(Workspace, Workspace.id == WorkspaceMember.workspace_id)
        .where(WorkspaceMember.user_id == user.id)
        .order_by(WorkspaceMember.left_at.desc().nulls_first(), WorkspaceMember.joined_at)
    )
    result = WorkspaceList(current=[], past=[])
    seen: set[uuid.UUID] = set()
    for stay, workspace, count in rows:
        # Active stays sort first, then the latest past one; older stays are skipped.
        if workspace.id in seen:
            continue
        seen.add(workspace.id)
        if stay.left_at is None:
            result.current.append(
                CurrentWorkspace(
                    id=workspace.id,
                    name=workspace.name,
                    property_type=workspace.property_type,
                    city=workspace.city,
                    role=stay.role,
                    member_count=count,
                )
            )
        else:
            result.past.append(
                PastWorkspace(
                    id=workspace.id,
                    **stay.left_snapshot,
                    left_at=stay.left_at,
                    left_reason=stay.left_reason,
                    hidden=stay.hidden_at is not None,
                )
            )
    return result


async def get_workspace(db: AsyncSession, workspace_id: uuid.UUID, user: User) -> WorkspaceDetail:
    stay = await require_member(db, workspace_id, user)
    workspace = await db.get_one(Workspace, workspace_id)
    return _to_detail(workspace, stay)


async def update_workspace(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, data: WorkspaceUpdate
) -> WorkspaceDetail:
    workspace = await lock_workspace(db, workspace_id)
    stay = await require_member(db, workspace_id, user, admin=True)

    changes = {}
    for field, value in data.model_dump(exclude_unset=True).items():
        old = getattr(workspace, field)
        if old == value:
            continue
        setattr(workspace, field, value)
        # History is visible to past members, who must not see the address.
        changes[field] = {} if field == "address" else {"from": old, "to": value}
    if changes:
        log_activity(
            db,
            workspace_id=workspace.id,
            actor=user,
            action="workspace.updated",
            at=datetime.now(timezone.utc),
            changes=changes,
        )
    await db.commit()
    return _to_detail(workspace, stay)


def _to_detail(workspace: Workspace, stay: WorkspaceMember) -> WorkspaceDetail:
    return WorkspaceDetail(
        id=workspace.id,
        name=workspace.name,
        property_type=workspace.property_type,
        city=workspace.city,
        resident_count=workspace.resident_count,
        address=workspace.address,
        timezone=workspace.timezone,
        role=stay.role,
    )


# --- Members ----------------------------------------------------------------


async def list_members(
    db: AsyncSession, workspace_id: uuid.UUID, user: User
) -> list[MemberResponse]:
    await require_member(db, workspace_id, user)
    rows = await db.execute(
        select(WorkspaceMember, User)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.left_at.is_(None))
        .order_by(WorkspaceMember.joined_at)
    )
    return [_to_member(stay, member) for stay, member in rows]


async def add_member(db: AsyncSession, workspace: Workspace, user: User) -> WorkspaceMember:
    """Start a new stay. The caller holds the workspace lock and commits."""
    stay = await latest_stay(db, workspace.id, user.id)
    if stay is not None and stay.left_at is None:
        return stay
    if len(await _active_stays(db, workspace.id)) >= MAX_PEOPLE:
        raise HTTPException(status.HTTP_409_CONFLICT, "This flat is full")
    now = datetime.now(timezone.utc)
    stay = WorkspaceMember(
        workspace_id=workspace.id, user_id=user.id, role=MemberRole.member, joined_at=now
    )
    db.add(stay)
    log_activity(db, workspace_id=workspace.id, actor=user, action="member.joined", at=now)
    return stay


async def change_role(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, member_id: uuid.UUID, role: MemberRole
) -> MemberResponse:
    await lock_workspace(db, workspace_id)
    await require_member(db, workspace_id, user, admin=True)
    stays = await _active_stays(db, workspace_id)
    target = _find_member(stays, member_id)
    member = await db.get_one(User, member_id)

    if target.role is not role:
        if role is MemberRole.member and not _has_other_admin(stays, member_id):
            raise HTTPException(status.HTTP_409_CONFLICT, "A flat needs at least one admin")
        target.role = role
        log_activity(
            db,
            workspace_id=workspace_id,
            actor=user,
            action="member.role_changed",
            at=datetime.now(timezone.utc),
            member_id=str(member_id),
            member_name=display_name(member),
            role=role.value,
        )
    await db.commit()
    return _to_member(target, member)


async def end_stay(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, member_id: uuid.UUID
) -> None:
    """Leave the flat, or remove someone else from it."""
    await end_stay_uncommitted(db, workspace_id, user, member_id)
    await db.commit()


async def end_stay_uncommitted(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, member_id: uuid.UUID
) -> None:
    """The same, as part of a bigger change. The caller commits."""
    workspace = await lock_workspace(db, workspace_id)
    leaving = member_id == user.id
    await require_member(db, workspace_id, user, admin=not leaving)
    stays = await _active_stays(db, workspace_id)
    target = _find_member(stays, member_id)
    is_last_person = len(stays) == 1

    if not is_last_person and not _has_other_admin(stays, member_id):
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"Make someone else an admin of {workspace.name} before you leave"
        )

    now = datetime.now(timezone.utc)
    target.left_at = now
    target.left_reason = LeftReason.left if leaving else LeftReason.removed
    target.left_snapshot = {
        "name": workspace.name,
        "property_type": workspace.property_type.value,
        "city": workspace.city,
    }
    if leaving:
        log_activity(db, workspace_id=workspace_id, actor=user, action="member.left", at=now)
    else:
        member = await db.get_one(User, member_id)
        notify(
            db, workspace=workspace, to=[member_id], actor=user, action="member.removed", at=now
        )
        log_activity(
            db,
            workspace_id=workspace_id,
            actor=user,
            action="member.removed",
            at=now,
            member_id=str(member_id),
            member_name=display_name(member),
        )
        # They may have the link, and could use it to come straight back.
        if await cancel_active_invite(db, workspace_id, now):
            log_activity(
                db, workspace_id=workspace_id, actor=user, action="invite.cancelled", at=now
            )
    # If they come back one day, they shouldn't still be marked as away.
    await db.execute(
        update(AwayPeriod)
        .where(
            AwayPeriod.workspace_id == workspace_id,
            AwayPeriod.user_id == member_id,
            AwayPeriod.cancelled_at.is_(None),
            AwayPeriod.ends_on >= local_date(workspace, now),
        )
        .values(cancelled_at=now)
    )
    await db.execute(
        update(Presence)
        .where(Presence.workspace_id == workspace_id, Presence.user_id == member_id)
        .values(status=None, message=None, until=None)
    )
    titles = await hand_over_chores(db, workspace, member_id, now)
    if titles and not is_last_person:
        leaver = await db.get_one(User, member_id)
        log_activity(
            db,
            workspace_id=workspace_id,
            actor=user,
            action="chore.handed_over",
            at=now,
            member_id=str(member_id),
            member_name=display_name(leaver),
            titles=titles,
        )
    cancelled, reopened = await close_out_requests(db, workspace, member_id, user, now)
    if (cancelled or reopened) and not is_last_person:
        leaver = await db.get_one(User, member_id)
        log_activity(
            db,
            workspace_id=workspace_id,
            actor=user,
            action="request.closed_out",
            at=now,
            member_id=str(member_id),
            member_name=display_name(leaver),
            cancelled=cancelled,
            reopened=reopened,
        )
    if is_last_person:
        workspace.archived_at = now
        await cancel_active_invite(db, workspace_id, now)
        # Flush so the "left" entry gets the earlier id.
        await db.flush()
        log_activity(db, workspace_id=workspace_id, actor=user, action="workspace.archived", at=now)


def _find_member(stays: list[WorkspaceMember], user_id: uuid.UUID) -> WorkspaceMember:
    for stay in stays:
        if stay.user_id == user_id:
            return stay
    raise HTTPException(status.HTTP_404_NOT_FOUND, "They're not in this flat")


def _has_other_admin(stays: list[WorkspaceMember], user_id: uuid.UUID) -> bool:
    return any(s.role is MemberRole.admin and s.user_id != user_id for s in stays)


def _to_member(stay: WorkspaceMember, user: User) -> MemberResponse:
    return MemberResponse(
        user_id=user.id,
        name=display_name(user),
        avatar_url=user.avatar_url,
        role=stay.role,
        joined_at=stay.joined_at,
    )


# --- History ----------------------------------------------------------------


async def get_history(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, *, before: int | None, limit: int
) -> HistoryPage:
    stay = await latest_stay(db, workspace_id, user.id)
    if stay is None:
        raise _not_found()
    items, next_cursor = await list_activity(
        db, workspace_id, until=stay.left_at, before_id=before, limit=limit
    )
    if stay.left_at is None:
        name = (await db.get_one(Workspace, workspace_id)).name
    else:
        name = stay.left_snapshot["name"]
    return HistoryPage(
        workspace_name=name,
        left_at=stay.left_at,
        left_reason=stay.left_reason,
        items=[HistoryItem.model_validate(item) for item in items],
        next_cursor=next_cursor,
    )


async def set_hidden(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, hidden: bool
) -> None:
    """Hide a past flat from this person's dashboard, or bring it back."""
    stay = await latest_stay(db, workspace_id, user.id)
    if stay is None:
        raise _not_found()
    if stay.left_at is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Leave the flat before removing it from your dashboard"
        )
    stay.hidden_at = datetime.now(timezone.utc) if hidden else None
    await db.commit()
