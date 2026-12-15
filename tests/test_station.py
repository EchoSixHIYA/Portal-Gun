import asyncio
from contextlib import asynccontextmanager
import time

import httpx
import pytest

from portal_gun.engine import Engine, file_stamp
from portal_gun.state import Job, Problem, Store
from portal_gun.web import application
from signin import sign_in
from test_flow import OWNER, fake_engine

SHARE = {"link": "https://pan.quark.cn/s/ab12345678cd?pwd=1234", "folder": "精选"}


@asynccontextmanager
async def client(engine):
    app = application(engine.cfg, "local-test", engine)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
            await sign_in(c, "local-test")
            yield c
    finally:
        app.state.site.db.close()


@pytest.mark.asyncio
async def test_only_selected_files_and_reordering(tmp_path):
    e, cloud = await fake_engine(tmp_path)
    try:
        async with client(e) as c:
            files = (await c.post("/api/preview", json=SHARE)).json()["files"]
            assert files[1]["relative"] == "示例/电影 02.bin"
            assert all("fid" not in row for row in files)
            cloud.sources = dict(reversed(list(cloud.sources.items())))
            # A conflict on an unchecked file must not prevent the selected file.
            collision = e.cfg.root / files[0]["path"]
            collision.parent.mkdir(parents=True)
            collision.write_bytes(b"keep")
            route = "/api/jobs/selected"
            key = files[1]["key"]
            for selection in ([], ["../x"]):
                assert (await c.post(route, json={**SHARE, "selected": selection})).status_code == 422
            for selection in ([key, key], ["0" * 64], [key, "1" * 64]):
                assert (await c.post(route, json={**SHARE, "selected": selection})).status_code == 400
            assert (await c.post("/api/jobs", json={**SHARE, "selected": []})).status_code == 422
            assert not e.store.jobs() and not cloud.copies
            result = await c.post(route, json={**SHARE, "selected": [key]})
            assert result.status_code == 200
            assert [j.path for j in e.store.jobs()] == ["精选/示例/电影 02.bin"]
            assert collision.read_bytes() == b"keep"
            cloud.sources["two"] = "changed.bin"
            stale = await c.post(route, json={**SHARE, "selected": [key]})
            assert stale.status_code == 400 and "重新解析" in stale.json()["message"]
            assert len(e.store.jobs()) == 1
    finally:
        await e.close()


@pytest.mark.asyncio
async def test_bulk_and_persistent_order(tmp_path):
    e, cloud = await fake_engine(tmp_path)
    try:
        a, b, c, d = [Job(n, 1, OWNER, "") for n in "abcd"]
        e.store.save(a, b, c)
        async with client(e) as h:
            async def call(action, *jobs):
                return await h.post("/api/queue/" + action, json={"ids": [j.id for j in jobs]})
            assert (await call("prioritize", c)).status_code == 200
            e.store.save(d)
            assert (await call("pause", b, c)).json()["count"] == 2
            assert (await call("pause", a, b)).status_code == 400
            assert e.store.find(a.id).phase == "queued"
            assert (await call("retry", b, c)).status_code == 200
            assert (await call("remove", b, b)).status_code == 400
            assert (await call("remove", d)).status_code == 200
            db = Store(e.cfg.state)
            try:
                assert [j.path for j in db.jobs()] == list("cab")
                assert all(j.phase == "queued" for j in db.jobs())
            finally:
                db.close()
            assert not cloud.deleted
    finally:
        await e.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("command", "before", "after"), [
    ("pause", "downloading", "paused"), ("skip", "paused", "skipped"),
])
async def test_bulk_keeps_confirmed_changes_on_partial_failure(tmp_path, monkeypatch, command, before, after):
    e, _ = await fake_engine(tmp_path)
    try:
        jobs = [Job(name, 1, OWNER, "", phase=before, gid=name) for name in ("one", "two", "three")]
        e.store.save(*jobs)

        async def task(gid):
            return {"status": "running"}

        async def pause(gid, action):
            assert action == "pause"
            if gid == "two":
                raise Problem("下载器暂停失败")

        monkeypatch.setattr(e.go, "task", task)
        monkeypatch.setattr(e.go, "action", pause)
        with pytest.raises(Problem, match="暂停失败"):
            await e.manage([j.id for j in jobs], command)
        assert [j.phase for j in e.store.jobs()] == [after, before, before]
    finally:
        await e.close()


@pytest.mark.asyncio
async def test_quark_scan_allows_queue_controls_but_keeps_account_stable(tmp_path, monkeypatch):
    e, _ = await fake_engine(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()
    original = e.quark.scan

    async def slow_scan(*args):
        entered.set()
        await release.wait()
        return await original(*args)

    monkeypatch.setattr(e.quark, "scan", slow_scan)
    job = Job("sample", 42, "source:http", "", provider="http")
    e.store.save(job)
    scan = asyncio.create_task(e.submit(SHARE["link"], "", "", preview=True))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        await asyncio.wait_for(e.command(job.id, "pause"), 2)
        assert e.store.find(job.id).phase == "paused"
        unbind = asyncio.create_task(e.unbind())
        await asyncio.sleep(0)
        assert not unbind.done()
        release.set()
        assert len((await scan)["files"]) == 2
        assert (await unbind)["removed"]
    finally:
        release.set()
        await asyncio.gather(scan, return_exceptions=True)
        await e.close()


@pytest.mark.asyncio
async def test_waiting_for_link_and_nonpreemptive_resume(tmp_path, monkeypatch):
    e, _ = await fake_engine(tmp_path)
    try:
        paused = Job("first", 1, OWNER, "", phase="paused", gid="gp1")
        link = Job("second", 1, OWNER, "", phase="ready", saved="copy")
        e.store.save(paused, link)
        assert not e.public_job(link)["processing"]
        seen = []
        started, release = asyncio.Event(), asyncio.Event()

        async def step(job):
            seen.append(job.id)
            started.set()
            await release.wait()
            job.phase = "downloading"
            e.store.save(job)

        monkeypatch.setattr(e, "step", step)
        tick = asyncio.create_task(e.tick())
        await asyncio.wait_for(started.wait(), 2)
        assert seen == [link.id] and e.public_job(link)["processing"]
        release.set()
        await tick
        await e.command(paused.id, "retry")
        assert e.store.find(paused.id).phase == "resuming"
        await e.tick()
        assert seen == [link.id, link.id]
        assert not e.public_job(link)["processing"]
        e.store.remove([link])
        await e.tick()
        assert seen[-1] == paused.id
        e.store.remove([paused])
    finally:
        await e.close()


@pytest.mark.asyncio
async def test_queue_hold_survives_restart(tmp_path):
    e, cloud = await fake_engine(tmp_path)
    try:
        job = Job("file", 123, OWNER, "", phase="ready", saved="copy")
        e.store.save(job)
        async with client(e) as c:
            assert (await c.post("/api/queue-control", json={"paused": True})).json()["queue_paused"]
            assert (await c.get("/api/status")).json()["queue_paused"]
        await e.tick()
        assert not cloud.requests and not e.store.find(job.id).error
    finally:
        await e.close()
    restarted = Engine(e.cfg)
    try:
        assert restarted.queue_paused
        await restarted.hold_queue(False)
        await restarted.command(job.id, "pause")
        await restarted.command(job.id, "retry")
        assert restarted.store.find(job.id).phase == "ready"
    finally:
        await restarted.close()


@pytest.mark.asyncio
async def test_download_links_check_local_file_and_expire(tmp_path, monkeypatch):
    e, _ = await fake_engine(tmp_path)
    try:
        job = Job("demo.bin", 4, OWNER, "", root=str(e.cfg.root))
        e.store.save(job)
        path = e.cfg.root / job.path
        path.write_bytes(b"test")
        async with client(e) as c:
            assert "download" not in (await c.get("/api/status")).json()["jobs"][0]
            job.phase = "done"
            job.verified_stamp = file_stamp(path.stat())
            e.store.save(job)
            url = (await c.get("/api/status")).json()["jobs"][0]["download"]
            assert (await c.get(url)).content == b"test"
            with monkeypatch.context() as clock:
                now = time.time()
                clock.setattr(time, "time", lambda: now + 901)
                assert (await c.get(url)).status_code == 410
            job.phase = "paused"
            e.store.save(job)
            assert (await c.get(url)).status_code == 410
            job.phase = "done"
            job.path = "../outside.bin"
            e.store.save(job)
            assert (await c.get(url)).status_code == 410
            job.path = "demo.bin"
            e.store.save(job)
            path.rename(e.cfg.root / "previous.bin")
            path.write_bytes(b"diff")
            assert (await c.get(url)).status_code == 410
    finally:
        await e.close()
