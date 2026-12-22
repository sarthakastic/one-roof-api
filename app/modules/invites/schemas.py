import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class InviteResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    expires_at: datetime


class InvitePreview(BaseModel):
    """Public: anyone holding the link sees this, so keep it to these fields."""

    workspace_name: str
    inviter_name: str
    # Only set when the person asking already lives there.
    workspace_id: uuid.UUID | None


class JoinResponse(BaseModel):
    workspace_id: uuid.UUID
