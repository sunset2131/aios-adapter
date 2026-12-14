"""Bounded SSE reader. A complete outer done event is the protocol terminator."""
import re

from .errors import bad, upstream_object

EVENT_LIMIT = 256 * 1024
STREAM_LIMIT = 4 * 1024 * 1024
EOL = re.compile(rb"[\r\n]")


async def events(response):
    event = None
    fields = []
    total = size = 0
    pending = bytearray()
    after_cr = False
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > STREAM_LIMIT:
            raise bad()
        offset = 0
        for end in EOL.finditer(chunk):
            pos = end.start()
            skip_lf = after_cr and pos == offset and chunk[pos] == 10
            after_cr = chunk[pos] == 13
            if skip_lf:
                if size:
                    size += 1
                    if size > EVENT_LIMIT:
                        raise bad()
            else:
                pending.extend(chunk[offset:pos])
                size += len(pending) + 1
                if size > EVENT_LIMIT:
                    raise bad()
                line = pending.decode("utf-8")
                pending.clear()
                if not line:
                    if event or fields:
                        if not event or not fields:
                            raise bad()
                        yield event, b"\n".join(fields)
                    event, fields, size = None, [], 0
                elif not line.startswith(":"):
                    name, sep, value = line.partition(":")
                    value = value.removeprefix(" ")
                    if not sep:
                        raise bad()
                    if name == "event" and event is None and value:
                        event = value
                    elif name == "data":
                        fields.append(value.encode())
                    elif name not in ("id", "retry"):
                        raise bad()
            offset = pos + 1
        if offset < len(chunk):
            after_cr = False
            pending.extend(chunk[offset:])
            if size + len(pending) > EVENT_LIMIT:
                raise bad()
    raise bad()


async def final_text(response, assistant, session):
    pieces = []
    try:
        async for event, raw in events(response):
            obj = upstream_object(raw, assistant, session)
            if event == "done":
                output = "".join(pieces)
                if obj.get("reason") != "completed" or not output.strip():
                    raise bad()
                return output
            if event == "metadata":
                continue
            if event != "message.stream":
                raise bad()
            kind = obj.get("type")
            if kind == "text":
                data = obj.get("data")
                if not isinstance(data, dict) or not isinstance(data.get("text"), str):
                    raise bad()
                data["text"].encode()
                pieces.append(data["text"])
            elif kind not in ("start", "reasoning", "done"):
                raise bad()
    except UnicodeError:
        raise bad() from None
    raise bad()
