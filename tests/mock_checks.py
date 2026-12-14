"""Black-box HTTP assertions. Only this container owns the scenario control key."""
import asyncio
import json
import os
import re
import ssl
import sys

import httpx

MOCK = "https://mock-aios:8443"
ADAPTER = "http://adapter:8000"
PATH = "/v1/chat/completions"
KEY = os.environ["TEST_CLIENT"]
CONTROL = {"X-Control-Key": os.environ["TEST_CONTROL"]}
OK = (200, "OK")
BAD = (502, "AIOS_BAD_RESPONSE")
DOWN = (502, "AIOS_UNAVAILABLE")
TRACE = []
PURPOSES = ("classification", "extract", "scoring", "asset_summary", "milestone_summary",
            "handover_prefill", "probe")


async def control(mode=None):
    r = await client.post(MOCK + "/control", headers=CONTROL, json={"mode": mode})
    assert r.status_code == 200
    state = r.json()
    assert set(state) == {"boot", "epoch", "active", "invalid", "exchange", "conversations",
                          "chat", "consumed", "stale", "markers"}
    assert re.fullmatch("[0-9a-f]{16}", state["boot"])
    assert all(marker in ("A", "B") for marker in state["markers"])
    assert all(type(state[k]) is int and state[k] >= 0 for k in state.keys() - {"boot", "markers"})
    assert state["invalid"] == 0
    return state


async def ask(marker="A", expect=OK, *, budget=7000, invalid=None, purpose="scoring"):
    headers = {"Authorization": "Bearer " + ("mock-wrong" if invalid == "key" else KEY),
               "X-AI-Purpose": purpose, "X-Timeout-Ms": str(budget), "Cookie": "caller=mock-inbound"}
    body = {"model": "aios", "stream": False, "messages": [
        {"role": "user", "content": "mock-material-" + marker}]}
    if invalid == "target":
        body["url"] = "https://forbidden.invalid"
    elif invalid == "large":
        body["messages"][0]["content"] = "X" * (2 * 1024 * 1024)
    elif invalid == "control":
        body["scenario"] = "reject"
    elif invalid == "encoding":
        headers["Content-Encoding"] = "identity"
    elif invalid == "purpose":
        headers["X-AI-Purpose"] = "unsupported"
    url = ADAPTER + PATH + ("?scenario=hold" if invalid == "query" else "")
    r = await client.post(url, headers=headers, json=body)
    rid = r.headers["x-request-id"]
    assert re.fullmatch("[a-f0-9]{32}", rid)
    assert "set-cookie" not in r.headers and r.headers["cache-control"] == "no-store"
    assert r.status_code == expect[0], f"expected {expect[0]}, observed {r.status_code}"
    if expect == OK:
        assert r.json()["choices"] == [{"index": 0, "finish_reason": "stop",
                                       "message": {"role": "assistant", "content": "结果-" + marker}}]
        assert all(s not in r.text for s in ("mock-private", "mock-session-", "mock-ticket-"))
    else:
        assert r.json() == {"detail": {"code": expect[1]}}
    TRACE.append([rid, *expect])


async def wait_state(key, value):
    async with asyncio.timeout(4):
        while True:
            state = await control()
            if state[key] == value:
                return state
            await asyncio.sleep(.02)


async def finish(name, before, expected):
    after = await wait_state("active", 0)
    # Include a short observation window after completion to catch delayed retries.
    await asyncio.sleep(.15)
    assert await control() == after, f"unexpected activity after {name}"
    assert before["boot"] == after["boot"] and before["epoch"] == after["epoch"]
    observed = tuple(after[k] - before[k] for k in ("exchange", "conversations", "chat"))
    assert expected == observed, f"{name}: expected {expected}, observed {observed}"
    print(f"PASS {name} expected={expected} actual={observed} status={TRACE[-1][1]}")
    return after


async def single(mode, expected, delta, **kwargs):
    before = await control(mode)
    await ask(expect=expected, **kwargs)
    return await finish(kwargs.get("purpose", mode), before, delta)


async def concurrent(limit):
    before = await control("hold")
    tasks = [asyncio.create_task(ask("A"))]
    try:
        if limit == 2:
            tasks.append(asyncio.create_task(ask("B")))
            blocked = await wait_state("active", 2)
            assert sorted(blocked["markers"]) == ["A", "B"]
            await asyncio.wait_for(asyncio.gather(
                ask("A", (429, "ADAPTER_BUSY")), ask("B", (429, "ADAPTER_BUSY"))), 2)
        else:
            snapshot = await wait_state("active", 1)
            await asyncio.wait_for(ask("B", (429, "ADAPTER_BUSY")), 2)
            blocked = await control()
            assert blocked["active"] == 1
            assert all(blocked[k] == snapshot[k] for k in ("exchange", "conversations", "chat"))
    finally:
        await control("release")
        await asyncio.gather(*tasks)
    after = await finish(f"concurrency-{limit}", before, (1, limit, limit))
    assert after["consumed"] - before["consumed"] == limit
    await single("normal", OK, (0, 1, 1))


async def main(case):
    before = await control("normal")
    for endpoint in ("live", "ready"):
        r = await client.get(ADAPTER + "/health/" + endpoint)
        assert r.status_code == 200
        TRACE.append([r.headers["x-request-id"], 200, "OK"])
    await finish("health", before, (0, 0, 0))
    if case == "matrix":
        assert all(before[k] == 0 for k in ("exchange", "conversations", "chat", "consumed"))
        assert (await client.post(MOCK + "/control", json={"mode": "reject"})).status_code == 403
        for name, error in [("key", (401, "INTERNAL_AUTH")), ("target", (400, "INVALID_REQUEST")),
                            ("query", (400, "INVALID_REQUEST")), ("purpose", (400, "INVALID_REQUEST")),
                            ("encoding", (400, "INVALID_REQUEST")),
                            ("control", (400, "INVALID_REQUEST")), ("large", (413, "REQUEST_TOO_LARGE"))]:
            before = await control()
            await ask(expect=error, invalid=name)
            await finish(name, before, (0, 0, 0))
        await concurrent(2)
        await single("conversation401", OK, (1, 2, 1))
        await single("chat401", (502, "AIOS_ACCESS_DENIED"), (0, 1, 1))
        await single("exchange503", DOWN, (1, 0, 0))
        for _ in range(2):
            await single("nottl", OK, (1, 1, 1))
        await single("normal", OK, (1, 1, 1))
        for purpose in PURPOSES:
            await single("normal", OK, (0, 1, 1), purpose=purpose)
        await single("afterdone", OK, (0, 1, 1), budget=2500)
        for mode, err in [("partial", BAD), ("broken", DOWN), ("error", BAD), ("tool", BAD), ("mismatch", BAD),
                          ("assistant", BAD),
                          ("redirect", BAD), ("rate", (429, "AIOS_RATE_LIMITED")),
                          ("unavailable", DOWN), ("heartbeat", (504, "BUDGET_EXHAUSTED"))]:
            await single(mode, err, (0, 1, 1), budget=1200 if mode == "heartbeat" else 7000)
            await single("normal", OK, (0, 1, 1))
        await single("denied", BAD, (0, 1, 0))
        await single("normal", OK, (0, 1, 1))
    elif case == "restart-mock":
        assert all(before[k] == 0 for k in ("exchange", "conversations", "chat"))
        after = await single("normal", OK, (1, 2, 1))
        assert after["stale"] == 1
        await single("normal", OK, (0, 1, 1))
    elif case == "limit":
        await concurrent(1)
    elif case in ("dns", "refused", "certificate"):
        await single("normal", DOWN, (0, 0, 0))
    elif case == "recover":
        await single("normal", OK, (1, 1, 1))
    else:
        raise ValueError("unknown check")
    print("TRACE", json.dumps({"boot": before["boot"], "requests": TRACE}))


async def run():
    global client
    tls = ssl.create_default_context(cafile="/ca.crt")
    async with httpx.AsyncClient(verify=tls, trust_env=False, timeout=12) as client:
        await main(sys.argv[1])


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assertions must be enabled")
    asyncio.run(run())
