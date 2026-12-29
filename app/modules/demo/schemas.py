import uuid

from pydantic import BaseModel


class DemoFlat(BaseModel):
    workspace_id: uuid.UUID
