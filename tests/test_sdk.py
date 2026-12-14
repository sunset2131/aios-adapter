import asyncio
import json
import unittest

import httpx

from support import Site, PATH, BODY


class SDK(unittest.IsolatedAsyncioTestCase):
    async def test_errors(self):
        for step in ("exchange","conversations","chat"):
            for status, code in [(302,"AIOS_BAD_RESPONSE"),(403,"AIOS_ACCESS_DENIED"),
                                (401,"AIOS_ACCESS_DENIED"),(429,"AIOS_RATE_LIMITED"),(503,"AIOS_UNAVAILABLE")]:
                s = Site()
                s.fixed(step,httpx.Response(status,headers={"Location":"https://other.invalid"},text="upstream-secret"))
                async with s.client() as client:
                    r = await client.post(PATH,json=BODY)
                    self.assertEqual(r.status_code,429 if status == 429 else 502)
                    self.assertEqual(r.json(),{"detail":{"code":code}})
                    self.assertEqual(s.count(step),2 if step=="conversations" and status==401 else 1)

    async def test_business_errors(self):
        for data in [dict(success=False,data={"id":"x"}),dict(data={"session_id":"x","id":"y"}),
                     dict(data={"id":"x","assistant_id":"other"}),dict(data={}),dict(data={"id":True})]:
            s = Site()
            s.fixed("conversations",httpx.Response(200,json=data))
            async with s.client() as c:
                self.assertEqual((await c.post(PATH,json=BODY)).status_code,502)
                self.assertEqual(s.count("chat"),0)

    async def test_invalid_bodies_and_text_never_delivered(self):
        for stage in ("exchange", "conversations", "chat"):
            for content in (b'{"success":false,"data":{"sdk_token":"x"}}',
                            b'{"data":{"id":"x","id":"x"}}',
                            b'{"unknown":"' + b'x' * 262144 + b'"}', b'{"data":null}'):
                s = Site()
                s.fixed(stage, httpx.Response(200, content=content,
                                             headers={"Content-Type":"application/json"}))
                async with s.client() as c:
                    r = await c.post(PATH, json=BODY)
                    self.assertEqual(r.json(), {"detail":{"code":"AIOS_BAD_RESPONSE"}})
                    self.assertEqual(s.count("chat"), int(stage == "chat"))

    async def test_concurrent_success_no_session_reuse(self):
        s = Site()
        async def exchange(_):
            await asyncio.sleep(.04)
            return httpx.Response(200,json={"success":True,"data":{"sdk_token":"synthetic","expires_in":600}})
        s.hooks["exchange"] = exchange
        async with s.client() as c:
            replies = await asyncio.gather(*(c.post(PATH,json=BODY) for _ in range(3)))
            self.assertEqual([r.status_code for r in replies],[200]*3)
            self.assertEqual(s.count("exchange"),1)
            self.assertEqual(len({json.loads(x.content)["session_id"] for x in s.calls if x.url.path.endswith("chat")}),3)

    async def test_refresh(self):
        s = Site()
        async def once(_):
            del s.hooks["conversations"]
            return httpx.Response(401)
        s.hooks["conversations"] = once
        async with s.client() as c:
            self.assertEqual((await c.post(PATH,json=BODY)).status_code,200)
            self.assertEqual([s.count(k) for k in ("exchange","conversations","chat")],[2,2,1])
            s.fixed("chat",httpx.Response(401))
            self.assertEqual((await c.post(PATH,json=BODY)).status_code,502)
            del s.hooks["chat"]
            self.assertEqual((await c.post(PATH,json=BODY)).status_code,200)
            self.assertEqual(s.count("exchange"),3)
            self.assertEqual(s.count("chat"),3)

    async def test_late_old_401_does_not_clear_new_ticket_with_same_value(self):
        s = Site()
        started, release = asyncio.Event(), asyncio.Event()
        async def convo(_):
            if s.count("conversations")==1:
                started.set()
                await release.wait()
            else:
                del s.hooks["conversations"]
            return httpx.Response(401)
        s.hooks["conversations"] = convo
        async with s.client() as c:
            earlier = asyncio.create_task(c.post(PATH,json=BODY))
            await asyncio.wait_for(started.wait(),1)
            r = await c.post(PATH,json=BODY)
            release.set()
            self.assertEqual([r.status_code,(await earlier).status_code],[200,200])
            self.assertEqual(s.count("exchange"),2)
            self.assertEqual(len({json.loads(x.content)["session_id"] for x in s.calls if x.url.path.endswith("chat")}),2)

    async def test_concurrent_exchange_failure_and_recovery(self):
        s = Site()
        async def fail(_):
            await asyncio.sleep(.04)
            return httpx.Response(503)
        s.hooks["exchange"] = fail
        async with s.client() as c:
            replies = await asyncio.gather(*(c.post(PATH,json=BODY) for _ in range(3)))
            self.assertEqual([r.status_code for r in replies],[502]*3)
            self.assertEqual(s.count("exchange"),1)
            del s.hooks["exchange"]
            self.assertEqual((await c.post(PATH,json=BODY)).status_code,200)

    async def test_expiry(self):
        s = Site()
        now = 0
        async with s.client(lambda:now) as c:
            for now, count in [(0,1),(119,1),(120,2)]:
                self.assertEqual((await c.post(PATH,json=BODY)).status_code,200)
                self.assertEqual(s.count("exchange"),count)
        for ttl in [None, 2, 0, False, "123"]:
            s = Site()
            data = {"sdk_token":"synthetic"}
            if ttl is not None:
                data["expires_in"] = ttl
            async def reply(_):
                return httpx.Response(200,json={"success":True,"data":data})
            s.hooks["exchange"] = reply
            async with s.client() as c:
                for _ in range(2):
                    self.assertEqual((await c.post(PATH,json=BODY)).status_code,200 if ttl in (None,2) else 502)
                self.assertEqual(s.count("exchange"),2)
