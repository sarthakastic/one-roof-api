"""A made-up flat for people trying One Roof without logging in.

Every visitor gets their own copy, so nothing they do reaches anyone else. The three flatmates
are the same rows in every copy: they have no login, and only their names are ever shown.
"""

import uuid
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.service import log_activity
from app.modules.availability.models import AwayPeriod, Presence, PresenceStatus
from app.modules.calendar.models import FlatEvent
from app.modules.chores.models import Chore, ChoreRotation, ChoreTurn, Repeat, TurnStatus
from app.modules.chores.turns import create_turns, local_date, person_after
from app.modules.notifications.service import notify
from app.modules.requests.models import FavorRequest, RequestStatus
from app.modules.users.models import User
from app.modules.workspaces.models import MemberRole, PropertyType, Workspace, WorkspaceMember

VISITOR = "Asha"
FLATMATES = {
    name: uuid.uuid5(uuid.NAMESPACE_URL, f"one-roof-demo/{name}")
    for name in ("Rahul", "Priya", "Kabir")
}


async def _flatmates(db: AsyncSession) -> list[User]:
    await db.execute(
        insert(User)
        .values([{"id": id_, "name": name, "is_demo": True} for name, id_ in FLATMATES.items()])
        .on_conflict_do_nothing()
    )
    found = {u.id: u for u in await db.scalars(select(User).where(User.id.in_(FLATMATES.values())))}
    return [found[id_] for id_ in FLATMATES.values()]


async def build_flat(db: AsyncSession, visitor: User, now: datetime) -> Workspace:
    """The caller commits."""
    visitor.name = visitor.name or VISITOR
    rahul, priya, kabir = await _flatmates(db)
    everyone = [visitor, rahul, priya, kabir]

    workspace = Workspace(
        name="Sunrise 402",
        property_type=PropertyType.apartment,
        city="Bengaluru",
        resident_count=4,
        timezone="Asia/Kolkata",
        created_by=visitor.id,
    )
    db.add(workspace)
    await db.flush()
    today = local_date(workspace, now)
    flat = _Flat(db, workspace, today, now)

    # History is shown in the order it's added, so everything below goes from old to new.
    moved_in = now - timedelta(days=30)
    for i, person in enumerate(everyone):
        joined = moved_in + timedelta(hours=i)
        db.add(
            WorkspaceMember(
                workspace_id=workspace.id,
                user_id=person.id,
                role=MemberRole.member if i else MemberRole.admin,
                joined_at=joined,
            )
        )
        if i:
            await flat.log(person, "member.joined", joined)
        else:
            await flat.log(person, "workspace.created", joined, workspace_name=workspace.name)

    # Before the chores, so the ones that fall on Kabir's trip look for cover by themselves.
    trip = (today - timedelta(days=1), today + timedelta(days=3))
    db.add(
        AwayPeriod(
            workspace_id=workspace.id,
            user_id=kabir.id,
            starts_on=trip[0],
            ends_on=trip[1],
            note="Goa",
            cover_chores=True,
        )
    )
    db.add(
        Presence(
            workspace_id=workspace.id,
            user_id=rahul.id,
            status=PresenceStatus.busy,
            message="On calls",
            until=now + timedelta(hours=6),
        )
    )

    dishes = await flat.chore("Wash the dishes", [rahul, priya, kabir, visitor], Repeat.daily, days_ago=7)
    trash = await flat.chore("Take out the trash", [priya, rahul], Repeat.daily, every=2, days_ago=4)
    await flat.chore("Clean the bathroom", [priya, visitor, rahul], Repeat.weekly, starts_in=2)
    await flat.chore("Water the plants", [kabir, visitor], Repeat.daily, every=3, starts_in=1)
    await flat.chore("Pay the wifi bill", [visitor], Repeat.once, starts_in=-1)

    # Done in turn over the last days, oldest first.
    done = [
        (dishes, -7, rahul), (dishes, -6, priya), (dishes, -5, kabir), (trash, -4, priya),
        (dishes, -4, visitor), (dishes, -3, rahul), (trash, -2, rahul), (dishes, -2, priya),
    ]  # fmt: skip
    for chore, days, person in done:
        await flat.finished(chore, days, person)
    await flat.log(
        kabir,
        "away.added",
        flat.at(-2, time(22)),
        starts_on=trip[0].isoformat(),
        ends_on=trip[1].isoformat(),
    )
    await flat.finished(dishes, -1, kabir, by=visitor)

    lately = now - timedelta(hours=3)
    await flat.event("Movie night", priya, 3, time(20), lately)
    await flat.event("Landlord visiting", rahul, 1, time(11), lately + timedelta(minutes=20))
    await flat.favor("Borrow your drill", priya, None, lately + timedelta(minutes=40), helper=rahul)
    # Never a time that has already passed.
    milk_day = 0 if now < flat.at(0, time(18)) else 1
    await flat.favor(
        "Pick up milk", priya, None, lately + timedelta(minutes=70), days=milk_day, at=time(19)
    )
    await flat.favor(
        "Let the plumber in", rahul, visitor, lately + timedelta(minutes=100), days=1, at=time(16)
    )
    return workspace


class _Flat:
    """Adds things to the sample flat as if they had happened at a given time."""

    def __init__(self, db: AsyncSession, workspace: Workspace, today: date, now: datetime):
        self.db, self.workspace, self.today, self.now = db, workspace, today, now

    def at(self, days: int, clock: time) -> datetime:
        zone = ZoneInfo(self.workspace.timezone)
        return datetime.combine(self.today + timedelta(days=days), clock, zone)

    async def log(self, actor: User, action: str, at: datetime, **data: object) -> None:
        log_activity(
            self.db, workspace_id=self.workspace.id, actor=actor, action=action, at=at, **data
        )
        # Saved one by one: ids set the order of the history.
        await self.db.flush()

    async def chore(
        self,
        title: str,
        people: list[User],
        repeat: Repeat,
        *,
        every: int = 1,
        days_ago: int = 0,
        starts_in: int = 0,
    ) -> Chore:
        """`people` are in turn order from its first day."""
        start = self.today + timedelta(days=starts_in - days_ago)
        ids = [p.id for p in people]
        up_next = ids[0]
        for _ in range(days_ago // every):
            up_next = person_after(ids, up_next)
        chore = Chore(
            id=uuid.uuid4(),
            workspace_id=self.workspace.id,
            title=title,
            repeat=repeat,
            interval=every,
            weekdays=[start.weekday()] if repeat is Repeat.weekly else [],
            start_date=start,
            next_user_id=up_next,
            created_by=people[0].id,
            created_at=self.now - timedelta(days=29),
        )
        self.db.add(chore)
        await self.db.flush()
        self.db.add_all(
            ChoreRotation(chore_id=chore.id, user_id=id_, position=i) for i, id_ in enumerate(ids)
        )
        await self.db.flush()
        await create_turns(self.db, chore, self.today)
        return chore

    async def finished(
        self, chore: Chore, days: int, person: User, *, by: User | None = None
    ) -> None:
        due, at, by = self.today + timedelta(days=days), self.at(days, time(21)), by or person
        self.db.add(
            ChoreTurn(
                chore_id=chore.id,
                workspace_id=self.workspace.id,
                due_date=due,
                rotation_user_id=person.id,
                assignee_id=by.id,
                covering_for_id=None if by is person else person.id,
                status=TurnStatus.done,
                closed_by=by.id,
                closed_at=at,
            )
        )
        await self.log(
            by, "chore.done", at,
            chore_id=str(chore.id), title=chore.title, due_date=due.isoformat(),
        )  # fmt: skip

    async def event(self, title: str, by: User, days: int, clock: time, at: datetime) -> None:
        event = FlatEvent(
            id=uuid.uuid4(),
            workspace_id=self.workspace.id,
            title=title,
            date=self.today + timedelta(days=days),
            time=clock,
            created_by=by.id,
        )
        self.db.add(event)
        data = {
            "event_id": str(event.id),
            "title": title,
            "date": event.date.isoformat(),
            "time": clock.isoformat("minutes"),
        }
        await self.log(by, "event.added", at, **data)
        self._tell_visitor(by, "event.added", at, **data)

    async def favor(
        self,
        title: str,
        by: User,
        asked: User | None,
        when: datetime,
        *,
        days: int | None = None,
        at: time | None = None,
        helper: User | None = None,
    ) -> None:
        favor = FavorRequest(
            id=uuid.uuid4(),
            workspace_id=self.workspace.id,
            title=title,
            needed_by=None if days is None else self.today + timedelta(days=days),
            needed_time=at,
            status=RequestStatus.accepted if helper else RequestStatus.open,
            created_by=by.id,
            asked_id=asked and asked.id,
            helper_id=helper and helper.id,
            created_at=when,
        )
        self.db.add(favor)
        data = {"request_id": str(favor.id), "title": title}
        extra = {"member_id": str(asked.id), "member_name": asked.name} if asked else {}
        await self.log(by, "request.created", when, **data, **extra)
        if helper:
            await self.log(helper, "request.accepted", when + timedelta(minutes=10), **data)
        else:
            self._tell_visitor(by, "request.asked_you" if asked else "request.created", when, **data)

    def _tell_visitor(self, by: User, action: str, at: datetime, **data: object) -> None:
        notify(
            self.db,
            workspace=self.workspace,
            to=[self.workspace.created_by],
            actor=by,
            action=action,
            at=at,
            **data,
        )
