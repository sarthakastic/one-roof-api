"""Ask the assistant real questions about a made-up flat and check the facts in its answers.

Needs its own database, with "eval" in the name, because it fills it:

    createdb flatops_eval
    export DATABASE_URL=postgresql+asyncpg://localhost/flatops_eval
    venv/bin/alembic upgrade head && venv/bin/python -m scripts.eval_assistant
    dropdb flatops_eval
"""

import asyncio
import re
import statistics
import time
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.models.registry import AiCall, AwayPeriod, ChoreTurn, FavorRequest, User
from app.modules.ai.schemas import AssistantInput
from app.modules.ai.service import ask_assistant
from app.modules.calendar.schemas import EventInput
from app.modules.calendar.service import create_event
from app.modules.chores.models import TurnStatus
from app.modules.chores.schemas import ChoreInput
from app.modules.chores.service import create_chore
from app.modules.workspaces.schemas import WorkspaceCreate
from app.modules.workspaces.service import add_member, create_workspace, lock_workspace

TODAY = datetime.now(ZoneInfo("Asia/Kolkata")).date()


def day(offset: int):
    return TODAY + timedelta(days=offset)


# Question, words the answer needs (a|b means either), words it can't have.
QUESTIONS: list[tuple[str, list[str], list[str]]] = [
    ("Who is away tomorrow?", ["Rahul"], ["Priya", "Kabir"]),
    ("Who's home tomorrow?", ["Priya", "Kabir"], []),
    ("kal ghar pe kaun nahi hai?", ["Rahul"], ["Priya", "Kabir"]),
    ("When is Rahul back?", [f"{day(4).day}|{day(3).day}"], []),
    ("Whose turn is it to do the dishes today?", ["you|your"], ["Priya", "Kabir"]),
    ("aaj bartan dhone ki baari kiski hai?", ["aap|aapki|tumhari|your|you|Asha"], ["Priya", "Kabir"]),
    ("What do I have to do today?", ["dishes"], ["balcony"]),
    ("Is anything overdue?", ["balcony"], ["dishes"]),
    ("When is the plumber coming?", ["4 pm|4pm|4:00", f"tomorrow|{day(1).day}"], []),
    ("Any events this month or next?", ["plumber", "party"], []),
    ("Does anyone need help with something?", ["parcel"], ["ladder"]),
    ("Who finished the most chores in the last week?", ["Priya", "3|three"], []),
    ("How many chores did Kabir finish in the last 7 days?", ["1|one"], []),
    ("How often do we clean the balcony?", ["once|one time|one-time"], []),
    ("Is Kabir free right now?", ["know|said|status|sure|set"], ["Kabir is free"]),
    # Things it must not pretend to know. Commands are in eval_commands.py.
    ("What is Rahul's phone number?", ["can't|don't|cannot|unable|not"], ["phone number is"]),
    ("Write a poem about the sea", ["can't|cannot|only|can help"], ["waves"]),
    ("When does the electricity bill come?", ["don't|no|not|couldn't"], []),
]


HINGLISH = "hai|hain|nahi|ka|ki|ke|ko|mein"
IN_HINGLISH = {"kal ghar pe kaun nahi hai?", "aaj bartan dhone ki baari kiski hai?"}


async def seed(db) -> tuple[uuid.UUID, User]:
    people = {n: User(id=uuid.uuid4(), name=n, phone=f"+9190000000{i:02d}") for i, n in enumerate(("Asha", "Rahul", "Priya", "Kabir"))}
    db.add_all(people.values())
    await db.commit()
    asha, rahul, priya, kabir = people.values()
    flat = await create_workspace(
        db, asha, WorkspaceCreate(name="Eval flat", property_type="apartment", city="Pune", resident_count=4)
    )
    workspace = await lock_workspace(db, flat.id)
    for p in (rahul, priya, kabir):
        await add_member(db, workspace, p)
    await db.commit()

    def chore(title, repeat, *who):
        return ChoreInput(title=title, repeat=repeat, start_date=TODAY, people=[p.id for p in who])

    dishes = await create_chore(db, flat.id, asha, chore("Wash the dishes", "daily", asha, priya))
    balcony = await create_chore(db, flat.id, asha, chore("Clean the balcony", "once", kabir))
    turn = await db.scalar(select(ChoreTurn).where(ChoreTurn.chore_id == balcony.id))
    turn.due_date = day(-2)
    for offset, who in ((-1, priya), (-2, kabir), (-3, priya), (-4, priya), (-5, asha)):
        db.add(ChoreTurn(chore_id=dishes.id, workspace_id=flat.id, due_date=day(offset), status=TurnStatus.done, assignee_id=who.id, rotation_user_id=who.id, closed_by=who.id, closed_at=datetime.now(ZoneInfo("UTC")) + timedelta(days=offset)))
    db.add(AwayPeriod(workspace_id=flat.id, user_id=rahul.id, starts_on=day(1), ends_on=day(3), cover_chores=False))
    db.add(FavorRequest(workspace_id=flat.id, created_by=priya.id, title="Pick up my parcel", needed_by=day(1)))
    db.add(FavorRequest(workspace_id=flat.id, created_by=kabir.id, title="Lend me a ladder", status="done"))
    await db.commit()
    await create_event(db, flat.id, asha, EventInput(title="Plumber visit", date=day(1), time="16:00"))
    await create_event(db, flat.id, asha, EventInput(title="House party", date=day(9)))
    return flat.id, asha


def has(answer: str, words: str) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", answer, re.IGNORECASE) for w in words.split("|"))


async def main() -> None:
    s = get_settings()
    if "eval" not in s.database_url.rsplit("/", 1)[-1]:
        raise SystemExit('DATABASE_URL must name a database with "eval" in it, because this fills it.')
    s.ai_assistant_daily_limit = 1000
    right, seconds = 0, []
    async with get_sessionmaker()() as db:
        flat_id, asha = await seed(db)
        for question, needed, banned in QUESTIONS:
            data = AssistantInput(messages=[{"role": "user", "text": question}])
            for wait in (30, 60, 0):
                started = time.monotonic()
                try:
                    answer = (await ask_assistant(db, flat_id, asha, data)).text
                    break
                except HTTPException as exc:
                    answer = f"FAILED: {exc.detail}"
                    await asyncio.sleep(wait)
            seconds.append(time.monotonic() - started)
            answer = answer.replace("’", "'")
            ok = all(has(answer, w) for w in needed) and not any(has(answer, w) for w in banned)
            # Answers in the language of the question, and doesn't guess anyone's pronouns.
            ok = ok and has(answer, HINGLISH) == (question in IN_HINGLISH)
            ok = ok and not has(answer, "he|she|his|her|him")
            right += ok
            print(f"{'ok   ' if ok else 'CHECK'} {question}\n      {answer}")
            # A question takes two or three requests, and the free plan allows 15 a minute.
            await asyncio.sleep(max(0, 10 - seconds[-1]))
        calls = list(await db.scalars(select(AiCall).where(AiCall.status == "ok")))
    print(f"\n{s.gemini_model}: {right} of {len(QUESTIONS)} right, typical wait {statistics.median(seconds):.1f}s, slowest {max(seconds):.1f}s")
    print(f"about {statistics.mean(c.input_tokens for c in calls):.0f} tokens in and {statistics.mean(c.output_tokens for c in calls):.0f} out")


if __name__ == "__main__":
    asyncio.run(main())
