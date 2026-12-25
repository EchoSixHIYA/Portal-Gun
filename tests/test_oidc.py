"""Exercise the confidential OIDC flow with a local signer and no live provider."""
import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey
from nacl.public import Box, PrivateKey, PublicKey

from portal_gun.oidc import callback_mode
from portal_gun.web import application
from signin import sign_in
from test_users import config

ORIGIN = "https://downloads.example.test"
ISSUER = "https://accounts.example.test/tenant"
CALLBACK = ORIGIN + "/auth/oidc/callback?app=portal"
PREFS = dict(enabled=True, issuer=ISSUER, client="test-client", secret="only-in-backend",
             redirect=CALLBACK, scope="openid profile", label="统一登录", prompt_login=True)
ADMIN = "/api/admin/oidc"
SESSION = "/api/auth/session"


class Provider:
    def __init__(self, callback=CALLBACK):
        self.callback = callback
        self.key = RSAKey.generate_key(2048, parameters={"kid": "demo"})
        self.subject = "unique-123"
        self.change = {}
        self.identity = None
        self.calls = []
        self.invalid_signature = False

    def __call__(self, request):
        url = str(request.url)
        self.calls.append(url)
        if url == ISSUER + "/.well-known/openid-configuration":
            return httpx.Response(200, json={"issuer": ISSUER, "authorization_endpoint": ISSUER + "/authorize",
                "token_endpoint": ISSUER + "/token", "userinfo_endpoint": ISSUER + "/me", "jwks_uri": ISSUER + "/keys"})
        if url == ISSUER + "/token":
            basic = base64.b64encode(b"test-client:only-in-backend").decode()
            assert request.headers["authorization"] == "Basic " + basic
            form = parse_qs(request.content.decode())
            assert form["code"] == ["single-use"] and form["grant_type"] == ["authorization_code"]
            assert form["redirect_uri"] == [self.callback]
            verifier = form["code_verifier"][0].encode()
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier).digest()).rstrip(b"=").decode()
            assert challenge == self.query["code_challenge"][0]
            now = int(time.time())
            claims = dict(iss=ISSUER, aud="test-client", sub=self.subject, nonce=self.query["nonce"][0],
                          iat=now, exp=now + 600)
            claims.update(self.change)
            key = RSAKey.generate_key(2048) if self.invalid_signature else self.key
            return httpx.Response(200, json={"access_token": "private-access", "token_type": "Bearer",
                "id_token": jwt.encode({"alg": "RS256", "kid": "demo"}, claims, key)})
        if url == ISSUER + "/keys":
            return httpx.Response(200, json={"keys": [self.key.as_dict(private=False)]})
        assert url == ISSUER + "/me" and request.headers["authorization"] == "Bearer private-access"
        return httpx.Response(200, json={"sub": self.identity or self.subject,
                                        "preferred_username": "admin", "account_type": "staff"})

    async def start(self, browser):
        result = await browser.post("/api/auth/oidc/start", json={})
        assert result.status_code == 200, result.text
        assert "only-in-backend" not in result.text
        target = urlsplit(result.json()["url"])
        self.query = q = parse_qs(target.query)
        assert q["response_type"] == ["code"] and q["redirect_uri"] == [self.callback]
        assert q["code_challenge_method"] == ["S256"]
        assert q["prompt"] == ["login"] and q["nonce"] and q["state"]
        return self.callback + "&state=" + q["state"][0] + "&code=single-use"


def client(app):
    return httpx.AsyncClient(base_url=ORIGIN, transport=httpx.ASGITransport(app=app), headers={"Origin": ORIGIN})


@pytest.mark.asyncio
async def test_config_and_login(tmp_path):
    cfg = config(tmp_path)
    cfg.public_url = ORIGIN
    provider = Provider()
    app = application(cfg, "key", oidc_transport=httpx.MockTransport(provider))
    try:
        async with client(app) as admin, client(app) as guest:
            assert (await guest.get(SESSION)).json() == {"setup": True, "user": None}
            assert (await guest.post(ADMIN, json=PREFS)).status_code == 401
            await sign_in(admin, "key")
            assert not (await admin.get(ADMIN)).json()["enabled"]
            for patch in ({"issuer": "http://bad.test"}, {"redirect": "https://other.test/auth/oidc/callback"},
                          {"secret": ""}, {"scope": "anything"}):
                assert (await admin.post(ADMIN, json={**PREFS, **patch})).is_error
            saved = await admin.post(ADMIN, json=PREFS)
            assert saved.json()["ready"] and "only-in-backend" not in saved.text
            assert (await guest.get(SESSION)).json()["oidc"] == PREFS["label"]
            assert (await guest.post("/api/auth/oidc/start", headers={"Origin": "https://cross.test"})).is_error
            url = await provider.start(guest)
            result = await guest.get(url)
            assert result.status_code == 303 and result.headers["location"] == "/"
            assert "Secure" in result.headers["set-cookie"] and "private-access" not in result.text
            session = (await guest.get(SESSION)).json()
            assert not session["user"]["admin"] and session["user"]["oidc"]
            name = session["user"]["name"]
            assert name != "admin"
            guest.headers["X-Portal-Session"] = session["csrf"]
            assert (await guest.get(ADMIN)).status_code == 403
            assert (await guest.post(ADMIN, json=PREFS)).status_code == 403
            assert (await admin.post("/api/users/" + name, json={"password": "new-user-password"})).is_error
            assert (await guest.post("/api/auth/logout")).is_success
            assert (await guest.get(url)).headers["location"] == "/?login=expired"
            assert (await guest.get(SESSION)).json()["user"] is None
            changed = {**PREFS, "secret": "", "scope": "openid", "allow_new": False}
            assert (await admin.post(ADMIN, json={**changed, "client": "other"})).is_error
            assert (await admin.post(ADMIN, json=changed)).json()["has_secret"]
    finally:
        await app.state.site.close()

    assert b"only-in-backend" not in (cfg.state / "users.sqlite3").read_bytes()
    app = application(cfg, oidc_transport=httpx.MockTransport(provider))
    try:
        async with client(app) as admin, client(app) as guest:
            await sign_in(admin)
            assert "only-in-backend" not in (await admin.get(ADMIN)).text
            provider.calls.clear()
            assert (await guest.get(await provider.start(guest))).headers["location"] == "/"
            assert (await guest.get(SESSION)).json()["user"]["name"] == name
            assert ISSUER + "/me" not in provider.calls
            await admin.post("/api/users/" + name, json={"active": False})
            assert (await guest.get(SESSION)).json()["user"] is None
            assert (await guest.get(await provider.start(guest))).headers["location"] == "/?login=disabled"
            provider.subject = "new-user"
            assert (await guest.get(await provider.start(guest))).headers["location"] == "/?login=disabled"
            assert (await admin.post(ADMIN, json={**changed, "enabled": False})).is_success
            assert "oidc" not in (await guest.get(SESSION)).json()
    finally:
        await app.state.site.close()


@pytest.mark.asyncio
async def test_reject_invalid_callback_and_tokens(tmp_path):
    cfg = config(tmp_path)
    cfg.public_url = ORIGIN
    provider = Provider()
    app = application(cfg, "key", oidc_transport=httpx.MockTransport(provider))
    try:
        async with client(app) as admin, client(app) as guest, client(app) as other:
            await sign_in(admin, "key")
            await admin.post(ADMIN, json=PREFS)
            url = await provider.start(guest)
            assert (await other.get(url)).headers["location"] == "/?login=expired"
            assert (await guest.get(url.replace("app=portal", "app=other"))).headers["location"] == "/?login=expired"
            url = await provider.start(guest)
            denial = url.replace("code=single-use", "error=access_denied")
            assert (await guest.get(denial)).headers["location"] == "/?login=cancelled"
            assert (await guest.get(url)).headers["location"] == "/?login=expired"
            assert ISSUER + "/token" not in provider.calls
            for patch in [{"nonce": "other"}, {"aud": "other"}, {"iss": ISSUER + "/other"},
                          {"exp": int(time.time()) - 1}, {"azp": "other"}, {"sub": ""}]:
                provider.change = patch
                assert (await guest.get(await provider.start(guest))).headers["location"] == "/?login=failed"
            provider.change = {}
            provider.invalid_signature = True
            assert (await guest.get(await provider.start(guest))).headers["location"] == "/?login=failed"
            provider.invalid_signature = False
            provider.identity = "different-user"
            assert (await guest.get(await provider.start(guest))).headers["location"] == "/?login=failed"
            assert (await guest.get(SESSION)).json()["user"] is None
            assert len(app.state.site.list_users()) == 1
    finally:
        await app.state.site.close()


def seal_for_admin(key, prefs):
    sender = PrivateKey.generate()
    box = Box(sender, PublicKey(base64.b64decode(key)))
    payload = json.dumps([prefs["issuer"], prefs["client"], prefs["secret"]]).encode()
    encrypted = box.encrypt(payload)
    return {"sender": base64.b64encode(bytes(sender.public_key)).decode(),
            "nonce": base64.b64encode(encrypted.nonce).decode(),
            "ciphertext": base64.b64encode(encrypted.ciphertext).decode()}


@pytest.mark.asyncio
async def test_public_http_draft_then_https_activation(tmp_path):
    cfg = config(tmp_path)
    cfg.public_url = site = "http://203.0.113.8:33871"
    app = application(cfg, "key")
    try:
        async with httpx.AsyncClient(base_url=site, transport=httpx.ASGITransport(app=app),
                                     headers={"Origin": site}) as admin:
            await sign_in(admin, "key")
            meta = (await admin.get(ADMIN)).json()
            assert meta["callback_mode"] == "blocked"
            assert (await admin.get("/tweetnacl-1.0.3.min.js")).status_code == 200
            payload = dict(PREFS, redirect=meta["callback"], enabled=False)
            assert (await admin.post(ADMIN, json=payload)).status_code == 400
            upload = seal_for_admin(meta["upload_key"], payload)
            del payload["secret"]
            payload["secret_box"] = upload
            for change in ({"enabled": True}, {"client": "wrong"}, {"issuer": ISSUER + "/other"},
                           {"secret_box": dict(upload, ciphertext="invalid")}):
                bad = await admin.post(ADMIN, json={**payload, **change})
                assert bad.status_code == 400 and PREFS["secret"] not in bad.text
            saved = await admin.post(ADMIN, json=payload)
            assert saved.status_code == 200 and saved.json()["has_secret"]
            assert PREFS["secret"] not in saved.text and "secret_box" not in saved.json()
            assert not saved.json()["ready"] and app.state.oidc is None
            assert (await admin.post(ADMIN, json=payload)).status_code == 400
            del payload["secret_box"]
            assert (await admin.post(ADMIN, json={**payload, "client": "changed"})).status_code == 400
            assert (await admin.post(ADMIN, json=payload)).json()["has_secret"]
    finally:
        await app.state.site.close()

    assert PREFS["secret"].encode() not in (cfg.state / "users.sqlite3").read_bytes()
    cfg.public_url = ORIGIN
    app = application(cfg)
    try:
        async with client(app) as admin, client(app) as guest:
            await sign_in(admin)
            meta = (await admin.get(ADMIN)).json()
            assert meta["redirect"] == ORIGIN + "/auth/oidc/callback"
            assert meta["has_secret"] and "oidc" not in (await guest.get(SESSION)).json()
            payload.update(enabled=True, redirect=meta["redirect"])
            assert (await admin.post(ADMIN, json=payload)).json()["ready"]
            assert app.state.oidc.config.secret == PREFS["secret"]
            assert (await guest.get(SESSION)).json()["oidc"] == PREFS["label"]
    finally:
        await app.state.site.close()


def test_callback_address_policy(monkeypatch):
    for addr in ("10.23.45.6", "172.16.0.1", "172.31.255.252", "192.168.11.3"):
        assert callback_mode("http://" + addr + ":33871") == "lan"
    for addr in ("0.0.0.0", "172.32.1.2", "169.254.1.1", "203.0.113.5", "192.0.2.8"):
        assert callback_mode("http://" + addr) == "blocked"
    assert callback_mode("http://localhost:19781") == "loopback"
    assert callback_mode("https://portal.example.test") == "https"
    records = []
    monkeypatch.setattr("portal_gun.oidc.socket.getaddrinfo", lambda *args, **kwargs: records)
    assert callback_mode("http://nas.example.test") == "blocked"
    records.append((0, 0, 0, "", ("192.168.50.5", 0)))
    assert callback_mode("http://nas.example.test") == "lan"
    records.append((0, 0, 0, "", ("203.0.113.5", 0)))
    assert callback_mode("http://nas.example.test") == "blocked"


@pytest.mark.asyncio
async def test_lan_http_activation_and_sign_in(tmp_path):
    cfg = config(tmp_path)
    cfg.public_url = origin = "http://10.23.45.6:33871"
    callback = origin + "/auth/oidc/callback?app=portal"
    provider = Provider(callback)
    app = application(cfg, "key", oidc_transport=httpx.MockTransport(provider))

    def browser(peer="192.168.50.5"):
        return httpx.AsyncClient(base_url=origin, headers={"Origin": origin},
                                 transport=httpx.ASGITransport(app=app, client=(peer, 32500)))

    try:
        async with browser() as admin:
            await sign_in(admin, "key")
            meta = (await admin.get(ADMIN)).json()
            assert meta["callback_mode"] == "lan" and meta["callback"] == callback.split("?")[0]
            payload = dict(PREFS, redirect=callback, secret_box=seal_for_admin(meta["upload_key"], PREFS))
            del payload["secret"]
            wrong = callback.replace(":33871", ":19781")
            assert (await admin.post(ADMIN, json=dict(payload, redirect=wrong))).status_code == 400
            saved = await admin.post(ADMIN, json=payload)
            assert saved.status_code == 200 and saved.json()["ready"]
    finally:
        await app.state.site.close()

    app = application(cfg, oidc_transport=httpx.MockTransport(provider))
    try:
        async with browser() as guest, browser("203.0.113.8") as outside:
            assert "oidc" not in (await outside.get(SESSION)).json()
            assert (await outside.post("/api/auth/oidc/start")).status_code == 400
            assert (await guest.get(SESSION)).json()["oidc"] == PREFS["label"]
            url = await provider.start(guest)
            result = await guest.get(url)
            assert result.headers["location"] == "/" and "Secure" not in result.headers["set-cookie"]
            session = (await guest.get(SESSION)).json()
            assert session["user"]["oidc"] and not session["user"]["admin"]
            assert (await guest.get(url)).headers["location"] == "/?login=expired"
    finally:
        await app.state.site.close()
