from __future__ import annotations

import json
from pathlib import Path

from .models import MessageSummary, TurnSummary


def _as_text(content) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
                elif item.get("type") == "text" and isinstance(item.get("content"), str):
                    parts.append(item["content"])
                else:
                    parts.append(json.dumps(item, ensure_ascii=False, indent=2))
            else:
                parts.append(json.dumps(item, ensure_ascii=False, indent=2))
        return "\n".join(part for part in parts if part)
    return json.dumps(content, ensure_ascii=False, indent=2)


def _message_display_text(message: dict) -> str:
    text = _as_text(message.get("content"))
    extra = {key: value for key, value in message.items() if key not in {"role", "content"}}
    if not extra:
        return text
    extra_text = json.dumps(extra, ensure_ascii=False, indent=2)
    if text:
        return f"{text}\n\n{extra_text}"
    return extra_text


def _preview(text: str, limit: int = 80) -> str:
    normalized = " ".join(text.split())
    if len(normalized) <= limit:
        return normalized
    return f"{normalized[: limit - 3]}..."


def load_request_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def extract_turn_summary(path: Path) -> TurnSummary:
    payload = load_request_json(path)
    body = payload.get("body") or {}
    messages = body.get("messages") or []

    system_text = ""
    message_summaries: list[MessageSummary] = []
    for index, message in enumerate(messages):
        role = str(message.get("role", "unknown"))
        text = _message_display_text(message)
        if not system_text and role == "system":
            system_text = text
        message_summaries.append(
            MessageSummary(
                index=index,
                role=role,
                length=len(text),
                preview=_preview(text),
                text=text,
            )
        )

    tools = body.get("tools")
    if isinstance(tools, list):
        tools_count = len(tools)
    else:
        tools_count = 0

    tool_choice = body.get("tool_choice")
    if tool_choice is None:
        tool_choice_text = "none"
    else:
        tool_choice_text = str(tool_choice)

    token_limit = body.get("max_completion_tokens")
    if token_limit is None:
        token_limit = body.get("max_tokens")
    token_limit_text = "none" if token_limit is None else str(token_limit)

    stream = body.get("stream")
    stream_text = "none" if stream is None else str(stream).lower()

    return TurnSummary(
        model=str(body.get("model", "unknown")),
        message_count=len(messages),
        system_text=system_text,
        system_length=len(system_text),
        tools_count=tools_count,
        tool_choice=tool_choice_text,
        stream=stream_text,
        token_limit=token_limit_text,
        messages=message_summaries,
    )

