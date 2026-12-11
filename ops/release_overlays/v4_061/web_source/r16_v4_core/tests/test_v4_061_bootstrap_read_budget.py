import asyncio

from v4_core.api.app import _ArchiveReadBudget


def test_bootstrap_reads_share_archive_budget_through_response_send():
    async def simulate():
        entered = asyncio.Event()
        release = asyncio.Event()
        observed = []

        async def app(scope, receive, send):
            await send(scope["path"])

        async def send(path):
            observed.append(path)
            if path == "/api/v4/preselection-pools":
                entered.set()
                await release.wait()

        async def get(path):
            await guarded({"type": "http", "method": "GET", "path": path}, None, send)

        guarded = _ArchiveReadBudget(app)
        pool = "/api/v4/preselection-pools"
        bootstrap = [
            "/api/v1/runs/date-list",
            "/api/v4/research/wechat/materials/mentions",
            "/api/v4/runtime-graph/frontend-build",
            "/api/v4/research/workbench/days",
        ]
        # A long-lived SSE connection must not hold or queue for the archive budget.
        event_stream = "/api/v4/research/workbench/days/2026-12-10/events"

        first = asyncio.create_task(get(pool))
        await entered.wait()
        home = [asyncio.create_task(get(path)) for path in bootstrap]
        stream = asyncio.create_task(get(event_stream))
        try:
            await asyncio.wait_for(stream, timeout=1)
            assert observed == [pool, event_stream]
        finally:
            release.set()
            await asyncio.gather(first, *home)

        assert observed == [pool, event_stream, *bootstrap]

    asyncio.run(simulate())


def test_archive_asgi_budget_rejects_writes_before_dispatch():
    async def run():
        async def app(*_args):
            raise AssertionError("write reached the archive router")

        sent = []

        async def send(message):
            sent.append(message)

        await _ArchiveReadBudget(app)(
            {"type": "http", "method": "POST", "path": "/api/v4/events/publish"}, None, send,
        )
        assert sent[0]["status"] == 405
        assert sent[1]["body"] == b"read-only archive replay"

    asyncio.run(run())


def test_finite_http11_archive_connection_closes_without_affecting_sse_or_http2():
    async def reply(http_version, content_type, content):
        sent = []

        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", content_type)]})
            await send({"type": "http.response.body", "body": content})

        async def send(message):
            sent.append(message)

        await _ArchiveReadBudget(app)({"type": "http", "method": "GET", "path": "/archive",
                                       "http_version": http_version}, None, send)
        assert sent[0]["status"] == 200 and sent[1]["body"] == content
        return dict(sent[0]["headers"])

    finite = asyncio.run(reply("1.1", b"application/json", b"{}"))
    events = asyncio.run(reply("1.1", b"text/event-stream; charset=utf-8", b": heartbeat\n\n"))
    http2 = asyncio.run(reply("2", b"application/json", b"{}"))
    assert finite[b"connection"] == b"close"
    assert b"connection" not in events
    assert b"connection" not in http2
