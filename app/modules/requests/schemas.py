import enum
import uuid
from datetime import date, datetime, time
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field

from app.core.clock import ClockTime
from app.core.text import collapse_spaces, strip_or_none
from app.modules.chores.schemas import PersonRef
from app.modules.requests.models import RequestStatus


class RequestInput(BaseModel):
    title: Annotated[str, BeforeValidator(collapse_spaces), Field(min_length=1, max_length=80)]
    notes: Annotated[
        Annotated[str, Field(max_length=500)] | None, BeforeValidator(strip_or_none)
    ] = None
    needed_by: date | None = None
    needed_time: ClockTime | None = None
    # Empty asks everyone.
    asked_id: uuid.UUID | None = None


class RequestAction(str, enum.Enum):
    accept = "accept"
    decline = "decline"
    release = "release"
    done = "done"
    cancel = "cancel"
    reopen = "reopen"


class RequestChange(BaseModel):
    action: RequestAction


class RequestResponse(BaseModel):
    id: uuid.UUID
    title: str
    notes: str | None
    needed_by: date | None
    needed_time: time | None
    status: RequestStatus
    requester: PersonRef
    asked: PersonRef | None
    helper: PersonRef | None
    created_at: datetime
    closed_at: datetime | None


class RequestList(BaseModel):
    # Today in the flat's timezone.
    today: date
    requests: list[RequestResponse]
