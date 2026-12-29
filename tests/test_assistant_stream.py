import asyncio
import json

import httpx
import pytest
import respx
from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from app.core.db import get_sessionmaker
from app.models.registry import AiCall
from app.modules.ai.stream import stream
from tests.test_quick_add import URL
from tests.test_requests import day

STREAM_URL = URL.replace("generateContent", "streamGenerateContent")


def chunks(*parts, finish=True, status=200):
    """What Gemini sends: one event per part, then one that only says it has finished."""
    events = [{"candidates": [{"content": {"role": "model", "parts": [p]}}]} for p in parts]
    if finish:
        usage = {"promptTokenCount": 100, "candidatesTokenCount": 10}
        events.append({"candidates": [{"finishReason": "STOP"}], "usageMetadata": usage})
    return httpx.Response(status, text="".join(f"data: {json.dumps(e)}\r\n\r\n" for e in events))


def looks_up(name, **args):
    return {"functionCall": {"id": f"id-{name}", "name": name, "args": args}, "thoughtSignature": "sig"}


@pytest.fixture
def ask(flat, client):
    flat_id, asha, _ = flat

    async def ask(*replies, who=None, expect=200):
        with respx.mock:
            route = respx.post(url__startswith=STREAM_URL).mock(side_effect=list(replies))
            response = await client.post(
                f"/workspaces/{flat_id}/assistant/stream",
                json={"messages": [{"role": "user", "text": "who is home?"}]},
                headers=(who or asha).headers,
            )
            ask.sent = [json.loads(c.request.content) for c in route.calls]
        assert response.status_code == expect, response.text
        if expect != 200:
            return response.json()
        assert response.headers["content-type"].startswith("text/event-stream")
        return [json.loads(e.removeprefix("data: ")) for e in response.text.split("\n\n") if e]

    return ask


async def test_says_what_it_does_then_answers_in_pieces(ask):
    events = await ask(
        chunks({"text": "Let me see."}, looks_up("list_people"), looks_up("list_chores")),
        chunks({"text": "Asha is "}, {"text": "home. "}, {"text": "", "thoughtSignature": "end"}),
    )
    assert events == [
        {"type": "step", "steps": []},
        {"type": "text", "text": "Let me see."},
        {"type": "step", "steps": ["flatmates", "chores"]},
        {"type": "text", "text": "Asha is "},
        {"type": "text", "text": "home. "},
        {
            "type": "done",
            "result": {"text": "Asha is home.", "sources": ["flatmates", "chores"], "proposals": [], "today": day()},
        },
    ]
    # Gemini's own message goes back with its parts and signatures as they were.
    asked = ask.sent[1]["contents"][1]
    assert asked["role"] == "model" and [len(p) for p in asked["parts"]] == [1, 2, 2]
    assert asked["parts"][1]["thoughtSignature"] == "sig"
    async with get_sessionmaker()() as db:
        [call] = list(await db.scalars(select(AiCall)))
    assert (call.status.value, call.input_tokens, call.output_tokens) == ("ok", 200, 20)


async def test_cards_come_whole(ask):
    events = await ask(chunks(looks_up("add_item", kind="favor", title="Milk")))
    assert [e.get("steps") for e in events] == [[], ["card"], None]
    [card] = events[-1]["result"]["proposals"]
    assert card["draft"]["title"] == "Milk"


async def test_problems_before_it_starts_are_normal_errors(ask, person):
    assert "detail" in await ask(who=await person("Stranger"), expect=404)
    for _ in range(3):
        await ask(chunks({"text": "ok"}))
    assert "daily limit" in (await ask(expect=429))["detail"]


async def test_problems_on_the_way_are_told(ask):
    # Cut off halfway: not asked again, because part of the answer is already on screen.
    events = await ask(chunks({"text": "Asha is"}, finish=False))
    assert events[1]["text"] == "Asha is"
    assert events[-1] == {"type": "error", "message": "The assistant didn't work this time. Please try again."}
    assert "busy" in (await ask(chunks(status=429)))[-1]["message"]
    async with get_sessionmaker()() as db:
        assert {c.status.value for c in await db.scalars(select(AiCall))} == {"failed"}


async def test_asks_again_when_nothing_came(ask):
    events = await ask(httpx.ReadTimeout("slow"), chunks({"text": "Hi."}))
    assert events[-1]["result"]["text"] == "Hi."


class Answer(BaseModel):
    text: str = "ok"


async def test_stops_working_when_the_reader_leaves():
    stopped = asyncio.Event()

    async def work(tell):
        tell({"type": "step", "steps": []})
        try:
            await asyncio.sleep(60)
        finally:
            # Cleaning up takes a moment too, and has to finish first.
            await asyncio.sleep(0.01)
            stopped.set()

    async def leaves_after_the_first(message):
        if message["type"] == "http.response.body":
            raise OSError("gone")

    response = await stream(work)
    with pytest.raises(OSError):
        await response.stream_response(leaves_after_the_first)
    assert stopped.is_set()


async def test_crashes_dont_say_why():
    async def work(tell):
        tell({"type": "step", "steps": []})
        raise RuntimeError("private")

    body = "".join([line async for line in (await stream(work)).body_iterator])
    assert "Something went wrong" in body and "private" not in body

    async def refuses(tell):
        raise HTTPException(403, "no")

    with pytest.raises(HTTPException):
        await stream(refuses)
