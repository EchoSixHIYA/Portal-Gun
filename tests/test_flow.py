"""Test only with synthetic data; no real Quark requests or real account state."""
import asyncio
import hashlib
import json
import socket

import httpx
import pytest
import uvicorn

from portal_gun.engine import Engine
from portal_gun.quark import Quark
from portal_gun.relay import bounds
from portal_gun.state import Settings
from portal_gun.web import application
from signin import sign_in

COOKIE = "__uid=tester; __puus=synthetic-session"
OWNER = hashlib.sha256(b"tester").hexdigest()
DATA = bytes(range(256)) * 12289


class Stream(httpx.AsyncByteStream):
    def __init__(self, data):
        self.data = data

    async def __aiter__(self):
        for i in range(0, len(self.data), 65536):
            await asyncio.sleep(0.002)
            yield self.data[i:i+65536]


class Cloud:
    def __init__(self):
        self.copies = {}
        self.deleted = []
        self.links = 0
        self.requests = []
        self.cdn_hits = []
        self.sources = {"one": "电影 01.bin", "two": "电影 02.bin"}

    def api(self, request):
        path = request.url.path.split("/clouddrive/")[-1]
        self.requests.append(path)
        query = request.url.params
        body = json.loads(request.content or b"{}")
        assert request.headers["cookie"] == COOKIE
        if path == "file/sort":
            d = {"list": list(self.copies.values()) if query["pdir_fid"] == "temp" else []}
        elif path == "member":
            d = {"total_capacity": len(DATA) + 20, "use_capacity": len(self.copies) * len(DATA)}
        elif path == "share/sharepage/token":
            assert body == {"pwd_id": "ab12345678cd", "passcode": "1234"}
            d = {"stoken": "share-ticket"}
        elif path == "share/sharepage/detail":
            if query["pdir_fid"] == "0":
                d = {"list": [{"file_name": "示例", "fid": "dir", "dir": True}]}
            else:
                d = {"list": [dict(file_name=v, fid=k, dir=False, size=len(DATA),
                                   share_fid_token=k + "-ticket", md5=hashlib.md5(DATA).hexdigest())
                              for k, v in self.sources.items()]}
        elif path == "file":
            assert body["dir_path"].startswith("/PortalGun_")
            d = {"fid": "temp"}
        elif path == "share/sharepage/save":
            assert not self.copies and body["to_pdir_fid"] == "temp" and body["pdir_fid"] == "0"
            fid = body["fid_list"][0]
            assert body["fid_token_list"] == [fid + "-ticket"]
            self.copies["copy-" + fid] = dict(fid="copy-" + fid, dir=False, size=len(DATA), pdir_fid="temp")
            d = {"task_id": fid}
        elif path == "task":
            d = {"status": 2, "save_as": {"save_as_top_fids": ["copy-" + query["task_id"]]}}
        elif path == "file/download":
            self.links += 1
            fid = body["fids"][0]
            assert fid in self.copies
            d = [{"fid": fid, "download_url": "https://dl.quark.cn/test?url=" + str(self.links)}]
        elif path == "file/delete":
            assert body["action_type"] == 2
            fid, = body["filelist"]
            self.copies.pop(fid)
            self.deleted.append(fid)
            d = {}
        else:
            pytest.fail(path)
        return httpx.Response(200, json={"code": 0, "status": 200, "data": d})

    def cdn(self, request):
        assert request.headers["Cookie"] == COOKIE
        value = request.headers.get("Range", "")
        self.cdn_hits.append((request.url.params["url"], value))
        if request.url.params["url"] == "1":
            return httpx.Response(403)
        first, last = bounds(value, len(DATA))
        headers = {"Content-Length": str(last - first + 1)}
        if value:
            headers["Content-Range"] = f"bytes {first}-{last}/{len(DATA)}"
        return httpx.Response(206 if value else 200, headers=headers, stream=Stream(DATA[first:last+1]))


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def fake_engine(tmp_path):
    cfg = Settings(root=tmp_path / "out", state=tmp_path / "state",
                   port=free_port(), go_port=free_port(), connections=2)
    e = Engine(cfg)
    cloud = Cloud()
    await e.quark.close()
    await e.relay.http.aclose()
    e.quark = e.relay.quark = Quark(COOKIE, transport=httpx.MockTransport(cloud.api), spacing=0)
    e.relay.http = httpx.AsyncClient(transport=httpx.MockTransport(cloud.cdn))
    e.store.put("owner", OWNER)
    return e, cloud


@pytest.mark.asyncio
async def test_gopeed_download(tmp_path):
    e, cloud = await fake_engine(tmp_path)
    e.cfg.connections = 4
    app = application(e.cfg, "test-key", e)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=e.cfg.port,
                                            access_log=False, log_level="warning"))
    run = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(40):
            while not server.started:
                assert not run.done(), "server could not start"
                await asyncio.sleep(0.1)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{e.cfg.port}", trust_env=False) as c:
            assert (await c.get("/api/status")).status_code == 401
            gp = f"http://127.0.0.1:{e.cfg.go_port}/api/v1/tasks"
            assert (await c.get(gp)).status_code == 401
            page = await c.get("/")
            assert page.status_code == 200 and app.title == "Portal Gun"
            assert f"<title>{app.title} · NAS 聚合下载站</title>" in page.text
            assert 'src="/banner.png"' in page.text
            banner = await c.get("/banner.png")
            assert banner.status_code == 200 and banner.headers["content-type"] == "image/png"
            assert banner.content.startswith(b"\x89PNG\r\n\x1a\n")
            for path in ("/style.css", "/app.js"):
                assert (await c.get(path)).status_code == 200
            await sign_in(c, "test-key")
            bad = await c.post("/api/account", json={"cookie": "synthetic-unused-value"})
            assert bad.status_code == 400 and "synthetic-unused-value" not in bad.text
            body = {"link": "https://pan.quark.cn/s/ab12345678cd?pwd=1234", "folder": "电视剧"}
            preview = (await c.post("/api/preview", json=body)).json()
            assert len(preview["files"]) == 2 and not cloud.copies
            submission = (await c.post("/api/jobs", json={**body, "connections": 2})).json()
            assert len(submission["ids"]) == 2
            for _ in range(200):
                r = await c.get("/api/status")
                assert "synthetic-session" not in r.text and "ab12345678cd" not in r.text
                jobs = r.json()["jobs"]
                if any(j["error"] for j in jobs) or all(j["phase"] == "done" for j in jobs):
                    break
                await asyncio.sleep(0.2)
            for j in jobs:
                if j["gid"]:
                    details = await e.go.task(j["gid"])
                    assert details["meta"]["opts"]["extra"]["connections"] == j["connection_limit"] == 2
                    assert "synthetic-session" not in str(details) and "dl.quark.cn" not in str(details)
                assert j["phase"] == "done", (jobs, cloud.requests, cloud.cdn_hits)
                assert (e.cfg.root / j["path"]).read_bytes() == DATA
            assert cloud.deleted == ["copy-one", "copy-two"]
            assert cloud.links == 3 and any(r for _, r in cloud.cdn_hits)
            async with httpx.AsyncClient(base_url=str(c.base_url), trust_env=False) as browser:
                url = jobs[0]["download"]
                assert "test-key" not in url and "quark.cn" not in url
                assert (await browser.get(url)).status_code == 404
                browser.cookies.update(c.cookies)
                result = await browser.get(url)
                assert result.status_code == 200 and result.content == DATA
                assert "attachment" in result.headers["content-disposition"]
                assert (await browser.head(url)).headers["content-length"] == str(len(DATA))
                part = await browser.get(url, headers={"Range": "bytes=3-27"})
                assert part.status_code == 206 and part.content == DATA[3:28]
                assert (await browser.get(url + "x")).status_code == 404
                assert (await browser.get(url.replace(jobs[0]["id"], jobs[1]["id"]))).status_code == 404
                removed = await c.post("/api/queue/remove", json={"ids": [jobs[0]["id"]]})
                assert removed.json() == {"count": 1}
                assert (await browser.get(url)).status_code == 410
                assert (e.cfg.root / jobs[0]["path"]).read_bytes() == DATA
                assert [t["id"] for t in await e.go.call("GET", "tasks")] == [jobs[1]["gid"]]
            assert (await c.post("/api/jobs", json=body)).status_code == 400
            assert (await c.post("/api/unbind")).json()["removed"]
            assert not e.store.get("cookie") and not e.store.get("owner")
    finally:
        server.should_exit = True
        await run


@pytest.mark.asyncio
async def test_real_pause_restart_and_resume(tmp_path, monkeypatch):
    async def slow(self):
        for n in range(0, len(self.data), 16384):
            await asyncio.sleep(0.025)
            yield self.data[n:n + 16384]
    monkeypatch.setattr(Stream, "__aiter__", slow)
    e, cloud = await fake_engine(tmp_path)
    cloud.sources.pop("two")

    async def boot(engine):
        server = uvicorn.Server(uvicorn.Config(application(engine.cfg, "local", engine),
            host="127.0.0.1", port=engine.cfg.port, access_log=False, log_level="warning"))
        run = asyncio.create_task(server.serve())
        async with asyncio.timeout(30):
            while not server.started:
                assert not run.done()
                await asyncio.sleep(0.1)
        return server, run

    server, run = await boot(e)
    try:
        result = await e.submit("https://pan.quark.cn/s/ab12345678cd?pwd=1234", "", "")
        jid, = result["ids"]
        async with asyncio.timeout(25):
            while True:
                j = e.store.find(jid)
                assert not j.error, j.error
                if j.phase == "downloading" and j.progress > 0:
                    break
                await asyncio.sleep(.1)
        await e.command(jid, "pause")
        assert e.store.find(jid).phase == "paused" and not cloud.deleted
        with pytest.raises(Exception, match="先完成或跳过"):
            await e.unbind()
        assert 0 < j.progress < j.size
        print("paused at", j.progress)
    finally:
        server.should_exit = True
        await run

    resumed = Engine(e.cfg)
    await resumed.quark.close()
    await resumed.relay.http.aclose()
    resumed.relay.quark = resumed.quark = Quark(COOKIE, transport=httpx.MockTransport(cloud.api), spacing=0)
    resumed.relay.http = httpx.AsyncClient(transport=httpx.MockTransport(cloud.cdn))
    server, run = await boot(resumed)
    try:
        assert resumed.store.find(jid).phase == "paused"
        await resumed.command(jid, "retry")
        async with asyncio.timeout(25):
            while True:
                current = resumed.store.find(jid)
                assert not current.error, current.error
                if current.phase == "done":
                    break
                await asyncio.sleep(0.15)
        assert current.gid == j.gid and cloud.deleted == ["copy-one"]
        assert (resumed.cfg.root / j.path).read_bytes() == DATA
        assert cloud.requests.count("share/sharepage/save") == 1
        print("resume ranges", cloud.cdn_hits[-3:])
    finally:
        server.should_exit = True
        await run
