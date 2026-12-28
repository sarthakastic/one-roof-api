import uuid

from fastapi import APIRouter, Depends, status

from app.core.deps import CurrentUser, DbSession
from app.modules.activity.limits import limit_changes
from app.modules.chores import service
from app.modules.chores.schemas import (
    ChoreBoard,
    ChoreInput,
    ChoreResponse,
    CoverAnswer,
    TurnResponse,
    TurnUpdate,
)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["chores"], dependencies=[Depends(limit_changes)])


@router.get("/chores")
async def get_board(workspace_id: uuid.UUID, user: CurrentUser, db: DbSession) -> ChoreBoard:
    return await service.get_board(db, workspace_id, user)


@router.post("/chores", status_code=status.HTTP_201_CREATED)
async def create_chore(
    workspace_id: uuid.UUID, data: ChoreInput, user: CurrentUser, db: DbSession
) -> ChoreResponse:
    return await service.create_chore(db, workspace_id, user, data)


@router.put("/chores/{chore_id}")
async def update_chore(
    workspace_id: uuid.UUID,
    chore_id: uuid.UUID,
    data: ChoreInput,
    user: CurrentUser,
    db: DbSession,
) -> ChoreResponse:
    return await service.update_chore(db, workspace_id, user, chore_id, data)


@router.delete("/chores/{chore_id}", status_code=status.HTTP_204_NO_CONTENT)
async def archive_chore(
    workspace_id: uuid.UUID, chore_id: uuid.UUID, user: CurrentUser, db: DbSession
) -> None:
    await service.archive_chore(db, workspace_id, user, chore_id)


@router.patch("/chore-turns/{turn_id}")
async def update_turn(
    workspace_id: uuid.UUID, turn_id: uuid.UUID, data: TurnUpdate, user: CurrentUser, db: DbSession
) -> TurnResponse:
    return await service.update_turn(db, workspace_id, user, turn_id, data)


@router.post("/chore-cover", status_code=status.HTTP_204_NO_CONTENT)
async def answer_cover(
    workspace_id: uuid.UUID, data: CoverAnswer, user: CurrentUser, db: DbSession
) -> None:
    await service.answer_cover(db, workspace_id, user, data)
