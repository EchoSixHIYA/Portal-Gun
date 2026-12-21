"""Per-source and per-submission connection settings, using synthetic content."""
import asyncio
import sqlite3
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from portal_gun.engine import Engine
from portal_gun.state import CONNECTION_GUIDES, Job, Settings
from portal_gun.web import application
from signin import sign_in
from test_flow import fake_engine
from test_users import client, config


def test_defaults_and_segment_limits():
    cfg = Settings()
    assert {k: cfg.requested_connections(k) for k in CONNECTION_GUIDES} == {
        "quark": 1024, "uc": 32, "ali": 8, "xunlei": 8, "baidu": 1, "http": 4,
        "gdrive": 4, "dropbox": 4, "ftp": 2,
    }
    cfg.source_connections = {"uc": 192}
    assert cfg.requested_connections("uc") == 192
    assert cfg.requested_connections("uc", 91) == 91
    assert cfg.requested_connections("bt") == 0
    job = Job("test", 32 << 20, "", "", provider="uc", requested_connections=192)
    assert cfg.job_connections(job) == 128
    job.ranges = False
    assert cfg.job_connections(job) == 1
    job.ranges = True
    assert replace(cfg, relay_limit=40).job_connections(job) == 40


@pytest.mark.asyncio
async def test_preferences_and_task_snapshot(tmp_path):
    cfg = replace(config(tmp_path), connections=512)
    engine = Engine(replace(cfg, relay_limit=cfg.connections))
    app = application(cfg, "test", engine)
    prefs = {"folder": "", "cleanup": True, "connections": 128, "source_connections": {"http": 12, "uc": 200}}
    body = {"link": "https://example.org/archive.zip"}

    async def scan(*args):
        return [dict(path="test.zip", size=256 << 20, fid="test", parent="", checksum="")]

    engine.sources.scan = scan
    try:
        async with client(app) as user:
            await sign_in(user, "test")
            for invalid in ({"http": 0}, {"uc": 513}, {"ali": True}, {"bt": 1}, {"ftp": 1.5}):
                assert (await user.post("/api/settings", json={**prefs, "source_connections": invalid})).is_error
            profile = (await user.post("/api/settings", json=prefs)).json()
            assert profile["source_connections"] == prefs["source_connections"]
            assert profile["connection_guides"]["http"]["high"] == 16
            assert engine.cfg.requested_connections("uc") == 128
            preview = (await user.post("/api/preview", json=body)).json()
            f, = preview["files"]
            assert f["connection_cap"] == 512
            selection = {**body, "selected": [f["key"]]}
            for invalid in (0, 129, 2.5, "1", False):
                assert (await user.post("/api/jobs/selected", json={**selection, "connections": invalid})).is_error
            assert not engine.store.jobs()
            assert (await user.post("/api/jobs/selected", json={**selection, "connections": 23})).is_success
            assert (await user.post("/api/jobs", json={**body, "folder": "next"})).is_success
            jobs = engine.store.jobs()
            assert [j.requested_connections for j in jobs] == [23, 12]
            # Settings sent by older clients do not clear source overrides.
            updated = await user.post("/api/settings", json={"folder": "", "cleanup": True, "connections": 3})
            assert updated.json()["source_connections"] == prefs["source_connections"]
            assert engine.cfg.requested_connections("http") == 3
            assert [engine.public_job(j)["connection_limit"] for j in jobs] == [23, 12]
            result = await user.post("/api/users", json={"name": "member", "password": "synthetic-password"})
            assert result.is_success
    finally:
        await app.state.site.close()

    app = application(cfg, "unused")
    try:
        async with client(app) as admin, client(app) as member:
            profile = await sign_in(admin)
            assert profile["source_connections"] == prefs["source_connections"]
            assert (await sign_in(member, name="member"))["source_connections"] == {}
            reset = await admin.post("/api/settings", json={**prefs, "source_connections": {}})
            assert reset.json()["source_connections"] == {}
    finally:
        await app.state.site.close()


@pytest.mark.asyncio
async def test_overload_quark_gopeed(tmp_path):
    # Use synthetic Quark metadata and a local origin. Inspect the real Gopeed
    # task options without transferring a large object or load testing the NAS.
    engine, _ = await fake_engine(tmp_path)
    engine.cfg.connections = 3000
    engine.quark.space = AsyncMock(return_value=1 << 30)
    engine.quark.scan = AsyncMock(return_value=[
        dict(path="overload.bin", size=512 << 20, fid="synthetic", parent="", checksum="")])
    app = application(engine.cfg, "demo", engine)
    body = {"link": "https://pan.quark.cn/s/ab12345678cd?pwd=1234"}
    prefs = {"folder": "", "cleanup": True, "connections": 3000, "source_connections": {"quark": 3000}}

    async def origin(reader, writer):
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\nConnection: close\r\n\r\nx")
            await writer.drain()
        finally:
            writer.close()

    try:
        async with client(app) as user:
            await sign_in(user, "demo")
            result = (await user.post("/api/settings", json=prefs)).json()
            assert result["max_connections"] == result["source_connections"]["quark"] == 3000
            assert (await user.post("/api/jobs", json={**body, "connections": 3001})).is_error
            preview = (await user.post("/api/preview", json=body)).json()
            assert preview["files"][0]["connection_cap"] == 3000
            assert (await user.post("/api/jobs", json=body)).is_success
            assert (await user.post("/api/jobs", json={**body, "folder": "next", "connections": 3000})).is_success
            first, second = engine.store.jobs()
            assert first.requested_connections == second.requested_connections == 3000
            await engine.go.start()
            async with await asyncio.start_server(origin, "127.0.0.1", engine.cfg.port):
                gid = await engine.go.create(first, engine.cfg.root / first.path, engine.relay.url(first.id))
                task = await engine.go.task(gid)
                assert task["meta"]["opts"]["extra"]["connections"] == 3000
    finally:
        await app.state.site.close()


@pytest.mark.asyncio
async def test_upgrade_existing_user_table(tmp_path):
    cfg = config(tmp_path)
    cfg.state.mkdir(parents=True)
    db = sqlite3.connect(cfg.state / "users.sqlite3")
    db.execute("CREATE TABLE users(name TEXT PRIMARY KEY, admin INTEGER, active INTEGER, salt BLOB, digest BLOB,"
               "go_port INTEGER UNIQUE, folder TEXT, cleanup INTEGER, connections INTEGER)")
    db.execute("INSERT INTO users VALUES('owner', 1, 1, NULL, NULL, ?, 'saved', 1, 7)", (cfg.go_port,))
    db.commit()
    db.close()
    site = application(cfg).state.site
    try:
        profile = site.profile(site.account("owner"))
        assert profile["source_connections"] == {}
        assert profile["folder"] == "saved" and profile["connections"] == 7
    finally:
        await site.close()
