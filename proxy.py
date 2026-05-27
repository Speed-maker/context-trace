import json
import os
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import aiofiles
import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse

from compare_tools.viewer_data import get_session, get_turn_compare, list_sessions

# --- Configuration ---
CONFIG_FILE = "config.json"
COMPARE_ROOT = Path("context-compare")
VIEWER_HTML = Path(__file__).parent / "static" / "viewer.html"
HOP_BY_HOP_HEADERS = {
    "host",
    "content-length",
    "connection",
    "accept-encoding",
    "transfer-encoding",
    "proxy-connection",
    "content-encoding",
}


def load_config():
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "LISTEN_PORT": 8080,
        "TARGET_BASE_URL": "https://api.openai.com",
        "LOG_DIR": "./payload_logs",
    }


def build_target_url(base_url: str, path: str, query: str) -> str:
    parts = urlsplit(base_url.rstrip("/"))
    base_path = parts.path.rstrip("/")
    req_path = f"/{path.lstrip('/')}" if path else ""

    # Avoid duplicated prefixes such as "/v1" + "/v1/chat/completions".
    if base_path and req_path.startswith(f"{base_path}/"):
        final_path = req_path
    elif base_path == req_path:
        final_path = req_path
    else:
        final_path = f"{base_path}{req_path}" or "/"

    return urlunsplit((parts.scheme, parts.netloc, final_path, query, ""))


def redact_headers(headers: dict) -> dict:
    sanitized = {}
    for key, value in headers.items():
        sanitized[key] = "[REDACTED]" if key.lower() == "authorization" else value
    return sanitized


def filter_outbound_headers(headers: dict) -> dict:
    return {k: v for k, v in headers.items() if k.lower() not in HOP_BY_HOP_HEADERS}


def filter_response_headers(headers: httpx.Headers) -> dict:
    return {k: v for k, v in headers.items() if k.lower() not in HOP_BY_HOP_HEADERS}


def parse_sse_events(text: str) -> list[dict]:
    events: list[dict] = []
    data_lines: list[str] = []

    def flush_event() -> None:
        if not data_lines:
            return
        payload = "\n".join(data_lines).strip()
        data_lines.clear()
        if not payload or payload == "[DONE]":
            return
        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            events.append({"raw": payload})
            return
        if isinstance(event, dict):
            events.append(event)

    for line in text.splitlines():
        if not line:
            flush_event()
            continue
        if line.startswith("data:"):
            data_lines.append(line.removeprefix("data:").lstrip())

    flush_event()
    return events


def _merge_tool_call(tool_calls: list[dict], delta_tool_call: dict) -> None:
    index = int(delta_tool_call.get("index", len(tool_calls)))
    while len(tool_calls) <= index:
        tool_calls.append({"index": len(tool_calls)})

    target = tool_calls[index]
    for key in ("id", "type"):
        value = delta_tool_call.get(key)
        if value is not None:
            target[key] = value

    function_delta = delta_tool_call.get("function")
    if isinstance(function_delta, dict):
        function = target.setdefault("function", {})
        name = function_delta.get("name")
        if name is not None:
            function["name"] = name
        arguments = function_delta.get("arguments")
        if arguments is not None:
            function["arguments"] = function.get("arguments", "") + str(arguments)


def aggregate_chat_completion_chunks(events: list[dict]) -> dict:
    result: dict = {
        "id": None,
        "object": "chat.completion",
        "created": None,
        "model": None,
        "choices": [],
    }
    choices_by_index: dict[int, dict] = {}

    for event in events:
        for key in ("id", "created", "model", "system_fingerprint", "usage"):
            if key in event and event[key] is not None:
                result[key] = event[key]

        object_name = event.get("object")
        if isinstance(object_name, str):
            result["object"] = object_name.replace(".chunk", "")

        for choice in event.get("choices") or []:
            index = int(choice.get("index", 0))
            aggregate_choice = choices_by_index.setdefault(
                index,
                {
                    "index": index,
                    "message": {"role": "assistant", "content": ""},
                    "finish_reason": None,
                },
            )
            delta = choice.get("delta") or {}
            message = aggregate_choice["message"]

            role = delta.get("role")
            if role:
                message["role"] = role

            content = delta.get("content")
            if content:
                message["content"] += content

            reasoning_content = delta.get("reasoning_content")
            if reasoning_content:
                message["reasoning_content"] = (
                    message.get("reasoning_content", "") + reasoning_content
                )

            for tool_call in delta.get("tool_calls") or []:
                tool_calls = message.setdefault("tool_calls", [])
                _merge_tool_call(tool_calls, tool_call)

            if "logprobs" in choice:
                aggregate_choice["logprobs"] = choice["logprobs"]
            if choice.get("finish_reason") is not None:
                aggregate_choice["finish_reason"] = choice["finish_reason"]

    result["choices"] = [choices_by_index[index] for index in sorted(choices_by_index)]
    return {key: value for key, value in result.items() if value is not None}


def format_response_log(raw_bytes: bytes, content_type: str | None) -> str:
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        return json.dumps(
            {
                "error": "Failed to decode response body as UTF-8",
                "raw_body_len": len(raw_bytes),
                "decode_error": str(exc),
            },
            ensure_ascii=False,
            indent=2,
        )

    is_sse = "text/event-stream" in (content_type or "").lower() or any(
        line.startswith("data:") for line in text.splitlines()
    )
    if is_sse:
        events = parse_sse_events(text)
        return json.dumps(
            aggregate_chat_completion_chunks(events),
            ensure_ascii=False,
            indent=2,
        )

    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _response_log_as_json_value(raw_bytes: bytes, content_type: str | None):
    log_text = format_response_log(raw_bytes, content_type)
    try:
        return json.loads(log_text)
    except json.JSONDecodeError:
        return log_text


def _finish_reason(response_payload) -> str | None:
    if not isinstance(response_payload, dict):
        return None
    choices = response_payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first_choice = choices[0]
    if not isinstance(first_choice, dict):
        return None
    finish_reason = first_choice.get("finish_reason")
    return str(finish_reason) if finish_reason is not None else None


def should_persist_capture(response_payload) -> bool:
    return _finish_reason(response_payload) != "tool_calls"


config = load_config()
LISTEN_PORT = config.get("LISTEN_PORT", 8080)
TARGET_BASE_URL = config.get("TARGET_BASE_URL", "https://api.openai.com")
LOG_DIR = config.get("LOG_DIR", "./payload_logs")

# --- App init ---
app = FastAPI()
os.makedirs(LOG_DIR, exist_ok=True)


def _validate_viewer_name(value: str, label: str) -> str:
    if not value or "/" in value or "\\" in value or ".." in value:
        raise HTTPException(status_code=400, detail=f"Invalid {label}: {value}")
    return value


@app.get("/viewer", response_class=HTMLResponse)
async def viewer_page():
    if not VIEWER_HTML.exists():
        raise HTTPException(status_code=404, detail="viewer.html not found")
    return HTMLResponse(VIEWER_HTML.read_text(encoding="utf-8"))


@app.get("/viewer/api/sessions")
async def viewer_sessions():
    return {"sessions": list_sessions(COMPARE_ROOT)}


@app.get("/viewer/api/sessions/{session_name}")
async def viewer_session(session_name: str):
    session_name = _validate_viewer_name(session_name, "session")
    return get_session(COMPARE_ROOT, session_name)


@app.get("/viewer/api/sessions/{session_name}/turns/{turn_id}")
async def viewer_turn(session_name: str, turn_id: str):
    session_name = _validate_viewer_name(session_name, "session")
    turn_id = _validate_viewer_name(turn_id, "turn")
    return get_turn_compare(COMPARE_ROOT, session_name, turn_id)


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"])
async def proxy_request(path: str, request: Request):
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    trace_id = f"{timestamp}_{str(uuid.uuid4())[:8]}"

    body = await request.body()
    try:
        body_json = json.loads(body) if body else None
    except Exception:
        body_json = {
            "error": "Failed to parse body as JSON",
            "raw_body_len": len(body),
        }

    req_log_path = os.path.join(LOG_DIR, f"{trace_id}_request.json")
    req_log_payload = {
        "method": request.method,
        "path": path,
        "query_params": dict(request.query_params),
        "headers": redact_headers(dict(request.headers)),
        "body": body_json,
    }

    print(f"[Req] {trace_id} -> {request.method} /{path}")

    target_url = build_target_url(TARGET_BASE_URL, path, request.url.query)
    outbound_headers = filter_outbound_headers(dict(request.headers))
    res_log_path = os.path.join(LOG_DIR, f"{trace_id}_response.txt")

    client = httpx.AsyncClient(timeout=120.0, trust_env=False)
    try:
        upstream_request = client.build_request(
            method=request.method,
            url=target_url,
            headers=outbound_headers,
            content=body,
        )
        upstream_response = await client.send(upstream_request, stream=True)
    except Exception as exc:
        await client.aclose()
        print(f"[Exception] {trace_id}: {exc}")
        async with aiofiles.open(res_log_path, mode="a", encoding="utf-8") as f:
            await f.write(f"\n[PROXY EXCEPTION]: {exc}\n")
        raise HTTPException(status_code=502, detail=f"Proxy Error: {exc}") from exc

    if upstream_response.status_code >= 400:
        print(f"[Err] {trace_id} Target returned {upstream_response.status_code}")

    async def response_stream():
        response_body = bytearray()
        try:
            async for chunk in upstream_response.aiter_bytes():
                if chunk:
                    response_body.extend(chunk)
                    yield chunk
        except Exception as exc:
            log_text = json.dumps(
                {
                    "error": f"Response stream interrupted: {exc}",
                    "partial_response": _response_log_as_json_value(
                        bytes(response_body),
                        upstream_response.headers.get("content-type"),
                    )
                    if response_body
                    else None,
                },
                ensure_ascii=False,
                indent=2,
            )
            async with aiofiles.open(res_log_path, mode="w", encoding="utf-8") as f:
                await f.write(log_text)
            raise
        else:
            log_text = format_response_log(
                bytes(response_body),
                upstream_response.headers.get("content-type"),
            )
            response_payload = _response_log_as_json_value(
                bytes(response_body),
                upstream_response.headers.get("content-type"),
            )
            if should_persist_capture(response_payload):
                async with aiofiles.open(req_log_path, mode="w", encoding="utf-8") as f:
                    await f.write(
                        json.dumps(
                            req_log_payload,
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                async with aiofiles.open(res_log_path, mode="w", encoding="utf-8") as f:
                    await f.write(log_text)
                print(f"[Saved] {trace_id} -> {req_log_path}, {res_log_path}")
            else:
                print(f"[Skip] {trace_id} tool_calls intermediate response not persisted")
        finally:
            await upstream_response.aclose()
            await client.aclose()

    return StreamingResponse(
        response_stream(),
        status_code=upstream_response.status_code,
        headers=filter_response_headers(upstream_response.headers),
    )


if __name__ == "__main__":
    print("Starting Context-Proxy...")
    print(f"Listening on: http://127.0.0.1:{LISTEN_PORT}")
    print(f"Target API:   {TARGET_BASE_URL}")
    print(f"Log Dir:      {os.path.abspath(LOG_DIR)}")
    print("--------------------------------------------------")
    uvicorn.run("proxy:app", host="127.0.0.1", port=LISTEN_PORT, reload=True)
