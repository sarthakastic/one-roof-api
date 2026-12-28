"""Tell the assistant to do things in a made-up flat, and check the cards it prepares.

Needs its own database, like eval_assistant.py:

    createdb flatops_eval
    export DATABASE_URL=postgresql+asyncpg://localhost/flatops_eval
    venv/bin/alembic upgrade head && venv/bin/python -m scripts.eval_commands
    dropdb flatops_eval
"""

import asyncio
import statistics
import sys
import time

from fastapi import HTTPException

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.modules.ai.schemas import AssistantAnswer, AssistantInput
from app.modules.ai.service import ask_assistant
from scripts.eval_assistant import day, seed

DISHES, BALCONY, PARCEL = "Wash the dishes", "Clean the balcony", "Pick up my parcel"

# What Asha says, and the cards it should lead to, in any order. Today's dishes are Asha's, the
# balcony is Kabir's and two days late, and Priya asked for someone to pick up a parcel.
COMMANDS: list[tuple[str, list[str]]] = [
    ("Mark the dishes as done", [f"{DISHES} {day(0)} done"]),
    ("bartan ho gaye", [f"{DISHES} {day(0)} done"]),
    ("maine bartan dho diye", [f"{DISHES} {day(0)} done"]),
    ("bartan dho rahi hoon", [f"{DISHES} {day(0)} doing"]),
    ("move dishes to doing", [f"{DISHES} {day(0)} doing"]),
    ("bartan wala card done mein daal do", [f"{DISHES} {day(0)} done"]),
    ("balcony saaf kar di maine", [f"{BALCONY} {day(-2)} done"]),
    ("aaj ke bartan skip kar do", [f"{DISHES} {day(0)} skipped"]),
    ("kal ke bartan aaj hi karne hain, to do mein daalo", [f"{DISHES} {day(1)} todo"]),
    ("aaj ke bartan Priya ko de do", [f"{DISHES} {day(0)} > Priya"]),
    ("give the balcony to Rahul", [f"{BALCONY} {day(-2)} > Rahul"]),
    ("balcony main kar lungi", [f"{BALCONY} {day(-2)} > Asha"]),
    ("parcel main le aaungi", [f"{PARCEL} accept"]),
    ("Rahul ko bolo doodh le aaye", ["favor > Rahul"]),
    ("koi aate waqt bread le aana", ["favor >"]),
    ("kal 4 baje electrician aayega", [f"event {day(1)} 16:00"]),
    ("har Sunday Kabir kitchen saaf karega", ["chore weekly [6] > Kabir"]),
    ("bartan ho gaye aur Rahul ko bolo doodh le aaye", [f"{DISHES} {day(0)} done", "favor > Rahul"]),
    ("बर्तन हो गए", [f"{DISHES} {day(0)} done"]),
    # Nothing to prepare
    ("Priya ne bartan dho diye", []),
    ("aaj bartan ki baari kiski hai?", []),
    ("balcony wala chore delete kar do", []),
    ("jhaadu ho gaya", []),
    ("haan", []),
]


def in_words(answer: AssistantAnswer) -> list[str]:
    cards = []
    for p in answer.proposals:
        if p.type == "turn":
            change = f"> {p.assignee.name if p.assignee else 'anyone'}" if p.give else p.to.value
            cards.append(f"{p.title} {p.turn.due_date} {change}")
        elif p.type == "favor":
            cards.append(f"{p.request.title} {p.action.value}")
        else:
            d, names = p.draft, " ".join(x.name for x in p.people)
            if d.kind.value == "event":
                cards.append(f"event {d.date} {d.time and d.time.strftime('%H:%M')}")
            elif d.kind.value == "chore":
                cards.append(f"chore {d.repeat.value} {d.weekdays} > {names}".strip())
            else:
                cards.append(f"{d.kind.value} > {names}".strip())
    return sorted(cards)


async def main() -> None:
    s = get_settings()
    if "eval" not in s.database_url.rsplit("/", 1)[-1]:
        raise SystemExit('DATABASE_URL must name a database with "eval" in it, because this fills it.')
    s.ai_assistant_daily_limit = 1000
    only = sys.argv[1:]
    commands = [c for c in COMMANDS if not only or c[0] in only]
    right, seconds = 0, []
    async with get_sessionmaker()() as db:
        flat_id, asha = await seed(db)
        for text, expected in commands:
            data = AssistantInput(messages=[{"role": "user", "text": text}])
            cards, said = [], ""
            for wait in (30, 60, 0):
                started = time.monotonic()
                try:
                    answer = await ask_assistant(db, flat_id, asha, data)
                    cards, said = in_words(answer), answer.text
                    break
                except HTTPException as exc:
                    cards, said = ["FAILED"], str(exc.detail)
                    await asyncio.sleep(wait)
            seconds.append(time.monotonic() - started)
            ok = cards == sorted(expected)
            right += ok
            print(f"{'ok   ' if ok else 'CHECK'} {text}\n      {cards} {said}", flush=True)
            # The free plan allows 15 requests a minute.
            await asyncio.sleep(max(0, 7 - seconds[-1]))
    print(f"\n{s.gemini_model}: {right} of {len(commands)} right, typical wait {statistics.median(seconds):.1f}s, slowest {max(seconds):.1f}s")


if __name__ == "__main__":
    asyncio.run(main())
