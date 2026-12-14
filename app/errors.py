import json


class Rejected(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code
        super().__init__(code)


def bad():
    return Rejected(502, "AIOS_BAD_RESPONSE")


def parse(raw):
    def invalid(*_):
        raise ValueError

    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            invalid()
        return obj

    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)
    if not isinstance(obj, dict):
        invalid()
    return obj


def upstream_object(raw, assistant, session=None):
    try:
        obj = parse(raw)
    except (ValueError, RecursionError):
        raise bad() from None
    for part in (obj, obj.get("data")):
        if not isinstance(part, dict):
            continue
        if (part.get("success", True) is not True or part.get("error")
                or part.get("assistant_id", "") not in ("", assistant)
                or (session is not None and part.get("session_id", session) != session)
                or any(k in part for k in ("tool_call", "tool_calls", "function_call"))):
            raise bad()
    return obj
