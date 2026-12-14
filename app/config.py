import re
import ssl
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx


@dataclass(frozen=True, repr=False)
class Settings:
    host: str
    tls: ssl.SSLContext
    client_key: str
    api_key: str
    assistant: str
    external_user: str
    ttl: int
    timeout: int
    concurrency: int


def valid_header(value):
    return isinstance(value, str) and re.fullmatch(r"[!-~]{1,16384}", value) is not None


def configure(env):
    def identifier(key):
        value = env[key]
        if not value.isprintable() or not value or value.strip() != value:
            raise ValueError
        return value

    def number(key, default):
        value = env.get(key, str(default))
        if not re.fullmatch("[1-9][0-9]{0,8}", value):
            raise ValueError
        return int(value)

    try:
        host = env["AIOS_HOST"]
        url = urlsplit(host)
        if (url.scheme != "https" or url.path not in ("", "/") or not url.hostname
                or url.port == 0 or url.netloc.endswith(":") or not host.isprintable()
                or re.search(r"[\s@\\?#%]", host) or httpx.URL(host).host != url.hostname):
            return None
        key, api_key = env["AIOS_CLIENT_KEY"], env["AIOS_SDK_API_KEY"]
        if not re.fullmatch("[0-9a-f]{64}", key) or not valid_header(api_key) or key == api_key:
            return None
        tls = ssl.create_default_context(cafile=env.get("AIOS_CA_FILE") or None)
        return Settings(host.rstrip("/"), tls, key, api_key,
                        identifier("AIOS_ASSISTANT_ID"), identifier("AIOS_EXTERNAL_USER_ID"),
                        number("AIOS_TOKEN_TTL_SECONDS", 3600), number("AIOS_TIMEOUT_SECONDS", 120),
                        number("AIOS_MAX_CONCURRENCY", 1))
    except (KeyError, OSError, ValueError, httpx.InvalidURL):
        return None
