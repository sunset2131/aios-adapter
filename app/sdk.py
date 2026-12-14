import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx

from .config import valid_header
from .errors import Rejected, bad, upstream_object
from .sse import final_text


def _conversation_id(obj):
    data = obj["data"]
    values = [value for value in (data.get("id"), data.get("session_id"))
              if value not in (None, "")]
    if not values:
        raise bad()
    sid = values[0]
    if (not isinstance(sid, str) or not sid.isprintable() or sid != sid.strip()
            or any(value != sid for value in values) or obj.get("session_id") not in (None, "", sid)):
        raise bad()
    return sid


@dataclass(frozen=True, repr=False)
class Ticket:
    value: str
    until: float


class SDK:
    def __init__(self, settings, transport=None, clock=None):
        self.cfg = settings
        self.transport = transport
        self.now = clock or time.monotonic
        self._lock = asyncio.Lock()
        self._ticket = None
        self._failed_round = 0
        self._last_failure = None

    @asynccontextmanager
    async def _post(self, stage, body, ticket=None):
        media = "text/event-stream" if stage == "chat" else "application/json"
        auth = {"X-Sdk-Token": ticket.value} if ticket else {"X-API-Key": self.cfg.api_key}
        headers = {"Accept": media, "Accept-Encoding": "identity", "Cache-Control": "no-store", **auth}
        url = self.cfg.host + "/api/sdk/" + stage
        # Never propagate a cookie, even between stages within one platform request.
        async with httpx.AsyncClient(verify=self.cfg.tls, trust_env=False, follow_redirects=False,
                                    transport=self.transport, timeout=None) as client:
            async with client.stream("POST", url, headers=headers, json=body) as res:
                status = res.status_code
                if status == 401 and ticket is not None:
                    if self._ticket is ticket:
                        self._ticket = None
                    if stage == "conversations":
                        yield None
                        return
                if status in (401, 403):
                    raise Rejected(502, "AIOS_ACCESS_DENIED")
                if status == 429:
                    raise Rejected(429, "AIOS_RATE_LIMITED")
                if status >= 500:
                    raise Rejected(502, "AIOS_UNAVAILABLE")
                if (status != 200 or res.headers.get("content-encoding", "identity").lower() != "identity"
                        or res.headers.get("content-type", "").partition(";")[0].lower().strip() != media):
                    raise bad()
                yield res

    async def _data(self, res):
        raw = bytearray()
        async for chunk in res.aiter_bytes():
            if len(raw) + len(chunk) > 256 * 1024:
                raise bad()
            raw.extend(chunk)
        obj = upstream_object(raw, self.cfg.assistant)
        if not isinstance(obj.get("data"), dict):
            raise bad()
        return obj

    async def _exchange(self):
        body = dict(external_user_id=self.cfg.external_user, assistant_id=self.cfg.assistant,
                    ttl_seconds=self.cfg.ttl)
        start = self.now()
        async with self._post("exchange", body) as res:
            obj = await self._data(res)
        data = obj["data"]
        token = data.get("sdk_token")
        if obj.get("success") is not True or not valid_header(token):
            raise bad()
        if "expires_in" not in data:
            return Ticket(token, start)
        ttl = data["expires_in"]
        if type(ttl) is not int or ttl <= 0:
            raise bad()
        expiry = start + min(ttl, self.cfg.ttl)
        if self.now() >= expiry:
            raise bad()
        return Ticket(token, expiry - 60)

    async def _get(self):
        observed = self._failed_round
        async with self._lock:
            if observed != self._failed_round:
                raise Rejected(*self._last_failure)
            if self._ticket and self.now() < self._ticket.until:
                return self._ticket
            try:
                result = await self._exchange()
            except (Rejected, httpx.HTTPError, OSError) as error:
                self._failed_round += 1
                self._last_failure = ((error.status, error.code) if isinstance(error, Rejected)
                                      else (502, "AIOS_UNAVAILABLE"))
                raise
            self._ticket = result if self.now() < result.until else None
            return result

    async def chat(self, content):
        for _ in range(2):
            ticket = await self._get()
            async with self._post("conversations", {"assistant": self.cfg.assistant}, ticket) as res:
                if res is None:
                    continue
                obj = await self._data(res)
            sid = _conversation_id(obj)
            break
        else:
            raise Rejected(502, "AIOS_ACCESS_DENIED")
        async with self._post("chat", {"session_id": sid, "content": content}, ticket) as res:
            return await final_text(res, self.cfg.assistant, sid)
