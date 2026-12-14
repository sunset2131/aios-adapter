import asyncio
import json
import unittest

import httpx

from support import BODY, PATH, Site, headers


class Contract(unittest.IsolatedAsyncioTestCase):
    async def test_routes_and_response(self):
        s = Site()
        async with s.client() as c:
            for p, status in [("/health/live",200),("/health/ready",200),("/docs",404),(PATH,405)]:
                r = await c.get(p)
                self.assertEqual(r.status_code, status)
                self.assertEqual(r.headers["cache-control"], "no-store")
            self.assertFalse(s.calls)
            with self.assertLogs("uvicorn.error", "INFO") as logs:
                r = await c.post(PATH, json=BODY, headers={"Cookie":"in=secret","X-Request-ID":"caller-id"})
            self.assertEqual(r.status_code, 200)
            self.assertNotEqual(r.headers["x-request-id"], "caller-id")
            self.assertNotIn("set-cookie", r.headers)
            self.assertEqual(r.json()["choices"], [dict(index=0, finish_reason="stop",
                                                      message=dict(role="assistant",content="结果"))])
            self.assertNotIn("usage", r.json())
            self.assertEqual([x.url.path for x in s.calls], ["/api/sdk/"+x for x in ("exchange","conversations","chat")])
            for i, q in enumerate(s.calls):
                self.assertEqual((q.method,q.url.host,q.url.scheme), ("POST","sdk.invalid","https"))
                self.assertNotIn("cookie", q.headers)
                self.assertNotIn("authorization", q.headers)
                self.assertEqual(q.headers.get("x-api-key"), None if i else s.env["AIOS_SDK_API_KEY"])
                self.assertEqual(q.headers.get("x-sdk-token"), "test-sdk" if i else None)
            self.assertEqual(json.loads(s.calls[0].content), dict(assistant_id="helper", external_user_id="service", ttl_seconds=3600))
            self.assertEqual(json.loads(s.calls[1].content), {"assistant":"helper"})
            q = s.calls[2]
            self.assertEqual(q.headers["accept"], "text/event-stream")
            content = json.loads(q.content)
            self.assertEqual(set(content), {"session_id","content"})
            self.assertIn("合成", content["content"])
            for secret in ("合成","结果","test-sdk","caller-id","cookie",s.env["AIOS_CLIENT_KEY"],s.env["AIOS_SDK_API_KEY"]):
                self.assertNotIn(secret, str(logs.output))

    async def test_no_outbound(self):
        s = Site()
        async with s.client() as c:
            for key in ("authorization","x-timeout-ms","x-ai-purpose","content-type"):
                v = c.headers[key]
                r = await c.post(PATH, json=BODY, headers=[(key,v),(key,v)])
                self.assertEqual(r.status_code, 401 if key == "authorization" else 400)
            for key,v in [("Authorization","Bearer bad"),("X-Timeout-Ms","0"),("X-AI-Purpose","debug"),
                          ("Content-Type","text/plain"),("Content-Encoding","gzip")]:
                r = await c.post(PATH,json=BODY,headers={key:v})
                self.assertEqual(r.status_code, 401 if key == "Authorization" else 400)
            for extra in ({"model":"x"},{"stream":0},{"messages":[]},{"tools":[]},{"url":"https://other"},
                          {"messages":[dict(role="tool",content="x")]},{"session_id":"s"},{"user_id":"bob"}):
                self.assertEqual((await c.post(PATH,json=BODY | extra)).status_code,400)
            for invalid in [b'{"model":0,"model":"aios"}',b'\xff',b'[]',b'{"messages":["\\ud800"]}']:
                self.assertEqual((await c.post(PATH,content=invalid)).status_code,400)
            self.assertEqual((await c.post(PATH,content=b'x'*(2**21+1))).status_code,413)
        self.assertFalse(s.calls)

    async def test_invalid_configuration(self):
        for key,value in [("AIOS_HOST", x) for x in ("http://sdk","https://u@host","https://h/url","https://h?",
                "https://h:0","https://h\\x")] + [("AIOS_CLIENT_KEY","short"),("AIOS_MAX_CONCURRENCY","0"),
                ("AIOS_TIMEOUT_SECONDS","-1"),("AIOS_CA_FILE","/nothing"),("AIOS_EXTERNAL_USER_ID","")]:
            s = Site()
            s.env[key] = value
            async with s.client() as c:
                self.assertEqual((await c.get("/health/live")).status_code,200)
                self.assertEqual((await c.get("/health/ready")).status_code,503)
                self.assertEqual((await c.post(PATH,json=BODY)).status_code,503)
                self.assertFalse(s.calls)
