"""Streaming client for any OpenAI-compatible chat endpoint. No vendor SDK needed."""
import asyncio
import json

import httpx2

from .. import config


class LLMError(Exception):
    """Its text ends up in logs, so the key is masked here, whatever library wrote the message."""

    def __init__(self, message: str):
        for part in config.LLM_API_KEY.split():  # by parts, because a line break is printed as \\n
            message = message.replace(part, "***")
        super().__init__(message)


def configured() -> bool:
    return bool(config.LLM_BASE_URL and config.LLM_API_KEY and config.LLM_MODEL)


async def chat(messages: list[dict], tools: list[dict], on_text, usage: dict) -> dict:
    """Stream one reply. Returns the assistant message, ready to append to history."""
    body = {"model": config.LLM_MODEL, "messages": messages, "temperature": 0.2,
            "stream": True, "stream_options": {"include_usage": True}}
    if tools:
        body["tools"] = tools
    for attempt in range(2):
        try:
            return await _stream(body, on_text, usage)
        except LLMError as e:
            if attempt or not getattr(e, "retry", False):
                raise
            await asyncio.sleep(2)


async def _stream(body: dict, on_text, usage: dict) -> dict:
    text, calls = "", {}
    try:
        async with httpx2.AsyncClient(timeout=httpx2.Timeout(45, connect=10)) as http:
            async with http.stream("POST", f"{config.LLM_BASE_URL}/chat/completions", json=body,
                                   headers={"Authorization": f"Bearer {config.LLM_API_KEY}"}) as response:
                if response.status_code != 200:
                    error = LLMError(f"HTTP {response.status_code}: {(await response.aread())[:300]!r}")
                    error.retry = response.status_code in (429, 500, 502, 503)
                    raise error
                async for line in response.aiter_lines():
                    if not line.startswith("data:") or line[5:].strip() == "[DONE]":
                        continue
                    chunk = json.loads(line[5:])
                    if chunk.get("usage"):
                        # Some providers repeat a running total, so keep the last one for this call.
                        last = chunk["usage"]
                        usage["_call"] = (last.get("prompt_tokens") or 0, last.get("completion_tokens") or 0)
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            text += delta["content"]
                            await on_text(delta["content"])
                        for part in delta.get("tool_calls") or []:
                            _merge(calls, part)
    except (httpx2.HTTPError, json.JSONDecodeError) as e:
        raise LLMError(f"{type(e).__name__}: {e}") from e
    tokens_in, tokens_out = usage.pop("_call", (0, 0))
    usage["input_tokens"] = usage.get("input_tokens", 0) + tokens_in
    usage["output_tokens"] = usage.get("output_tokens", 0) + tokens_out
    if not text and not calls:
        raise LLMError("empty reply")
    message = {"role": "assistant", "content": text or None}
    if calls:
        message["tool_calls"] = list(calls.values())
    return message


def _merge(calls: dict, part: dict) -> None:
    """Tool calls arrive in fragments. Unknown keys are kept because Gemini needs its
    thought signature (`extra_content`) sent back unchanged."""
    index = part.get("index")
    if index is None or (part.get("id") and index in calls and calls[index]["id"] != part["id"]):
        index = len(calls)
    call = calls.setdefault(index, {"id": part.get("id") or f"call_{index}", "type": "function",
                                    "function": {"name": "", "arguments": ""}})
    function = part.get("function") or {}
    call["function"]["name"] += function.get("name") or ""
    call["function"]["arguments"] += function.get("arguments") or ""
    call.update({k: v for k, v in part.items() if k not in ("index", "id", "type", "function")})
