"""The only file that knows which AI company we use. To change it, rewrite this file."""

import asyncio
import base64
import json
import logging
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class AiError(Exception):
    """The model couldn't be reached, or didn't give a usable answer."""


class AiBusyError(AiError):
    """The provider's own limit was reached."""


@dataclass
class AiAnswer:
    data: Any
    input_tokens: int
    output_tokens: int


@dataclass
class ToolCall:
    id: str | None
    name: str
    args: dict[str, Any]


@dataclass
class AiTurn:
    """The model either says something or asks for tools to be run."""

    text: str
    calls: list[ToolCall]
    # Exactly what came back. Gemini wants it repeated unchanged, with its signatures.
    raw: dict[str, Any]
    input_tokens: int
    output_tokens: int


@dataclass
class Audio:
    data: bytes
    mime_type: str


async def ask_for_json(
    instructions: str, given: str | Audio, schema: dict[str, Any]
) -> AiAnswer:
    if isinstance(given, Audio):
        data = base64.b64encode(given.data).decode()
        part = {"inlineData": {"mimeType": given.mime_type, "data": data}}
    else:
        part = {"text": given}
    content, tokens_in, tokens_out = await _generate(
        instructions,
        [{"role": "user", "parts": [part]}],
        generationConfig={
            "responseMimeType": "application/json",
            "responseJsonSchema": schema,
            "maxOutputTokens": 1000,
        },
    )
    try:
        return AiAnswer(json.loads(_text(content)), tokens_in, tokens_out)
    except ValueError as exc:
        raise AiError("Unusable answer") from exc


async def converse(
    instructions: str, contents: list[dict[str, Any]], tools: list[dict[str, Any]]
) -> AiTurn:
    content, tokens_in, tokens_out = await _generate(
        instructions,
        contents,
        tools=[{"functionDeclarations": tools}],
        generationConfig={"maxOutputTokens": 1000},
    )
    calls = [
        ToolCall(call.get("id"), call["name"], call.get("args") or {})
        for part in content["parts"]
        if (call := part.get("functionCall"))
    ]
    return AiTurn(_text(content).strip(), calls, content, tokens_in, tokens_out)


def message(role: str, text: str) -> dict[str, Any]:
    return {"role": "model" if role == "assistant" else "user", "parts": [{"text": text}]}


def tool_results(results: list[tuple[ToolCall, Any]]) -> dict[str, Any]:
    parts = []
    for call, result in results:
        response = {"name": call.name, "response": {"result": result}}
        parts.append({"functionResponse": response | ({"id": call.id} if call.id else {})})
    return {"role": "user", "parts": parts}


def _text(content: dict[str, Any]) -> str:
    return "".join(p.get("text", "") for p in content["parts"] if not p.get("thought"))


async def _generate(
    instructions: str, contents: list[dict[str, Any]], **options: Any
) -> tuple[dict[str, Any], int, int]:
    """One request. Returns the model's message and the tokens in and out."""
    s = get_settings()
    payload = {
        "systemInstruction": {"parts": [{"text": instructions}]},
        "contents": contents,
        **options,
    }
    try:
        async with httpx.AsyncClient(timeout=s.ai_timeout_seconds) as client:

            async def send() -> httpx.Response:
                return await client.post(
                    _URL.format(model=s.gemini_model),
                    json=payload,
                    headers={"x-goog-api-key": s.gemini_api_key},
                )

            # Now and then an answer never comes, or Gemini is overloaded for a moment. Asking
            # once more usually helps.
            try:
                response = await send()
            except httpx.TimeoutException:
                response = await send()
            else:
                if response.status_code == 503:
                    await asyncio.sleep(1)
                    response = await send()
    except httpx.HTTPError as exc:
        logger.warning("Gemini request failed: %s", exc.__class__.__name__)
        raise AiError("Couldn't reach Gemini") from exc

    if response.status_code != 200:
        # Only the status: error messages can repeat what was sent.
        logger.warning("Gemini answered with HTTP %s", response.status_code)
        if response.status_code in (429, 503):
            raise AiBusyError("Gemini is busy")
        raise AiError(f"Gemini HTTP {response.status_code}")

    try:
        body = response.json()
        usage = body.get("usageMetadata", {})
        content = body["candidates"][0]["content"]
        if not content["parts"]:
            raise ValueError("No parts")
        return content, usage.get("promptTokenCount", 0), usage.get("candidatesTokenCount", 0)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        logger.warning("Gemini gave an unusable answer")
        raise AiError("Unusable answer") from exc
