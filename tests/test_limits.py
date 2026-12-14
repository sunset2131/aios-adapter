import asyncio
import json
import unittest

import httpx

from support import BODY, DONE, PATH, TEXT, Chunks, Site, stream


class Limits(unittest.IsolatedAsyncioTestCase):
    async def test_body_limit_counts_received_bytes(self):
        site = Site()
        boundary = json.dumps(BODY).encode().ljust(2 * 1024 * 1024)
        async def incoming(extra):
            yield boundary[:32]
            yield boundary[32:]
            if extra:
                yield b" "
        async with site.client() as client:
            r = await client.post(PATH, content=incoming(True))
            self.assertEqual(r.status_code, 413)
            self.assertFalse(site.calls)
            r = await client.post(PATH, content=incoming(False))
            self.assertEqual(r.status_code, 200)

    async def test_done_does_not_wait_for_eof(self):
        class HeldOpen(Chunks):
            async def __aiter__(self):
                yield (TEXT + DONE).encode()
                await asyncio.Event().wait()

        site = Site()
        source = HeldOpen([])
        site.fixed("chat", stream(source))
        async with site.client() as client:
            r = await asyncio.wait_for(client.post(PATH, json=BODY), 1)
            self.assertEqual(r.status_code, 200)
            self.assertTrue(source.closed)

    async def test_data_json_after_reasoning_incomplete_stream_fails_closed(self):
        invalid = [
            'event: message.stream\ndata: {"type":"text","data":{"text":"{\\"ok\\":true}"}}\n\n'
            'event: message.stream\ndata: {"type":"done"}\n\n',
            TEXT + DONE.rstrip(),
            TEXT + 'event: message.stream\ndata: {"type":"tool_call"}\n\n' + DONE,
            TEXT + 'event: error\ndata: {"detail":"sensitive-error"}\n\n' + DONE,
            TEXT + 'event: done\ndata: {"reason":"failed","reason":"completed"}\n\n',
            TEXT + 'event: done\ndata: {"reason":"completed","data":{"session_id":"wrong"}}\n\n',
        ]
        for event in invalid:
            site = Site()
            site.fixed("chat", stream(event))
            async with site.client() as client:
                r = await client.post(PATH, json=BODY)
                self.assertEqual(r.status_code, 502)
                self.assertEqual(r.json(), {"detail": {"code": "AIOS_BAD_RESPONSE"}})
                self.assertEqual(site.count("chat"), 1)

    async def test_identity_encoding_required(self):
        for encoding in ("gzip", "deflate", "other"):
            site = Site()
            site.fixed("chat", httpx.Response(
                200, stream=Chunks([(TEXT + DONE).encode()]),
                headers={"content-type": "text/event-stream", "content-encoding": encoding}))
            async with site.client() as client:
                r = await client.post(PATH, json=BODY)
                self.assertEqual(r.status_code, 502)
                self.assertEqual(site.count("chat"), 1)
