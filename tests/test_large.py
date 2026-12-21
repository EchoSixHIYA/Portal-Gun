"""Desktop link requests and large, seekable, synthetic downloads (no real Quark account)."""
import asyncio
import hashlib
import json
import os

import httpx
import pytest
import uvicorn
from fastcrc import crc64

from portal_gun.engine import verify
from portal_gun.quark import DOWNLOAD_HEADERS, PC_VERSION, Quark
from portal_gun.relay import DownloadTransport, bounds, object_crc
from portal_gun.state import Job, Problem, Settings, seal
from portal_gun.web import application
from test_flow import COOKIE, OWNER, fake_engine


def test_connection_budget(monkeypatch, tmp_path):
    monkeypatch.setattr("portal_gun.state.BASE", tmp_path)
    cfg = Settings.load()
    assert cfg.connections_for(1) == 1
    assert cfg.connections_for(4 << 20) == 8
    assert cfg.connections_for(32 << 20) == 128
    assert cfg.connections_for(64 << 20) == 512
    assert cfg.connections_for(5 << 30) == 3000
    assert cfg.connections_for(5 << 30, cfg.requested_connections("quark")) == 1024
    file = tmp_path / "local.toml"
    file.write_text("connections = 512")
    assert Settings.load().connections_for(5 << 30) == 512
    file.write_text("connections = 3000")
    assert Settings.load().connections == 3000
    for value in ("0", "3001", "true", "1.5"):
        file.write_text(f"connections = {value}")
        with pytest.raises(Problem):
            Settings.load()


@pytest.mark.asyncio
async def test_restore_saved_only_without_existing_download(tmp_path):
    e, cloud = await fake_engine(tmp_path)
    try:
        job = Job("large", 1 << 31, OWNER, seal('["sid","","0","source"]'),
                  root=str(e.cfg.root), phase="skipped", folder="temp", saved="copy",
                  error="prior download limit")
        e.store.put("folder:" + OWNER, "temp")
        e.store.save(job)
        assert e.public_job(job)["restorable"]
        with pytest.raises(Problem, match="副本不存在"):
            await e.command(job.id, "restore")
        assert e.store.find(job.id).phase == "skipped"
        cloud.copies["copy"] = dict(fid="copy", dir=False, size=job.size, pdir_fid="temp")
        job.gid = "already-created"
        e.store.save(job)
        assert not e.public_job(job)["restorable"]
        with pytest.raises(Problem, match="未提交"):
            await e.command(job.id, "restore")
        job.gid = ""
        e.store.save(job)
        dest = e.cfg.root / job.path
        dest.write_bytes(b"keep")
        with pytest.raises(Problem, match="拒绝覆盖"):
            await e.command(job.id, "restore")
        assert dest.read_bytes() == b"keep"
        dest.unlink()
        await e.command(job.id, "restore")
        restored = e.store.find(job.id)
        assert restored.phase == "ready" and restored.saved == "copy" and not restored.error
        assert "share/sharepage/save" not in cloud.requests and not cloud.deleted
    finally:
        await e.close()


@pytest.mark.asyncio
async def test_concurrent_expired_link_failure_is_shared(tmp_path):
    e, cloud = await fake_engine(tmp_path)
    try:
        job = Job("large", 1 << 31, OWNER, "", phase="downloading", saved="copy")
        original = ("https://dl.quark.cn/expired", 0, "")
        e.relay.cache[job.id] = original
        calls = 0

        async def limited(fid, size):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0)
            raise Problem("HTTP 429")

        e.quark.link = limited
        results = await asyncio.gather(*(e.relay.address(job, original) for _ in range(1024)),
                                       return_exceptions=True)
        assert calls == 1 and all(str(r) == "HTTP 429" for r in results)
        e.relay.forget(job.id)
        with pytest.raises(Problem, match="429"):
            await e.relay.address(job)
        assert calls == 2
    finally:
        await e.close()


@pytest.mark.asyncio
async def test_rate_limit_blocks_retries(tmp_path):
    e, cloud = await fake_engine(tmp_path)
    try:
        job = Job("large", 1 << 31, OWNER, "", saved="copy")
        cloud.copies[job.saved] = {}
        called = []

        def cdn(req):
            called.append(req)
            return httpx.Response(429)

        await e.relay.http.aclose()
        e.relay.http = httpx.AsyncClient(transport=httpx.MockTransport(cdn))
        for _ in range(2):
            with pytest.raises(Problem, match="429"):
                await e.relay.prepare(job)
        assert len(called) == 1 and not cloud.deleted
        e.relay.forget(job.id)
        assert job.id not in e.relay.blocked
    finally:
        await e.close()


@pytest.mark.asyncio
async def test_desktop_request_and_error():
    def api(req):
        assert req.url.params["sys"] == "win32" and req.url.params["ve"] == PC_VERSION
        assert req.headers["user-agent"] == DOWNLOAD_HEADERS["User-Agent"]
        assert "PortalGun/" in req.headers["user-agent"]
        assert json.loads(req.content) == {"fids": ["copy"]}
        return httpx.Response(400, json={"code": 23018, "status": 400,
                                         "message": "download file size limit[sensitive]"})

    q = Quark(COOKIE, transport=httpx.MockTransport(api))
    try:
        with pytest.raises(Problem, match="HTTP 400 / 23018.*大小") as error:
            await q.link("copy", 5 * 1024**3)
        assert "sensitive" not in str(error.value)
    finally:
        await q.close()


@pytest.mark.asyncio
async def test_dual_stack_fallback(monkeypatch):
    transport = DownloadTransport(2)
    seen = []

    async def ipv4(req):
        seen.append("ipv4")
        raise httpx.ConnectTimeout("unreachable")

    async def dual(req):
        seen.append("dual")
        return httpx.Response(206)

    monkeypatch.setattr(transport.ipv4, "handle_async_request", ipv4)
    monkeypatch.setattr(transport.dual, "handle_async_request", dual)
    async with httpx.AsyncClient(transport=transport) as client:
        assert (await client.get("https://dl.quark.cn/test")).status_code == 206
    assert seen == ["ipv4", "dual"]


def test_crc64(tmp_path):
    assert crc64.xz(b"123456789") == 0x995DC9BBDF1939FA
    assert not object_crc({})
    assert object_crc({"x-oss-hash-crc64ecma": "0"}) == "crc64:0"
    for bad in ("-1", "bad", str(1 << 64)):
        with pytest.raises(Problem):
            object_crc({"x-oss-hash-crc64ecma": bad})
    p = tmp_path / "data"
    p.write_bytes(b"123456780")
    with pytest.raises(Problem, match="哈希"):
        verify(Job("data", 9, OWNER, "", f"crc64:{crc64.xz(b'123456789')}"), p)


@pytest.mark.asyncio
async def test_changed_object_rejected(tmp_path):
    e, cloud = await fake_engine(tmp_path)
    try:
        j = Job("data", (1 << 34) + 5, OWNER, "", "crc64:1", phase="downloading", saved="copy")
        cloud.copies[j.saved] = {}
        e.store.save(j)
        await e.relay.http.aclose()

        def cdn(req):
            assert req.headers["range"] == f"bytes={j.size - 1}-"
            return httpx.Response(206, headers={
                "content-range": f"bytes {j.size - 1}-{j.size - 1}/{j.size}",
                "x-oss-hash-crc64ecma": "2"}, content=b"x")

        e.relay.http = httpx.AsyncClient(transport=httpx.MockTransport(cdn))
        req = httpx.Request("GET", "http://localhost", headers={"range": f"bytes={j.size - 1}-"})
        result = await e.relay.serve(req, j.id, e.relay.signature(j.id))
        assert result.status_code == 502 and "CRC64" in e.relay.failures[j.id]
        assert not cloud.deleted
    finally:
        await e.close()


class RepeatingStream(httpx.AsyncByteStream):
    def __init__(self, pattern, start, end):
        self.pattern, self.start, self.end = pattern, start, end

    async def __aiter__(self):
        pos = self.start
        while pos <= self.end:
            offset = pos % len(self.pattern)
            chunk = self.pattern[offset:offset + self.end - pos + 1]
            yield chunk
            pos += len(chunk)


@pytest.mark.asyncio
async def test_large_gopeed(tmp_path):
    # Opt in to the full 4 GiB boundary test. Regular runs use only 9 MiB.
    large = os.getenv("QUARK_TEST_4G") == "1"
    pattern = hashlib.shake_128(b"test").digest(1024 * 1024 + 7)
    count = 4096 if large else 9
    size = count * len(pattern) + 519
    checksum = 0
    for _ in range(count):
        checksum = crc64.xz(pattern, checksum)
    checksum = crc64.xz(pattern[:519], checksum)
    e, cloud = await fake_engine(tmp_path)
    job = Job("large.bin", size, OWNER, seal('["sid","","0","source"]'),
              root=str(e.cfg.root), phase="ready", saved="copy", folder="temp")
    cloud.copies["copy"] = dict(fid="copy", dir=False, size=size, pdir_fid="temp")
    e.store.put("folder:" + OWNER, "temp")
    e.store.save(job)
    original_link = e.quark.link

    async def link(fid, length):
        url, _ = await original_link(fid, length)
        return url, "md5:" + "0" * 32

    e.quark.link = link
    await e.relay.http.aclose()

    def cdn(req):
        assert req.headers["user-agent"] == DOWNLOAD_HEADERS["User-Agent"]
        value = req.headers.get("range", "")
        first, last = bounds(value, size)
        ticket = req.url.params["url"]
        cloud.cdn_hits.append((ticket, value))
        if ticket == "1" and value != "bytes=0-0":
            return httpx.Response(403)
        headers = {"Content-Length": str(last - first + 1), "x-oss-hash-crc64ecma": str(checksum)}
        if value:
            headers["Content-Range"] = f"bytes {first}-{last}/{size}"
        return httpx.Response(206 if value else 200, headers=headers,
                              stream=RepeatingStream(pattern, first, last))

    e.relay.http = httpx.AsyncClient(transport=httpx.MockTransport(cdn))
    server = uvicorn.Server(uvicorn.Config(application(e.cfg, engine=e), host="127.0.0.1",
        port=e.cfg.port, access_log=False, log_level="warning"))
    process = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(600 if large else 45):
            while True:
                assert not process.done()
                current = e.store.find(job.id)
                assert not current.error, current.error
                if current.phase == "done":
                    break
                await asyncio.sleep(0.2)
        assert current.checksum == f"crc64:{checksum}"
        assert current.progress == size == (e.cfg.root / job.path).stat().st_size
        assert cloud.cdn_hits[0] == ("1", "bytes=0-0") and cloud.links >= 2
        assert cloud.deleted == ["copy"] and "share/sharepage/save" not in cloud.requests
        print("verified bytes", size, "CDN requests", len(cloud.cdn_hits))
    finally:
        server.should_exit = True
        await process
        (e.cfg.root / job.path).unlink(missing_ok=True)
