import uuid

from fastapi import APIRouter, HTTPException, Request, status

from app.core.deps import CurrentUser, DbSession
from app.modules.ai import service
from app.modules.ai.provider import Audio
from app.modules.ai.schemas import (
    AssistantAnswer,
    AssistantInput,
    Draft,
    QuickAddInput,
    Transcript,
)
from app.modules.ai.stream import EventStream, stream

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["ai"])

# What browsers record in. 30 seconds is well under a megabyte in either of the first two.
AUDIO_TYPES = {"audio/webm", "audio/mp4", "audio/ogg", "audio/wav"}
MAX_AUDIO_BYTES = 2_000_000


@router.post("/quick-add")
async def quick_add(
    workspace_id: uuid.UUID, data: QuickAddInput, user: CurrentUser, db: DbSession
) -> Draft:
    return await service.quick_add(db, workspace_id, user, data)


@router.post("/assistant")
async def ask_assistant(
    workspace_id: uuid.UUID, data: AssistantInput, user: CurrentUser, db: DbSession
) -> AssistantAnswer:
    return await service.ask_assistant(db, workspace_id, user, data)


@router.post("/assistant/stream", response_model=None)
async def stream_assistant(
    workspace_id: uuid.UUID, data: AssistantInput, user: CurrentUser, db: DbSession
) -> EventStream:
    """The same answer, sent while it's being written. See stream.py for the events."""
    return await stream(lambda tell: service.ask_assistant(db, workspace_id, user, data, tell))


@router.post("/transcribe")
async def transcribe(
    workspace_id: uuid.UUID, request: Request, user: CurrentUser, db: DbSession
) -> Transcript:
    """The body is the recording itself, with its type in Content-Type."""
    # Browsers add the codec: "audio/webm;codecs=opus".
    mime_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if mime_type not in AUDIO_TYPES:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "This browser's recordings aren't supported"
        )
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_AUDIO_BYTES:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "That recording is too long")
    if not data:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The recording is empty")
    return await service.transcribe(db, workspace_id, user, Audio(bytes(data), mime_type))
