"""Add sample flatmates to a flat in your local database, until invites exist.

    venv/bin/python -m scripts.add_sample_members            # your newest flat
    venv/bin/python -m scripts.add_sample_members <flat-id>
"""

import asyncio
import sys
import uuid

from sqlalchemy import select

from app.core.db import get_engine, get_sessionmaker
from app.models.registry import User, Workspace
from app.modules.workspaces.service import add_member, lock_workspace

# Numbers starting with 0 can't belong to a real person.
SAMPLES = {"Rahul": "+910000000001", "Aman": "+910000000002", "Karan": "+910000000003"}


async def main(flat_id: str | None) -> None:
    if get_engine().url.host not in ("localhost", "127.0.0.1"):
        sys.exit("Refusing to run: DATABASE_URL is not a local database.")

    async with get_sessionmaker()() as db:
        if flat_id is None:
            flat_id = await db.scalar(
                select(Workspace.id)
                .where(Workspace.archived_at.is_(None))
                .order_by(Workspace.created_at.desc())
                .limit(1)
            )
            if flat_id is None:
                sys.exit("No flats yet. Create one in the app first.")
        workspace = await lock_workspace(db, uuid.UUID(str(flat_id)))
        for name, phone in SAMPLES.items():
            user = await db.scalar(select(User).where(User.phone == phone))
            if user is None:
                user = User(id=uuid.uuid4(), phone=phone, name=name)
                db.add(user)
                await db.flush()
            await add_member(db, workspace, user)
        await db.commit()
        print(f"{', '.join(SAMPLES)} now live in {workspace.name}.")
    await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None))
