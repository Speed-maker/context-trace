from __future__ import annotations

import difflib
import json
from pathlib import Path
from typing import Any

from .models import MessageSummary
from .reporter import align_messages


NATIVE_SOURCE = "openclaw-native"
LOSSLESS_SOURCE = "lossless-claw"


def _preview(text: str, limit: int = 120) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return f"{compact[: limit - 3]}..."


def _as_text(content: Any) -> str:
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
        return "\n".join(part for part in parts if part)
    return json.dumps(content, ensure_ascii=False)


def _load_json(path: Path | None) -> Any:
    if path is None or not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"error": f"Failed to parse JSON: {exc}", "path": str(path)}


def _load_text(path: Path | None) -> str | None:
    if path is None or not path.exists():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="utf-8", errors="replace")


def _parse_sse_response(text: str) -> dict[str, Any]:
    content = ""
    reasoning_content = ""
    usage = None
    finish_reason = None
    response_id = None
    model = None
    created = None
    system_fingerprint = None

    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line.removeprefix("data:").strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            continue
        response_id = event.get("id", response_id)
        model = event.get("model", model)
        created = event.get("created", created)
        system_fingerprint = event.get("system_fingerprint", system_fingerprint)
        usage = event.get("usage", usage)
        for choice in event.get("choices") or []:
            delta = choice.get("delta") or {}
            content += delta.get("content") or ""
            reasoning_content += delta.get("reasoning_content") or ""
            if choice.get("finish_reason") is not None:
                finish_reason = choice["finish_reason"]

    message: dict[str, Any] = {"role": "assistant", "content": content}
    if reasoning_content:
        message["reasoning_content"] = reasoning_content
    return {
        "id": response_id,
        "object": "chat.completion",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "system_fingerprint": system_fingerprint,
        "usage": usage,
    }


def _load_response(path: Path | None) -> Any:
    text = _load_text(path)
    if text is None:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        if any(line.strip().startswith("data:") for line in text.splitlines()):
            return _parse_sse_response(text)
        return {"raw_text": text}


def _turn_paths(session_dir: Path) -> dict[str, dict[str, Path | None]]:
    turns: dict[str, dict[str, Path | None]] = {}
    if not session_dir.exists():
        return turns
    for request_path in sorted(session_dir.glob("turn-*-request.json")):
        turn_id = request_path.stem.removesuffix("-request")
        turns[turn_id] = {
            "request_path": request_path,
            "response_path": request_path.with_name(f"{turn_id}-response.txt"),
        }
        if not turns[turn_id]["response_path"].exists():
            turns[turn_id]["response_path"] = None
    return turns


def _messages_from_request(request_payload: Any) -> list[dict[str, Any]]:
    body = request_payload.get("body") if isinstance(request_payload, dict) else {}
    raw_messages = body.get("messages") if isinstance(body, dict) else []
    messages: list[dict[str, Any]] = []
    for index, message in enumerate(raw_messages or []):
        if not isinstance(message, dict):
            continue
        text = _as_text(message.get("content"))
        messages.append(
            {
                "index": index,
                "role": str(message.get("role", "unknown")),
                "content": text,
                "preview": _preview(text),
                "length": len(text),
            }
        )
    return messages


def _message_summaries(messages: list[dict[str, Any]]) -> list[MessageSummary]:
    return [
        MessageSummary(
            index=int(message["index"]),
            role=str(message["role"]),
            length=int(message["length"]),
            preview=str(message["preview"]),
            text=str(message["content"]),
        )
        for message in messages
    ]


def _tools_from_request(request_payload: Any) -> list[Any]:
    body = request_payload.get("body") if isinstance(request_payload, dict) else {}
    tools = body.get("tools") if isinstance(body, dict) else []
    return tools if isinstance(tools, list) else []


def _params_from_request(request_payload: Any, response_payload: Any) -> dict[str, Any]:
    body = request_payload.get("body") if isinstance(request_payload, dict) else {}
    if not isinstance(body, dict):
        body = {}
    messages = body.get("messages") if isinstance(body.get("messages"), list) else []
    tools = body.get("tools") if isinstance(body.get("tools"), list) else []
    token_limit = body.get("max_completion_tokens", body.get("max_tokens"))
    return {
        "model": body.get("model"),
        "stream": body.get("stream"),
        "store": body.get("store"),
        "token_limit": token_limit,
        "tool_choice": body.get("tool_choice"),
        "messages_count": len(messages),
        "tools_count": len(tools),
        "response_model": response_payload.get("model") if isinstance(response_payload, dict) else None,
        "finish_reason": _finish_reason(response_payload),
        "usage": response_payload.get("usage") if isinstance(response_payload, dict) else None,
    }


def _last_user(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message["role"] == "user":
            return str(message["content"])
    return ""


def _assistant_response(response_payload: Any) -> str:
    if not isinstance(response_payload, dict):
        return ""
    choices = response_payload.get("choices")
    if isinstance(choices, list) and choices:
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        if isinstance(message, dict):
            content = message.get("content")
            if isinstance(content, str):
                return content
    raw_text = response_payload.get("raw_text")
    return raw_text if isinstance(raw_text, str) else ""


def _finish_reason(response_payload: Any) -> str | None:
    if not isinstance(response_payload, dict):
        return None
    choices = response_payload.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        reason = choices[0].get("finish_reason")
        return str(reason) if reason is not None else None
    return None


def _side_detail(turn: dict[str, Path | None] | None, source: str) -> dict[str, Any] | None:
    if turn is None:
        return None
    request_payload = _load_json(turn["request_path"])
    response_payload = _load_response(turn["response_path"])
    messages = _messages_from_request(request_payload)
    tools = _tools_from_request(request_payload)
    params = _params_from_request(request_payload, response_payload)
    return {
        "source": source,
        "request_path": str(turn["request_path"]) if turn.get("request_path") else None,
        "response_path": str(turn["response_path"]) if turn.get("response_path") else None,
        "messages": messages,
        "tools": tools,
        "params": params,
        "qa": {
            "user": _last_user(messages),
            "assistant": _assistant_response(response_payload),
        },
        "raw": {
            "request": request_payload,
            "response": response_payload,
        },
    }


def _side_dirs(compare_root: Path, session_name: str) -> tuple[Path, Path]:
    return (
        compare_root / NATIVE_SOURCE / session_name,
        compare_root / LOSSLESS_SOURCE / session_name,
    )


def list_sessions(compare_root: Path) -> list[dict[str, Any]]:
    native_root = compare_root / NATIVE_SOURCE
    lossless_root = compare_root / LOSSLESS_SOURCE
    session_names = {
        path.name for path in native_root.iterdir() if path.is_dir()
    } if native_root.exists() else set()
    if lossless_root.exists():
        session_names.update(path.name for path in lossless_root.iterdir() if path.is_dir())

    sessions: list[dict[str, Any]] = []
    for name in sorted(session_names):
        native_dir, lossless_dir = _side_dirs(compare_root, name)
        native_turns = set(_turn_paths(native_dir))
        lossless_turns = set(_turn_paths(lossless_dir))
        paired = native_turns & lossless_turns
        sessions.append(
            {
                "name": name,
                "native_turn_count": len(native_turns),
                "lossless_turn_count": len(lossless_turns),
                "paired_turn_count": len(paired),
                "missing_native_turns": sorted(lossless_turns - native_turns),
                "missing_lossless_turns": sorted(native_turns - lossless_turns),
            }
        )
    return sessions


def get_session(compare_root: Path, session_name: str) -> dict[str, Any]:
    native_dir, lossless_dir = _side_dirs(compare_root, session_name)
    native_turns = _turn_paths(native_dir)
    lossless_turns = _turn_paths(lossless_dir)
    turn_ids = sorted(set(native_turns) | set(lossless_turns))
    summaries = [
        _turn_summary(turn_id, native_turns.get(turn_id), lossless_turns.get(turn_id))
        for turn_id in turn_ids
    ]
    return {
        "session": next(
            (item for item in list_sessions(compare_root) if item["name"] == session_name),
            {
                "name": session_name,
                "native_turn_count": 0,
                "lossless_turn_count": 0,
                "paired_turn_count": 0,
                "missing_native_turns": [],
                "missing_lossless_turns": [],
            },
        ),
        "turns": summaries,
    }


def _turn_summary(
    turn_id: str,
    native_turn: dict[str, Path | None] | None,
    lossless_turn: dict[str, Path | None] | None,
) -> dict[str, Any]:
    native = _side_detail(native_turn, NATIVE_SOURCE) if native_turn else None
    lossless = _side_detail(lossless_turn, LOSSLESS_SOURCE) if lossless_turn else None
    detail = _compare_details(native, lossless)
    preferred = native or lossless
    alt = lossless or native
    last_user = (preferred or {}).get("qa", {}).get("user", "")
    assistant = (alt or {}).get("qa", {}).get("assistant", "")
    return {
        "turn_id": turn_id,
        "paired": native is not None and lossless is not None,
        "native": _compact_side(native),
        "lossless": _compact_side(lossless),
        "last_user_preview": _preview(last_user),
        "assistant_preview": _preview(assistant),
        "message_diff_count": len(detail["message_diffs"]),
        "tool_diff_count": len(detail["tool_diffs"]),
        "param_diff_count": len(detail["param_diffs"]),
    }


def _compact_side(detail: dict[str, Any] | None) -> dict[str, Any] | None:
    if detail is None:
        return None
    params = detail["params"]
    return {
        "source": detail["source"],
        "model": params.get("model"),
        "message_count": params.get("messages_count"),
        "tools_count": params.get("tools_count"),
        "finish_reason": params.get("finish_reason"),
    }


def get_turn_compare(compare_root: Path, session_name: str, turn_id: str) -> dict[str, Any]:
    native_dir, lossless_dir = _side_dirs(compare_root, session_name)
    native_turn = _turn_paths(native_dir).get(turn_id)
    lossless_turn = _turn_paths(lossless_dir).get(turn_id)
    native = _side_detail(native_turn, NATIVE_SOURCE) if native_turn else None
    lossless = _side_detail(lossless_turn, LOSSLESS_SOURCE) if lossless_turn else None
    compare = _compare_details(native, lossless)
    summary = _diff_summary(native, lossless, compare)
    return {
        "session": session_name,
        "turn_id": turn_id,
        "native_detail": native,
        "lossless_detail": lossless,
        "qa": {
            "native": (native or {}).get("qa"),
            "lossless": (lossless or {}).get("qa"),
        },
        "diff_summary": summary,
        "message_rows": _message_rows(
            (native or {}).get("messages", []),
            (lossless or {}).get("messages", []),
        ),
        "message_diffs": compare["message_diffs"],
        "tool_diffs": compare["tool_diffs"],
        "param_diffs": compare["param_diffs"],
        "raw": {
            "native": (native or {}).get("raw"),
            "lossless": (lossless or {}).get("raw"),
        },
    }


def _diff_summary(
    native: dict[str, Any] | None,
    lossless: dict[str, Any] | None,
    compare: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    message_counts = _kind_counts(compare["message_diffs"])
    tool_counts = _kind_counts(compare["tool_diffs"])
    native_params = (native or {}).get("params", {})
    lossless_params = (lossless or {}).get("params", {})
    metric_keys = [
        "model",
        "stream",
        "token_limit",
        "messages_count",
        "tools_count",
        "finish_reason",
        "usage",
    ]
    return {
        "messages": {
            **message_counts,
            "native_count": len((native or {}).get("messages", [])),
            "lossless_count": len((lossless or {}).get("messages", [])),
        },
        "tools": {
            **tool_counts,
            "native_count": len((native or {}).get("tools", [])),
            "lossless_count": len((lossless or {}).get("tools", [])),
        },
        "params": {
            "replace": len(compare["param_diffs"]),
            "total": len(compare["param_diffs"]),
        },
        "key_metrics": [
            {
                "key": key,
                "native": native_params.get(key),
                "lossless": lossless_params.get(key),
                "changed": _canonical(native_params.get(key))
                != _canonical(lossless_params.get(key)),
            }
            for key in metric_keys
        ],
    }


def _kind_counts(diffs: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"insert": 0, "delete": 0, "replace": 0, "total": len(diffs)}
    for diff in diffs:
        kind = diff.get("kind")
        if kind in counts:
            counts[kind] += 1
    return counts


def _compare_details(
    native: dict[str, Any] | None, lossless: dict[str, Any] | None
) -> dict[str, list[dict[str, Any]]]:
    if native is None or lossless is None:
        return {"message_diffs": [], "tool_diffs": [], "param_diffs": []}
    return {
        "message_diffs": _message_diffs(native["messages"], lossless["messages"]),
        "tool_diffs": _tool_diffs(native["tools"], lossless["tools"]),
        "param_diffs": _param_diffs(native["params"], lossless["params"]),
    }


def _message_diffs(
    native_messages: list[dict[str, Any]], lossless_messages: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    diffs = []
    for diff in align_messages(
        _message_summaries(native_messages), _message_summaries(lossless_messages)
    ):
        item: dict[str, Any] = {"kind": diff.kind}
        if diff.native is not None:
            item["native"] = _message_summary_dict(diff.native)
        if diff.lossless is not None:
            item["lossless"] = _message_summary_dict(diff.lossless)
        if diff.native is not None and diff.lossless is not None:
            item["text_diff"] = _inline_text_diff(diff.native.text, diff.lossless.text)
        diffs.append(item)
    return diffs


def _message_rows(
    native_messages: list[dict[str, Any]], lossless_messages: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    native_summaries = _message_summaries(native_messages)
    lossless_summaries = _message_summaries(lossless_messages)
    matcher = difflib.SequenceMatcher(
        a=[_message_signature(message) for message in native_summaries],
        b=[_message_signature(message) for message in lossless_summaries],
        autojunk=False,
    )
    rows: list[dict[str, Any]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for native_message, lossless_message in zip(
                native_summaries[i1:i2], lossless_summaries[j1:j2]
            ):
                rows.append(
                    _message_row("equal", native_message, lossless_message)
                )
        elif tag == "delete":
            for native_message in native_summaries[i1:i2]:
                rows.append(_message_row("delete", native_message, None))
        elif tag == "insert":
            for lossless_message in lossless_summaries[j1:j2]:
                rows.append(_message_row("insert", None, lossless_message))
        elif tag == "replace":
            native_slice = native_summaries[i1:i2]
            lossless_slice = lossless_summaries[j1:j2]
            overlap = min(len(native_slice), len(lossless_slice))
            for index in range(overlap):
                rows.append(
                    _message_row(
                        "replace", native_slice[index], lossless_slice[index]
                    )
                )
            for native_message in native_slice[overlap:]:
                rows.append(_message_row("delete", native_message, None))
            for lossless_message in lossless_slice[overlap:]:
                rows.append(_message_row("insert", None, lossless_message))
    return rows


def _message_row(
    kind: str,
    native: MessageSummary | None,
    lossless: MessageSummary | None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "kind": kind,
        "role": (native or lossless).role if (native or lossless) else "unknown",
    }
    if native is not None:
        row["native"] = _message_summary_dict(native)
    if lossless is not None:
        row["lossless"] = _message_summary_dict(lossless)
    if native is not None and lossless is not None and kind != "equal":
        row["text_diff"] = _inline_text_diff(native.text, lossless.text)
    return row


def _message_signature(message: MessageSummary) -> str:
    prefix = _preview(message.text, 80)
    length_bucket = message.length // 20
    return f"{message.role}|{length_bucket}|{prefix}"


def _message_summary_dict(message: MessageSummary) -> dict[str, Any]:
    return {
        "index": message.index,
        "role": message.role,
        "length": message.length,
        "preview": message.preview,
        "content": message.text,
    }


def _inline_text_diff(left: str, right: str) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for line in difflib.ndiff(left.splitlines() or [left], right.splitlines() or [right]):
        if line.startswith("- "):
            result.append({"kind": "removed", "text": line[2:]})
        elif line.startswith("+ "):
            result.append({"kind": "added", "text": line[2:]})
    return result[:40]


def _tool_name(tool: Any, index: int) -> str:
    if not isinstance(tool, dict):
        return f"tool-{index:03d}"
    function = tool.get("function")
    if isinstance(function, dict) and function.get("name"):
        return str(function["name"])
    if tool.get("name"):
        return str(tool["name"])
    return f"{tool.get('type', 'tool')}-{index:03d}"


def _tool_diffs(native_tools: list[Any], lossless_tools: list[Any]) -> list[dict[str, Any]]:
    native_by_name = {_tool_name(tool, index): tool for index, tool in enumerate(native_tools)}
    lossless_by_name = {
        _tool_name(tool, index): tool for index, tool in enumerate(lossless_tools)
    }
    diffs: list[dict[str, Any]] = []
    for name in sorted(set(native_by_name) | set(lossless_by_name)):
        native_tool = native_by_name.get(name)
        lossless_tool = lossless_by_name.get(name)
        if native_tool is None:
            diffs.append({"kind": "insert", "name": name, "lossless": lossless_tool})
        elif lossless_tool is None:
            diffs.append({"kind": "delete", "name": name, "native": native_tool})
        elif _canonical(native_tool) != _canonical(lossless_tool):
            diffs.append(
                {
                    "kind": "replace",
                    "name": name,
                    "native": native_tool,
                    "lossless": lossless_tool,
                }
            )
    return diffs


def _param_diffs(native_params: dict[str, Any], lossless_params: dict[str, Any]) -> list[dict[str, Any]]:
    diffs: list[dict[str, Any]] = []
    for key in sorted(set(native_params) | set(lossless_params)):
        native_value = native_params.get(key)
        lossless_value = lossless_params.get(key)
        if _canonical(native_value) != _canonical(lossless_value):
            diffs.append({"key": key, "native": native_value, "lossless": lossless_value})
    return diffs


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
