from __future__ import annotations

import difflib
import json
import re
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
        return _format_json_string(content)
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


def _format_json_string(value: str) -> str:
    stripped = value.strip()
    if not stripped or stripped[0] not in "[{":
        return value
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return value
    if isinstance(payload, (dict, list)):
        return json.dumps(payload, ensure_ascii=False, indent=2)
    return value


def _message_display_text(message: dict[str, Any]) -> str:
    """Render the complete model message without hiding non-content fields."""
    text = _as_text(message.get("content"))
    extra = {key: value for key, value in message.items() if key not in {"role", "content"}}
    if not extra:
        return text
    extra_text = json.dumps(extra, ensure_ascii=False, indent=2)
    if text:
        return f"{text}\n\n{extra_text}"
    return extra_text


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
        text = _message_display_text(message)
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


def _question_key(text: str) -> str:
    return " ".join(_user_question_text(text).split()).casefold()


def _user_question_text(text: str) -> str:
    value = text.strip()
    value = re.sub(
        r"^Sender \(untrusted metadata\):\s*```json\s*.*?\s*```\s*",
        "",
        value,
        flags=re.DOTALL,
    ).strip()
    value = re.sub(r"^\[[^\]]+\]\s*", "", value).strip()
    return value or text.strip()


def _turn_question(detail: dict[str, Any] | None, turn_id: str) -> tuple[str, str]:
    question = ((detail or {}).get("qa") or {}).get("user") or ""
    key = _question_key(str(question))
    if key:
        return key, str(question)
    return f"__turn__:{turn_id}", ""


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
    native_details = _side_details_by_turn(native_turns, NATIVE_SOURCE)
    lossless_details = _side_details_by_turn(lossless_turns, LOSSLESS_SOURCE)
    aligned_groups = _align_question_groups(native_details, lossless_details)
    summaries = [
        _aligned_turn_summary(index, native_group, lossless_group)
        for index, (native_group, lossless_group) in enumerate(aligned_groups, start=1)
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


def _final_question_summaries(
    native_turn_id: str | None,
    native: dict[str, Any] | None,
    lossless_turn_id: str | None,
    lossless: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    rows = _question_rows(
        (native or {}).get("messages", []),
        (lossless or {}).get("messages", []),
    )
    summaries: list[dict[str, Any]] = []
    for index, row in enumerate(rows, start=1):
        summaries.append(
            {
                "turn_id": f"question-{index:03d}",
                "alignment": "user-question",
                "paired": row["kind"] == "equal",
                "native_turn_ids": [native_turn_id] if native_turn_id else [],
                "lossless_turn_ids": [lossless_turn_id] if lossless_turn_id else [],
                "native_turn_id": native_turn_id,
                "lossless_turn_id": lossless_turn_id,
                "native": _compact_side(native),
                "lossless": _compact_side(lossless),
                "last_user_preview": _preview(str(row.get("question") or "")),
                "assistant_preview": "",
                "message_diff_count": 0 if row["kind"] == "equal" else 1,
                "tool_diff_count": 0,
                "param_diff_count": 0,
            }
        )
    return summaries


def _final_side_detail(
    turns: dict[str, dict[str, Path | None]],
    source: str,
) -> tuple[str | None, dict[str, Any] | None]:
    fallback: tuple[str | None, dict[str, Any] | None] = (None, None)
    candidate: tuple[str | None, dict[str, Any] | None] = (None, None)
    for turn_id, turn in sorted(turns.items()):
        detail = _side_detail(turn, source)
        fallback = (turn_id, detail)
        if detail and detail.get("response_path") and detail["params"].get("finish_reason") != "tool_calls":
            candidate = (turn_id, detail)
    return candidate if candidate[1] is not None else fallback


def _final_context_summary(
    native_turn_id: str | None,
    native: dict[str, Any] | None,
    lossless_turn_id: str | None,
    lossless: dict[str, Any] | None,
) -> dict[str, Any]:
    detail = _compare_details(native, lossless)
    preferred = native or lossless or {}
    alt = lossless or native or {}
    return {
        "turn_id": "final-context",
        "alignment": "final-context",
        "paired": native is not None and lossless is not None,
        "native_turn_ids": [native_turn_id] if native_turn_id else [],
        "lossless_turn_ids": [lossless_turn_id] if lossless_turn_id else [],
        "native_turn_id": native_turn_id,
        "lossless_turn_id": lossless_turn_id,
        "native": _compact_side(native),
        "lossless": _compact_side(lossless),
        "last_user_preview": _preview(((preferred.get("qa") or {}).get("user") or "")),
        "assistant_preview": _preview(str((alt.get("qa") or {}).get("assistant") or "")),
        "message_diff_count": len(detail["message_diffs"]),
        "tool_diff_count": len(detail["tool_diffs"]),
        "param_diff_count": len(detail["param_diffs"]),
    }


def _side_details_by_turn(
    turns: dict[str, dict[str, Path | None]],
    source: str,
) -> dict[str, dict[str, Any]]:
    return {
        turn_id: _side_detail(turn, source)
        for turn_id, turn in sorted(turns.items())
        if turn is not None
    }


def _question_groups(
    details_by_turn: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    for turn_id, detail in sorted(details_by_turn.items()):
        key, question = _turn_question(detail, turn_id)
        if groups and groups[-1]["key"] == key:
            groups[-1]["turn_ids"].append(turn_id)
            groups[-1]["details"].append(detail)
            if question:
                groups[-1]["question"] = question
            continue
        groups.append(
            {
                "key": key,
                "question": question,
                "turn_ids": [turn_id],
                "details": [detail],
            }
        )
    return groups


def _align_question_groups(
    native_details: dict[str, dict[str, Any]],
    lossless_details: dict[str, dict[str, Any]],
) -> list[tuple[dict[str, Any] | None, dict[str, Any] | None]]:
    native_groups = _question_groups(native_details)
    lossless_groups = _question_groups(lossless_details)
    matcher = difflib.SequenceMatcher(
        a=[group["key"] for group in native_groups],
        b=[group["key"] for group in lossless_groups],
        autojunk=False,
    )
    aligned: list[tuple[dict[str, Any] | None, dict[str, Any] | None]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for native_group, lossless_group in zip(
                native_groups[i1:i2], lossless_groups[j1:j2]
            ):
                aligned.append((native_group, lossless_group))
        elif tag == "delete":
            for native_group in native_groups[i1:i2]:
                aligned.append((native_group, None))
        elif tag == "insert":
            for lossless_group in lossless_groups[j1:j2]:
                aligned.append((None, lossless_group))
        elif tag == "replace":
            native_slice = native_groups[i1:i2]
            lossless_slice = lossless_groups[j1:j2]
            overlap = min(len(native_slice), len(lossless_slice))
            for index in range(overlap):
                aligned.append((native_slice[index], lossless_slice[index]))
            for native_group in native_slice[overlap:]:
                aligned.append((native_group, None))
            for lossless_group in lossless_slice[overlap:]:
                aligned.append((None, lossless_group))
    return aligned


def _group_last_detail(group: dict[str, Any] | None) -> dict[str, Any] | None:
    if not group:
        return None
    details = group.get("details") or []
    return details[-1] if details else None


def _group_question(group: dict[str, Any] | None) -> str:
    return str((group or {}).get("question") or "")


def _aligned_turn_summary(
    index: int,
    native_group: dict[str, Any] | None,
    lossless_group: dict[str, Any] | None,
) -> dict[str, Any]:
    native = _group_last_detail(native_group)
    lossless = _group_last_detail(lossless_group)
    detail = _compare_details(native, lossless)
    preferred_question = _user_question_text(
        _group_question(native_group) or _group_question(lossless_group)
    )
    assistant = ((lossless or native or {}).get("qa") or {}).get("assistant", "")
    native_turn_ids = list((native_group or {}).get("turn_ids") or [])
    lossless_turn_ids = list((lossless_group or {}).get("turn_ids") or [])
    return {
        "turn_id": f"question-{index:03d}",
        "alignment": "user-question",
        "paired": native is not None and lossless is not None,
        "native_turn_ids": native_turn_ids,
        "lossless_turn_ids": lossless_turn_ids,
        "native_turn_id": native_turn_ids[-1] if native_turn_ids else None,
        "lossless_turn_id": lossless_turn_ids[-1] if lossless_turn_ids else None,
        "native": _compact_side(native),
        "lossless": _compact_side(lossless),
        "last_user_preview": _preview(preferred_question),
        "assistant_preview": _preview(str(assistant)),
        "message_diff_count": len(detail["message_diffs"]),
        "tool_diff_count": len(detail["tool_diffs"]),
        "param_diff_count": len(detail["param_diffs"]),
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
    native_turns = _turn_paths(native_dir)
    lossless_turns = _turn_paths(lossless_dir)
    if turn_id == "final-context":
        native_final_turn_id, native = _final_side_detail(native_turns, NATIVE_SOURCE)
        lossless_final_turn_id, lossless = _final_side_detail(
            lossless_turns, LOSSLESS_SOURCE
        )
        native_turn_ids = [native_final_turn_id] if native_final_turn_id else []
        lossless_turn_ids = [lossless_final_turn_id] if lossless_final_turn_id else []
        alignment = "final-context"
        return _turn_compare_payload(
            session_name,
            turn_id,
            alignment,
            native_turn_ids,
            lossless_turn_ids,
            native,
            lossless,
        )

    native_turn = native_turns.get(turn_id)
    lossless_turn = lossless_turns.get(turn_id)
    native_turn_ids: list[str] = [turn_id] if native_turn else []
    lossless_turn_ids: list[str] = [turn_id] if lossless_turn else []
    if native_turn is not None or lossless_turn is not None:
        native = _side_detail(native_turn, NATIVE_SOURCE) if native_turn else None
        lossless = _side_detail(lossless_turn, LOSSLESS_SOURCE) if lossless_turn else None
        alignment = "turn"
    else:
        native_details = _side_details_by_turn(native_turns, NATIVE_SOURCE)
        lossless_details = _side_details_by_turn(lossless_turns, LOSSLESS_SOURCE)
        native_group, lossless_group = _resolve_aligned_question_group(
            turn_id, native_details, lossless_details
        )
        native = _group_last_detail(native_group)
        lossless = _group_last_detail(lossless_group)
        native_turn_ids = list((native_group or {}).get("turn_ids") or [])
        lossless_turn_ids = list((lossless_group or {}).get("turn_ids") or [])
        alignment = "user-question"
    return _turn_compare_payload(
        session_name,
        turn_id,
        alignment,
        native_turn_ids,
        lossless_turn_ids,
        native,
        lossless,
    )


def _final_question_compare_payload(
    session_name: str,
    turn_id: str,
    native_turn_id: str | None,
    native: dict[str, Any] | None,
    lossless_turn_id: str | None,
    lossless: dict[str, Any] | None,
) -> dict[str, Any] | None:
    try:
        index = int(turn_id.removeprefix("question-")) - 1
    except ValueError:
        return None
    rows = _question_rows(
        (native or {}).get("messages", []),
        (lossless or {}).get("messages", []),
    )
    if index < 0 or index >= len(rows):
        return None
    row = rows[index]
    native_detail = _detail_for_question_block(native, row.get("native_messages") or [])
    lossless_detail = _detail_for_question_block(lossless, row.get("lossless_messages") or [])
    payload = _turn_compare_payload(
        session_name,
        turn_id,
        "user-question",
        [native_turn_id] if native_turn_id else [],
        [lossless_turn_id] if lossless_turn_id else [],
        native_detail,
        lossless_detail,
    )
    payload["question_rows"] = [row]
    return payload


def _detail_for_question_block(
    detail: dict[str, Any] | None,
    messages: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if detail is None:
        return None
    narrowed = dict(detail)
    narrowed["messages"] = messages
    narrowed["params"] = dict(detail.get("params") or {})
    narrowed["params"]["messages_count"] = len(messages)
    narrowed["qa"] = {
        "user": _last_user(messages),
        "assistant": _last_assistant(messages),
    }
    return narrowed


def _last_assistant(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") == "assistant":
            return str(message.get("content") or "")
    return ""


def _turn_compare_payload(
    session_name: str,
    turn_id: str,
    alignment: str,
    native_turn_ids: list[str],
    lossless_turn_ids: list[str],
    native: dict[str, Any] | None,
    lossless: dict[str, Any] | None,
) -> dict[str, Any]:
    compare = _compare_details(native, lossless)
    summary = _diff_summary(native, lossless, compare)
    return {
        "session": session_name,
        "turn_id": turn_id,
        "alignment": alignment,
        "native_turn_ids": native_turn_ids,
        "lossless_turn_ids": lossless_turn_ids,
        "native_turn_id": native_turn_ids[-1] if native_turn_ids else None,
        "lossless_turn_id": lossless_turn_ids[-1] if lossless_turn_ids else None,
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
        "question_rows": _question_rows(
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


def _question_rows(
    native_messages: list[dict[str, Any]], lossless_messages: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    native_blocks = _message_question_blocks(_message_summaries(native_messages))
    lossless_blocks = _message_question_blocks(_message_summaries(lossless_messages))
    matcher = difflib.SequenceMatcher(
        a=[block["key"] for block in native_blocks],
        b=[block["key"] for block in lossless_blocks],
        autojunk=False,
    )
    rows: list[dict[str, Any]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for native_block, lossless_block in zip(
                native_blocks[i1:i2], lossless_blocks[j1:j2]
            ):
                rows.append(_question_row("equal", native_block, lossless_block))
        elif tag == "delete":
            for native_block in native_blocks[i1:i2]:
                rows.append(_question_row("delete", native_block, None))
        elif tag == "insert":
            for lossless_block in lossless_blocks[j1:j2]:
                rows.append(_question_row("insert", None, lossless_block))
        elif tag == "replace":
            for native_block in native_blocks[i1:i2]:
                rows.append(_question_row("delete", native_block, None))
            for lossless_block in lossless_blocks[j1:j2]:
                rows.append(_question_row("insert", None, lossless_block))
    return rows


def _question_row(
    kind: str,
    native_block: dict[str, Any] | None,
    lossless_block: dict[str, Any] | None,
) -> dict[str, Any]:
    native_messages = list((native_block or {}).get("messages") or [])
    lossless_messages = list((lossless_block or {}).get("messages") or [])
    native_user = _first_user_summary(native_messages)
    lossless_user = _first_user_summary(lossless_messages)
    question = (
        _user_question_text(native_user.text)
        if native_user is not None
        else _user_question_text(lossless_user.text)
        if lossless_user is not None
        else "System / prelude"
    )
    native_index = native_user.index if native_user is not None else None
    lossless_index = lossless_user.index if lossless_user is not None else None
    return {
        "row_id": f"question:{native_index if native_index is not None else '-'}:{lossless_index if lossless_index is not None else '-'}",
        "kind": kind,
        "question": question,
        "native_user_index": native_index,
        "lossless_user_index": lossless_index,
        "native_messages": [_message_summary_dict(message) for message in native_messages],
        "lossless_messages": [_message_summary_dict(message) for message in lossless_messages],
        "message_rows": _message_rows_for_matched_question_block(
            native_messages, lossless_messages
        ),
        "native_message_count": len(native_messages),
        "lossless_message_count": len(lossless_messages),
    }


def _first_user_summary(messages: list[MessageSummary]) -> MessageSummary | None:
    return next((message for message in messages if message.role == "user"), None)


def _resolve_aligned_question_group(
    alignment_id: str,
    native_details: dict[str, dict[str, Any]],
    lossless_details: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    groups = _align_question_groups(native_details, lossless_details)
    if alignment_id.startswith("question-"):
        try:
            index = int(alignment_id.removeprefix("question-")) - 1
        except ValueError:
            index = -1
        if 0 <= index < len(groups):
            return groups[index]

    for native_group, lossless_group in groups:
        native_ids = set((native_group or {}).get("turn_ids") or [])
        lossless_ids = set((lossless_group or {}).get("turn_ids") or [])
        if alignment_id in native_ids or alignment_id in lossless_ids:
            return native_group, lossless_group
    return None, None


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
    return _message_rows_by_user_question(native_summaries, lossless_summaries)


def _message_rows_by_user_question(
    native_messages: list[MessageSummary],
    lossless_messages: list[MessageSummary],
) -> list[dict[str, Any]]:
    native_blocks = _message_question_blocks(native_messages)
    lossless_blocks = _message_question_blocks(lossless_messages)
    matcher = difflib.SequenceMatcher(
        a=[block["key"] for block in native_blocks],
        b=[block["key"] for block in lossless_blocks],
        autojunk=False,
    )
    rows: list[dict[str, Any]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for native_block, lossless_block in zip(
                native_blocks[i1:i2], lossless_blocks[j1:j2]
            ):
                rows.extend(
                    _message_rows_for_matched_question_block(
                        native_block["messages"], lossless_block["messages"]
                    )
                )
        elif tag == "delete":
            for native_block in native_blocks[i1:i2]:
                rows.extend(
                    _message_row("delete", native_message, None)
                    for native_message in native_block["messages"]
                )
        elif tag == "insert":
            for lossless_block in lossless_blocks[j1:j2]:
                rows.extend(
                    _message_row("insert", None, lossless_message)
                    for lossless_message in lossless_block["messages"]
                )
        elif tag == "replace":
            for native_block in native_blocks[i1:i2]:
                rows.extend(
                    _message_row("delete", native_message, None)
                    for native_message in native_block["messages"]
                )
            for lossless_block in lossless_blocks[j1:j2]:
                rows.extend(
                    _message_row("insert", None, lossless_message)
                    for lossless_message in lossless_block["messages"]
                )
    return rows


def _message_question_blocks(messages: list[MessageSummary]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    prelude: dict[str, Any] | None = None

    for message in messages:
        if message.role == "user":
            key = f"user:{_question_key(message.text)}"
            if current is not None and current["key"] == key:
                continue
            current = {
                "key": key,
                "messages": [message],
            }
            blocks.append(current)
            continue

        if current is not None:
            current["messages"].append(message)
            continue

        if prelude is None:
            prelude = {"key": "__prelude__", "messages": []}
            blocks.append(prelude)
        prelude["messages"].append(message)

    return blocks


def _message_rows_for_matched_question_block(
    native_messages: list[MessageSummary],
    lossless_messages: list[MessageSummary],
) -> list[dict[str, Any]]:
    if not native_messages:
        return [_message_row("insert", None, message) for message in lossless_messages]
    if not lossless_messages:
        return [_message_row("delete", message, None) for message in native_messages]

    rows = [_message_row_for_same_question_anchor(native_messages[0], lossless_messages[0])]
    rows.extend(_message_replace_rows_by_role(native_messages[1:], lossless_messages[1:]))
    return rows


def _message_row_for_same_question_anchor(
    native_message: MessageSummary,
    lossless_message: MessageSummary,
) -> dict[str, Any]:
    if native_message.role == "user" and lossless_message.role == "user":
        kind = (
            "equal"
            if _question_key(native_message.text) == _question_key(lossless_message.text)
            else "replace"
        )
    else:
        kind = "equal" if _canonical(native_message.text) == _canonical(lossless_message.text) else "replace"
    return _message_row(kind, native_message, lossless_message)


def _message_replace_rows_by_role(
    native_messages: list[MessageSummary],
    lossless_messages: list[MessageSummary],
) -> list[dict[str, Any]]:
    matcher = difflib.SequenceMatcher(
        a=[message.role for message in native_messages],
        b=[message.role for message in lossless_messages],
        autojunk=False,
    )
    rows: list[dict[str, Any]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for native_message, lossless_message in zip(
                native_messages[i1:i2], lossless_messages[j1:j2]
            ):
                rows.append(_message_row("replace", native_message, lossless_message))
        elif tag == "delete":
            for native_message in native_messages[i1:i2]:
                rows.append(_message_row("delete", native_message, None))
        elif tag == "insert":
            for lossless_message in lossless_messages[j1:j2]:
                rows.append(_message_row("insert", None, lossless_message))
        elif tag == "replace":
            for native_message in native_messages[i1:i2]:
                rows.append(_message_row("delete", native_message, None))
            for lossless_message in lossless_messages[j1:j2]:
                rows.append(_message_row("insert", None, lossless_message))
    return rows


def _message_row(
    kind: str,
    native: MessageSummary | None,
    lossless: MessageSummary | None,
) -> dict[str, Any]:
    native_index = native.index if native is not None else None
    lossless_index = lossless.index if lossless is not None else None
    row: dict[str, Any] = {
        "row_id": f"{kind}:{native_index if native_index is not None else '-'}:{lossless_index if lossless_index is not None else '-'}",
        "kind": kind,
        "status": kind,
        "role": (native or lossless).role if (native or lossless) else "unknown",
        "native_index": native_index,
        "lossless_index": lossless_index,
        "native_length": native.length if native is not None else 0,
        "lossless_length": lossless.length if lossless is not None else 0,
        "preview": (lossless or native).preview if (native or lossless) else "",
    }
    if native is not None:
        row["native"] = _message_summary_dict(native)
    if lossless is not None:
        row["lossless"] = _message_summary_dict(lossless)
    row["text_diff"] = _inline_text_diff(
        native.text if native is not None else "",
        lossless.text if lossless is not None else "",
    )
    row["text_diff_pairs"] = _paired_text_diff(
        native.text if native is not None else "",
        lossless.text if lossless is not None else "",
    )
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
    left_lines = left.splitlines() if left else []
    right_lines = right.splitlines() if right else []
    if left and not left_lines:
        left_lines = [left]
    if right and not right_lines:
        right_lines = [right]
    for line in difflib.ndiff(left_lines, right_lines):
        if line.startswith("- "):
            result.append({"kind": "removed", "text": line[2:]})
        elif line.startswith("+ "):
            result.append({"kind": "added", "text": line[2:]})
        elif line.startswith("  "):
            result.append({"kind": "equal", "text": line[2:]})
    return result


def _text_lines(value: str) -> list[str]:
    lines = value.splitlines() if value else []
    if value and not lines:
        return [value]
    return lines


def _paired_text_diff(left: str, right: str) -> list[dict[str, Any]]:
    left_lines = _text_lines(left)
    right_lines = _text_lines(right)
    matcher = difflib.SequenceMatcher(a=left_lines, b=right_lines, autojunk=False)
    pairs: list[dict[str, Any]] = []

    def append_pair(
        native_text: str = "",
        lossless_text: str = "",
        native_kind: str = "blank",
        lossless_kind: str = "blank",
    ) -> None:
        pairs.append(
            {
                "native": {"kind": native_kind, "text": native_text},
                "lossless": {"kind": lossless_kind, "text": lossless_text},
            }
        )

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for native_line, lossless_line in zip(left_lines[i1:i2], right_lines[j1:j2]):
                append_pair(native_line, lossless_line, "equal", "equal")
        elif tag == "delete":
            for native_line in left_lines[i1:i2]:
                append_pair(native_line, "", "removed", "blank")
        elif tag == "insert":
            for lossless_line in right_lines[j1:j2]:
                append_pair("", lossless_line, "blank", "added")
        elif tag == "replace":
            native_slice = left_lines[i1:i2]
            lossless_slice = right_lines[j1:j2]
            overlap = min(len(native_slice), len(lossless_slice))
            for index in range(overlap):
                append_pair(native_slice[index], lossless_slice[index], "removed", "added")
            for native_line in native_slice[overlap:]:
                append_pair(native_line, "", "removed", "blank")
            for lossless_line in lossless_slice[overlap:]:
                append_pair("", lossless_line, "blank", "added")
    return pairs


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
