"""Set up and test WhatsApp login codes. Needs the WA_* values in .env.

    venv/bin/python -m scripts.whatsapp check
    venv/bin/python -m scripts.whatsapp create-template
    venv/bin/python -m scripts.whatsapp send-test 9812345678
"""

import argparse
import asyncio
import secrets
import sys

import httpx

from app.core.config import get_settings
from app.core.phone import is_allowed_number, normalize_e164
from app.modules.whatsapp.client import WhatsAppSendError, error_from, hint_for, send_auth_otp

NO_TEMPLATE_PERMISSION = "2388185"


async def graph(method: str, path: str, **kwargs) -> dict:
    s = get_settings()
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.request(
            method,
            f"https://graph.facebook.com/{s.wa_graph_version}/{path}",
            headers={"Authorization": f"Bearer {s.wa_access_token}"},
            **kwargs,
        )
    if r.status_code >= 400:
        error = error_from(r)
        try:
            subcode = str(r.json()["error"].get("error_subcode", ""))
        except (ValueError, KeyError, AttributeError):
            subcode = ""
        if subcode == NO_TEMPLATE_PERMISSION:
            error.code = subcode
        raise error
    return r.json()


async def find_template() -> dict | None:
    s = get_settings()
    found = await graph(
        "GET", f"{s.wa_business_account_id}/message_templates", params={"name": s.wa_template_name}
    )
    # Meta's name filter can also return longer names that contain this one.
    return next(
        (
            t
            for t in found.get("data", [])
            if t.get("name") == s.wa_template_name and t.get("language") == s.wa_template_lang
        ),
        None,
    )


def require(*names: str) -> None:
    missing = [n for n in names if not getattr(get_settings(), n.lower())]
    if missing:
        sys.exit(f"Add these to planner-server/.env first: {', '.join(missing)}")


async def check() -> None:
    s = get_settings()
    require("WA_PHONE_NUMBER_ID", "WA_BUSINESS_ACCOUNT_ID", "WA_ACCESS_TOKEN")

    number = await graph("GET", s.wa_phone_number_id, params={"fields": "display_phone_number"})
    print(f"OK    Token works. Sending from {number.get('display_phone_number')}")

    template = await find_template()
    if template is None:
        print(f"TODO  No template '{s.wa_template_name}' ({s.wa_template_lang}). Run: create-template")
    elif template.get("category", "").upper() != "AUTHENTICATION":
        print(f"TODO  The template is {template.get('category')}, but it must be AUTHENTICATION")
    elif template.get("status") != "APPROVED":
        print(f"WAIT  The template is {template.get('status')}. It must be APPROVED")
    else:
        print("OK    The template is approved. Run: send-test <your number>")

    if not s.wa_app_secret:
        print("NOTE  WA_APP_SECRET is empty, so delivery updates from Meta will be rejected")


async def create_template() -> None:
    s = get_settings()
    require("WA_BUSINESS_ACCOUNT_ID", "WA_ACCESS_TOKEN")

    if existing := await find_template():
        print(f"It already exists: {existing.get('status')}")
        return
    created = await graph(
        "POST",
        f"{s.wa_business_account_id}/message_templates",
        json={
            "name": s.wa_template_name,
            "language": s.wa_template_lang,
            "category": "authentication",
            "components": [
                {"type": "body", "add_security_recommendation": True},
                {"type": "footer", "code_expiration_minutes": 5},
                {
                    "type": "buttons",
                    "buttons": [{"type": "otp", "otp_type": "copy_code", "text": "Copy code"}],
                },
            ],
        },
    )
    print(f"Created: {created.get('status')}. Run 'check' until it says approved.")


async def send_test(number: str) -> None:
    require("WA_PHONE_NUMBER_ID", "WA_ACCESS_TOKEN")
    digits = number.strip()
    phone = normalize_e164(f"91{digits}" if len(digits) == 10 else digits)
    if not is_allowed_number(phone, get_settings().allowed_country_codes):
        sys.exit("Enter a 10-digit Indian mobile number.")
    code = f"{secrets.randbelow(1_000_000):06d}"
    await send_auth_otp(phone, code)
    print(f"Meta accepted it. WhatsApp should show {code}. It's only a test and can't log anyone in.")


def explain(error: WhatsAppSendError) -> str:
    if error.code == NO_TEMPLATE_PERMISSION:
        hint = "Meta won't let this account create the template. It may want the business verified."
    else:
        hint = hint_for(error.code)
    return f"Meta said: {error} (code {error.code or 'none'})" + (f"\n{hint}" if hint else "")


def main() -> None:
    parser = argparse.ArgumentParser(description="Set up and test WhatsApp login codes")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="check the settings and the template")
    commands.add_parser("create-template", help="create the login code template")
    commands.add_parser("send-test", help="send a test code").add_argument("number")
    args = parser.parse_args()

    if args.command == "check":
        job = check()
    elif args.command == "create-template":
        job = create_template()
    else:
        job = send_test(args.number)
    try:
        asyncio.run(job)
    except WhatsAppSendError as error:
        sys.exit(explain(error))
    except httpx.HTTPError as error:
        sys.exit(f"Couldn't reach Meta: {error.__class__.__name__}")


if __name__ == "__main__":
    main()
