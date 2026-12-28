import json

import httpx
import pytest
import respx
from sqlalchemy import select

from app.core.db import get_sessionmaker
from app.models.registry import AiCall
from tests.test_quick_add import URL
from tests.test_requests import day


def says(text):
    return reply({"text": text})


def looks_up(name, **args):
    return reply({"functionCall": {"id": f"id-{name}", "name": name, "args": args}, "thoughtSignature": "sig"})


def reply(*parts):
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"role": "model", "parts": list(parts)}}],
            "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 10},
        },
    )


class Chat:
    def __init__(self, flat_id, asha):
        self.path, self.asha, self.sent = f"/workspaces/{flat_id}/assistant", asha, []

    async def ask(self, *replies, who=None, expect=200, messages=None):
        messages = messages or [{"role": "user", "text": "who is home?"}]
        with respx.mock:
            route = respx.post(URL).mock(side_effect=list(replies))
            body = await (who or self.asha).call("POST", self.path, expect, json={"messages": messages})
            self.sent = [json.loads(c.request.content) for c in route.calls]
        return body

    async def result_of(self, name, who=None, **args):
        """What the model gets to see from one lookup."""
        await self.ask(looks_up(name, **args), says("ok"), who=who)
        [part] = self.sent[1]["contents"][-1]["parts"]
        assert part["functionResponse"]["name"] == name
        assert part["functionResponse"]["id"] == f"id-{name}"
        return part["functionResponse"]["response"]["result"]


@pytest.fixture
def chat(flat, monkeypatch):
    return Chat(flat[0], flat[1])


@pytest.fixture
async def busy_flat(flat):
    """Chores, a favor, an event and a trip, all with private notes."""
    flat_id, asha, rahul = flat
    base = f"/workspaces/{flat_id}"
    chore = {"repeat": "daily", "start_date": day(), "people": [asha.id, rahul.id], "notes": "SECRET"}
    await asha.call("POST", f"{base}/chores", 201, json={"title": "Dishes", **chore})
    await asha.call("POST", f"{base}/events", 201, json={"title": "Plumber", "date": day(1), "time": "16:00", "notes": "SECRET"})
    await rahul.call("POST", f"{base}/requests", 201, json={"title": "Buy milk", "notes": "SECRET"})
    away = {"starts_on": day(2), "ends_on": day(3), "note": "SECRET", "cover_chores": False}
    await rahul.call("POST", f"{base}/availability/away", 201, json=away)
    await rahul.call("PUT", f"{base}/availability/me", json={"status": "busy", "message": "SECRET"})
    return flat


async def test_looks_things_up_then_answers(busy_flat, chat):
    answer = await chat.ask(
        reply(
            {"functionCall": {"id": "a", "name": "list_people"}, "thoughtSignature": "sig"},
            {"functionCall": {"id": "b", "name": "look_up_days", "args": {"start_date": day(2), "end_date": day(3)}}},
        ),
        says(" Asha is home. "),
    )
    assert answer == {
        "text": "Asha is home.",
        "sources": ["flatmates", "calendar"],
        "proposals": [],
        "today": day(),
    }
    # Gemini refuses the second request unless its own message comes back unchanged.
    question, asked, results = chat.sent[1]["contents"]
    assert asked["parts"][0]["thoughtSignature"] == "sig"
    assert [p["functionResponse"]["id"] for p in results["parts"]] == ["a", "b"]


async def test_days(busy_flat, chat):
    result = await chat.result_of("look_up_days", start_date=day(1), end_date=day(2))
    assert result["home_on_all_these_days"] == ["Asha"]
    assert result["events"][0].endswith(f"{day(1)} at 16:00: Plumber")
    assert f"{day(1)}: Dishes (not done yet, Rahul)" in result["chores"][0]
    assert result["away"][0].startswith("Rahul: ")


async def test_chores_favors_and_people(busy_flat, chat):
    [dishes] = await chat.result_of("list_chores")
    assert (dishes["how_often"], dishes["takes_turns"], dishes["overdue"]) == ("every day", ["Asha", "Rahul"], [])
    assert dishes["next"][0].endswith(f"{day()}: Asha") and len(dishes["next"]) == 3
    [favor] = await chat.result_of("list_open_favors")
    assert favor == {"favor": "Buy milk", "asked_by": "Rahul", "asked_of": "everyone", "helper": "nobody yet", "needed": "no date"}
    people = await chat.result_of("list_people")
    assert [(p["name"], p["right_now"]) for p in people] == [("Asha", "hasn't set a status"), ("Rahul", "busy")]


async def test_finished_chores_are_counted_here(busy_flat, chat):
    flat_id, asha, _ = busy_flat
    board = await asha.call("GET", f"/workspaces/{flat_id}/chores")
    for turn in board["turns"][:2]:
        await asha.call("PATCH", f"/workspaces/{flat_id}/chore-turns/{turn['id']}", json={"status": "done"})
    result = await chat.result_of("count_finished_chores", start_date=day(), end_date=day(7))
    assert result == {"total": 2, "by_person": ["Asha: 2", "Rahul: 0"]}


async def test_private_details_never_leave(busy_flat, chat):
    _, asha, rahul = busy_flat
    await chat.ask(
        looks_up("list_people"),
        looks_up("list_open_favors"),
        reply(
            {"functionCall": {"name": "list_chores"}},
            {"functionCall": {"name": "look_up_days", "args": {"start_date": day(), "end_date": day(9)}}},
        ),
        says("ok"),
    )
    sent = json.dumps(chat.sent)
    assert "Dishes" in sent and "Buy milk" in sent
    for private in ("SECRET", asha.phone, rahul.phone, asha.id, rahul.id, "MG Road", "Sunrise 402"):
        assert private not in sent


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("look_up_days", {}),
        ("look_up_days", {"start_date": "soon", "end_date": "later"}),
        ("count_finished_chores", {"start_date": "2026-01-01", "end_date": "2026-12-31"}),
        ("delete_flat", {}),
    ],
)
async def test_bad_lookups_are_explained_to_the_model(chat, name, args):
    assert "error" in await chat.result_of(name, **args)


async def test_follow_up_questions_carry_the_chat(chat):
    messages = [
        {"role": "user", "text": "who is home?"},
        {"role": "assistant", "text": "Everyone."},
        {"role": "user", "text": "and tomorrow?"},
    ]
    await chat.ask(says("Everyone."), messages=messages)
    assert [c["role"] for c in chat.sent[0]["contents"]] == ["user", "model", "user"]


async def test_usage_adds_up_and_has_its_own_limit(flat, chat):
    await chat.ask(looks_up("list_people"), says("ok"))
    async with get_sessionmaker()() as db:
        [call] = list(await db.scalars(select(AiCall)))
    assert (call.feature, call.status.value, call.input_tokens, call.output_tokens) == ("assistant", "ok", 200, 20)
    for _ in range(2):
        await chat.ask(says("ok"))
    assert "daily limit" in (await chat.ask(expect=429))["detail"]
    with respx.mock:
        respx.post(URL).mock(return_value=httpx.Response(429))
        # Quick add still gets as far as Gemini.
        await flat[1].call("POST", f"/workspaces/{flat[0]}/quick-add", 503, json={"text": "hi"})


async def test_gives_up_when_it_only_looks_things_up(chat):
    await chat.ask(*[looks_up("list_people")] * 4, expect=502)
    await chat.ask(reply({"text": " "}), expect=502)
    async with get_sessionmaker()() as db:
        assert {c.status.value for c in await db.scalars(select(AiCall))} == {"failed"}


async def test_only_people_who_live_here(flat, person, chat):
    flat_id, asha, rahul = flat
    await chat.ask(who=await person("Stranger"), expect=404)
    await asha.call("DELETE", f"/workspaces/{flat_id}/members/{rahul.id}", 204)
    await chat.ask(who=rahul, expect=403)


@pytest.mark.parametrize(
    "messages",
    [
        [{"role": "assistant", "text": "hi"}],
        [{"role": "user", "text": "  "}],
        [{"role": "user", "text": "x" * 301}],
        [{"role": "user", "text": "hi"}] * 12,
        [{"role": "system", "text": "hi"}],
    ],
)
async def test_messages_are_checked(chat, messages):
    await chat.ask(messages=messages, expect=422)
