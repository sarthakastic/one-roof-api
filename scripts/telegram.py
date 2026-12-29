"""Set up the Telegram bot. Needs TELEGRAM_BOT_TOKEN in .env.

    venv/bin/python -m scripts.telegram check
    venv/bin/python -m scripts.telegram set-webhook https://your-api.example.com
    venv/bin/python -m scripts.telegram poll        # on your own machine, instead of a webhook
"""

import argparse
import asyncio
import logging
import sys

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.modules.telegram.client import TelegramError, bot_username, call, send, webhook_secret
from app.modules.telegram.service import handle_update

UPDATES = ["message", "callback_query"]
COMMANDS = {
    "help": "What you can say",
    "flat": "Pick the flat your messages are about",
    "stop": "Stop updates and disconnect",
}


async def check() -> None:
    print(f"OK    The token works. The bot is @{await bot_username()}")
    hook = await call("getWebhookInfo")
    if not hook.get("url"):
        print("TODO  No webhook, so the bot can't answer. Run: set-webhook, or poll")
        return
    print(f"OK    Telegram sends messages to {hook['url']}")
    if hook.get("last_error_message"):
        print(f"NOTE  Its last failed try: {hook['last_error_message']}")


async def set_webhook(api: str) -> None:
    if not api.startswith("https://"):
        sys.exit("The address must start with https://")
    url = f"{api.rstrip('/')}/webhooks/telegram"
    await call("setWebhook", url=url, secret_token=webhook_secret(), allowed_updates=UPDATES)
    commands = [{"command": c, "description": d} for c, d in COMMANDS.items()]
    await call("setMyCommands", commands=commands)
    print(f"Telegram now sends messages to {url}")


async def poll() -> None:
    if (await call("getWebhookInfo")).get("url"):
        sys.exit("This bot has a webhook, so it's in use elsewhere. Make a second bot for local work.")
    print(f"Listening to @{await bot_username()}. Press Ctrl+C to stop.")
    offset = 0
    while True:
        updates = await call(
            "getUpdates", timeout=40, offset=offset, allowed_updates=UPDATES, **{"limit": 20}
        )
        for update in updates:
            offset = update["update_id"] + 1
            async with get_sessionmaker()() as db:
                reply = await handle_update(db, update)
            if reply:
                await send(reply)
        if not updates:
            await asyncio.sleep(1)


def main() -> None:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description="Set up the Telegram bot")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="check the token and the webhook")
    commands.add_parser("set-webhook", help="tell Telegram where the API is").add_argument("api")
    commands.add_parser("poll", help="answer messages from this machine")
    args = parser.parse_args()
    if not get_settings().telegram_bot_token:
        sys.exit("Add TELEGRAM_BOT_TOKEN to planner-server/.env first")
    jobs = {"check": check, "poll": poll}
    try:
        asyncio.run(set_webhook(args.api) if args.command == "set-webhook" else jobs[args.command]())
    except TelegramError as error:
        sys.exit(f"Telegram said: {error}")
    except KeyboardInterrupt:
        print("Stopped")


if __name__ == "__main__":
    main()
