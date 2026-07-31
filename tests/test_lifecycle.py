from __future__ import annotations

import asyncio

import pytest
from httpx import AsyncClient

from saveme.lifecycle import ClientRegistry


def make_registry(
    *,
    grace: float = 0.05,
    busy: bool = False,
    hook: object = "default",
    enabled: bool = True,
) -> tuple[ClientRegistry, list[str]]:
    exits: list[str] = []
    request_exit = (lambda: exits.append("exit")) if hook == "default" else hook
    registry = ClientRegistry(
        grace_seconds=grace,
        is_busy=lambda: busy,
        request_exit=request_exit,  # type: ignore[arg-type]
        enabled=enabled,
    )
    return registry, exits


async def settle(registry: ClientRegistry, seconds: float = 0.3) -> None:
    """Give the watchdog time to tick. Its interval is 1s, so tests drive
    _should_exit directly where they can; this is for the wiring tests."""
    await asyncio.sleep(seconds)


# -- connection accounting -------------------------------------------------


async def test_connections_are_counted_not_flagged() -> None:
    """Two tabs open on the same server is ordinary, and closing one of them
    must not look like closing the app."""
    registry, _ = make_registry()
    registry.connect()
    registry.connect()
    assert registry.count == 2

    registry.disconnect()
    assert registry.count == 1
    assert registry._should_exit(_now(registry) + 999) is False


async def test_disconnect_never_goes_negative() -> None:
    registry, _ = make_registry()
    registry.disconnect()
    assert registry.count == 0


def _now(registry: ClientRegistry) -> float:
    return registry._idle_since or 0.0


# -- the exit decision -----------------------------------------------------

# Boundary assertions pin the idle clock to an exactly representable value
# instead of deriving `now` from the live loop clock. `idle_at + grace` is a
# coin flip when idle_at came from loop.time(): for roughly 1% of plausible
# values (a + 10) - a evaluates to 9.999999999999993, not 10, so the `>= grace`
# comparison fails at random. The production comparison is against genuinely
# elapsed time and the watchdog re-ticks every second, so it is unaffected --
# this was only ever a flaw in the arithmetic these tests were doing.
IDLE_AT = 1000.0


def pin_clock(registry: ClientRegistry) -> None:
    assert registry._idle_since is not None, "the idle clock should already be running"
    registry._idle_since = IDLE_AT


async def test_exits_once_the_last_client_has_been_gone_for_the_grace_period() -> None:
    registry, exits = make_registry(grace=10)
    registry.connect()
    registry.disconnect()
    pin_clock(registry)

    assert registry._should_exit(IDLE_AT + 9) is False, "inside the grace period"
    assert registry._should_exit(IDLE_AT + 10) is True


async def test_a_reload_inside_the_grace_period_does_not_exit() -> None:
    """F5 closes the socket and immediately opens a new one."""
    registry, _ = make_registry(grace=10)
    registry.connect()
    registry.disconnect()
    pin_clock(registry)

    registry.connect()  # the reloaded page
    assert registry._should_exit(IDLE_AT + 999) is False


async def test_an_active_download_outlives_the_window() -> None:
    """Closing the browser mid-download must finish the download, not abandon
    it -- the file the user asked for is the whole point."""
    registry, exits = make_registry(grace=1, busy=True)
    registry.connect()
    registry.disconnect()
    pin_clock(registry)

    assert registry._should_exit(IDLE_AT + 3600) is False
    assert exits == []


async def test_the_grace_period_restarts_when_the_queue_drains() -> None:
    """Otherwise the last job finishing would trip an instant exit, since the
    idle clock had been running the whole time it was downloading."""
    busy = True
    exits: list[str] = []
    registry = ClientRegistry(
        grace_seconds=10,
        is_busy=lambda: busy,
        request_exit=lambda: exits.append("exit"),
    )
    registry.connect()
    registry.disconnect()

    assert registry._should_exit(1000.0) is False
    busy = False
    # The clock was pushed to 1000.0 by the busy check above, so the full grace
    # still has to elapse from there.
    assert registry._should_exit(1005.0) is False
    assert registry._should_exit(1010.0) is True


async def test_a_server_that_never_sees_a_browser_still_exits() -> None:
    """Launched with the wrong port, or the browser failed to open: nothing
    ever connects, and without this the process would linger forever."""
    registry, _ = make_registry(grace=10)
    await registry.start()
    try:
        assert registry._idle_since is not None, "the clock starts at boot, not at first connect"
        pin_clock(registry)
        assert registry._should_exit(IDLE_AT + 10) is True
    finally:
        await registry.stop()


# -- disabling -------------------------------------------------------------


async def test_disabled_registry_never_exits() -> None:
    registry, exits = make_registry(grace=0, enabled=False)
    await registry.start()
    registry.connect()
    registry.disconnect()
    await settle(registry)
    await registry.stop()
    assert exits == []


async def test_no_shutdown_hook_disables_the_whole_mechanism() -> None:
    """`uvicorn saveme.app:app` owns the process; saveme must not try to stop
    a server it did not start."""
    registry, _ = make_registry(hook=None)
    assert registry.enabled is False
    assert registry.can_quit is False
    assert registry.quit() is False


async def test_quit_is_idempotent() -> None:
    """The watchdog can fire while a Quit click is in flight."""
    registry, exits = make_registry()
    assert registry.quit() is True
    assert registry.quit() is True
    assert exits == ["exit"], "the server is only asked to stop once"


# -- watchdog wiring -------------------------------------------------------


async def test_the_watchdog_actually_fires() -> None:
    registry, exits = make_registry(grace=0.01)
    await registry.start()
    registry.connect()
    registry.disconnect()
    await settle(registry, 1.4)  # the tick is 1s
    await registry.stop()
    assert exits == ["exit"]


async def test_a_failing_busy_check_does_not_kill_the_server() -> None:
    """A watchdog that dies takes the exit behaviour with it, silently."""

    def explode() -> bool:
        raise RuntimeError("boom")

    registry = ClientRegistry(
        grace_seconds=0.01, is_busy=explode, request_exit=lambda: None
    )
    await registry.start()
    registry.connect()
    registry.disconnect()
    await settle(registry, 1.4)
    assert registry._task is not None and not registry._task.done()
    await registry.stop()


# -- HTTP / WebSocket surface ----------------------------------------------


async def test_health_reports_whether_quitting_is_possible(client: AsyncClient) -> None:
    body = (await client.get("/api/health")).json()
    assert "can_quit" in body


async def test_quit_is_refused_when_saveme_does_not_own_the_server(
    client: AsyncClient,
) -> None:
    """The test app is built by create_app directly, so no shutdown hook was
    ever installed -- exactly the `uvicorn saveme.app:app` case."""
    response = await client.post("/api/quit")
    assert response.status_code == 409
    assert response.json()["code"] == "server_not_ours"


async def test_quit_stops_the_server_when_it_can(client: AsyncClient) -> None:
    stopped: list[str] = []
    app = client._transport.app  # type: ignore[attr-defined]
    app.state.clients._request_exit = lambda: stopped.append("stopped")

    response = await client.post("/api/quit")
    assert response.status_code == 200
    assert response.json()["stopping"] is True
    assert stopped == ["stopped"]


@pytest.mark.parametrize(
    ("headers", "reason"),
    [
        ({"host": "evil.example.com"}, "a rebound DNS name"),
        ({"origin": "http://evil.example.com"}, "a page the user happened to visit"),
    ],
)
async def test_the_socket_rejects_what_the_middleware_would(
    client: AsyncClient, headers: dict[str, str], reason: str
) -> None:
    """WebSockets skip BaseHTTPMiddleware entirely and are exempt from the
    same-origin policy, so the route has to run these checks itself."""
    from saveme.middleware import LocalOriginPolicy

    app = client._transport.app  # type: ignore[attr-defined]
    policy: LocalOriginPolicy = app.state.origin_policy

    allowed = policy.host_allowed(headers.get("host")) and policy.origin_allowed(
        headers.get("origin")
    )
    assert allowed is False, reason


async def test_the_socket_accepts_the_real_ui(client: AsyncClient) -> None:
    app = client._transport.app  # type: ignore[attr-defined]
    policy = app.state.origin_policy
    assert policy.host_allowed("127.0.0.1:8765") is True
    assert policy.origin_allowed("http://localhost:8765") is True


def test_the_socket_tracks_a_real_connection(config_state) -> None:
    """End to end through the actual route: connecting and disconnecting has to
    move the count, or none of the logic above is reachable in production."""
    from fastapi.testclient import TestClient

    from saveme.app import create_app

    app = create_app(config_state)
    # TestClient sends Host: testserver whatever base_url says, and that is
    # (correctly) not on the allowlist -- so spell the real one out.
    local = {"host": "127.0.0.1:8765"}
    with TestClient(app) as test_client:
        assert app.state.clients.count == 0
        with test_client.websocket_connect("/api/ws", headers=local):
            assert app.state.clients.count == 1
            with test_client.websocket_connect("/api/ws", headers=local):
                assert app.state.clients.count == 2, "a second tab"
            assert app.state.clients.count == 1
        assert app.state.clients.count == 0


def test_the_socket_refuses_a_foreign_origin(config_state) -> None:
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from saveme.app import create_app

    app = create_app(config_state)
    with TestClient(app) as test_client:
        with pytest.raises(WebSocketDisconnect), test_client.websocket_connect(
            "/api/ws",
            headers={"host": "127.0.0.1:8765", "origin": "http://evil.example.com"},
        ):
            pass
        assert app.state.clients.count == 0, "a refused socket must not count"
