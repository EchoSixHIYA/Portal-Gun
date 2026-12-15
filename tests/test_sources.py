"""All cloud service traffic uses in-process mock transports, including CDN redirects."""
import asyncio
import hashlib
import json
import socket
from urllib.parse import parse_qs

import httpx
import pytest
import uvicorn

from portal_gun.public_http import WebFiles, VersionChanged, public_ip, parse_url
from portal_gun.relay import bounds
from portal_gun.sources import Sources, classify
from portal_gun.state import Problem
from portal_gun.web import application
from test_flow import fake_engine, Stream

LINKS = {
    "uc": "https://drive.uc.cn/s/123456789abc?pwd=1234",
    "ali": "https://www.alipan.com/s/aBcDe12345 提取码：1234",
    "xunlei": "https://pan.xunlei.com/s/abcdefghijklmnop?pwd=1234#",
    "baidu": "https://pan.baidu.com/s/1Test_file_123?pwd=1234",
    "http": "http://files.example.test/path/file?signature=secret-123",
    "dropbox": "https://www.dropbox.com/scl/fi/ab/abc.bin?rlkey=xyz&dl=0",
    "gdrive": "https://drive.google.com/file/d/abcdefg123/view",
}
DATA = b"mock binary file" * 25001
DIGEST = hashlib.sha256(DATA).hexdigest()
BASE = "https://storage.example.test/"


def test_routes():
    for key, url in LINKS.items():
        assert classify(url)[0] == key
    assert classify("https://pan.baidu.com/share/init?surl=abc_DEF&pwd=abcd") == ("baidu", "1abc_DEF", "abcd", "0")
    assert classify("https://www.aliyundrive.com/s/TestID123/folder/testdir")[-1] == "testdir"
    assert classify("https://fast.uc.cn/s/abc12345#/list/share/abc-def")[-1] == "abc"
    assert classify("https://www.alipan.com.external.test/s/12345678")[0] == "http"
    assert classify("https://arxiv.org/abs/1706.03762")[1] == "https://arxiv.org/pdf/1706.03762"
    for invalid in ["http://user:pass@example.org", "ftp://files.test/x", "https://127.0.0.1\\@test/"]:
        with pytest.raises(Problem):
            parse_url(invalid)
    for ip in ["0.0.0.0", "127.0.0.1", "192.168.0.1", "172.16.1.1", "169.254.169.254", "::1",
               "fc00::1", "::ffff:10.1.1.1", "64:ff9b::7f00:1", "224.0.0.1", "100.64.0.1"]:
        assert not public_ip(ip)


@pytest.mark.asyncio
async def test_dns_pin_and_private_redirect(monkeypatch):
    client = WebFiles()
    calls = []

    async def resolve(host, port, **_):
        address = "127.0.0.1" if host == "internal.test" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, port))]

    async def send(req):
        assert req.url.host == "93.184.216.34" and req.headers["host"] == "public.test"
        assert req.extensions["sni_hostname"] == "public.test"
        calls.append(req)
        return httpx.Response(302, headers={"location": "https://internal.test/no"})

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    monkeypatch.setattr(client.http._transport.pool("public.test"), "handle_async_request", send)
    try:
        with pytest.raises(Problem, match="公网"):
            await client.probe("https://public.test/file")
        assert len(calls) == 1
    finally:
        await client.http.aclose()


class MockSites:
    def __init__(self):
        self.hit = []
        self.downloads = []
        self.requires_copy = False
        self.deny = False
        self.guest = False
        self.uncertain = False

    def api(self, req):
        path = req.url.path
        self.hit.append(path)
        params = req.url.params
        body = json.loads(req.content) if req.content.startswith(b"{") else {}
        host = req.url.host
        if host == "pc-api.uc.cn":
            assert "uc-only" in req.headers["cookie"]
            if path.endswith("/token"):
                assert body["passcode"] == "1234"
                result = {"data": {"stoken": "share-uc"}}
            elif path.endswith("/v2/detail"):
                assert body["stoken"] == "share-uc" and params["pr"] == "UCBrowser"
                item = (dict(fid="sub", dir=True, file_name="目录") if body["pdir_fid"] == "0" else
                        dict(fid="ucfile", file_name="uc.bin", size=len(DATA), dir=False, share_fid_token="signed"))
                result = {"data": {"list": [item]}, "metadata": {"_total": 1}}
            else:
                assert path.endswith("/file/download") and body["fids_token"] == ["signed"]
                result = {"data": [{"fid": "ucfile", "download_url": BASE + "uc.bin"}]}
        elif host == "api.aliyundrive.com":
            assert req.headers["authorization"] == "Bearer ali-only"
            if path.endswith("get_share_token"):
                assert body["share_pwd"] == "1234"
                result = {"share_token": "ali-share"}
            elif path.endswith("list_by_share"):
                assert req.headers["x-share-token"] == "ali-share"
                assert body["parent_file_id"] == "root"
                result = {"items": [dict(file_id="alifile", name="ali.bin", size=len(DATA), type="file")]}
            elif path.endswith("batch"):
                assert body["requests"][0]["body"]["to_parent_file_id"] == "private-folder"
                result = {"responses": [{"status": 201, "body": {"file_id": "saved-ali"}}]}
            elif path.endswith("get_download_url"):
                assert body["file_id"] == "saved-ali" and "x-share-token" not in req.headers
                result = {"url": BASE + "ali.bin"}
            else:
                assert path.endswith("get_share_link_download_url") and body["file_id"] == "alifile"
                result = {"url": BASE + "ali.bin"}
        elif host == "api-pan.xunlei.com":
            assert req.headers["authorization"] == "Bearer xunlei-only"
            if path.endswith("/restore"):
                assert body["pass_code_token"] == "pct" and body["file_ids"] == ["xlfile"]
                result = {"params": {"trace_file_ids": '{"xlfile":"saved-xl"}'}}
            elif path.endswith("/files/saved-xl"):
                result = {"web_content_link": BASE + "xunlei.bin"}
            elif path.endswith("/share"):
                assert params["pass_code"] == "1234"
                result = {"pass_code_token": "pct", "files": [{"name":"目录", "id":"sub", "kind":"drive#folder"}]}
            else:
                assert path.endswith("/share/detail") and params["pass_code_token"] == "pct"
                result = {"files": [{"id": "xlfile", "kind": "drive#file", "name": "xunlei.bin", "size": len(DATA),
                                     "links": {} if self.requires_copy else {
                                         "application/octet-stream": {"url": BASE + "xunlei.bin"}}}]}
        elif host == "pan.baidu.com":
            if self.deny:
                return httpx.Response(200, json={"errno": 9019, "message": "untrusted-sensitive-message"})
            form = parse_qs(req.content.decode())
            if path == "/share/verify":
                assert form["pwd"] == ["1234"] and params["surl"] == "Test_file_123"
                return httpx.Response(200, json={"errno": 0}, headers={"Set-Cookie":"BDCLND=key%2B1; Path=/"})
            if path == "/api/filemetas":
                assert "baidu-only" in req.headers["cookie"] and params["fsids"] == '["44"]'
                return httpx.Response(200, json={"errno": 0, "info": [{"fs_id": 44, "path": "/NAS下载/baidu.bin"}]})
            if path != "/api/gettemplatevariable":
                assert "BDCLND=key%2B1" in req.headers["cookie"]
            if path == "/share/list":
                result = {"uk":11, "share_id":22, "list":[{"fs_id":33, "isdir":0, "size":len(DATA),
                          "server_filename":"baidu.bin"}]}
                if self.guest:
                    assert "baidu-only" not in req.headers["cookie"]
                    result["list"][0]["dlink"] = BASE + "baidu.bin"
            elif path == "/share/transfer":
                assert form == {"fsidlist": ['["33"]'], "path": ["/NAS下载"]}
                assert params["from"] == "11" and params["shareid"] == "22" and params["sekey"] == "key+1"
                if self.uncertain:
                    raise httpx.ReadTimeout("lost response")
                result = {"extra": {"list": [{"from_fs_id": 33, "to_fs_id": 44}]}}
            elif path.endswith("gettemplatevariable"):
                result = {"result":{"bdstoken":"bdtoken"}}
            elif path.endswith("tplconfig"):
                result = {"data":{"sign":"sig", "timestamp":123}}
            else:
                assert path == "/api/sharedownload" and form["fid_list"] == ["[33]"]
                assert json.loads(form["extra"][0])["sekey"] == "key+1"
                result = {"list":[{"fs_id":33, "dlink":"https://d.pcs.baidu.com/baidu.bin"}]}
            result["errno"] = 0
        elif host == "d.pcs.baidu.com":
            assert req.method == "POST" and params["method"] == "locatedownload" and params["vip"] == "0"
            assert req.headers["cookie"] == "session=baidu-only" and params["path"] == "/NAS下载/baidu.bin"
            result = {"urls": [{"encrypt": 1, "url": BASE+"unsupported"},
                               {"encrypt": 0, "url": BASE+"baidu.bin"}]}
        else:
            pytest.fail("unexpected provider host")
        return httpx.Response(200, json=result)

    def cdn(self, req):
        assert "authorization" not in req.headers and "x-share-token" not in req.headers
        if req.url.host == "d.pcs.baidu.com":
            assert "baidu-only" in req.headers["cookie"]
            return httpx.Response(302, headers={"Location":BASE+"baidu.bin"})
        assert "cookie" not in req.headers
        name = req.url.path.split("/")[-1]
        if req.url.host == "files.example.test":
            return httpx.Response(302, headers={"Location":BASE+"http.bin", "Set-Cookie":"private=redacted"})
        if req.url.host == "www.dropbox.com":
            assert req.url.params["dl"] == "1" and req.url.params["rlkey"] == "xyz"
            name = "dropbox.bin"
        if req.url.host == "drive.google.com":
            assert req.url.params["id"] == "abcdefg123"
            name = "gdrive.bin"
        self.downloads.append(name)
        value = "" if name == "http.bin" else req.headers.get("range", "")
        start, end = bounds(value, len(DATA))
        headers = {"Content-Disposition": "attachment; filename=" + name,
                   "Content-Length": str(end-start+1), "ETag": '"sha256:'+DIGEST+'"'}
        if value:
            headers["Content-Range"] = f"bytes {start}-{end}/{len(DATA)}"
        return httpx.Response(206 if value else 200, headers=headers, stream=Stream(DATA[start:end+1]))


async def with_mocks(tmp_path):
    e, quark = await fake_engine(tmp_path)
    sites = MockSites()
    await e.sources.files.http.aclose()
    e.sources = e.relay.sources = Sources(e.store, httpx.MockTransport(sites.api), httpx.MockTransport(sites.cdn))
    e.store.put("owner", "")
    return e, quark, sites


@pytest.mark.asyncio
async def test_all_sources_via_gopeed(tmp_path):
    e, quark, sites = await with_mocks(tmp_path)
    app = application(e.cfg, "demo", e)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=e.cfg.port,
                                           access_log=False, log_level="warning"))
    process = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(100):
            while not server.started:
                assert not process.done()
                await asyncio.sleep(.1)
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{e.cfg.port}", trust_env=False,
                                         headers={"Authorization":"Bearer demo"}) as c:
                for kind in ("uc","ali","xunlei","baidu"):
                    raw = ("session=" if kind in ("uc","baidu") else "Bearer ") + kind + "-only"
                    r = await c.post("/api/accounts/"+kind, json={"credential":raw})
                    assert r.json()["bound"] and raw not in r.text
                for kind, link in LINKS.items():
                    body = {"link":link}
                    preview = (await c.post("/api/preview", json=body)).json()
                    assert preview.get("provider") == kind, preview
                    item, = preview["files"]
                    assert item["path"].endswith(kind+".bin")
                    assert "-only" not in str(preview) and "secret-123" not in str(preview)
                    body["selected"] = [item["key"]]
                    result = await c.post("/api/jobs/selected", json=body)
                    assert result.status_code == 200, result.text
                while True:
                    status = (await c.get("/api/status")).json()
                    assert "-only" not in str(status) and "secret-123" not in str(status)
                    assert not any(j["error"] for j in status["jobs"]), status["jobs"]
                    if all(j["phase"] == "done" for j in status["jobs"]):
                        break
                    await asyncio.sleep(.2)
                assert len(status["jobs"]) == len(LINKS)
                for row in status["jobs"]:
                    assert row["ranges"] == (row["provider"] != "http")
                    assert (e.cfg.root / row["path"]).read_bytes() == DATA
                    assert (await c.get(row["download"])).content == DATA
                    task = await e.go.task(row["gid"])
                    assert "-only" not in str(task) and "secret-123" not in str(task)
                    assert not row["cleanup"]
                assert not quark.requests
                assert (await c.delete("/api/accounts/baidu")).json() == {"bound":False}
    finally:
        server.should_exit = True
        await process


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["ali", "xunlei"])
async def test_explicit_cloud_copy_and_reuse(tmp_path, kind):
    e, _, sites = await with_mocks(tmp_path)
    sites.requires_copy = True
    try:
        creds = json.dumps({"access_token":kind+"-only", "drive_id":"disk", "folder_id":"private-folder"})
        await e.configure_source(kind,creds,True)
        await e.submit(LINKS[kind], "", "")
        job, = e.store.jobs()
        job.phase = "ready"
        url, _ = await e.sources.link(job)
        assert url == BASE + kind + ".bin"
        saved = e.store.find(job.id)
        assert saved.saved and not saved.copy_pending
        assert (await e.sources.link(saved))[0] == url
        assert sum(p.endswith(("/batch", "/restore")) for p in sites.hit) == 1
    finally:
        await e.close()


@pytest.mark.asyncio
async def test_baidu_guest_and_challenge(tmp_path):
    e, _, sites = await with_mocks(tmp_path)
    try:
        await e.submit(LINKS["baidu"], "", "")
        waiting, = e.store.jobs()
        waiting.phase = "ready"
        e.store.save(waiting)
        await e.tick()
        job, = e.store.jobs()
        assert "游客" in job.error and not job.gid
        sites.deny = True
        with pytest.raises(Problem, match="验证") as error:
            await e.submit(LINKS["baidu"], "", "", True)
        assert "sensitive" not in str(error.value)
    finally:
        await e.close()


@pytest.mark.asyncio
async def test_public_baidu_link_needs_no_account(tmp_path):
    e, _, sites = await with_mocks(tmp_path)
    sites.guest = True
    try:
        await e.submit(LINKS["baidu"], "", "")
        job, = e.store.jobs()
        assert await e.relay.prepare(job) == ""
        assert set(sites.hit) == {"/share/verify", "/share/list"}
        assert sites.downloads == ["baidu.bin"]
    finally:
        await e.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("uncertain", [True, False])
async def test_baidu_opt_in_copy_and_refresh(tmp_path, uncertain):
    e, _, sites = await with_mocks(tmp_path)
    sites.uncertain = uncertain
    try:
        for bad in ["/", "relative", "/a/../b", "/a//b"]:
            with pytest.raises(Problem):
                await e.configure_source("baidu", json.dumps({"cookie":"session=x", "folder_id":bad}), True)
        raw = json.dumps({"cookie": "session=baidu-only", "folder_id": "/NAS下载"})
        await e.configure_source("baidu", raw, True)
        await e.submit(LINKS["baidu"], "", "")
        job, = e.store.jobs()
        job.phase = "ready"
        if uncertain:
            with pytest.raises(Problem):
                await e.sources.link(job)
            with pytest.raises(Problem, match="避免重复转存"):
                await e.sources.link(e.store.find(job.id))
        else:
            assert (await e.sources.link(job))[0] == BASE + "baidu.bin"
            saved = e.store.find(job.id)
            assert saved.saved == "44" and not saved.cleanup
            assert await e.relay.prepare(saved) == ""
            assert sites.hit.count("/rest/2.0/pcs/file") == 2
        assert sites.hit.count("/share/transfer") == 1
    finally:
        await e.close()


@pytest.mark.asyncio
async def test_http_inconsistent_range_falls_back_without_mixing(tmp_path):
    e, _, sites = await with_mocks(tmp_path)
    try:
        await e.submit(LINKS["gdrive"], "", "")
        job, = e.store.jobs()
        version = '"sha256:' + DIGEST + '"'
        def send(request):
            response = sites.cdn(request)
            if request.headers.get("range"):
                response.headers["ETag"] = '"v2"'
            return response
        e.sources.files.http._transport.handler = send
        await e.relay.prepare(job)
        assert not job.ranges
        with pytest.raises(VersionChanged):
            await e.sources.files.open(BASE + "gdrive.bin", "bytes=1-2", version=version)
    finally:
        await e.close()


@pytest.mark.asyncio
async def test_http_rejects_html_and_downgrade():
    def send(req):
        if req.url.path == "/redirect":
            return httpx.Response(302, headers={"Location": "http://external.test/file"})
        return httpx.Response(200, headers={"Content-Type": "text/html"}, content=b"<html>login</html>")
    f = WebFiles(httpx.MockTransport(send))
    try:
        for page in ("html", "redirect"):
            with pytest.raises(Problem):
                await f.probe(BASE + page)
    finally:
        await f.http.aclose()


@pytest.mark.asyncio
async def test_stalled_http_stops_and_does_not_lock_queue(tmp_path, monkeypatch):
    e, _, _ = await with_mocks(tmp_path)
    try:
        await e.submit(LINKS["http"], "", "")
        job, = e.store.jobs()
        assert not job.ranges
        job.gid, job.phase = "mock", "downloading"
        e.store.save(job)
        pauses = []
        async def task(gid):
            return {"status": "running", "meta": {"req": {"labels": {"quark_job": job.id}}, "opts": {}},
                    "progress": {"downloaded": job.progress}}
        async def action(gid, operation):
            pauses.append(operation)
        monkeypatch.setattr(e.go, "task", task)
        monkeypatch.setattr(e.go, "action", action)
        for value in [123, 0, 132, 0, 140, 0]:
            job.progress = value
            await e.tick()
        stopped = e.store.find(job.id)
        assert "从头开始" in stopped.error and pauses == ["pause"]
        await e.command(job.id, "retry")
        await e.tick()
        assert job.id not in e.http_watches and job.id not in e.relay.blocked
        e.http_watches[job.id] = (0, 0, -200, 0)
        await e.tick()
        assert "没有新进度" in e.store.find(job.id).error

        entered, release = asyncio.Event(), asyncio.Event()
        original = e.sources.scan
        async def slow(*args):
            entered.set()
            await release.wait()
            return await original(*args)
        monkeypatch.setattr(e.sources, "scan", slow)
        preview = asyncio.create_task(e.submit(LINKS["http"], "", "", True))
        await entered.wait()
        try:
            await asyncio.wait_for(e.hold_queue(True), timeout=2)
            assert e.queue_paused
        finally:
            release.set()
            await preview
    finally:
        await e.close()


@pytest.mark.asyncio
async def test_baidu_selection_expires_if_transfer_is_enabled(tmp_path):
    e, _, sites = await with_mocks(tmp_path)
    try:
        result = await e.submit(LINKS["baidu"], "", "", True)
        key = result["files"][0]["key"]
        raw = json.dumps({"cookie":"session=baidu-only", "folder_id":"/NAS下载"})
        await e.configure_source("baidu", raw, True)
        with pytest.raises(Problem, match="重新解析"):
            await e.submit(LINKS["baidu"], "", "", selected=[key])
        assert "/share/transfer" not in sites.hit and not e.store.jobs()
    finally:
        await e.close()
