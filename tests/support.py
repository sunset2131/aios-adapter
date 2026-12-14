import json
import secrets

import httpx

from app.main import create_app


def config():
    return dict(AIOS_HOST="https://sdk.invalid", AIOS_SDK_API_KEY=secrets.token_hex(25),
                AIOS_CLIENT_KEY=secrets.token_hex(32), AIOS_EXTERNAL_USER_ID="service",
                AIOS_ASSISTANT_ID="helper", AIOS_MAX_CONCURRENCY="3")


PATH = "/v1/chat/completions"
BODY = dict(model="aios", stream=False, messages=[
    dict(role="system", content="只输出 JSON"), dict(role="user", content="合成\n</user>")])
TEXT = 'event: message.stream\ndata: {"type":"text","data":{"text":"结果"}}\n\n'
DONE = 'event: done\ndata: {"reason":"completed"}\n\n'


def headers(env):
    return {"Authorization": "Bearer " + env["AIOS_CLIENT_KEY"], "X-AI-Purpose": "scoring",
            "X-Timeout-Ms": "3000", "Content-Type": "application/json"}


class Chunks(httpx.AsyncByteStream):
    def __init__(self, items):
        self.items = items
        self.closed = False

    async def __aiter__(self):
        for item in self.items:
            yield item

    async def aclose(self):
        self.closed = True


def stream(value=TEXT + DONE):
    return httpx.Response(200, headers={"Content-Type": "text/event-stream; charset=utf-8"},
                          stream=Chunks([value.encode()]) if isinstance(value, str) else value)


class Site:
    def __init__(self):
        self.calls = []
        self.env = config()
        self.hooks = {}

    def client(self, clock=None):
        app = create_app(self.env, transport=httpx.MockTransport(self.handle), clock=clock)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://adapter",
                                 headers=headers(self.env))

    def count(self, stage):
        return sum(r.url.path.endswith("/" + stage) for r in self.calls)

    async def handle(self, request):
        self.calls.append(request)
        path = request.url.path.rsplit("/", 1)[-1]
        if path in self.hooks:
            return await self.hooks[path](request)
        if path == "exchange":
            res = httpx.Response(200, json=dict(success=True, data=dict(sdk_token="test-sdk", expires_in=180)))
        elif path == "conversations":
            res = httpx.Response(200, json=dict(success=True, data=dict(id="session-" + str(self.count(path)))))
        else:
            res = stream()
        res.headers["Set-Cookie"] = "upstream=cookie; Path=/"
        return res

    def fixed(self, stage, response):
        async def answer(_):
            return response
        self.hooks[stage] = answer
