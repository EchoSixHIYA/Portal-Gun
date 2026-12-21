"""Only synthetic QR grants, with no provider traffic or shared browser state."""
import asyncio
import base64
import json

import httpx
import pytest

from portal_gun.engine import Engine
from portal_gun.quark import Quark
from portal_gun.web import application
from signin import sign_in
from test_flow import COOKIE, OWNER, fake_engine
from test_users import client

BASE = "/api/drive-login/"
SECRET = "synthetic-session"


class Passport:
    def __init__(self):
        self.count = 0
        self.calls = []

    def api(self, req):
        self.calls.append(req)
        path = req.url.path
        assert req.url.scheme == "https"
        if path.endswith("/getTokenForQrcodeLogin"):
            assert not req.headers.get("cookie")
            return httpx.Response(200, json={"status": 2000000, "data": {"members": {"token": "synthetic"}}})
        if path.endswith("/getServiceTicketByQrcodeToken"):
            assert req.url.params["token"] == "synthetic"
            self.count += 1
            if self.count == 1:
                return httpx.Response(200, json={"status": 50004001})
            return httpx.Response(200, json={"status": 2000000, "data": {"members": {"service_ticket": "test"}}})
        if path == "/account/info":
            assert req.url.params["st"] == "test"
            domain = "uc.cn" if req.url.host == "drive.uc.cn" else "quark.cn"
            headers = [("Set-Cookie", f"{pair}; Domain=.{domain}; Path=/; Secure; HttpOnly")
                       for pair in COOKIE.split("; ")]
            headers.append(("Set-Cookie", "ignored=sso-only; Path=/; Secure"))
            return httpx.Response(200, headers=headers)
        if path in ("/cas/login", "/1/clouddrive/config"):
            return httpx.Response(200)
        if path.endswith("/generate.do"):
            data = {"t": 42, "ck": "synthetic-ck", "codeContent": "https://example.invalid/login"}
            return httpx.Response(200, json={"content": {"data": data}})
        if path.endswith("/query.do"):
            assert b"ck=synthetic-ck" in req.content
            self.count += 1
            payload = {"pds_login_result": {"accessToken": SECRET, "defaultDriveId": 123, "refreshToken": "unused"}}
            data = {"qrCodeStatus": "SCANED" if self.count == 1 else "CONFIRMED",
                    "bizExt": base64.b64encode(json.dumps(payload).encode()).decode()}
            return httpx.Response(200, json={"content": {"data": data}})
        if path.endswith("/device/code"):
            return httpx.Response(200, json={"device_code": "synthetic-device", "interval": 3,
                                             "verification_uri_complete": "https://i.xunlei.com/example"})
        if path == "/v1/auth/token":
            assert json.loads(req.content)["device_code"] == "synthetic-device"
            self.count += 1
            if self.count == 1:
                return httpx.Response(400, json={"error": "slow_down"})
            return httpx.Response(200, json={"access_token": SECRET, "refresh_token": "unused"})
        if path.endswith("/getqrcode"):
            return httpx.Response(200, text='cb({"sign":"one-time-sign"});',
                                  headers={"Set-Cookie": "BAIDUID=example; Path=/; Domain=.baidu.com"})
        if path == "/channel/unicast":
            assert req.url.params["channel_id"] == "one-time-sign"
            assert "BAIDUID=example" in req.headers["cookie"]
            self.count += 1
            channel = {"status": 1 if self.count == 1 else 0, "v": "one-time-ticket"}
            return httpx.Response(200, json={"errno": 0, "channel_v": json.dumps(channel)})
        if path.endswith("/qrbdusslogin"):
            assert req.url.params["bduss"] == "one-time-ticket"
            return httpx.Response(200, headers={"Set-Cookie": f"BDUSS={SECRET}; Path=/; Domain=.baidu.com"})
        if path == "/disk/home":
            return httpx.Response(200)
        raise AssertionError(path)


def attempt(app):
    return next(s.login for s in app.state.site.sessions.values() if s.login)


async def start(c, kind, folder=""):
    res = await c.post(BASE + "start", json={"kind": kind, "folder": folder})
    assert res.status_code == 200, res.text[:90]
    data = res.json()
    assert set(data) == {"png", "id", "interval", "expires"}
    assert base64.b64decode(data["png"]).startswith(b"\x89PNG")
    assert res.headers["cache-control"] == "no-store"
    return {"id": data["id"]}


async def poll(app, c, handle):
    attempt(app).next_poll = 0
    return await c.post(BASE + "poll", json=handle)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,folder", [("quark", ""), ("uc", ""), ("ali", "box"),
                                         ("xunlei", "box"), ("baidu", "/测试")])
async def test_authorize(tmp_path, monkeypatch, kind, folder):
    e, cloud = await fake_engine(tmp_path)
    monkeypatch.setattr("portal_gun.engine.Quark", lambda raw: Quark(raw, transport=httpx.MockTransport(cloud.api),
                                                                    spacing=0))
    passport = Passport()
    app = application(e.cfg, "setup", e, login_transport=httpx.MockTransport(passport.api))
    try:
        async with client(app) as c:
            await sign_in(c, "setup")
            handle = await start(c, kind, folder)
            # An impatient tab cannot force the provider to be polled early.
            assert (await c.post(BASE + "poll", json=handle)).json()["state"] == "waiting"
            assert not passport.count
            first = (await poll(app, c, handle)).json()
            assert first["state"] == ("scanned" if kind in ("baidu", "ali") else "waiting")
            if kind == "xunlei":
                assert first["interval"] == 8
            res = await poll(app, c, handle)
            assert res.status_code == 200 and res.json()["state"] == "bound", res.text
            assert SECRET not in res.text and SECRET not in (await c.get("/api/status")).text
            assert (await c.post(BASE + "poll", json=handle)).status_code == 400
            if kind == "quark":
                assert res.json()["account"] == OWNER[:8]
                assert e.store.get("cookie") == COOKIE and res.json()["free"] > 0
            else:
                auth = e.sources.auth(kind)
                assert auth["allow_transfer"] == bool(folder)
                if folder:
                    assert auth["folder_id"] == folder
                if kind == "uc":
                    assert auth["cookie"] == COOKIE
                elif kind == "baidu":
                    assert "BDUSS=" + SECRET in auth["cookie"]
                else:
                    assert auth["access_token"] == SECRET and "refresh_token" not in auth
                    if kind == "ali":
                        assert auth["drive_id"] == "123"
    finally:
        await app.state.site.close()


@pytest.mark.asyncio
async def test_session_isolation_cancel_and_expiry(tmp_path):
    e, _ = await fake_engine(tmp_path)
    passport = Passport()
    app = application(e.cfg, "setup", e, login_transport=httpx.MockTransport(passport.api))
    try:
        async with client(app) as c, client(app) as other:
            assert (await c.post(BASE + "start", json={"kind": "uc"})).status_code == 401
            await sign_in(c, "setup")
            await sign_in(other)
            await e.configure_source("uc", "__pus=previous")
            assert (await c.post(BASE + "start", json={"kind": "uc", "url": "ignored"})).status_code == 422
            assert (await c.get("/drive-login/uc")).status_code == 200
            assert (await c.get("/drive-login.js")).status_code == 200
            for kind, folder in [("uc", "root"), ("ali", "root"), ("baidu", "/../"), ("xunlei", " ")]:
                assert (await c.post(BASE + "start", json={"kind": kind, "folder": folder})).status_code == 400
            assert not passport.calls
            old = await start(c, "uc")
            assert (await other.post(BASE + "poll", json=old)).status_code == 400
            new = await start(c, "uc")
            assert (await c.post(BASE + "poll", json=old)).status_code == 400
            await c.post(BASE + "cancel", json=old)
            assert attempt(app).id == new["id"]
            await c.post(BASE + "cancel", json=new)
            assert (await c.post(BASE + "poll", json=new)).status_code == 400
            new = await start(c, "uc")
            attempt(app).deadline = 1
            assert (await poll(app, c, new)).status_code == 400
            assert not passport.count
            new = await start(c, "uc")
            await c.post("/api/auth/logout", json={})
            await sign_in(c)
            assert (await c.post(BASE + "poll", json=new)).status_code == 400
            assert e.sources.auth("uc")["cookie"] == "__pus=previous"
    finally:
        await app.state.site.close()


@pytest.mark.asyncio
async def test_late_confirmation_and_errors_preserve_prior_account(tmp_path):
    e, _ = await fake_engine(tmp_path)
    stage, release = asyncio.Event(), asyncio.Event()
    passport = Passport()

    async def handler(req):
        if req.url.path.endswith("/auth/token"):
            if not stage.is_set():
                stage.set()
                await release.wait()
                return httpx.Response(200, json={"access_token": SECRET})
            return httpx.Response(400, json={"error": "access_denied", "error_description": SECRET})
        return passport.api(req)

    app = application(e.cfg, "setup", e, login_transport=httpx.MockTransport(handler))
    try:
        async with client(app) as c:
            await sign_in(c, "setup")
            await e.configure_source("xunlei", "previous")
            handle = await start(c, "xunlei")
            pending = asyncio.create_task(poll(app, c, handle))
            await asyncio.wait_for(stage.wait(), 3)
            await c.post(BASE + "cancel", json=handle)
            release.set()
            assert (await pending).status_code == 400
            result = await poll(app, c, await start(c, "xunlei"))
            assert result.status_code == 400 and SECRET not in result.text
            assert e.sources.auth("xunlei")["access_token"] == "previous"
    finally:
        await app.state.site.close()


@pytest.mark.asyncio
async def test_logout_during_quark_validation(tmp_path, monkeypatch):
    e, cloud = await fake_engine(tmp_path)
    e.store.put("cookie", "old-cookie")
    stage, release = asyncio.Event(), asyncio.Event()

    async def slow_validation(req):
        if req.url.path.endswith("/member"):
            stage.set()
            await release.wait()
        return cloud.api(req)

    monkeypatch.setattr("portal_gun.engine.Quark", lambda raw: Quark(
        raw, transport=httpx.MockTransport(slow_validation), spacing=0))
    passport = Passport()
    passport.count = 1
    app = application(e.cfg, "setup", e, login_transport=httpx.MockTransport(passport.api))
    try:
        async with client(app) as c:
            await sign_in(c, "setup")
            handle = await start(c, "quark")
            pending = asyncio.create_task(poll(app, c, handle))
            await asyncio.wait_for(stage.wait(), 3)
            await c.post("/api/auth/logout", json={})
            release.set()
            assert (await pending).status_code == 400
            assert e.store.get("cookie") == "old-cookie"
    finally:
        release.set()
        await app.state.site.close()


@pytest.mark.asyncio
async def test_newer_manual_import_and_invalid_grant(tmp_path):
    e, _ = await fake_engine(tmp_path)
    passport = Passport()

    def no_session(req):
        if req.url.path == "/account/info":
            return httpx.Response(200, headers={"Set-Cookie": "__pus=not-for-drive; Path=/"}, text=SECRET)
        return passport.api(req)

    app = application(e.cfg, "setup", e, login_transport=httpx.MockTransport(no_session))
    try:
        async with client(app) as c, client(app) as second:
            await sign_in(c, "setup")
            await sign_in(second)
            handle = await start(c, "uc")
            manual = await second.post("/api/accounts/uc", json={"credential": "__pus=new-import"})
            assert manual.is_success
            assert (await c.post(BASE + "poll", json=handle)).status_code == 400
            passport.count = 1
            result = await poll(app, c, await start(c, "uc"))
            assert result.status_code == 400 and SECRET not in result.text
            assert e.sources.auth("uc")["cookie"] == "__pus=new-import"
    finally:
        await app.state.site.close()


@pytest.mark.asyncio
async def test_pasted_credentials_survive_restart_without_echo(tmp_path, monkeypatch):
    e, cloud = await fake_engine(tmp_path)
    cfg = e.cfg
    app = application(cfg, "setup", e)
    grants = {"uc": "Cookie: session=synthetic-uc", "ali": "Authorization: Bearer synthetic-ali",
              "baidu": "Cookie: session=synthetic-baidu", "xunlei": "Bearer synthetic-xunlei"}
    try:
        async with client(app) as c:
            await sign_in(c, "setup")
            with monkeypatch.context() as patch:
                patch.setattr("portal_gun.engine.Quark", lambda raw: Quark(
                    raw, transport=httpx.MockTransport(cloud.api), spacing=0))
                bound = await c.post("/api/account", json={"cookie": "Cookie: " + COOKIE})
                assert bound.is_success and SECRET not in bound.text
            for kind, raw in grants.items():
                saved = await c.post("/api/accounts/" + kind, json={"credential": raw})
                assert saved.is_success and "synthetic-" not in saved.text
            await c.post("/api/auth/logout", json={})
    finally:
        await app.state.site.close()

    assert b"synthetic-" not in (cfg.state / "queue.sqlite3").read_bytes()
    reopened = Engine(cfg)
    app = application(cfg, "unused", reopened)
    try:
        async with client(app) as c:
            assert (await c.get("/api/status")).status_code == 401
            await sign_in(c)
            status = await c.get("/api/status")
            assert status.json()["account"] == OWNER[:8] and "synthetic-" not in status.text
            assert reopened.quark.cookie == COOKIE
            for kind in grants:
                assert status.json()["sources"][kind]["bound"]
                data = reopened.sources.auth(kind)
                if kind in {"ali", "xunlei"}:
                    assert data["access_token"] == "synthetic-" + kind
                else:
                    assert data["cookie"] == "session=synthetic-" + kind
    finally:
        await app.state.site.close()
