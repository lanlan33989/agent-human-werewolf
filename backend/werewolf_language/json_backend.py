"""Small provider-neutral adapter; accepts strings and common chat response shapes.

For structured-output/tool-call APIs, users may inject a backend which directly
returns the decoded JSON object. This layer never makes network requests itself.
"""
from __future__ import annotations
import json
from typing import Any


def _get(obj: Any, key: str, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def response_text(response: Any) -> str:
    if isinstance(response, str):
        return response
    if isinstance(response, dict) and ("events" in response or "text" in response):
        return json.dumps(response, ensure_ascii=False)
    if isinstance(response, dict) and "output_text" in response:
        return str(response["output_text"])
    if _get(response, "output_text") is not None:
        return str(_get(response, "output_text"))
    choices = _get(response, "choices")
    if choices:
        message = _get(choices[0], "message")
        if message is not None:
            content = _get(message, "content")
            calls = _get(message, "tool_calls")
            if content is None and calls:
                function = _get(calls[0], "function")
                args = _get(function, "arguments")
                if isinstance(args, str):
                    return args
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return "\n".join(str(_get(p, "text", "")) for p in content)
    blocks = _get(response, "content")
    if isinstance(blocks, list):
        return "\n".join(str(_get(p, "text", "")) for p in blocks)
    output = _get(response, "output")
    if isinstance(output, list):
        parts = []
        for block in output:
            for content in (_get(block, "content") or []):
                t = _get(content, "text")
                if isinstance(t, str):
                    parts.append(t)
        if parts:
            return "\n".join(parts)
    raise TypeError(f"unsupported model response: {type(response).__name__}")


def json_object(response: Any, max_chars: int = 50000) -> dict:
    """Extract one JSON object even from a fenced response; fail closed on invalid JSON."""
    raw = response_text(response).strip()
    if len(raw) > max_chars:
        raise ValueError("model response too long")
    if raw.startswith("```"):
        lines = raw.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            raw = "\n".join(lines[1:-1])
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        payload = None
        for i, char in enumerate(raw):
            if char != "{":
                continue
            try:
                maybe, _ = decoder.raw_decode(raw[i:])
            except json.JSONDecodeError:
                continue
            if isinstance(maybe, dict):
                payload = maybe
                break
        if payload is None:
            raise ValueError("no valid JSON object in model response") from None
    if not isinstance(payload, dict):
        raise ValueError("expected JSON object")
    return payload
