"""Exercise real sessions and independent Windows stores with synthetic accounts."""
import asyncio

import httpx
import pytest

from portal_gun.state import Settings, Store, Job, Problem
from portal_gun.web import application
from signin import sign_in
from test_flow import COOKIE, free_port


def config(tmp_path):
    return Settings(state=tmp_path / "state", root=tmp_path / "out",
                    port=free_port(), go_port=free_port(), connections=16)


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1")


@pytest.mark.asyncio
async def test_bootstrap_and_access_control(tmp_path):
    cfg = config(tmp_path)
    app = application(cfg, "setup-demo")
    async with app.router.lifespan_context(app), client(app) as admin, client(app) as member:
        for path in ("/settings", "/settings.css", "/settings.js", "/license"):
            assert (await admin.get(path)).status_code == 200
        assert "GNU AFFERO GENERAL PUBLIC LICENSE" in (await admin.get("/license")).text
        assert (await admin.get("/api/auth/session")).json() == {"setup": True, "user": None}
        payload = {"name": "admin", "password": "temporary-password", "key": "wrong"}
        assert (await member.post("/api/auth/setup", json=payload)).status_code == 400
        payload["key"] = "setup-demo"
        assert (await member.post("/api/auth/setup", json=payload,
                                  headers={"Origin": "https://cross.example.org"})).status_code == 403
        await sign_in(admin, "setup-demo")
        assert (await member.post("/api/auth/setup", json=payload)).status_code == 400
        assert (await member.get("/api/status", headers={"Authorization": "Bearer setup-demo"})).status_code == 401
        assert (await admin.get("/api/users", headers={"X-Portal-Session": "stale"})).status_code == 401
        create = {"name": "Member", "password": "temporary-password"}
        for name in ["..", r"a\bad", "guest:1", "name/user", "admin", "ADMIN"]:
            assert (await admin.post("/api/users", json={**create, "name": name})).status_code == 400
        assert (await admin.post("/api/users", json={**create, "password": "short"})).status_code == 400
        assert (await admin.post("/api/users", json=create)).status_code == 200
        assert (await admin.post("/api/users/admin", json={"active": False})).status_code == 400
        await sign_in(member, None, "member", create["password"])
        assert (await member.get("/api/users")).status_code == 403
        assert (await member.post("/api/users/admin", json={"password": "another-password"})).status_code == 403
        assert (await admin.post("/api/users/member", json={"active": False})).status_code == 200
        assert (await member.get("/api/status")).status_code == 401
        assert (await member.post("/api/auth/login", json=create)).status_code == 400
        await admin.post("/api/users/member", json={"active": True})
        await admin.post("/api/users/member", json={"password": "fresh-password"})
        assert (await member.post("/api/auth/login", json=create)).status_code == 400
        await sign_in(member, None, "member", "fresh-password")
        await member.post("/api/auth/logout")
        assert (await member.get("/api/status")).status_code == 401
        assert "temporary-password" not in (await admin.get("/api/users")).text
    assert b"temporary-password" not in (cfg.state / "users.sqlite3").read_bytes()


@pytest.mark.asyncio
async def test_temporary_folder_does_not_change_preferences_or_create_directories(tmp_path):
    cfg = config(tmp_path)
    cfg.root.mkdir()
    (cfg.root / "taken").write_text("keep", encoding="utf8")
    app = application(cfg, "setup")
    async with app.router.lifespan_context(app), client(app) as c:
        await sign_in(c, "setup")
        prefs = {"folder": "default", "connections": 4, "cleanup": False}
        assert (await c.post("/api/settings", json=prefs)).status_code == 200
        for path in ["taken/sub", "taken", "../escape", "pgusers/a", ".NAS-incomplete/temp", "NUL"]:
            assert (await c.post("/api/settings/folder", json={"folder": path})).status_code == 400
            assert (await c.post("/api/settings", json={**prefs, "folder": path})).status_code == 400
        check = await c.post("/api/settings/folder", json={"folder": r" 本周\测试 "})
        assert check.json() == {"folder": "本周/测试"}
        assert (await c.get("/api/auth/session")).json()["user"]["folder"] == "default"
        assert not (cfg.root / "本周").exists()
        assert not app.state.site.workers


@pytest.mark.asyncio
async def test_profiles_persist_and_authentication_expires(tmp_path):
    cfg = config(tmp_path)
    app = application(cfg, "once")
    async with app.router.lifespan_context(app), client(app) as admin, client(app) as second:
        await sign_in(admin, "once")
        await sign_in(second)
        prefs = {"folder": "资料/本周", "connections": 8, "cleanup": False}
        for folder in ["../other", r"C:\other", r"\\server\directory", "pGusers/u-member", ".nas-incomplete"]:
            assert (await admin.post("/api/settings", json={**prefs, "folder": folder})).status_code == 400
        assert (await admin.post("/api/settings", json={**prefs, "connections": 17})).status_code == 400
        assert (await admin.post("/api/settings", json=prefs)).status_code == 200
        change = {"current": "synthetic-password", "password": "updated-test-password"}
        assert (await admin.post("/api/auth/password", json=change)).status_code == 200
        assert (await second.get("/api/users")).status_code == 401
        for session in app.state.site.sessions.values():
            session.expiry = 0
        assert (await admin.get("/api/users")).status_code == 401
    app = application(cfg, "changed")
    async with app.router.lifespan_context(app), client(app) as admin:
        assert not (await admin.get("/api/auth/session")).json()["setup"]
        profile = await sign_in(admin, None, "admin", "updated-test-password")
        assert all(profile[key] == value for key, value in prefs.items())


@pytest.mark.asyncio
async def test_two_real_gopeed_instances_and_separate_files(tmp_path):
    cfg = config(tmp_path)
    old = Store(cfg.state)
    old.put("cookie", COOKIE)
    old.close()
    app = application(cfg, "setup")
    async with app.router.lifespan_context(app), client(app) as admin, client(app) as member:
        await sign_in(admin, "setup")
        await admin.post("/api/users", json={"name": "小明", "password": "synthetic-password"})
        await sign_in(member, None, "小明")
        first, second = await asyncio.gather(admin.get("/api/status"), member.get("/api/status"))
        assert first.status_code == second.status_code == 200, (first.status_code, second.status_code)
        site = app.state.site
        a, b = [await site.worker(site.account(name)) for name in ("admin", "小明")]
        assert str(cfg.root) not in second.json()["root"]
        assert a.cfg.state != b.cfg.state and a.go.process.pid != b.go.process.pid
        assert a.cfg.root == cfg.root and b.cfg.root != cfg.root
        assert a.store.get("cookie") == COOKIE and not b.store.get("cookie")
        assert a.go.token != b.go.token
        prefs = {"folder": "工作/项目", "cleanup": False, "connections": 3}
        assert (await member.post("/api/settings", json=prefs)).status_code == 200
        assert b.cfg.connections == 3 and not b.cfg.cleanup
        assert a.cfg.connections == 16 and a.cfg.cleanup

        async def scan(*args):
            return [{"path": "demo.pdf", "fid": "sample", "size": 120, "parent": "", "checksum": ""}]

        for e in (a, b):
            e.sources.scan = scan
        body = {"link": "https://demo.example.org/demo.pdf"}
        for c, expected in [(member, "工作/项目/demo.pdf"), (admin, "demo.pdf")]:
            preview = await c.post("/api/preview", json=body)
            assert preview.json()["files"][0]["path"] == expected
        bad = await admin.post("/api/preview", json={**body, "folder": "PGUSERS/u-小明"})
        assert bad.status_code == 400
        assert not (await admin.get("/api/status")).json()["jobs"]
        for c, e, content in [(admin, a, b"first"), (member, b, b"second")]:
            cred = "session=synthetic-" + content.decode()
            assert (await c.post("/api/accounts/uc", json={"credential": cred})).status_code == 200
            assert e.sources.auth("uc")["cookie"] == cred
            assert cred.encode() not in (e.cfg.state / "queue.sqlite3").read_bytes()
            job = Job("same.bin", len(content), "", "", phase="done", root=str(e.cfg.root))
            e.store.save(job)
            (e.cfg.root / job.path).write_bytes(content)
            assert site.signed_worker(job.id, e.relay.signature(job.id)) is e
        assert a.sources.auth("uc") != b.sources.auth("uc")
        await admin.post("/api/queue-control", json={"paused": True})
        assert a.queue_paused and not b.queue_paused
        ja, jb = [(await c.get("/api/status")).json()["jobs"][0] for c in (admin, member)]
        assert ja["id"] != jb["id"]
        assert (await member.post("/api/jobs/" + ja["id"] + "/remove")).status_code == 400
        assert (await admin.get(ja["download"])).content == b"first"
        assert (await member.get(jb["download"])).content == b"second"
        assert (await member.get(ja["download"])).status_code == 404
        assert (await admin.get(jb["download"])).status_code == 404
        await member.post("/api/auth/logout")
        assert (await member.get(jb["download"])).status_code == 404


def test_lan_config_is_opt_in(tmp_path, monkeypatch):
    monkeypatch.setattr("portal_gun.state.BASE", tmp_path)
    assert Settings.load().listen_host == "127.0.0.1"
    path = tmp_path / "local.toml"
    path.write_text("lan_ip = '192.168.1.10'")
    assert Settings.load().listen_host == "0.0.0.0"
    for invalid in ("'0.0.0.0'", "'*'", "'127.0.0.1'", "'example.com'", "'8.8.8.8'", "123"):
        path.write_text("lan_ip = " + invalid)
        with pytest.raises(Problem, match="lan_ip"):
            Settings.load()


@pytest.mark.asyncio
async def test_lan_login_host_and_internal_downloads(tmp_path):
    cfg = config(tmp_path)
    cfg.lan_ip = "192.168.1.10"
    base = f"http://{cfg.lan_ip}:{cfg.port}"
    app = application(cfg, "setup")
    transport = httpx.ASGITransport(app=app, client=("192.168.1.20", 41110))
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url=base) as lan:
        assert (await lan.get("/settings")).status_code == 200
        assert (await lan.get("/", headers={"Host": "example.com"})).status_code == 400
        assert (await lan.get("/api/status")).status_code == 401
        async with client(app) as local:
            await sign_in(local, "setup")
            for path in ("/content/demo/test", "/stream/demo/test/index.m3u8"):
                assert (await local.get(path)).status_code == 404
                r = await lan.get(path, headers={"X-Forwarded-For": "127.0.0.1"})
                assert r.status_code == 403
        lan.headers["Origin"] = base
        await sign_in(lan)
        assert (await lan.get("/api/auth/session")).json()["user"]["admin"]
        assert (await lan.get("/api/users")).is_success
        assert (await lan.get("/api/users", headers={"Origin": "http://example.com"})).status_code == 403
