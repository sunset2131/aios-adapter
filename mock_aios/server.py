"""Isolated TLS test peer. Control state is private to one ephemeral process."""
import asyncio
import json
import os
import secrets

from fastapi import FastAPI, Request
from starlette.responses import JSONResponse, StreamingResponse

app = FastAPI(openapi_url=None, redirect_slashes=False)
MODES = {"normal", "hold", "conversation401", "chat401", "partial", "error", "tool",
         "mismatch", "redirect", "rate", "unavailable", "heartbeat", "denied", "broken"}
stats = dict(boot=secrets.token_hex(8), epoch=0, active=0, invalid=0, exchange=0,
             conversations=0, chat=0, consumed=0, stale=0, markers=[])
mode = "normal"
release = asyncio.Event()
tickets = set()
sessions = {}
cookie = {"Set-Cookie": "mock-private=cookie; Path=/; Secure"}


def matches(request, name, value):
    return request.headers.getlist(name) == [value]


@app.get("/health/live")
async def live():
    return {"status": "ok"}


@app.post("/control")
async def control(request: Request):
    global mode
    if not matches(request, "x-control-key", os.environ["TEST_CONTROL"]):
        return JSONResponse({}, 403)
    choice = (await request.json())["mode"]
    if choice == "release":
        release.set()
    elif choice is not None:
        if choice not in MODES or stats["active"]:
            return JSONResponse({}, 409)
        mode = choice
        stats["epoch"] += 1
        stats["markers"] = []
        release.clear()
    return stats


def invalid():
    stats["invalid"] += 1
    return JSONResponse({}, 400)


def reply(status=200, **data):
    return JSONResponse({"success": status == 200, "data": data}, status, headers=cookie)


def event(name, **fields):
    data = json.dumps(fields, ensure_ascii=False)
    return f"event: {name}\r\ndata: {data}\r\n\r\n".encode()


async def chunks(scenario, marker, sid):
    stats["active"] += 1
    try:
        if scenario == "hold":
            await asyncio.wait_for(release.wait(), 10)
        yield b": alive\r\n\r\n"
        yield event("metadata", assistant_id=None, session_id=sid)
        yield event("message.stream", type="reasoning", data={"text": "mock-private"})
        frame = event("message.stream", type="text", data={"text": "结果-" + marker})
        frame = frame.replace(b', "data":', b',\r\ndata: "data":')
        split = frame.index("结".encode()) + 1
        yield frame[:split]
        await asyncio.sleep(.01)
        yield frame[split:-1]
        yield frame[-1:]
        if scenario == "heartbeat":
            while True:
                yield b": heartbeat\n\n"
                await asyncio.sleep(.05)
        if scenario == "partial":
            return
        if scenario == "broken":
            # Abort after response headers and text, before the HTTP chunk terminator.
            raise RuntimeError("intentional test stream interruption")
        if scenario == "error":
            yield event("error", error="mock-private")
        if scenario == "tool":
            yield event("message.stream", type="tool_call")
        yield event("done", reason="completed", session_id="wrong" if scenario == "mismatch" else sid)
    finally:
        stats["active"] -= 1


@app.api_route("/{path:path}", methods=["GET", "POST"])
async def sdk(path: str, request: Request):
    global mode
    if path not in ("api/sdk/exchange", "api/sdk/conversations", "api/sdk/chat"):
        return invalid()
    step = path.split("/")[-1]
    stats[step] += 1
    h = request.headers
    media = "text/event-stream" if step == "chat" else "application/json"
    if (request.method != "POST" or request.url.query or not matches(request, "accept", media)
            or not matches(request, "accept-encoding", "identity")
            or not matches(request, "content-type", "application/json")
            or any(k in h for k in ("cookie", "authorization", "x-control-key", "x-ai-purpose"))):
        return invalid()
    body = await request.json()
    if step == "exchange":
        if ("x-sdk-token" in h or not matches(request, "x-api-key", os.environ["TEST_SDK"])
                or body != dict(assistant_id="mock-assistant", external_user_id="mock-identity",
                                ttl_seconds=3600)):
            return invalid()
        token = "mock-ticket-" + secrets.token_hex(16)
        tickets.add(token)
        return reply(sdk_token=token, expires_in=3600)
    if "x-api-key" in h or len(h.getlist("x-sdk-token")) != 1:
        return invalid()
    ticket = h["x-sdk-token"]
    if ticket not in tickets:
        stats["stale"] += 1
        return reply(401)
    if step == "conversations":
        if body != {"assistant": "mock-assistant"}:
            return invalid()
        if mode == "conversation401":
            mode = "normal"
            tickets.remove(ticket)
            return reply(401)
        sid = "mock-session-" + secrets.token_hex(16)
        if mode == "denied":
            return JSONResponse({"success": False, "data": {"id": sid}})
        sessions[sid] = ticket
        return reply(id=None, session_id=sid, assistant_id="mock-assistant")
    if set(body) != {"session_id", "content"}:
        return invalid()
    sid = body["session_id"]
    if sessions.pop(sid, None) != ticket:
        return invalid()
    stats["consumed"] += 1
    try:
        messages = json.loads(body["content"].split("\n", 1)[1])
    except (IndexError, ValueError):
        return invalid()
    marker = next((m for m in ("A", "B") if messages == [
        {"role": "user", "content": "mock-material-" + m}]), None)
    if not marker:
        return invalid()
    stats["markers"].append(marker)
    if mode == "chat401":
        tickets.remove(ticket)
        return reply(401)
    if mode == "redirect":
        return JSONResponse({}, 307, headers={"Location": "/unexpected"})
    if mode in ("rate", "unavailable"):
        return reply(429 if mode == "rate" else 503)
    return StreamingResponse(chunks(mode, marker, sid), media_type=media, headers=cookie)
