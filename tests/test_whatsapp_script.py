import json

import httpx
import pytest
import respx

from app.core.config import get_settings
from app.modules.whatsapp.client import WhatsAppSendError
from scripts import whatsapp

BASE = "https://graph.facebook.com/v23.0"
TEMPLATES = f"{BASE}/555/message_templates"


def template(**changes) -> dict:
    return {
        "name": "flatops_login_otp",
        "language": "en",
        "category": "AUTHENTICATION",
        "status": "APPROVED",
        **changes,
    }


def mock_templates(*found: dict) -> None:
    respx.get(TEMPLATES).mock(return_value=httpx.Response(200, json={"data": list(found)}))


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        ([], "No template"),
        ([template(name="flatops_login_otp_old")], "No template"),
        ([template(status="PENDING")], "WAIT  The template is PENDING"),
        ([template(category="UTILITY")], "must be AUTHENTICATION"),
        ([template()], "The template is approved"),
    ],
)
@respx.mock
async def test_check_reports_the_template(capsys, found, expected):
    respx.get(f"{BASE}/1234567890").mock(
        return_value=httpx.Response(200, json={"display_phone_number": "+1 555 0100"})
    )
    mock_templates(*found)
    await whatsapp.check()
    out = capsys.readouterr().out
    assert expected in out
    assert "test-token" not in out


@respx.mock
async def test_creates_a_copy_code_template():
    mock_templates()
    route = respx.post(TEMPLATES).mock(return_value=httpx.Response(200, json={"status": "PENDING"}))
    await whatsapp.create_template()
    sent = json.loads(route.calls.last.request.content)
    assert (sent["name"], sent["language"], sent["category"]) == ("flatops_login_otp", "en", "authentication")
    assert sent["components"][2]["buttons"][0]["otp_type"] == "copy_code"


@respx.mock
async def test_does_not_create_the_template_twice():
    mock_templates(template())
    route = respx.post(TEMPLATES)
    await whatsapp.create_template()
    assert not route.called


@respx.mock
async def test_explains_when_meta_refuses_the_template():
    mock_templates()
    error = {"message": "No permission to create message template", "code": 10, "error_subcode": 2388185}
    respx.post(TEMPLATES).mock(return_value=httpx.Response(400, json={"error": error}))
    with pytest.raises(WhatsAppSendError) as caught:
        await whatsapp.create_template()
    assert "business verified" in whatsapp.explain(caught.value)


@respx.mock
async def test_send_test_adds_the_country_code():
    route = respx.post(f"{BASE}/1234567890/messages").mock(
        return_value=httpx.Response(200, json={"messages": [{"id": "wamid.T"}]})
    )
    await whatsapp.send_test("9812345678")
    assert json.loads(route.calls.last.request.content)["to"] == "919812345678"


async def test_names_the_missing_settings(monkeypatch):
    monkeypatch.setattr(get_settings(), "wa_access_token", "")
    with pytest.raises(SystemExit, match="WA_ACCESS_TOKEN"):
        await whatsapp.check()
