import uuid
from datetime import date, datetime
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field, model_validator

from app.core.text import collapse_spaces, strip_or_none
from app.modules.chores.models import OPEN_STATUSES, Repeat, TurnStatus


class ChoreInput(BaseModel):
    title: Annotated[str, BeforeValidator(collapse_spaces), Field(min_length=1, max_length=80)]
    notes: Annotated[
        Annotated[str, Field(max_length=500)] | None, BeforeValidator(strip_or_none)
    ] = None
    repeat: Repeat
    interval: Annotated[int, Field(ge=1, le=30)] = 1
    weekdays: Annotated[list[Annotated[int, Field(ge=0, le=6)]], Field(max_length=7)] = []
    start_date: date
    # In rotation order. Empty means anyone can do it.
    people: Annotated[list[uuid.UUID], Field(max_length=50)] = []

    @model_validator(mode="after")
    def tidy(self) -> "ChoreInput":
        if len(set(self.people)) != len(self.people):
            raise ValueError("Each person can only be in the rotation once")
        if self.repeat is Repeat.once and len(self.people) > 1:
            raise ValueError("A one-off chore can only be given to one person")
        if self.repeat is Repeat.weekly and not self.weekdays:
            raise ValueError("Pick at least one day of the week")
        self.weekdays = sorted(set(self.weekdays)) if self.repeat is Repeat.weekly else []
        if self.repeat is Repeat.once:
            self.interval = 1
        return self


class PersonRef(BaseModel):
    user_id: uuid.UUID
    name: str


class ChoreResponse(BaseModel):
    id: uuid.UUID
    title: str
    notes: str | None
    repeat: Repeat
    interval: int
    weekdays: list[int]
    start_date: date
    people: list[PersonRef]
    can_edit: bool


class TurnResponse(BaseModel):
    id: uuid.UUID
    chore_id: uuid.UUID
    due_date: date
    status: TurnStatus
    assignee: PersonRef | None
    # Whose turn it would be if they weren't away, and who has been asked to cover.
    covering_for: PersonRef | None
    suggested: PersonRef | None
    closed_by: PersonRef | None
    closed_at: datetime | None


class ChoreBoard(BaseModel):
    # The date in the flat's timezone, so every phone agrees on what's overdue.
    today: date
    chores: list[ChoreResponse]
    # Everything still to do, plus what was finished or skipped today.
    turns: list[TurnResponse]


class CoverAnswer(BaseModel):
    """Yes or no to covering turns of one chore."""

    turn_ids: Annotated[list[uuid.UUID], Field(min_length=1, max_length=400)]
    accept: bool


class TurnUpdate(BaseModel):
    status: TurnStatus | None = None
    assignee_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def check(self) -> "TurnUpdate":
        if not self.model_fields_set:
            raise ValueError("Nothing to change")
        if "status" not in self.model_fields_set:
            return self
        if self.status is None:
            raise ValueError("status can't be empty")
        # Undoing a move puts back the stage and the person together.
        if "assignee_id" in self.model_fields_set:
            if self.status not in OPEN_STATUSES:
                raise ValueError("A finished turn can't be given to someone")
            if self.status is TurnStatus.doing and self.assignee_id is None:
                raise ValueError("Someone has to be doing it")
        return self
