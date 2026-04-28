from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(slots=True)
class MessageSummary:
    index: int
    role: str
    length: int
    preview: str
    text: str


@dataclass(slots=True)
class TurnSummary:
    model: str
    message_count: int
    system_text: str
    system_length: int
    tools_count: int
    tool_choice: str
    stream: str
    token_limit: str
    messages: list[MessageSummary] = field(default_factory=list)


@dataclass(slots=True)
class TurnFiles:
    turn_id: str
    request_path: Path
    response_path: Path | None = None


@dataclass(slots=True)
class SessionPair:
    session_name: str
    native_turns: dict[str, TurnFiles]
    lossless_turns: dict[str, TurnFiles]


@dataclass(slots=True)
class MessageDiff:
    kind: str
    native: MessageSummary | None = None
    lossless: MessageSummary | None = None
