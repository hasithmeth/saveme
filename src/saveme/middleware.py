"""Local-only request guards.

saveme has no authentication: anything that can reach the port can queue
downloads and (without these checks) repoint the download directory. Two
distinct attacks need two distinct defenses.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .config import Settings

MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]", "::1")


def _allowed_origins(settings: Settings) -> frozenset[str]:
    origins = set()
    for host in _LOOPBACK_HOSTS:
        origins.add(f"http://{host}:{settings.port}")
        origins.add(f"https://{host}:{settings.port}")
    if not settings.is_loopback:
        origins.add(f"http://{settings.host}:{settings.port}")
    # The page a phone loads over the LAN is served from that IP, so its own
    # fetches carry it as Origin.
    for host in settings.extra_allowed_hosts:
        origins.add(f"http://{host}:{settings.port}")
        origins.add(f"https://{host}:{settings.port}")
    return frozenset(origins)


def _allowed_hosts(settings: Settings) -> frozenset[str]:
    hosts = set(_LOOPBACK_HOSTS)
    hosts.add(settings.host)
    # Opt-in additions, so a phone on the LAN can reach the app. Kept explicit
    # rather than "any private IP": the allowlist is the anti-rebinding
    # defence, and a wildcard would quietly remove it.
    hosts.update(settings.extra_allowed_hosts)
    # Host headers carry the port; compare on the hostname part only.
    return frozenset(hosts)


class LocalOriginPolicy:
    """The Host and Origin rules, separated from the middleware that applies them.

    The WebSocket route needs exactly these checks and cannot get them from the
    middleware: BaseHTTPMiddleware only ever sees `http` scopes, so a socket
    bypasses it completely. Worse, the browser same-origin policy does not
    apply to WebSockets at all -- any page the user happens to visit can open
    one to localhost without so much as a preflight. The socket has to police
    itself, and it should do it with the same allowlists as everything else.
    """

    def __init__(self, settings: Settings) -> None:
        self.origins = _allowed_origins(settings)
        self.hosts = _allowed_hosts(settings)

    @staticmethod
    def hostname(header: str) -> str:
        value = header.strip()
        if value.startswith("["):  # IPv6 literal: [::1]:8765
            end = value.find("]")
            return value[: end + 1] if end != -1 else value
        return value.split(":", 1)[0]

    def host_allowed(self, header: str | None) -> bool:
        return not header or self.hostname(header) in self.hosts

    def origin_allowed(self, origin: str | None) -> bool:
        # A missing Origin is allowed: non-browser clients (curl, the test
        # suite) omit it, and browsers always send it on cross-origin writes.
        return not origin or origin in self.origins


class LocalOriginMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, settings: Settings) -> None:
        super().__init__(app)
        self._policy = LocalOriginPolicy(settings)

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # Host allowlist defeats DNS rebinding, which an Origin check alone
        # does not: a rebound name sends a same-origin Origin header.
        if not self._policy.host_allowed(request.headers.get("host")):
            return JSONResponse(
                status_code=403,
                content={
                    "code": "forbidden_host",
                    "message": "Unrecognized Host header. saveme only serves localhost.",
                    "detail": None,
                },
            )

        # Origin check defeats classic CSRF from any page the user visits.
        if request.method in MUTATING_METHODS and not self._policy.origin_allowed(
            request.headers.get("origin")
        ):
            return JSONResponse(
                status_code=403,
                content={
                    "code": "forbidden_origin",
                    "message": "Cross-origin requests are not allowed.",
                    "detail": None,
                },
            )

        return await call_next(request)
