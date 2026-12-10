"""Gemini (via the Lumos winky gateway): speech transcription only.

generateContent with a text prompt and an audio file inline; JSON replies are parsed. The service key is the one
video-boomer uses, stored DPAPI-encrypted next to the shared Lumos login (`python -m montage gemini-key <key>`), or
read from the GEMINI_NEON_KEY environment variable.
"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import time
from pathlib import Path

BASE = os.environ.get("GEMINI_NEON_BASE", "https://lumos.diandian.info/winky/gemini/v1/models")
MODEL = os.environ.get("GEMINI_NEON_MODEL", "gemini-3.8-flash")
INLINE_LIMIT = 256_000_000          # gateway body limit (bytes)
SECRET = "gemini_neon_key"


def stored_key() -> str | None:
    from lumos_api import credentials
    return os.environ.get("GEMINI_NEON_KEY") or credentials.get_secret(SECRET)


def key() -> str:
    from montage.runtime import RuntimeFailure
    value = stored_key()
    if not value:
        raise RuntimeFailure("no Gemini key: run `python -m montage gemini-key <key>` (or set GEMINI_NEON_KEY)")
    return value


def save_key(value: str | None) -> None:
    from lumos_api import credentials
    credentials.save_secret(SECRET, value)


def file_part(path: Path) -> dict:
    """An audio file inline (a small mono MP3)."""
    data = Path(path).read_bytes()
    if len(data) > INLINE_LIMIT:
        raise ValueError(f"{path} is {len(data) / 1e6:.1f} MB; shrink it below {INLINE_LIMIT / 1e6:.0f} MB first")
    mime = mimetypes.guess_type(str(path))[0] or "audio/mpeg"
    return {"inlineData": {"mimeType": mime, "data": base64.b64encode(data).decode()}}


def _as_parts(content) -> list[dict]:
    parts = []
    for item in content if isinstance(content, (list, tuple)) else [content]:
        if isinstance(item, dict):
            parts.append(item)
        elif isinstance(item, Path):
            parts.append(file_part(item))
        else:
            parts.append({"text": str(item)})
    return parts


def generate(content, *, system: str | None = None, thinking: str = "low", temperature: float | None = None,
             json_out: bool = False, model: str = MODEL, timeout: float = 600, attempts: int = 3):
    """One generateContent call. `content`: text / Path (audio) / raw part dicts, or a list of them.
    Returns the reply text, or the parsed JSON value when `json_out`."""
    from lumos_api import net
    body = {"contents": [{"role": "user", "parts": _as_parts(content)}],
            "generationConfig": {"thinkingConfig": {"thinkingLevel": thinking}}}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if temperature is not None:
        body["generationConfig"]["temperature"] = temperature
    if json_out:
        body["generationConfig"]["responseMimeType"] = "application/json"
    url, headers = f"{BASE}/{model}:generateContent", {"x-goog-api-key": key()}
    last = None
    for attempt in range(attempts):
        try:
            reply = net.json_call("POST", url, body, headers=headers, timeout=timeout, attempts=2)
            text = reply_text(reply)
            return parse_json(text) if json_out else text
        except (net.HttpError, RuntimeError, ValueError) as error:
            last = error
            if isinstance(error, net.HttpError) and error.status in (400, 401, 403, 404):
                raise
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"Gemini failed after {attempts} attempts: {last}")


def reply_text(reply: dict) -> str:
    candidates = reply.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"Gemini returned no candidates: {json.dumps(reply, ensure_ascii=False)[:800]}")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if not text.strip():
        raise RuntimeError(f"Gemini returned an empty answer (finishReason {candidates[0].get('finishReason')})")
    return text


def parse_json(text: str):
    """JSON from a reply, tolerating ```json fences and leading prose."""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except ValueError:
        start = min([i for i in (text.find("{"), text.find("[")) if i >= 0] or [0])
        end = max(text.rfind("}"), text.rfind("]")) + 1
        return json.loads(text[start:end])
