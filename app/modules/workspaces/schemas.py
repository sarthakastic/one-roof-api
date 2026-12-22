import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from app.modules.workspaces.models import LeftReason, MemberRole, PropertyType


def _collapse_spaces(value: object) -> object:
    return " ".join(value.split()) if isinstance(value, str) else value


def _blank_to_none(value: object) -> object:
    return _collapse_spaces(value) or None if isinstance(value, str) else value


ShortText = Annotated[str, BeforeValidator(_collapse_spaces), Field(min_length=1, max_length=60)]
Address = Annotated[
    Annotated[str, Field(max_length=300)] | None, BeforeValidator(_blank_to_none)
]
ResidentCount = Annotated[int, Field(ge=1, le=50)]


class WorkspaceCreate(BaseModel):
    name: ShortText
    property_type: PropertyType
    city: ShortText
    resident_count: ResidentCount
    address: Address = None


class WorkspaceUpdate(BaseModel):
    name: ShortText | None = None
    property_type: PropertyType | None = None
    city: ShortText | None = None
    resident_count: ResidentCount | None = None
    address: Address = None

    @model_validator(mode="after")
    def only_address_can_be_cleared(self) -> "WorkspaceUpdate":
        for field in self.model_fields_set - {"address"}:
            if getattr(self, field) is None:
                raise ValueError(f"{field} can't be empty")
        return self


class WorkspaceDetail(BaseModel):
    id: uuid.UUID
    name: str
    property_type: PropertyType
    city: str
    resident_count: int
    address: str | None
    timezone: str
    role: MemberRole


class CurrentWorkspace(BaseModel):
    id: uuid.UUID
    name: str
    property_type: PropertyType
    city: str
    role: MemberRole
    member_count: int


class PastWorkspace(BaseModel):
    id: uuid.UUID
    name: str
    property_type: PropertyType
    city: str
    left_at: datetime
    left_reason: LeftReason
    hidden: bool


class WorkspaceList(BaseModel):
    current: list[CurrentWorkspace]
    past: list[PastWorkspace]


class MemberResponse(BaseModel):
    user_id: uuid.UUID
    name: str
    avatar_url: str | None
    role: MemberRole
    joined_at: datetime


class RoleUpdate(BaseModel):
    role: MemberRole


class MembershipUpdate(BaseModel):
    hidden: bool


class HistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    actor_id: uuid.UUID
    action: str
    data: dict[str, Any]
    created_at: datetime


class HistoryPage(BaseModel):
    workspace_name: str
    # Set for people who no longer live here; nothing after it is included.
    left_at: datetime | None
    left_reason: LeftReason | None
    items: list[HistoryItem]
    next_cursor: int | None
