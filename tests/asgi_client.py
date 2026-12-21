"""Synchronous test facade using public HTTPX/AnyIO APIs, with real app lifespan.

HTTP-only and buffered responses, like the existing suite's TestClient usage.
No network fallback, exception swallowing, warning filters or patched dependencies.
"""
from contextlib import contextmanager

import httpx
from anyio.from_thread import start_blocking_portal


class _PortalASGITransport(httpx.BaseTransport):
    def __init__(self, app, portal, lifespan_state):
        self.portal = portal

        async def with_state(scope, receive, send):
            scope['state'] = dict(lifespan_state)
            await app(scope, receive, send)

        self.transport = httpx.ASGITransport(app=with_state, raise_app_exceptions=True)

    def handle_request(self, request):
        body = request.read()

        async def send():
            async_request = httpx.Request(request.method, request.url, headers=request.headers,
                                         content=body, extensions=request.extensions)
            response = await self.transport.handle_async_request(async_request)
            try:
                content = await response.aread()
                return httpx.Response(response.status_code, headers=response.headers,
                                      content=content, extensions=response.extensions)
            finally:
                await response.aclose()

        return self.portal.call(send)

    def close(self):
        self.portal.call(self.transport.aclose)


@contextmanager
def asgi_client(app, base_url='https://fixture.invalid'):
    # A single event-loop thread serves lifespan plus every request, including
    # concurrent callers. Contexts unwind client -> lifespan -> portal on error.
    with start_blocking_portal() as portal:
        with portal.wrap_async_context_manager(app.router.lifespan_context(app)) as state:
            transport = _PortalASGITransport(app, portal, state or {})
            with httpx.Client(transport=transport, base_url=base_url, follow_redirects=True) as client:
                yield client
