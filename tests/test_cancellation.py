import asyncio
import json
import unittest

import httpx

from app.main import create_app
from support import BODY, PATH, Site, Chunks, headers, stream


class Cancellation(unittest.IsolatedAsyncioTestCase):
    async def test_disconnected_and_slow_upload(self):
        seen = asyncio.Event()
        class Hanging(Chunks):
            async def __aiter__(self):
                seen.set()
                yield b": ping\n\n"
                await asyncio.Event().wait()

        s = Site()
        s.env["AIOS_MAX_CONCURRENCY"] = "1"
        chunks = Hanging([])
        s.fixed("chat", stream(chunks))
        app = create_app(s.env,transport=httpx.MockTransport(s.handle))
        queue = asyncio.Queue()
        replies = []
        async def send(event):
            replies.append(event)
        async def dispatch(timeout):
            h = headers(s.env) | {"X-Timeout-Ms":str(timeout)}
            await app(dict(type="http",method="POST",path=PATH,query_string=b"",
                           headers=[(k.lower(),v) for k,v in httpx.Headers(h).raw]),queue.get,send)
            return replies[-2]["status"]
        self.assertEqual(await dispatch(20),504)
        self.assertEqual(s.calls,[])
        await queue.put({"type":"http.request","body":json.dumps(BODY).encode()})
        call = asyncio.create_task(dispatch(2000))
        await asyncio.wait_for(seen.wait(),1)
        await queue.put({"type":"http.disconnect"})
        self.assertEqual(await asyncio.wait_for(call,.5),499)
        self.assertTrue(chunks.closed)
        del s.hooks["chat"]
        await queue.put({"type":"http.request","body":json.dumps(BODY).encode()})
        self.assertEqual(await dispatch(1000),200)

    async def test_lock_waiter_timeout_then_owner_cancel(self):
        s = Site()
        entered = asyncio.Event()
        async def pause(_):
            entered.set()
            await asyncio.Event().wait()
        s.hooks["exchange"] = pause
        async with s.client() as c:
            owner = asyncio.create_task(c.post(PATH,json=BODY))
            await asyncio.wait_for(entered.wait(),1)
            r = await c.post(PATH,json=BODY,headers={"X-Timeout-Ms":"30"})
            self.assertEqual(r.status_code,504)
            self.assertFalse(owner.done())
            self.assertEqual(s.count("exchange"),1)
            owner.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await owner
            del s.hooks["exchange"]
            self.assertEqual((await c.post(PATH,json=BODY)).status_code,200)

    async def test_failure_details_are_private(self):
        for stage in ["exchange","conversations","chat"]:
            for exc in [httpx.ConnectError("sensitive-network-failure"),RuntimeError("sensitive-crash")]:
                s = Site()
                async def fail(_):
                    raise exc
                s.hooks[stage] = fail
                async with s.client() as c:
                    with self.assertLogs("uvicorn.error",level="INFO") as logs:
                        r = await c.post(PATH,json=BODY)
                    self.assertEqual(r.status_code,502 if isinstance(exc,httpx.HTTPError) else 500)
                    self.assertNotIn("sensitive",repr(logs.output)+r.text)
                    self.assertEqual(s.count(stage),1)
