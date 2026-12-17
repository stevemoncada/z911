"""A fake Clerk for tests: local RSA keys, a JWKS, OAuth token/userinfo and Backend API verify."""

from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from mad_xix.auth import AuthConfig, HostSession, make_session_cookie

FAPI_HOST = "clerk.test.example"
ISSUER = f"https://{FAPI_HOST}"
PUBLISHABLE_KEY = "pk_test_" + base64.b64encode(f"{FAPI_HOST}$".encode()).decode()
STEVE = "user_steve"
STRANGER = "user_stranger"
KID = "test-key"


def auth_config(public_url: str = "http://127.0.0.1:8911") -> AuthConfig:
    return AuthConfig(
        publishable_key=PUBLISHABLE_KEY,
        secret_key="sk_test_fake",
        oauth_client_id="client-id",
        oauth_client_secret="client-secret",
        session_secret="session-secret-for-tests",
        public_url=public_url,
        host_users=frozenset({STEVE}),
    )


def session_cookie(user: str = STEVE, config: AuthConfig | None = None) -> str:
    cfg = config or auth_config()
    return make_session_cookie(cfg, HostSession(user_id=user, email=f"{user}@x.test", name=user))


@dataclass
class FakeClerk:
    """Routes for an ``httpx.MockTransport``. Mint tokens with ``jwt_token`` / ``opaque``."""

    key: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    opaque_tokens: dict[str, dict[str, Any]] = field(default_factory=dict)
    codes: dict[str, str] = field(default_factory=dict)  # auth code -> user id
    requests: list[httpx.Request] = field(default_factory=list)
    jwks_fetches: int = 0
    verify_calls: int = 0

    def jwt_token(
        self,
        sub: str = STEVE,
        *,
        typ: str = "at+jwt",
        iss: str = ISSUER,
        exp_in: float = 3600,
        kid: str = KID,
        key: rsa.RSAPrivateKey | None = None,
        client_id: str = "dcr-client",
    ) -> str:
        now = int(time.time())
        claims = {"sub": sub, "iss": iss, "iat": now, "exp": now + int(exp_in)}
        claims["client_id"] = client_id
        return jwt.encode(
            claims, key or self.key, algorithm="RS256", headers={"kid": kid, "typ": typ}
        )

    def opaque(self, sub: str = STEVE, **extra: Any) -> str:
        token = f"oat_{len(self.opaque_tokens)}_{sub}"
        exp_ms = int((time.time() + 3600) * 1000)
        self.opaque_tokens[token] = {
            "subject": sub,
            "revoked": False,
            "expired": False,
            "expiration": exp_ms,
            "client_id": "dcr-client",
        } | extra
        return token

    def jwks(self) -> dict[str, Any]:
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        return {"keys": [jwk | {"kid": KID, "alg": "RS256", "use": "sig"}]}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if url == f"{ISSUER}/.well-known/jwks.json":
            self.jwks_fetches += 1
            return httpx.Response(200, json=self.jwks())
        if url == f"{ISSUER}/.well-known/oauth-authorization-server":
            return httpx.Response(200, json={"issuer": ISSUER, "registration_endpoint": "r"})
        if url == "https://api.clerk.com/v1/oauth_applications/access_tokens/verify":
            self.verify_calls += 1
            assert request.headers["authorization"] == "Bearer sk_test_fake"
            body = json.loads(request.content)
            data = self.opaque_tokens.get(body["access_token"])
            if data is None:
                return httpx.Response(404, json={"errors": [{"code": "not_found"}]})
            return httpx.Response(200, json=data)
        if url == f"{ISSUER}/oauth/token":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            user = self.codes.get(form.get("code", ""))
            if user is None or not form.get("code_verifier"):
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"access_token": f"login-{user}", "token_type": "B"})
        if url == f"{ISSUER}/oauth/userinfo":
            user = request.headers["authorization"].removeprefix("Bearer login-")
            return httpx.Response(
                200, json={"sub": user, "email": f"{user}@x.test", "name": user.title()}
            )
        return httpx.Response(599, text=f"unexpected request {url}")

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
