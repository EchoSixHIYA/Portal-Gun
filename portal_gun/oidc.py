"""Confidential OIDC code flow. Provider tokens only live during the callback."""
from __future__ import annotations

import asyncio
import base64
import hmac
import ipaddress
import json
import os
import secrets
import socket
import ssl
import time
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import parse_qsl, quote_plus, urlsplit

import httpx
from authlib.oauth2.rfc6749.parameters import prepare_grant_uri
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from authlib.oidc.core import CodeIDToken
from fastapi import Request, Response
from fastapi.responses import RedirectResponse
from joserfc import jwt
from joserfc.jwk import KeySet
from nacl.exceptions import CryptoError
from nacl.public import Box, PrivateKey, PublicKey

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool

from .state import Problem, seal, unseal

CALLBACK = "/auth/oidc/callback"
TTL = 300
LAN_NETWORKS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))


def lan_address(address):
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in net for net in LAN_NETWORKS)


def callback_mode(origin):
    """Classify only the operator-configured site, never a redirect or an incoming Host."""
    site = urlsplit(origin)
    if site.scheme == "https":
        return "https"
    if site.scheme != "http" or not site.hostname:
        return "blocked"
    if site.hostname in {"127.0.0.1", "localhost"}:
        return "loopback"
    try:
        private = lan_address(site.hostname)
    except ValueError:
        try:
            results = socket.getaddrinfo(site.hostname, None, type=socket.SOCK_STREAM)
            private = bool(results) and all(lan_address(row[4][0]) for row in results)
        except (ValueError, OSError):
            return "blocked"
    return "lan" if private else "blocked"


async def current_mode(origin):
    try:
        return await asyncio.wait_for(asyncio.to_thread(callback_mode, origin), 3)
    except TimeoutError:
        return "blocked"


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    enabled: StrictBool = False
    label: str = Field(default="使用 OpenID 登录", min_length=1, max_length=42)
    issuer: str = Field(default="", max_length=512)
    client: str = Field(default="", max_length=512)
    secret: SecretStr = Field(default=SecretStr(""), max_length=4096)
    scope: Literal["openid", "openid profile"] = "openid"
    allow_new: StrictBool = True
    prompt_login: StrictBool = False
    redirect: str = Field(default="", max_length=1024)


class Upload(BaseModel):
    sender: str = Field(max_length=44)
    nonce: str = Field(max_length=32)
    ciphertext: str = Field(max_length=49152, repr=False)


class Submission(Preferences):
    secret_box: Upload | None = None

    def unpack(self, session, allow_plain):
        data = Preferences(**self.model_dump(exclude={"secret_box"}))
        if self.secret_box is None:
            if data.secret.get_secret_value() and not allow_plain:
                raise Problem("当前连接不能明文提交密钥，请刷新页面或使用 HTTPS")
            return data
        if not session.oidc_upload or data.secret.get_secret_value():
            raise Problem("密钥上传会话已变化，请刷新后重试")
        upload = self.secret_box
        try:
            sender = PublicKey(base64.b64decode(upload.sender, validate=True))
            box = Box(session.oidc_upload, sender)
            raw = box.decrypt(base64.b64decode(upload.ciphertext, validate=True),
                              base64.b64decode(upload.nonce, validate=True))
            # A submission belongs to exactly one issuer and client.
            values = json.loads(raw)
            if (not isinstance(values, list) or len(values) != 3 or values[:2] != [data.issuer, data.client]
                    or not isinstance(values[2], str) or not 0 < len(values[2]) <= 4096):
                raise ValueError
            data.secret = SecretStr(values[2])
        except (CryptoError, ValueError, TypeError, RecursionError):
            raise Problem("无法确认此密钥所属的登录配置，请刷新后重试") from None
        return data


def https_url(value):
    u = urlsplit(value)
    if (u.scheme != "https" or not u.hostname or u.username is not None or u.query or u.fragment
            or u.port == 0 or "\\" in value or any(c.isspace() for c in value)):
        raise ValueError
    return u


@dataclass(frozen=True)
class Config:
    origin: str
    issuer: str
    client: str
    secret: str = field(repr=False)
    redirect: str
    scope: str
    label: str
    allow_new: bool
    prompt_login: bool

    @classmethod
    def load(cls, origin, pref, *, mode=None):
        if not pref.enabled:
            return None
        secret = pref.secret.get_secret_value()
        if not pref.client.strip() or not secret.strip():
            raise Problem("请填写 Client ID 和 Client Secret")
        try:
            https_url(pref.issuer)
        except ValueError:
            raise Problem("Issuer 必须是可信的 HTTPS 地址，可包含租户路径，不含查询或片段") from None
        if (mode or callback_mode(origin)) == "blocked":
            raise Problem("HTTP 回调需要内网 IP 或仅解析到内网的站点域名，请检查 public_url")
        try:
            redirect = pref.redirect or origin + CALLBACK
            if redirect.split("?", 1)[0] != origin + CALLBACK or "#" in redirect or not redirect.isascii() or any(c.isspace() for c in redirect):
                raise ValueError
            fixed = parse_qsl(urlsplit(redirect).query, keep_blank_values=True, strict_parsing=True)
            if any(k in {"state", "code", "iss", "error", "error_description"} for k, _ in fixed):
                raise ValueError
        except ValueError:
            raise Problem("回调必须匹配站点 public_url 和回调路径，可附固定查询参数") from None
        return cls(origin, pref.issuer, pref.client, secret, redirect, pref.scope, pref.label,
                   pref.allow_new, pref.prompt_login)


@dataclass(repr=False)
class Attempt:
    binding: str
    nonce: str
    verifier: str
    expires: float
    endpoints: dict


class Login:
    def __init__(self, config, transport=None):
        self.config = config
        self.transport = transport
        self.pending: dict[str, Attempt] = {}
        self.secure = config.origin.startswith("https://")
        self.cookie = ("__Host-" if self.secure else "") + "portal_oidc"

    def matches(self, request):
        if not self.secure:
            try:
                peer = request.client.host if request.client else ""
                if not (ipaddress.ip_address(peer).is_loopback or lan_address(peer)):
                    return False
            except ValueError:
                return False
        return request.headers.get("host", "").lower() == urlsplit(self.config.origin).netloc.lower()

    def client(self):
        tls = ssl.create_default_context()
        if os.environ.get("OIDC_CA_FILE"):
            tls.load_verify_locations(cafile=os.environ["OIDC_CA_FILE"])
        return httpx.AsyncClient(transport=self.transport, verify=tls, trust_env=False,
                                 timeout=8, follow_redirects=False)

    async def start(self, response):
        cfg = self.config
        async with self.client() as client:
            r = await client.get(cfg.issuer.rstrip("/") + "/.well-known/openid-configuration")
            doc = r.raise_for_status().json()
        # The administrator pins the issuer. Endpoints come only from its TLS discovery document.
        if doc["issuer"] != cfg.issuer:
            raise ValueError
        endpoints = {}
        names = ["authorization_endpoint", "token_endpoint", "jwks_uri"]
        if cfg.scope == "openid profile":
            names.append("userinfo_endpoint")
        for name in names:
            url = doc[name]
            https_url(url)
            endpoints[name] = url
        if len(self.pending) >= 512:
            raise ValueError
        state, binding, nonce = (secrets.token_urlsafe(32) for _ in range(3))
        verifier = secrets.token_urlsafe(64)
        target = prepare_grant_uri(endpoints["authorization_endpoint"], cfg.client, "code",
                                   redirect_uri=cfg.redirect, scope=cfg.scope, state=state, nonce=nonce,
                                   code_challenge=create_s256_code_challenge(verifier),
                                   code_challenge_method="S256", **({"prompt": "login"} if cfg.prompt_login else {}))
        self.pending[state] = Attempt(binding, nonce, verifier, time.monotonic() + TTL, endpoints)
        asyncio.get_running_loop().call_later(TTL, self.pending.pop, state, None)
        response.set_cookie(self.cookie, binding, max_age=TTL, secure=self.secure, httponly=True, samesite="lax")
        return {"url": target}

    def consume(self, request):
        query = request.query_params
        state = query.get("state", "")
        attempt = self.pending.get(state)
        binding = request.cookies.get(self.cookie, "")
        if (not attempt or attempt.expires <= time.monotonic()
                or not hmac.compare_digest(binding.encode(), attempt.binding.encode())):
            return None
        self.pending.pop(state)
        fixed = parse_qsl(urlsplit(self.config.redirect).query, keep_blank_values=True)
        if (any(len(query.getlist(k)) != 1 for k in ("state", "code", "iss", "error") if k in query)
                or any(query.getlist(k) != [v for key, v in fixed if key == k] for k, _ in fixed)
                or query.get("iss", self.config.issuer) != self.config.issuer):
            return None
        return attempt

    async def identity(self, attempt, code):
        cfg, endpoints = self.config, attempt.endpoints
        async with self.client() as client:
            token_response = await client.post(endpoints["token_endpoint"],
                auth=httpx.BasicAuth(quote_plus(cfg.client), quote_plus(cfg.secret)),
                data={"grant_type": "authorization_code", "code": code, "redirect_uri": cfg.redirect,
                      "code_verifier": attempt.verifier})
            token = token_response.raise_for_status().json()
            access = token["access_token"]
            if not access or token["token_type"].lower() != "bearer":
                raise ValueError
            jwks = await client.get(endpoints["jwks_uri"])
            keys = KeySet.import_key_set(jwks.raise_for_status().json())
            signed = jwt.decode(token["id_token"], keys, algorithms=["RS256"])
            claims = CodeIDToken(signed.claims, signed.header,
                                 options={"iss": {"essential": True, "value": cfg.issuer}},
                                 params={"nonce": attempt.nonce, "client_id": cfg.client, "access_token": access})
            claims.validate(leeway=0)
            sub = claims["sub"]
            if (not isinstance(sub, str) or not sub or len(sub) > 255
                    or claims["aud"] not in (cfg.client, [cfg.client])
                    or claims.get("azp", cfg.client) != cfg.client):
                raise ValueError
            preferred = ""
            if cfg.scope == "openid profile":
                info = await client.get(endpoints["userinfo_endpoint"], headers={"Authorization": "Bearer " + access})
                user = info.raise_for_status().json()
                if user["sub"] != sub:
                    raise ValueError
                preferred = user.get("preferred_username") or user.get("name") or ""
            return cfg.issuer, sub, preferred


def install(app, site, transport=None):
    origin = site.cfg.public_url or f"http://{site.cfg.lan_ip or '127.0.0.1'}:{site.cfg.port}"
    saved = site.db.execute("SELECT value FROM site_settings WHERE key='oidc'").fetchone()
    prefs = Preferences(redirect=origin + CALLBACK)
    app.state.oidc = None
    if saved:
        prefs = Preferences.model_validate_json(unseal(saved["value"]))
        try:
            config = Config.load(origin, prefs)
        except Problem:
            # A changed public URL must never lock the local administrator out.
            config = None
        if config:
            app.state.oidc = Login(config, transport)

    def settings(session, mode):
        if session.oidc_upload is None:
            session.oidc_upload = PrivateKey.generate()
        public = base64.b64encode(bytes(session.oidc_upload.public_key)).decode("ascii")
        return {"upload_key": public, **prefs.model_dump(exclude={"secret"}), "has_secret": bool(prefs.secret.get_secret_value()),
                "redirect": prefs.redirect or origin + CALLBACK,
                "callback": origin + CALLBACK, "callback_mode": mode, "ready": app.state.oidc is not None}

    @app.get("/api/admin/oidc")
    async def read(request: Request):
        return settings(request.state.session, await current_mode(origin))

    @app.post("/api/admin/oidc")
    async def save(request: Request, submission: Submission):
        nonlocal prefs
        session = request.state.session
        current = request.headers.get("origin", str(request.base_url).rstrip("/"))
        local = request.url.hostname in {"localhost", "127.0.0.1"}
        mode = await current_mode(origin)
        data = submission.unpack(session, local or current.startswith("https://"))
        if data.enabled and current != origin:
            raise Problem("请从配置的站点地址启用 OpenID 登录，也可以先保存未启用的配置")
        if data.secret.get_secret_value() and (not data.issuer or not data.client):
            raise Problem("请同时填写签发方地址和 Client ID，再保存密钥")
        if not data.secret.get_secret_value() and prefs.secret.get_secret_value():
            if (data.issuer, data.client) != (prefs.issuer, prefs.client):
                raise Problem("更换签发方或 Client ID 后请重新填写密钥")
            data.secret = prefs.secret
        # A draft using the default callback follows any change of site URL.
        if not data.enabled and data.redirect == origin + CALLBACK:
            data.redirect = ""
        elif data.enabled and not data.redirect:
            data.redirect = origin + CALLBACK
        config = Config.load(origin, data, mode=mode)
        record = data.model_dump(exclude={"secret"})
        record["secret"] = data.secret.get_secret_value()
        with site.db:
            site.db.execute("INSERT OR REPLACE INTO site_settings VALUES ('oidc',?)", (seal(json.dumps(record)),))
        prefs = data
        app.state.oidc = Login(config, transport) if config else None
        session.oidc_upload = None
        return settings(session, mode)

    @app.post("/api/auth/oidc/start")
    async def start(request: Request, response: Response):
        login = app.state.oidc
        if (not login or site.empty() or request.state.session or not login.matches(request)
                or request.headers.get("origin") != login.config.origin):
            raise Problem("请从已配置的站点地址发起 OpenID 登录")
        if not login.secure and await current_mode(origin) == "blocked":
            raise Problem("当前 HTTP 站点未解析到内网，请联系管理员检查站点地址")
        try:
            return await login.start(response)
        except Exception:
            raise Problem("无法连接身份提供方，请检查 Issuer、DNS 和 CA 证书") from None

    @app.get(CALLBACK)
    async def callback(request: Request):
        login = app.state.oidc
        params = request.query_params
        attempt = login.consume(request) if login and login.matches(request) else None
        if attempt is None:
            return RedirectResponse("/?login=expired", status_code=303)
        response = RedirectResponse("/", status_code=303)
        response.delete_cookie(login.cookie, secure=login.secure, httponly=True, samesite="lax")
        try:
            if "error" in params or not params.get("code"):
                response.headers["location"] = ("/?login=cancelled" if params.get("error") == "access_denied"
                                                else "/?login=failed")
            else:
                identity = await login.identity(attempt, params["code"])
                if app.state.oidc is not login:
                    return RedirectResponse("/?login=expired", status_code=303)
                row = site.oidc_account(*identity, allow_new=login.config.allow_new)
                if row and row["active"]:
                    site.issue(row, response, site.session(request))
                else:
                    response.headers["location"] = "/?login=disabled"
        except Exception:
            # Never include codes, claims, provider responses or tokens in a redirect.
            response.headers["location"] = "/?login=failed"
        return response
