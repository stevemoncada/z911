"""Clerk-backed identity for the host page and the MCP clue editor.

One Clerk instance (Ayla's) is the identity provider for both, and one allowlist of Clerk user ids
(``MAD_XIX_HOST_USERS``) decides who may host or edit clues. Clerk authenticates; the allowlist
authorizes (sign-up on the instance is open, so a valid Clerk user alone means nothing).

Host page (browser):
    ``/mad-xix/auth/login`` runs an OAuth 2 authorization-code + PKCE login against Clerk (a
    confidential OAuth application registered for this game), ``/mad-xix/auth/callback`` exchanges
    the code, reads ``/oauth/userinfo`` and sets an HttpOnly signed session cookie (``Secure`` when
    the public URL is https). ``/mad-xix/auth/me`` tells the page who is signed in and whether
    they may host; ``/mad-xix/auth/logout`` clears the cookie. The WebSocket upgrade reads the
    same cookie (see ``host_user_from_cookies``).

MCP (``/mcp``, bearer tokens):
    Clients discover Clerk through ``/.well-known/oauth-protected-resource`` (RFC 9728) and do
    dynamic client registration + PKCE there. ``McpAuth`` answers 401 + ``WWW-Authenticate:
    Bearer resource_metadata=...`` without a valid token and 403 for a valid token whose user is
    not allowlisted (a 401 would make clients re-run OAuth forever). ``TokenVerifier`` accepts
    Clerk OAuth access tokens in both formats: JWTs (``typ: at+jwt``) are checked locally against
    the instance JWKS; opaque tokens through the Backend API's verify endpoint.

Reference implementation (TypeScript): ``~/ayla/server/mcp/auth.ts`` and ``clerk-metadata.ts``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import jwt
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = logging.getLogger("mad_xix.auth")

CLERK_API = "https://api.clerk.com/v1"
SESSION_COOKIE = "madxix_host"
LOGIN_COOKIE = "madxix_login"  # PKCE verifier + state for one login round trip
SESSION_TTL = 14 * 24 * 3600.0
LOGIN_TTL = 10 * 60.0
LOGIN_SCOPES = "openid profile email"
TOKEN_CACHE_TTL = 60.0  # seconds a verified MCP token is trusted without re-checking Clerk
NEGATIVE_CACHE_TTL = 60.0  # seconds a rejected token is rejected without asking Clerk again
OPAQUE_PREFIX = "oat_"  # Clerk's opaque OAuth access tokens; anything else never reaches Clerk
VERIFY_WINDOW = 60.0  # at most VERIFY_MAX Backend API verify calls per window (Ayla's key!)
VERIFY_MAX = 30
VERIFY_CONCURRENCY = 4
MIN_SESSION_SECRET = 32  # bytes
JWKS_TTL = 3600.0
JWKS_MIN_REFRESH = 30.0  # don't refetch JWKS for unknown kids more often than this

CALLBACK_PATH = "/mad-xix/auth/callback"
HOST_PAGE = "/mad-xix/host"
PROTECTED_RESOURCE_PATH = "/.well-known/oauth-protected-resource"


@dataclass(frozen=True)
class AuthConfig:
    publishable_key: str  # pk_live_/pk_test_: encodes the Clerk Frontend API host
    secret_key: str  # sk_…: Backend API (opaque token verification)
    oauth_client_id: str  # the confidential OAuth app used for host sign-in
    oauth_client_secret: str
    session_secret: str  # HMAC key for the session/login cookies
    public_url: str  # e.g. https://z911empire.com (no trailing slash)
    host_users: frozenset[str]  # allowlisted Clerk user ids (host role + MCP)

    @property
    def issuer(self) -> str:
        return clerk_frontend_api(self.publishable_key)

    @property
    def secure_cookies(self) -> bool:
        return self.public_url.startswith("https://")

    @property
    def mcp_resource(self) -> str:
        return f"{self.public_url}/mcp"

    @property
    def resource_metadata_url(self) -> str:
        return f"{self.public_url}{PROTECTED_RESOURCE_PATH}"

    def allowed(self, user_id: str | None) -> bool:
        return user_id is not None and user_id in self.host_users


def clerk_frontend_api(publishable_key: str) -> str:
    """``pk_live_<base64("clerk.example.com$")>`` -> ``https://clerk.example.com``."""
    try:
        _, _, encoded = publishable_key.split("_", 2)
        host = base64.b64decode(encoded + "=" * (-len(encoded) % 4)).decode().rstrip("$")
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError("CLERK_PUBLISHABLE_KEY is not a Clerk publishable key") from e
    if not host or "/" in host:
        raise ValueError("CLERK_PUBLISHABLE_KEY is not a Clerk publishable key")
    return f"https://{host}"


def parse_user_list(raw: str) -> frozenset[str]:
    return frozenset(u.strip() for u in raw.split(",") if u.strip())


# ---- signed cookies --------------------------------------------------------------------------


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def sign(secret: str, payload: Mapping[str, Any], *, purpose: str) -> str:
    body = _b64(json.dumps({**payload, "p": purpose}, separators=(",", ":")).encode())
    mac = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    return f"{body}.{_b64(mac)}"


def unsign(
    secret: str, value: str | None, *, purpose: str, now: float | None = None
) -> dict[str, Any] | None:
    """The payload if ``value`` is ours, for ``purpose``, and unexpired; else ``None``."""
    if not value or value.count(".") != 1:
        return None
    body, mac = value.split(".")
    want = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    try:
        if not hmac.compare_digest(_unb64(mac), want):
            return None
        payload = json.loads(_unb64(body))
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or payload.get("p") != purpose:
        return None
    exp = payload.get("exp")
    if not isinstance(exp, int | float) or exp < (time.time() if now is None else now):
        return None
    return payload


@dataclass(frozen=True)
class HostSession:
    user_id: str
    email: str
    name: str


def make_session_cookie(
    config: AuthConfig, session: HostSession, *, now: float | None = None
) -> str:
    exp = (time.time() if now is None else now) + SESSION_TTL
    payload = {"sub": session.user_id, "email": session.email, "name": session.name, "exp": exp}
    return sign(config.session_secret, payload, purpose="session")


def read_session(config: AuthConfig, cookies: Mapping[str, str]) -> HostSession | None:
    payload = unsign(config.session_secret, cookies.get(SESSION_COOKIE), purpose="session")
    if payload is None or not isinstance(payload.get("sub"), str):
        return None
    return HostSession(
        user_id=payload["sub"],
        email=str(payload.get("email") or ""),
        name=str(payload.get("name") or ""),
    )


def same_origin(headers: Headers) -> bool:
    """False when the browser says the request came from another site."""
    origin = headers.get("origin")
    if origin and urlsplit(origin).netloc != headers.get("host", ""):
        return False
    return headers.get("sec-fetch-site", "same-origin") in ("same-origin", "none")


def host_user_from_cookies(
    config: AuthConfig, headers: Headers, cookies: Mapping[str, str]
) -> str | None:
    """The allowlisted Clerk user id behind a WebSocket upgrade, else ``None``.

    Cross-site pages can't ride the cookie: if the browser sent an ``Origin``, its host must be
    the one the socket was opened on.
    """
    if not same_origin(headers):
        return None
    session = read_session(config, cookies)
    if session is None or not config.allowed(session.user_id):
        return None
    return session.user_id


# ---- host sign-in routes ---------------------------------------------------------------------


class HostLogin:
    """``/mad-xix/auth/*``: server-side OAuth (code + PKCE) against Clerk, then a session cookie."""

    def __init__(self, config: AuthConfig, http: Callable[[], httpx.AsyncClient]) -> None:
        self.config = config
        self._http = http

    def _cookie_kwargs(self, path: str = "/") -> dict[str, Any]:
        return {
            "httponly": True,
            "secure": self.config.secure_cookies,
            "samesite": "lax",
            "path": path,
        }

    @property
    def redirect_uri(self) -> str:
        return f"{self.config.public_url}{CALLBACK_PATH}"

    async def login(self, request: Request) -> Response:
        nxt = request.query_params.get("next", HOST_PAGE)
        if not nxt.startswith("/mad-xix") or "\\" in nxt:
            nxt = HOST_PAGE
        if request.url.netloc != urlsplit(self.config.public_url).netloc:
            # The login cookie must live on the origin Clerk will redirect back to (e.g. www ->
            # apex, localhost -> 127.0.0.1), or the callback can't find it.
            target = f"{self.config.public_url}/mad-xix/auth/login?{urlencode({'next': nxt})}"
            return RedirectResponse(target, 302, headers={"Cache-Control": "no-store"})
        verifier = secrets.token_urlsafe(48)
        state = secrets.token_urlsafe(24)
        challenge = _b64(hashlib.sha256(verifier.encode()).digest())
        params = {
            "response_type": "code",
            "client_id": self.config.oauth_client_id,
            "redirect_uri": self.redirect_uri,
            "scope": LOGIN_SCOPES,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        resp = RedirectResponse(f"{self.config.issuer}/oauth/authorize?{urlencode(params)}", 302)
        login = sign(
            self.config.session_secret,
            {"state": state, "verifier": verifier, "next": nxt, "exp": time.time() + LOGIN_TTL},
            purpose="login",
        )
        resp.set_cookie(LOGIN_COOKIE, login, max_age=int(LOGIN_TTL), **self._cookie_kwargs())
        resp.headers["Cache-Control"] = "no-store"
        return resp

    async def callback(self, request: Request) -> Response:
        pending = unsign(
            self.config.session_secret, request.cookies.get(LOGIN_COOKIE), purpose="login"
        )
        q = request.query_params
        if q.get("error"):
            return self._back(f"Clerk said: {q.get('error')}")
        code, state = q.get("code"), q.get("state")
        if pending is None or not code or not state:
            return self._back("sign-in expired; try again")
        if not hmac.compare_digest(str(pending.get("state")), state):
            return self._back("sign-in state mismatch; try again")
        try:
            session = await self._exchange(code, str(pending["verifier"]))
        except (httpx.HTTPError, ValueError, KeyError) as e:
            log.warning("host sign-in failed: %s", e)
            return self._back("sign-in failed; try again")
        if not self.config.allowed(session.user_id):
            # Not a secret, and the way to learn your id the first time: copy it into the env.
            log.warning(
                "host sign-in by %s (%s): not in MAD_XIX_HOST_USERS", session.user_id, session.email
            )
        resp = RedirectResponse(str(pending.get("next") or HOST_PAGE), 302)
        resp.set_cookie(
            SESSION_COOKIE,
            make_session_cookie(self.config, session),
            max_age=int(SESSION_TTL),
            **self._cookie_kwargs(),
        )
        resp.delete_cookie(LOGIN_COOKIE, **self._cookie_kwargs())
        return resp

    async def _exchange(self, code: str, verifier: str) -> HostSession:
        http = self._http()
        token = await http.post(
            f"{self.config.issuer}/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri,
                "code_verifier": verifier,
            },
            auth=(self.config.oauth_client_id, self.config.oauth_client_secret),
        )
        token.raise_for_status()
        access = token.json()["access_token"]
        info = await http.get(
            f"{self.config.issuer}/oauth/userinfo", headers={"Authorization": f"Bearer {access}"}
        )
        info.raise_for_status()
        u = info.json()
        sub = u.get("sub") or u.get("user_id")
        if not isinstance(sub, str) or not sub:
            raise ValueError("userinfo has no subject")
        name = u.get("name") or " ".join(
            str(p) for p in (u.get("given_name"), u.get("family_name")) if p
        )
        return HostSession(user_id=sub, email=str(u.get("email") or ""), name=str(name or ""))

    def _back(self, message: str) -> Response:
        resp = RedirectResponse(f"{HOST_PAGE}?{urlencode({'auth_error': message})}", 302)
        resp.delete_cookie(LOGIN_COOKIE, **self._cookie_kwargs())
        return resp

    async def logout(self, request: Request) -> Response:
        """POST only (a form on the host page); cross-site posts are refused."""
        if not same_origin(request.headers):
            return JSONResponse({"error": "cross-site request"}, status_code=403)
        resp = RedirectResponse(HOST_PAGE, 303)
        resp.delete_cookie(SESSION_COOKIE, **self._cookie_kwargs())
        return resp

    async def me(self, request: Request) -> Response:
        session = read_session(self.config, request.cookies)
        body: dict[str, Any] = {"signed_in": session is not None, "host": False}
        if session is not None:
            body |= {
                "host": self.config.allowed(session.user_id),
                "user_id": session.user_id,
                "email": session.email,
                "name": session.name,
            }
        return JSONResponse(body, headers={"Cache-Control": "no-store"})


# ---- MCP bearer tokens -----------------------------------------------------------------------


class TokenVerifier:
    """Clerk OAuth access token -> Clerk user id (or ``None``).

    The Backend API call uses Ayla's production secret key, so unauthenticated junk must not be
    able to burn its rate limit: only ``oat_``-prefixed tokens are sent, results (good and bad)
    are cached, and calls are capped per window and in flight.

    Tokens issued to the host sign-in OAuth app are refused (they were minted for the browser
    login, not for MCP). Residual risk: Clerk doesn't bind access tokens to a resource, so a token
    the allowlisted user granted to *another* client on this Clerk instance (e.g. Ayla's MCP
    connector) is also accepted here. Only the allowlisted user's own grants can do that.
    """

    def __init__(
        self,
        config: AuthConfig,
        http: Callable[[], httpx.AsyncClient],
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self._http = http
        self._clock = clock
        # sha256(token) -> (user or None for rejected, valid until)
        self._cache: dict[str, tuple[str | None, float]] = {}
        self._jwks: dict[str, jwt.PyJWK] = {}
        self._jwks_at = -1e18
        self._verify_times: list[float] = []
        self._verify_slots = asyncio.Semaphore(VERIFY_CONCURRENCY)

    async def verify(self, token: str) -> str | None:
        now = self._clock()
        key = hashlib.sha256(token.encode()).hexdigest()
        hit = self._cache.get(key)
        if hit is not None and hit[1] > now:
            return hit[0]
        if token.count(".") == 2:
            verify = self._verify_jwt
        elif token.startswith(OPAQUE_PREFIX) and len(token) <= 512:
            verify = self._verify_opaque
        else:
            return None  # not something Clerk issues: no network call, nothing cached
        try:
            user, exp, client = await verify(token)
        except _RateLimited:
            return None  # transient: don't cache
        except (httpx.HTTPError, jwt.PyJWTError, ValueError, KeyError, TypeError) as e:
            log.info("MCP bearer rejected: %s", e)
            user, exp, client = None, 0.0, None
        if user is not None and client == self.config.oauth_client_id:
            log.warning("MCP bearer from the host sign-in OAuth app refused (%s)", user)
            user = None
        if len(self._cache) > 5000:
            self._cache = {k: v for k, v in self._cache.items() if v[1] > now}
            if len(self._cache) > 5000:
                self._cache.clear()
        valid = min(now + TOKEN_CACHE_TTL, exp) if user else now + NEGATIVE_CACHE_TTL
        self._cache[key] = (user, valid)
        return user

    async def _verify_jwt(self, token: str) -> tuple[str | None, float, str | None]:
        header = jwt.get_unverified_header(token)
        # Only OAuth access tokens: Clerk session JWTs are signed by the same key.
        if str(header.get("typ", "")).lower() not in ("at+jwt", "application/at+jwt"):
            return None, 0.0, None
        key = await self._signing_key(str(header.get("kid", "")))
        if key is None:
            return None, 0.0, None
        claims = jwt.decode(
            token,
            key=key,
            algorithms=["RS256"],
            issuer=self.config.issuer,
            options={"require": ["exp", "sub", "iss"], "verify_aud": False},
            leeway=5,
        )
        client = claims.get("client_id") or claims.get("azp")
        return str(claims["sub"]), float(claims["exp"]), None if client is None else str(client)

    async def _signing_key(self, kid: str) -> jwt.PyJWK | None:
        now = self._clock()
        stale = now - self._jwks_at > JWKS_TTL
        if stale or (kid not in self._jwks and now - self._jwks_at > JWKS_MIN_REFRESH):
            r = await self._http().get(f"{self.config.issuer}/.well-known/jwks.json")
            r.raise_for_status()
            keys = jwt.PyJWKSet.from_dict(r.json()).keys
            self._jwks = {str(k.key_id): k for k in keys}
            self._jwks_at = now
        return self._jwks.get(kid)

    async def _verify_opaque(self, token: str) -> tuple[str | None, float, str | None]:
        now = self._clock()
        self._verify_times = [t for t in self._verify_times if t > now - VERIFY_WINDOW]
        if len(self._verify_times) >= VERIFY_MAX:
            log.warning("Clerk token verify budget exhausted; rejecting bearer for now")
            raise _RateLimited
        self._verify_times.append(now)
        async with self._verify_slots:
            r = await self._http().post(
                f"{CLERK_API}/oauth_applications/access_tokens/verify",
                json={"access_token": token},
                headers={"Authorization": f"Bearer {self.config.secret_key}"},
            )
        if r.status_code in (400, 401, 404, 422):
            return None, 0.0, None
        r.raise_for_status()
        d = r.json()
        if d.get("revoked") or d.get("expired") or not isinstance(d.get("subject"), str):
            return None, 0.0, None
        exp = d.get("expiration")
        if isinstance(exp, int | float) and not isinstance(exp, bool):
            expires = float(exp) / 1000 if exp > 1e11 else float(exp)  # Clerk uses unix ms
        else:
            expires = self._clock() + 3600
        if expires <= self._clock():
            return None, 0.0, None
        client = d.get("client_id")
        return str(d["subject"]), expires, None if client is None else str(client)


class _RateLimited(Exception):
    pass


def protected_resource_metadata(config: AuthConfig) -> dict[str, Any]:
    """RFC 9728 metadata naming Clerk as the authorization server (same shape as Ayla's)."""
    iss = config.issuer
    return {
        "resource": config.mcp_resource,
        "authorization_servers": [iss],
        "token_types_supported": ["urn:ietf:params:oauth:token-type:access_token"],
        "token_introspection_endpoint": f"{iss}/oauth/token",
        "token_introspection_endpoint_auth_methods_supported": [
            "client_secret_post",
            "client_secret_basic",
        ],
        "jwks_uri": f"{iss}/.well-known/jwks.json",
        "authorization_data_types_supported": ["oauth_scope"],
        "authorization_data_locations_supported": ["header", "body"],
        "key_challenges_supported": [
            {
                "challenge_type": "urn:ietf:params:oauth:pkce:code_challenge",
                "challenge_algs": ["S256"],
            }
        ],
        "bearer_methods_supported": ["header"],
        "resource_name": "MAD XIX clue editor",
        "service_documentation": "https://clerk.com/docs",
    }


CORS_HEADERS = {
    "access-control-allow-origin": "*",
    "access-control-allow-headers": "authorization, content-type, mcp-session-id, "
    "mcp-protocol-version, last-event-id",
    "access-control-expose-headers": "www-authenticate, mcp-session-id",
}


class WellKnown:
    """``/.well-known/oauth-protected-resource[/mcp]`` and an ``oauth-authorization-server``
    mirror of Clerk's (for clients that look for it on the resource's origin)."""

    def __init__(self, config: AuthConfig, http: Callable[[], httpx.AsyncClient]) -> None:
        self.config = config
        self._http = http
        self._as_cache: tuple[dict[str, Any], float] | None = None

    async def protected_resource(self, _request: Request) -> Response:
        return JSONResponse(
            protected_resource_metadata(self.config),
            headers={**CORS_HEADERS, "Cache-Control": "no-store"},
        )

    async def authorization_server(self, _request: Request) -> Response:
        now = time.time()
        if self._as_cache is None or self._as_cache[1] < now:
            try:
                r = await self._http().get(
                    f"{self.config.issuer}/.well-known/oauth-authorization-server"
                )
                r.raise_for_status()
                self._as_cache = (dict(r.json()), now + 3600)
            except (httpx.HTTPError, ValueError) as e:
                log.error("could not fetch Clerk authorization server metadata: %s", e)
                return JSONResponse(
                    {"error": "could not fetch authorization server metadata"},
                    status_code=502,
                    headers=CORS_HEADERS,
                )
        return JSONResponse(
            self._as_cache[0], headers={**CORS_HEADERS, "Cache-Control": "no-store"}
        )


class McpAuth:
    """ASGI guard in front of the MCP transport: bearer token -> allowlisted Clerk user."""

    def __init__(self, app: ASGIApp, config: AuthConfig, verifier: TokenVerifier) -> None:
        self.app = app
        self.config = config
        self.verifier = verifier

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope["method"] == "OPTIONS":
            await self._reply(send, 204, {"access-control-allow-methods": "GET, POST, DELETE"})
            return
        auth = Headers(scope=scope).get("authorization", "")
        scheme, _, token = auth.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            await self._unauthorized(send, invalid=False)
            return
        user = await self.verifier.verify(token.strip())
        if user is None:
            await self._unauthorized(send, invalid=True)
            return
        if not self.config.allowed(user):
            # 403, not 401: a 401 makes MCP clients discard the token and redo OAuth forever.
            log.warning("MCP access denied: %s is not in MAD_XIX_HOST_USERS", user)
            await self._reply(send, 403, {}, {"error": "forbidden"})
            return
        scope.setdefault("state", {})["clerk_user_id"] = user

        async def send_with_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers += [(k.encode(), v.encode()) for k, v in CORS_HEADERS.items()]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_cors)

    async def _unauthorized(self, send: Send, *, invalid: bool) -> None:
        value = f'Bearer realm="mad-xix", resource_metadata="{self.config.resource_metadata_url}"'
        if invalid:
            value += ', error="invalid_token"'
        await self._reply(send, 401, {"www-authenticate": value}, {"error": "unauthorized"})

    @staticmethod
    async def _reply(
        send: Send, status: int, headers: Mapping[str, str], body: Mapping[str, Any] | None = None
    ) -> None:
        raw = b"" if body is None else json.dumps(body).encode()
        all_headers = {**CORS_HEADERS, **headers, "cache-control": "no-store"}
        if body is not None:
            all_headers["content-type"] = "application/json"
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [(k.encode(), v.encode()) for k, v in all_headers.items()],
            }
        )
        await send({"type": "http.response.body", "body": raw})
