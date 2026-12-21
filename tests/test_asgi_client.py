"""The test harness must exercise real ASGI HTTP + lifespan, not mock endpoints."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import asyncio

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response, StreamingResponse


def test_client_runs_lifespan_once_and_propagates_scope_state():
    from asgi_client import asgi_client
    events = []

    @asynccontextmanager
    async def lifespan(app):
        events.append(('start', id(asyncio.get_running_loop())))
        yield {'marker': 'ready'}
        events.append(('stop', id(asyncio.get_running_loop())))

    app = FastAPI(lifespan=lifespan)

    @app.get('/')
    async def home(request: Request):
        return {'marker': request.state.marker, 'loop': id(asyncio.get_running_loop())}

    with asgi_client(app, base_url='https://fixture.invalid') as client:
        result = client.get('/').json()
        assert result['marker'] == 'ready' and result['loop'] == events[0][1]
        assert len(events) == 1
    assert [e[0] for e in events] == ['start', 'stop']
    assert events[0][1] == events[1][1]


def test_client_real_headers_cookies_redirects_body_and_streaming():
    from asgi_client import asgi_client
    app = FastAPI()

    @app.post('/echo')
    async def echo(request: Request):
        return Response(await request.body(), headers={'x-seen': request.headers['x-test']})

    @app.get('/cookie')
    async def cookie():
        response = RedirectResponse('/read-cookie')
        response.set_cookie('one', 'value', secure=True, httponly=True)
        response.set_cookie('two', 'second', secure=True)
        return response

    @app.get('/read-cookie')
    async def read_cookie(request: Request):
        return request.cookies

    @app.get('/stream')
    async def stream():
        async def chunks():
            yield b'one'
            yield b'two'
        return StreamingResponse(chunks())

    with asgi_client(app, base_url='https://fixture.invalid') as client:
        r = client.post('/echo', content=b'actual-bytes', headers={'x-test': 'present'})
        assert r.content == b'actual-bytes' and r.headers['x-seen'] == 'present'
        r = client.get('/cookie')
        assert len(r.history) == 1 and r.json() == {'one': 'value', 'two': 'second'}
        assert len(r.history[0].headers.get_list('set-cookie')) == 2
        with client.stream('GET', '/stream') as r:
            assert b''.join(r.iter_bytes()) == b'onetwo'
        assert client.head('/stream').content == b''


def test_client_propagates_endpoint_errors_and_cleans_up():
    from asgi_client import asgi_client
    events = []

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            events.append('closed')

    app = FastAPI(lifespan=lifespan)

    @app.get('/fail')
    async def fail():
        raise RuntimeError('endpoint exploded')

    with pytest.raises(RuntimeError, match='endpoint exploded'):
        with asgi_client(app) as client:
            client.get('/fail')
    assert events == ['closed']


def test_client_propagates_startup_failure():
    from asgi_client import asgi_client

    @asynccontextmanager
    async def lifespan(app):
        raise RuntimeError('startup failed')
        yield  # pragma: no cover

    with pytest.raises(RuntimeError, match='startup failed'):
        with asgi_client(FastAPI(lifespan=lifespan)):
            pytest.fail('A failed startup must not yield a client')


def test_client_concurrent_requests_share_running_asgi_lifespan():
    from asgi_client import asgi_client
    app = FastAPI()

    @app.get('/{number}')
    async def number(number: int):
        await asyncio.sleep(0)
        return {'number': number}

    with asgi_client(app) as client, ThreadPoolExecutor(max_workers=4) as executor:
        assert list(executor.map(lambda i: client.get(f'/{i}').json()['number'], range(12))) == list(range(12))


def test_shutdown_failure_propagates_and_client_and_portal_close(monkeypatch):
    import asgi_client as harness
    captured = {}
    original = harness._PortalASGITransport.__init__

    def capture(self, app, portal, state):
        captured['portal'] = portal
        original(self, app, portal, state)

    monkeypatch.setattr(harness._PortalASGITransport, '__init__', capture)

    @asynccontextmanager
    async def lifespan(app):
        yield
        raise RuntimeError('shutdown failed')

    with pytest.raises(RuntimeError, match='shutdown failed'):
        with harness.asgi_client(FastAPI(lifespan=lifespan)) as client:
            assert not client.is_closed
    assert client.is_closed
    with pytest.raises(RuntimeError, match='not running'):
        captured['portal'].call(lambda: None)
