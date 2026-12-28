"""Measure how well a model reads quick adds. Sends only the made-up sentences.

    venv/bin/python -m scripts.eval_quick_add [model ...]
"""

import asyncio
import statistics
import sys
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from app.core.config import get_settings
from app.modules.ai.provider import AiBusyError, AiError, ask_for_json
from app.modules.ai.quick_add import SCHEMA, Extraction, Flatmate, instructions, to_draft
from scripts.quick_add_sentences import SENTENCES

NOW = datetime(2026, 12, 28, 11, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
FLATMATES = [Flatmate(user_id=uuid.uuid4(), name=n) for n in ("Asha", "Rahul", "Priya", "Kabir")]
NAMES = {p.user_id: p.name for p in FLATMATES}
# The free plan allows 15 requests a minute.
GAP_SECONDS = 4.2


async def ask(text: str):
    for wait in (20, 60, None):
        try:
            return await ask_for_json(instructions(NOW), text, SCHEMA)
        except AiBusyError:
            if wait is None:
                raise
            await asyncio.sleep(wait)


async def measure(model: str) -> None:
    get_settings().gemini_model = model
    print(f"\n{model}")
    right, seconds, tokens_in, tokens_out = 0, [], [], []
    for text, expected in SENTENCES:
        started = time.monotonic()
        try:
            answer = await ask(text)
            draft = to_draft(
                text, Extraction.model_validate(answer.data), FLATMATES, FLATMATES[0].user_id, NOW
            )
        except (AiError, ValidationError) as exc:
            print(f"  FAILED {text!r}: {exc.__class__.__name__}")
            continue
        seconds.append(time.monotonic() - started)
        tokens_in.append(answer.input_tokens or 0)
        tokens_out.append(answer.output_tokens or 0)
        got = draft.model_dump(mode="json")
        got["people"] = [NAMES[p] for p in draft.people]
        got["time"] = got["time"] and got["time"][:5]
        if expected["kind"] in ("favor", "event"):
            expected = {"time": None, **expected}
        wrong = {k: (v, got[k]) for k, v in expected.items() if got[k] != v}
        right += not wrong
        for field, (want, have) in wrong.items():
            print(f"  {text!r}\n    {field}: wanted {want}, got {have}")
        await asyncio.sleep(max(0, GAP_SECONDS - seconds[-1]))
    print(f"  {right} of {len(SENTENCES)} fully right")
    if seconds:
        print(
            f"  typical wait {statistics.median(seconds):.1f}s, slowest {max(seconds):.1f}s, "
            f"about {statistics.mean(tokens_in):.0f} tokens in and {statistics.mean(tokens_out):.0f} out"
        )


async def main() -> None:
    for model in sys.argv[1:] or [get_settings().gemini_model]:
        await measure(model)


if __name__ == "__main__":
    asyncio.run(main())
