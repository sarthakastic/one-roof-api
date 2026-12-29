import datetime as dt
import enum
import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, Field, model_validator

from app.core.text import check_text, collapse_spaces
from app.modules.chores.models import Repeat, TurnStatus
from app.modules.chores.schemas import PersonRef, TurnResponse
from app.modules.requests.schemas import RequestAction, RequestResponse


class DraftKind(str, enum.Enum):
    chore = "chore"
    favor = "favor"
    event = "event"
    away = "away"


class QuickAddInput(BaseModel):
    text: Annotated[str, BeforeValidator(collapse_spaces), Field(min_length=1, max_length=300)]


class Draft(BaseModel):
    """What to fill a form with. Nothing is saved until the person submits that form."""

    # Empty when the sentence isn't something One Roof can add.
    kind: DraftKind | None
    title: str = ""
    notes: str | None = None
    # When it's due, needed or happening, or the first day away.
    date: dt.date | None = None
    # The last day away.
    end_date: dt.date | None = None
    time: dt.time | None = None
    repeat: Repeat = Repeat.once
    interval: int = 1
    weekdays: list[int] = []
    # In rotation order. Empty means anyone.
    people: list[uuid.UUID] = []
    # What the person should look at before saving.
    warnings: list[str] = []


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    text: Annotated[str, BeforeValidator(check_text), Field(min_length=1, max_length=2000)]


class AssistantInput(BaseModel):
    """The chat so far, ending with the new question. The server keeps no copy."""

    messages: Annotated[list[ChatMessage], Field(min_length=1, max_length=11)]

    @model_validator(mode="after")
    def check(self) -> "AssistantInput":
        question = self.messages[-1]
        if question.role != "user" or not question.text.strip():
            raise ValueError("The last message has to be a question")
        if len(question.text) > 300:
            raise ValueError("Keep the question under 300 characters")
        return self


class Source(str, enum.Enum):
    """The screen where someone can check an answer."""

    calendar = "calendar"
    chores = "chores"
    requests = "requests"
    flatmates = "flatmates"


class Stage(str, enum.Enum):
    """The columns of the chore board, plus skipping."""

    upcoming = "upcoming"
    todo = "todo"
    doing = "doing"
    done = "done"
    skipped = "skipped"


class TurnProposal(BaseModel):
    """Move a chore card, or give it to someone."""

    type: Literal["turn"] = "turn"
    title: str
    turn: TurnResponse
    # Where it goes, and the status that puts it there.
    to: Stage | None = None
    status: TurnStatus | None = None
    # Set when it changes hands. Nobody means anyone can take it.
    give: bool = False
    assignee: PersonRef | None = None


class FavorProposal(BaseModel):
    type: Literal["favor"] = "favor"
    request: RequestResponse
    action: RequestAction


class DraftProposal(BaseModel):
    """Something new to add."""

    type: Literal["draft"] = "draft"
    draft: Draft
    people: list[PersonRef]
    # What was first prepared, once it has been switched to another kind.
    original: "DraftProposal | None" = None


Proposal = Annotated[TurnProposal | FavorProposal | DraftProposal, Field(discriminator="type")]


class AssistantAnswer(BaseModel):
    # Empty when the proposals say it all.
    text: str
    sources: list[Source]
    # Changes waiting for the person's approval. Nothing has been saved.
    proposals: list[Proposal]
    # Today in the flat's timezone.
    today: dt.date


class Transcript(BaseModel):
    # Empty when nobody said anything.
    text: str
