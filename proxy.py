import json
import os
import uuid
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit

import aiofiles
import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse

# --- Configuration ---
CONFIG_FILE = "config.json"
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


config = load_config()
LISTEN_PORT = config.get("LISTEN_PORT", 8080)
TARGET_BASE_URL = config.get("TARGET_BASE_URL", "https://api.openai.com")
LOG_DIR = config.get("LOG_DIR", "./payload_logs")

# --- App init ---
app = FastAPI()
os.makedirs(LOG_DIR, exist_ok=True)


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
    async with aiofiles.open(req_log_path, mode="w", encoding="utf-8") as f:
        await f.write(
            json.dumps(
                {
                    "method": request.method,
                    "path": path,
                    "query_params": dict(request.query_params),
                    "headers": redact_headers(dict(request.headers)),
                    "body": body_json,
                },
                ensure_ascii=False,
                indent=2,
            )
        )

    print(f"[Req] {trace_id} -> {request.method} /{path} (Saved to {req_log_path})")

    target_url = build_target_url(TARGET_BASE_URL, path, request.url.query)
    outbound_headers = filter_outbound_headers(dict(request.headers))
    res_log_path = os.path.join(LOG_DIR, f"{trace_id}_response.txt")

    async with aiofiles.open(res_log_path, mode="w", encoding="utf-8") as f:
        await f.write(f"--- Response Stream for {trace_id} ---\n")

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
        try:
            async for chunk in upstream_response.aiter_bytes():
                if chunk:
                    async with aiofiles.open(res_log_path, mode="a", encoding="utf-8") as f:
                        await f.write(chunk.decode("utf-8", errors="ignore"))
                    yield chunk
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
