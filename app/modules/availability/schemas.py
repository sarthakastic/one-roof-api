import uuid
from datetime import date, datetime
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from app.core.text import collapse_spaces, strip_or_none
from app.modules.availability.models import PresenceStatus

ShortNote = Annotated[
    Annotated[str, Field(max_length=100)] | None,
    BeforeValidator(lambda v: strip_or_none(collapse_spaces(v))),
]


class PresenceInput(BaseModel):
    # Empty clears it.
    status: PresenceStatus | None
    message: ShortNote = None
    until: AwareDatetime | None = None


class AwayInput(BaseModel):
    starts_on: date
    # The last day away.
    ends_on: date
    note: ShortNote = None
    cover_chores: bool = True

    @model_validator(mode="after")
    def check(self) -> "AwayInput":
        if self.ends_on < self.starts_on:
            raise ValueError("The last day can't be before the first")
        return self


class AwayResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    starts_on: date
    ends_on: date
    note: str | None


class PersonAvailability(BaseModel):
    user_id: uuid.UUID
    name: str
    # Empty when they haven't said, or it ran out.
    status: PresenceStatus | None
    message: str | None
    until: datetime | None
    # Now and later, soonest first.
    away: list[AwayResponse]


class Availability(BaseModel):
    # Today in the flat's timezone.
    today: date
    people: list[PersonAvailability]
