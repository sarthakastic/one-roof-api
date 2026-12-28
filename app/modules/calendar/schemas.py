import datetime as dt
import uuid
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field

from app.core.clock import ClockTime
from app.core.text import collapse_spaces, strip_or_none
from app.modules.chores.models import TurnStatus
from app.modules.chores.schemas import PersonRef
from app.modules.requests.models import RequestStatus


class EventInput(BaseModel):
    title: Annotated[str, BeforeValidator(collapse_spaces), Field(min_length=1, max_length=80)]
    notes: Annotated[
        Annotated[str, Field(max_length=500)] | None, BeforeValidator(strip_or_none)
    ] = None
    date: dt.date
    time: ClockTime | None = None


class EventResponse(BaseModel):
    id: uuid.UUID
    title: str
    notes: str | None
    date: dt.date
    time: dt.time | None
    created_by: PersonRef
    cancelled: bool
    can_edit: bool


class CalendarTurn(BaseModel):
    id: uuid.UUID
    # Null once the chore is archived, as it has no page any more.
    chore_id: uuid.UUID | None
    title: str
    date: dt.date
    status: TurnStatus
    # Who did it, or who is down to do it.
    person: PersonRef | None


class CalendarFavor(BaseModel):
    id: uuid.UUID
    title: str
    date: dt.date
    time: dt.time | None
    status: RequestStatus
    requester: PersonRef
    helper: PersonRef | None


class CalendarTrip(BaseModel):
    id: uuid.UUID
    person: PersonRef
    starts_on: dt.date
    ends_on: dt.date
    note: str | None


class Calendar(BaseModel):
    # Today in the flat's timezone.
    today: dt.date
    events: list[EventResponse]
    turns: list[CalendarTurn]
    favors: list[CalendarFavor]
    trips: list[CalendarTrip]
