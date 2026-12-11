"""Local operator access control for PerfPilot Studio.

Studio is never reachable from the public evidence deployment. These checks keep the local
service restricted to the operator's own browser:

- a one-time launch token (printed in a URL *fragment*, so it is never sent to a server or
  written to a log) is exchanged once for a session cookie and a CSRF token;
- every request must carry an exact loopback ``Host`` header (DNS-rebinding defence);
- every state-changing request must come from the same origin and carry the CSRF header;
- there is no CORS support and no permissive default.
"""

from __future__ import annotations

import hmac
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass

COOKIE = "perfpilot_studio"
CSRF_HEADER = "x-perfpilot-csrf"
COOKIE_PATH = "/api/v1/studio"
SAFE_METHODS = frozenset({"GET", "HEAD"})


@dataclass(frozen=True)
class Session:
    sid: str
    csrf: str
    expires: float


class SessionGate:
    """Holds the launch token and at most one operator session."""

    def __init__(
        self,
        port: int,
        *,
        allowed_hosts: frozenset[str] | None = None,
        token_ttl: float = 600.0,
        session_ttl: float = 4 * 3600.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.allowed_hosts = allowed_hosts or frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})
        self._clock = clock
        self._token = secrets.token_urlsafe(32)
        self._token_expires = clock() + token_ttl
        self._token_used = False
        self._session_ttl = session_ttl
        self._session: Session | None = None

    @property
    def launch_token(self) -> str:
        return self._token

    @property
    def session_ttl(self) -> int:
        return int(self._session_ttl)

    def redeem(self, presented: str) -> Session | None:
        """Exchange the one-time launch token for a session. A second redemption fails."""
        valid = (
            not self._token_used
            and self._clock() < self._token_expires
            and hmac.compare_digest(presented.encode(), self._token.encode())
        )
        if not valid:
            return None
        self._token_used = True
        self._session = Session(
            secrets.token_urlsafe(32), secrets.token_urlsafe(32), self._clock() + self._session_ttl
        )
        return self._session

    def session(self, sid: str | None) -> Session | None:
        current = self._session
        if current is None or not sid or self._clock() >= current.expires:
            return None
        return current if hmac.compare_digest(sid.encode(), current.sid.encode()) else None

    def csrf_ok(self, session: Session, presented: str | None) -> bool:
        return bool(presented) and hmac.compare_digest(
            (presented or "").encode(), session.csrf.encode()
        )

    def host_ok(self, host: str | None) -> bool:
        return (host or "").lower() in self.allowed_hosts

    def origin_ok(self, origin: str | None) -> bool:
        return bool(origin) and (origin or "").lower() in {
            f"http://{h}" for h in self.allowed_hosts
        }
