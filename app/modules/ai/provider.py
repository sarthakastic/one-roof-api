"""The only file that knows which AI company we use. To change it, rewrite this file."""

import asyncio
import base64
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:{method}"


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
    instructions: str,
    contents: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    on_text: Callable[[str], None] | None = None,
) -> AiTurn:
    """With `on_text`, it also gets each piece of the text as it's written."""
    options = {
        "tools": [{"functionDeclarations": tools}],
        "generationConfig": {"maxOutputTokens": 1000},
    }
    if on_text:
        content, tokens_in, tokens_out = await _stream(instructions, contents, on_text, **options)
    else:
        content, tokens_in, tokens_out = await _generate(instructions, contents, **options)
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


def _request(
    method: str, instructions: str, contents: list[dict[str, Any]], options: dict[str, Any]
) -> dict[str, Any]:
    s = get_settings()
    return {
        "url": _URL.format(model=s.gemini_model, method=method),
        "headers": {"x-goog-api-key": s.gemini_api_key},
        "json": {
            "systemInstruction": {"parts": [{"text": instructions}]},
            "contents": contents,
            **options,
        },
    }


def _check(status_code: int) -> None:
    if status_code == 200:
        return
    # Only the status: error messages can repeat what was sent.
    logger.warning("Gemini answered with HTTP %s", status_code)
    if status_code in (429, 503):
        raise AiBusyError("Gemini is busy")
    raise AiError(f"Gemini HTTP {status_code}")


async def _generate(
    instructions: str, contents: list[dict[str, Any]], **options: Any
) -> tuple[dict[str, Any], int, int]:
    """One request. Returns the model's message and the tokens in and out."""
    s = get_settings()
    request = _request("generateContent", instructions, contents, options)
    try:
        async with httpx.AsyncClient(timeout=s.ai_timeout_seconds) as client:

            async def send() -> httpx.Response:
                return await client.post(**request)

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

    _check(response.status_code)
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


async def _stream(
    instructions: str,
    contents: list[dict[str, Any]],
    on_text: Callable[[str], None],
    **options: Any,
) -> tuple[dict[str, Any], int, int]:
    """Like _generate, but passes on the text while it's being written."""
    request = _request("streamGenerateContent", instructions, contents, options)
    parts: list[dict[str, Any]] = []
    usage: dict[str, int] = {}
    finished = False

    async def send() -> int:
        nonlocal finished
        async with client.stream("POST", params={"alt": "sse"}, **request) as response:
            if response.status_code != 200:
                return response.status_code
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                chunk = json.loads(line.removeprefix("data:"))
                # Each one repeats the total so far.
                usage.update(chunk.get("usageMetadata") or {})
                for candidate in (chunk.get("candidates") or [])[:1]:
                    finished = finished or bool(candidate.get("finishReason"))
                    # Kept apart, because some carry a signature that belongs to that part only.
                    new = (candidate.get("content") or {}).get("parts") or []
                    parts.extend(new)
                    if text := _text({"parts": new}):
                        on_text(text)
        return 200

    try:
        async with httpx.AsyncClient(timeout=get_settings().ai_timeout_seconds) as client:
            try:
                status_code = await send()
            except httpx.TimeoutException:
                # Asking again would start the answer over, so only when there's nothing of it yet.
                if parts:
                    raise
                status_code = await send()
            else:
                if status_code == 503:
                    await asyncio.sleep(1)
                    status_code = await send()
    except httpx.HTTPError as exc:
        logger.warning("Gemini stream failed: %s", exc.__class__.__name__)
        raise AiError("Couldn't reach Gemini") from exc
    except (ValueError, TypeError, AttributeError) as exc:
        logger.warning("Gemini gave an unusable answer")
        raise AiError("Unusable answer") from exc

    _check(status_code)
    if not parts or not finished:
        logger.warning("Gemini's answer was cut off")
        raise AiError("Incomplete answer")
    tokens = usage.get("promptTokenCount", 0), usage.get("candidatesTokenCount", 0)
    return {"role": "model", "parts": parts}, *tokens
