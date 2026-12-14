import json
import unittest

import httpx

from support import BODY, DONE, PATH, Site, stream


class Identifiers(unittest.IsolatedAsyncioTestCase):
    async def conversation(self, data, **outer):
        site = Site()
        site.fixed("conversations", httpx.Response(200, json={"data": data, **outer}))
        async with site.client() as client:
            response = await client.post(PATH, json=BODY)
        return site, response

    async def test_one_authoritative_session(self):
        for empty in ("", None):
            for data in ({"id": empty, "session_id": "x"}, {"id": "x", "session_id": empty},
                         {"id": "x"}, {"id": "x", "session_id": "x", "assistant_id": empty}):
                with self.subTest(data=data, outer=empty):
                    site, response = await self.conversation(data, session_id=empty)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(site.count("chat"), 1)
                    self.assertEqual(json.loads(site.calls[-1].content)["session_id"], "x")

    async def test_invalid_or_conflicting_ids_never_chat(self):
        for data, outer in [({"id": None, "session_id": ""}, "x"),
                            ({"id": "x", "session_id": "y"}, None),
                            ({"id": "x"}, "other"),
                            *[({"id": value, "session_id": "x"}, "x")
                              for value in (0, False, [], {}, " ", "x\n")]]:
            with self.subTest(data=data, outer=outer):
                site, response = await self.conversation(data, session_id=outer)
                self.assertEqual(site.count("chat"), 0)
                self.assertEqual(response.status_code, 502)
                self.assertEqual(response.json(), {"detail": {"code": "AIOS_BAD_RESPONSE"}})

    async def test_stream_id_and_tool_checks(self):
        # These names have protocol meaning in metadata, but are ordinary user data in text.
        result = '{"session_id":"other","assistant_id":"other","tool_calls":[],"success":false}'
        frame = {"type": "text", "data": {"text": result}}
        text = "event: message.stream\ndata: " + json.dumps(frame) + "\n\n"
        for metadata, expected in [
            ({"assistant_id": None}, 200), ({"assistant_id": ""}, 200),
            ({"assistant_id": False}, 502), ({"session_id": None}, 502),
            ({"data": {"data": {"session_id": "other"}}}, 502),
            ({"data": [{"assistant_id": "other"}]}, 502),
            ({"data": {"data": {"tool_calls": []}}}, 502),
            ({"data": [{"type": "tool_call"}]}, 502),
        ]:
            with self.subTest(metadata=metadata):
                site = Site()
                event = "event: metadata\ndata: " + json.dumps(metadata) + "\n\n"
                site.fixed("chat", stream(text + event + DONE))
                async with site.client() as client:
                    response = await client.post(PATH, json=BODY)
                self.assertEqual(site.count("chat"), 1)
                self.assertEqual(response.status_code, expected)
                if expected == 502:
                    self.assertEqual(response.json(), {"detail": {"code": "AIOS_BAD_RESPONSE"}})
                else:
                    self.assertEqual(response.json()["choices"][0]["message"]["content"], result)
