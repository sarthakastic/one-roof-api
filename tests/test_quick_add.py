import json
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
import respx
from sqlalchemy import select, update

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.models.registry import AiCall
from tests.conftest import join
from tests.test_requests import day

URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-test:generateContent"


def gemini(**over):
    answer = {
        "kind": "favor",
        "title": "Pick up my parcel",
        "notes": None,
        "people": [],
        "date": None,
        "end_date": None,
        "time": None,
        "repeat": "once",
        "interval": 1,
        "weekdays": [],
        **over,
    }
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": [{"text": json.dumps(answer)}]}}],
            "usageMetadata": {"promptTokenCount": 700, "candidatesTokenCount": 80},
        },
    )


@pytest.fixture
def ask(flat):
    flat_id, asha, _ = flat

    async def send(who=asha, expect=200, text="something", **answer):
        with respx.mock:
            route = respx.post(URL).mock(return_value=gemini(**answer))
            result = await who.call(
                "POST", f"/workspaces/{flat_id}/quick-add", expect, json={"text": text}
            )
            send.sent = route.calls.last.request if route.called else None
        return result

    return send


async def calls():
    async with get_sessionmaker()() as db:
        return list(await db.scalars(select(AiCall).order_by(AiCall.created_at)))


async def test_favor_is_drafted_but_not_saved(flat, ask):
    flat_id, asha, rahul = flat
    draft = await ask(text="at 5", people=["rahul"], date=day(1), time="17:00:00")
    assert (draft["kind"], draft["title"], draft["people"]) == ("favor", "Pick up my parcel", [rahul.id])
    assert (draft["date"], draft["time"], draft["warnings"]) == (day(1), "17:00:00", [])
    assert (await asha.call("GET", f"/workspaces/{flat_id}/requests"))["requests"] == []


async def test_only_the_sentence_and_date_leave_the_server(flat, ask):
    _, asha, rahul = flat
    await ask(text="buy milk")
    sent = ask.sent.content.decode()
    assert "buy milk" in sent and day() in sent
    for secret in (asha.id, asha.phone, rahul.phone, "Asha", "Sunrise 402", "MG Road"):
        assert secret not in sent
    assert "test-gemini-key" not in str(ask.sent.url)


async def test_usage_is_recorded_without_the_sentence(flat, ask):
    await ask(text="my secret sentence")
    [call] = await calls()
    assert (call.status.value, call.model, call.input_tokens, call.output_tokens) == ("ok", "gemini-test", 700, 80)
    assert call.duration_ms is not None
    assert "secret" not in str(vars(call))


async def test_repeating_chore(flat, ask):
    _, asha, rahul = flat
    draft = await ask(
        kind="chore", people=["Rahul", "me"], repeat="weekly", interval=2, weekdays=["sun", "wed"]
    )
    assert draft["people"] == [rahul.id, asha.id]
    assert (draft["repeat"], draft["interval"], draft["weekdays"]) == ("weekly", 2, [2, 6])


async def test_weekly_chore_without_days_gets_one(ask):
    draft = await ask(kind="chore", repeat="weekly", date=day(2))
    assert draft["weekdays"] == [date.fromisoformat(day(2)).weekday()]


async def test_everyone(flat, ask):
    _, asha, rahul = flat
    chore = await ask(kind="chore", repeat="daily", people=["everyone"])
    assert chore["people"] == [asha.id, rahul.id]
    favor = await ask(people=["everyone"])
    assert (favor["people"], favor["warnings"]) == ([], [])


async def test_one_time_chore_goes_to_one_person(ask):
    draft = await ask(kind="chore", people=["everyone"])
    assert draft["people"] == [] and "one person" in draft["warnings"][0]


async def test_names_are_matched_carefully(flat, person, ask):
    _, _, rahul = flat
    near = await ask(people=["Rahool"])
    assert (near["people"], near["warnings"]) == ([rahul.id], ["Is Rahool the same person as Rahul?"])
    unknown = await ask(people=["Vikram"])
    assert unknown["people"] == [] and "Vikram isn't in this flat" in unknown["warnings"][0]
    await join(flat[0], await person("Rahul Verma"), await person("Rahul Shah"))
    async with get_sessionmaker()() as db:
        await db.execute(update(AiCall).values(created_at=AiCall.created_at - timedelta(days=2)))
        await db.commit()
    # An exact name wins; a first name two people share doesn't.
    assert (await ask(people=["Rahul"]))["people"] == [rahul.id]
    await rahul.call("PATCH", "/me", json={"name": "Dev"})
    shared = await ask(people=["Rahul"])
    assert shared["people"] == [] and "More than one" in shared["warnings"][0]


async def test_away(ask):
    draft = await ask(kind="away", people=["me"], date=day(3), end_date=day(5), notes="Diwali")
    assert (draft["date"], draft["end_date"], draft["notes"]) == (day(3), day(5), "Diwali")
    other = await ask(kind="away", people=["Rahul"], date=day(3))
    assert other["kind"] is None and "yourself" in other["warnings"][0]


async def test_bad_dates_are_left_out(ask):
    past = await ask(kind="event", date=day(-1), time="25:00")
    assert (past["date"], past["time"]) == (None, None) and "date" in past["warnings"][0]
    nonsense = await ask(kind="event", date="next week")
    assert (nonsense["date"], nonsense["warnings"]) == (None, [])


async def test_times(ask):
    # Nobody said an hour, so the model guessed.
    assert (await ask(text="on Sunday morning", date=day(2), time="09:00"))["time"] is None
    # A time without a day is the next time that hour comes.
    now = datetime.now(ZoneInfo("Asia/Kolkata")).time()
    draft = await ask(text="by 8pm", time="20:00")
    assert (draft["date"], draft["time"]) == (day(1 if now >= time(20) else 0), "20:00:00")
    midnight = await ask(kind="event", text="barah baje", time="00:00")
    assert (midnight["date"], midnight["time"]) == (day(1), "00:00:00")


async def test_unclear(ask):
    draft = await ask(kind="unclear", title="hello")
    assert (draft["kind"], draft["title"]) == (None, "")


async def test_daily_limit_is_per_person(flat, ask):
    _, _, rahul = flat
    for _ in range(3):
        await ask()
    assert "daily limit" in (await ask(expect=429))["detail"]
    assert ask.sent is None
    await ask(rahul)


async def test_only_members_and_real_text(person, ask):
    await ask(await person("Stranger"), 404)
    await ask(expect=422, text="   ")
    await ask(expect=422, text="x" * 301)
    assert await calls() == []


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.Response(429, json={}), 503),
        (httpx.Response(400, json={"error": {"message": "bad key"}}), 502),
        (httpx.Response(200, json={"candidates": []}), 502),
        (httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}), 502),
        (httpx.ReadTimeout("slow"), 502),
    ],
)
async def test_provider_problems(flat, response, code):
    flat_id, asha, _ = flat
    with respx.mock:
        respx.post(URL).mock(side_effect=[response, response])
        body = await asha.call("POST", f"/workspaces/{flat_id}/quick-add", code, json={"text": "hi"})
    assert "gain" in body["detail"]
    [call] = await calls()
    assert call.status.value == "failed"


async def test_a_stuck_request_is_sent_again(flat):
    flat_id, asha, _ = flat
    with respx.mock:
        respx.post(URL).mock(side_effect=[httpx.ReadTimeout("slow"), gemini()])
        draft = await asha.call("POST", f"/workspaces/{flat_id}/quick-add", json={"text": "hi"})
    assert draft["kind"] == "favor"
    assert len(await calls()) == 1


async def test_not_set_up(flat, ask, monkeypatch):
    monkeypatch.setattr(get_settings(), "gemini_api_key", "")
    assert "set up" in (await ask(expect=503))["detail"]
