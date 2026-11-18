"""Exact transport for compatibility-error regression; old trial execution retired."""
import hashlib
import ipaddress
from urllib.parse import urlsplit

import httpx
from acceptance_support.qwen_review_budget import GateFailure

from app.services.provider_protocol import MAX_RESPONSE_BYTES


def require(condition, code):
    if not condition:
        raise GateFailure(code)


class RawHashStream(httpx.AsyncByteStream):
    def __init__(self, inner, audit):
        self.inner, self.audit = inner, audit

    async def __aiter__(self):
        async for data in self.inner:
            self.audit.raw_bytes += len(data)
            require(self.audit.raw_bytes <= MAX_RESPONSE_BYTES, "INVALID_OUTPUT")
            self.audit.raw_hash.update(data)
            yield data
        self.audit.raw_complete = True

    async def aclose(self):
        await self.inner.aclose()


class ExactTransport(httpx.AsyncBaseTransport):
    def __init__(self, wire, base_url, inner=None):
        self.wire = wire
        self.base = urlsplit(base_url)
        self.inner = inner if inner is not None else httpx.AsyncHTTPTransport(retries=0)
        self.sent = 0
        self.status = None
        self.raw_hash = hashlib.sha256()
        self.raw_bytes = 0
        self.raw_complete = False

    async def handle_async_request(self, request):
        require(
            self.sent == 0 and request.method == "POST" and request.content == self.wire,
            "FREEZE_CHANGED",
        )
        require(
            request.headers.get("host") == self.base.netloc
            and request.extensions.get("sni_hostname") == self.base.hostname
            and request.url.path == self.base.path.rstrip("/") + "/chat/completions"
            and request.url.scheme == "https"
            and (request.url.port or 443) == (self.base.port or 443)
            and ipaddress.ip_address(request.url.host).is_global,
            "TARGET_CHANGED",
        )
        self.sent += 1
        response = await self.inner.handle_async_request(request)
        self.status = response.status_code
        response.stream = RawHashStream(response.stream, self)
        return response

    async def aclose(self):
        await self.inner.aclose()
