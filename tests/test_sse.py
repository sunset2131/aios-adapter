import asyncio
import unittest

from support import Site, PATH, BODY, TEXT, DONE, Chunks, stream


class SSE(unittest.IsolatedAsyncioTestCase):
    async def test_split(self):
        events = (': ping\n\nevent: metadata\ndata: {"assistant_id":"","session_id":"session-1"}\n\n'
                  'event: message.stream\ndata: {"type":"reasoning","data":{"text":"secret"}}\n\n'
                  + TEXT.replace(',"data"',',\ndata: "data"') + TEXT + DONE)
        chunks = Chunks([bytes([b]) for b in events.replace('\n','\r\n').encode()])
        s = Site()
        s.fixed("chat",stream(chunks))
        async with s.client() as c:
            r = await c.post(PATH,json=BODY)
            self.assertEqual(r.json()["choices"][0]["message"]["content"],"结果结果")
            self.assertTrue(chunks.closed)

    async def test_reject(self):
        for body in [TEXT, DONE, TEXT+DONE.rstrip(), TEXT+DONE.replace("completed","failed"),
                     TEXT+TEXT.replace("text","error")+DONE, TEXT+TEXT.replace("text","tool_call")+DONE,
                     TEXT+'event: error\ndata: {}\n\n'+DONE, TEXT+'data: invalid\n\n'+DONE,
                     TEXT+DONE.replace('"reason"', '"session_id":"other","reason"'),
                     TEXT+DONE.replace('"reason"', '"assistant_id":"other","reason"'),
                     TEXT+TEXT.replace('"data":{','"data":{"assistant_id":"other",')+DONE,
                     TEXT.replace("text","reasoning")+DONE, TEXT+':'+('a'*262144)+'\n\n'+DONE,
                     (':'+('a'*65536)+'\n\n')*65+TEXT+DONE, Chunks([b'\xff'])]:
            s = Site()
            s.fixed("chat",stream(body))
            async with s.client() as c:
                r = await c.post(PATH,json=BODY)
                self.assertEqual(r.status_code,502)
                self.assertEqual(r.json(),{"detail":{"code":"AIOS_BAD_RESPONSE"}})

    async def test_timeout_busy_and_release(self):
        entered = asyncio.Event()
        class Pings(Chunks):
            async def __aiter__(self):
                entered.set()
                while True:
                    yield b': live\n\n'
                    await asyncio.sleep(.005)
        s = Site()
        s.env["AIOS_MAX_CONCURRENCY"] = "1"
        chunks = Pings([])
        s.fixed("chat",stream(chunks))
        async with s.client() as c:
            first = asyncio.create_task(c.post(PATH,json=BODY,headers={"X-Timeout-Ms":"180"}))
            await asyncio.wait_for(entered.wait(),1)
            self.assertEqual((await c.post(PATH,json=BODY)).status_code,429)
            self.assertEqual((await first).status_code,504)
            self.assertTrue(chunks.closed)
            del s.hooks["chat"]
            self.assertEqual((await c.post(PATH,json=BODY)).status_code,200)
