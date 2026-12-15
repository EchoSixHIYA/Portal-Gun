import json

import httpx
import pytest

from portal_gun.engine import verify
from portal_gun.quark import Quark, parse_share
from portal_gun.relay import bounds, check_url
from portal_gun.state import Job, Problem, Store, seal, subdir, unseal
from test_flow import COOKIE, DATA, OWNER, Stream, fake_engine


def test_import():
    assert parse_share("来自夸克 https://pan.quark.cn/s/1234567890ab 提取码：T3kY") == ("1234567890ab", "T3kY", "0")
    assert parse_share("https://drive.quark.cn/s/1234567890ab?pwd=A1#/list/share/abc-name", "B2") == (
        "1234567890ab", "B2", "abc")
    for url in ("https://fakequark.cn/s/123456789", "https://pan.quark.cn.evil/s/123456789", "口令",
                "https://pan.quark.cn/s/123456789 https://pan.quark.cn/s/123456788"):
        with pytest.raises(Problem):
            parse_share(url)


@pytest.mark.parametrize("raw", ["C:/test", "..", r"..\a", "/ab", "a//b", "x.", "LPT1", "%year%", "d:x"])
def test_sandbox(raw):
    with pytest.raises(Problem):
        subdir(raw)


def test_signatures_and_range():
    assert bounds("bytes=10-100", 15) == (10,14)
    assert bounds("bytes=-3", 8) == (5,7)
    for r in ("bytes=1-2,4-5", "bytes=-0", "bytes=99-", "xxx"):
        with pytest.raises(ValueError):
            bounds(r, 20)
    assert check_url("https://abc.quark.cn/path")
    assert not check_url("https://abc.aliyuncs.com/path")
    for url in ("http://x.quark.cn", "https://localhost", "https://q.quark.cn.evil", "https://a@a.quark.cn"):
        with pytest.raises(Problem):
            check_url(url)


def test_dpapi(tmp_path):
    s = Store(tmp_path)
    s.put("cookie", COOKIE)
    assert s.get("cookie") == COOKIE
    s.close()
    assert COOKIE.encode() not in (tmp_path / "queue.sqlite3").read_bytes()
    assert unseal(seal("提取码")) == "提取码"


def test_hash(tmp_path):
    j = Job("f", 2, OWNER, "", "md5:" + "0" * 32)
    (tmp_path / "f").write_bytes(b"xx")
    with pytest.raises(Problem, match="哈希"):
        verify(j, tmp_path / "f")


@pytest.mark.asyncio
async def test_auth_renew():
    replies = [401, 200, 200]
    def mock(r):
        status = replies.pop(0)
        if r.url.path.endswith("config"):
            assert "__puus=" not in r.headers["cookie"]
            return httpx.Response(status, headers={"set-cookie": "__puus=fresh; Path=/"})
        if status == 200:
            assert "__puus=fresh" in r.headers["cookie"]
        return httpx.Response(status, json={"data": {"list": []}, "code": 0})

    changes = []
    q = Quark(COOKIE + "; __pus=test", changes.append, httpx.MockTransport(mock), spacing=0)
    try:
        assert await q.owner() == OWNER
        assert len(changes) == 1 and "fresh" in changes[0]
    finally:
        await q.close()


@pytest.mark.asyncio
async def test_no_cleanup_on_bad_file(tmp_path):
    e, cloud = await fake_engine(tmp_path)
    try:
        source = seal(json.dumps(["12345678", "", "0", "file"]))
        j = Job("f", len(DATA), OWNER, source, root=str(e.cfg.root), phase="verifying",
                saved="copy", folder="temp")
        e.store.save(j)
        e.store.put("folder:" + OWNER, "temp")
        (e.cfg.root / "f").write_bytes(b"preview")
        await e.tick()
        assert "长度不符" in e.store.find(j.id).error and not cloud.deleted
        with pytest.raises(Problem):
            await e.quark.recycle("temp", "file", 1, "file")
        assert "file/delete" not in cloud.requests
    finally:
        await e.close()


@pytest.mark.asyncio
async def test_bad_cdn_length_and_unauthorized(tmp_path):
    e, cloud = await fake_engine(tmp_path)
    try:
        j = Job("f", len(DATA), OWNER, "", phase="downloading", saved="copy")
        cloud.copies["copy"] = {}
        e.store.save(j)
        await e.relay.http.aclose()
        e.relay.http = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda req: httpx.Response(200, headers={"content-length": "3"}, stream=Stream(b"bad"))))
        request = httpx.Request("GET", "http://localhost")
        assert (await e.relay.serve(request, j.id, "bad")).status_code == 404
        assert (await e.relay.serve(request, j.id, e.relay.signature(j.id))).status_code == 502
    finally:
        await e.close()


@pytest.mark.asyncio
async def test_uncertain_transfer_waits_for_operator(tmp_path):
    e, cloud = await fake_engine(tmp_path)
    try:
        j = Job("f", len(DATA), OWNER, seal('["sid","","parent","source"]'),
                root=str(e.cfg.root), phase="saving")
        e.store.save(j)
        await e.tick()
        assert "转存结果未知" in e.store.find(j.id).error
        assert not cloud.copies and not cloud.deleted
    finally:
        await e.close()
