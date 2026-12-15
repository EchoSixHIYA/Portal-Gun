"""Loopback fixtures and generated files only. Never download from public peers in CI."""
import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
import uvicorn

from portal_gun import ftp, hls
from portal_gun.engine import Engine, scheduled, lane
from portal_gun.native import stage_for
from portal_gun.p2p import sanitize_torrent, verified_selection, manifest
from portal_gun.public_http import WebFiles
from portal_gun.sources import classify
from portal_gun.state import Job, Problem, Settings
from portal_gun.web import application
from test_flow import free_port, Stream

ED = "ed2k://|file|Sample%20File.iso|42|0123456789ABCDEF0123456789ABCDEF|/"
MAG = "magnet:?xt=urn:btih:" + "a"*40
MEDIA = "https://video.example.test/master.m3u8"
CLIPS = [b"\x47"+bytes([n])*187 for n in range(5)]


def torrent():
    info = (b"d5:filesld6:lengthi3e4:pathl5:a.txteed6:lengthi3e4:pathl3:sub5:b.txteee"
            b"4:name4:demo12:piece lengthi16384e6:pieces20:" + hashlib.sha1(b"abcdef").digest() +
            b"7:privatei1ee")
    return b"d4:info" + info + b"e"


def test_protocols_and_scheduling():
    assert classify(ED)[0] == "ed2k"
    assert classify("magnet:?xt=urn:ed2k:"+"a"*32+"&xl=8")[0] == "ed2k"
    assert classify(MAG+"&ws=http://localhost/")[1] == MAG
    assert classify("ftpes://ftp.example.test/folder/")[0] == "ftp"
    assert classify(MEDIA + "?sig=secret")[0] == "hls"
    for raw in ("ed2k://|server|host|100|/", "magnet:?xt=invalid", "ftp://a:b@server/a",
                "ftps://example.org/%0d%0aLIST", "ftp://host/%2e%2e/test"):
        with pytest.raises(Problem):
            classify(raw)
    for unsafe in ("..", "/tmp", "C:", "dir/.."):
        with pytest.raises(Problem):
            manifest({"name": unsafe, "files": [{"name":"a", "path":"", "size":1}]})
    jobs = [Job(str(i), 1, "id", "", provider=k) for k in ["quark","uc","ftp","hls","http","bt","ed2k"]
            for i in range(5)]
    active = list(scheduled(jobs, {}))
    assert [sum(lane(j) == key for j in active) for key in ("cloud","web","bt","ed2k")] == [1,3,3,3]
    active[0].error = "denied"
    assert all(lane(j) != "cloud" for j in scheduled(jobs, {}))
    busy = {j.id: object() for j in active}
    assert not list(scheduled(jobs, busy))


@asynccontextmanager
async def station(tmp_path):
    cfg = Settings(root=tmp_path/"out", state=tmp_path/"state", port=free_port(), go_port=free_port(),
                   seed_seconds=2)
    e = Engine(cfg)
    server = uvicorn.Server(uvicorn.Config(application(cfg, "test", e), host="127.0.0.1", port=cfg.port,
                                           access_log=False, log_level="warning", timeout_graceful_shutdown=3))
    process = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(55):
            while not server.started:
                assert not process.done()
                await asyncio.sleep(.1)
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{cfg.port}", trust_env=False, timeout=20,
                                         headers={"Authorization":"Bearer test"}) as c:
                yield e, c
    finally:
        server.should_exit = True
        await process


async def completed(c, count=1):
    for _ in range(120):
        jobs = (await c.get("/api/status")).json()["jobs"]
        assert not any(r["error"] for r in jobs), [(r["phase"], r["error"]) for r in jobs]
        if len(jobs) == count and all(j["phase"] == "done" for j in jobs):
            return jobs
        await asyncio.sleep(.25)
    pytest.fail(str([(r["phase"], r["progress"]) for r in jobs]))


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [False, True])
async def test_torrent_selection_real_engine(tmp_path, partial):
    async with station(tmp_path) as (e,c):
        config = await e.go.call("GET","config")
        assert config["maxRunning"] == 10 and not config["autoStartTasks"]
        assert config["protocolConfig"]["bt"]["seedTime"] == 2
        config["protocolConfig"]["bt"].update(disableDht=True, disablePex=True)
        await e.go.call("PUT","config",config)
        await e.hold_queue(True)
        assert (await c.post("/api/torrent", content=b"bad")).status_code == 400
        key = (await c.post("/api/torrent", content=torrent())).json()["link"]
        assert key.startswith("torrent:")
        preview = (await c.post("/api/preview", json={"link": key})).json()
        assert [p["relative"] for p in preview["files"]] == ["demo/a.txt", "demo/sub/b.txt"]
        selected = [p["key"] for p in preview["files"]]
        if partial:
            selected.pop(0)
            (e.cfg.root/"demo").mkdir()
            (e.cfg.root/"demo"/"a.txt").write_bytes(b"keep")
        body = {"link":key,"selected":selected}
        assert (await c.post("/api/jobs/selected", json=body)).status_code == 200
        # Pre-seed a single piece in the isolated test staging area. Gopeed checks
        # the real .torrent hash and file selection without contacting a public swarm.
        create = e.peers.create
        async def seed_local(job, stage):
            (stage/"demo"/"sub").mkdir(parents=True)
            (stage/"demo"/"a.txt").write_bytes(b"abc")
            (stage/"demo"/"sub"/"b.txt").write_bytes(b"def")
            return await create(job,stage)
        e.peers.create = seed_local
        await e.hold_queue(False)
        row, = await completed(c)
        assert row["size"] == 3 * len(selected)
        assert row["file_count"] == len(selected)
        if partial:
            assert (await c.get(row["download"])).content == b"def"
            assert (e.cfg.root/"demo"/"a.txt").read_bytes() == b"keep"
            assert not (stage_for(e.cfg.root, e.store.find(row["id"]))/"demo"/"a.txt").exists()
        else:
            a,b = row["downloads"]
            assert (await c.get(a["url"])).content == b"abc"
            assert (await c.get(b["url"])).content == b"def"
            assert (await c.get(a["url"][:-1]+"1")).status_code == 404
        await e.command(row["id"],"remove")
        assert (e.cfg.root/"demo"/"sub"/"b.txt").read_bytes() == b"def"


@pytest.mark.asyncio
async def test_ed2k_preview_and_magnet_mock(tmp_path):
    async with station(tmp_path) as (e,c):
        await e.hold_queue(True)
        item = (await c.post("/api/preview",json={"link":ED})).json()
        assert item["files"][0]["relative"] == "Sample File.iso"
        assert item["files"][0]["size"] == 42
        async def resolve(rid,jid,url):
            assert url == MAG
            return {"hash":"a"*40,"files":[{"name":"movie.mp4","size":9,"path":""}]}
        e.go.resolve = resolve
        res = (await c.post("/api/jobs",json={"link": MAG})).json()
        assert len(res["ids"]) == 1
        row = (await c.get("/api/status")).json()["jobs"][0]
        assert row["provider"] == "bt" and row["phase"] == "queued" and "magnet:" not in str(row)


def media(req):
    assert "Cookie" not in req.headers and "Authorization" not in req.headers
    path = req.url.path
    if path == "/master.m3u8":
        data = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=16\nlow\n#EXT-X-STREAM-INF:BANDWIDTH=256\nvod/list\n"
    elif path == "/vod/list":
        data = ("#EXTM3U\n#EXT-X-TARGETDURATION:1\n" +
                "".join(f"#EXTINF:1,\n{i}.ts?key=private\n" for i in range(5))+"#EXT-X-ENDLIST\n").encode()
    elif path == "/live":
        data = b"#EXTM3U\n#EXTINF:1,\n0.ts"
    elif path == "/secret":
        data = b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="k"\n#EXTINF:1,\n0.ts\n#EXT-X-ENDLIST'
    else:
        assert path.startswith("/vod/") and req.url.params.get("key") == "private"
        data = CLIPS[int(path.split("/")[-1].split(".")[0])]
    return httpx.Response(200, headers={"Content-Length":str(len(data))}, stream=Stream(data))


@pytest.mark.asyncio
async def test_hls_gopeed(tmp_path):
    async with station(tmp_path) as (e,c):
        await e.sources.files.http.aclose()
        e.sources.files = WebFiles(httpx.MockTransport(media))
        for path in ("secret", "live"):
            with pytest.raises(Problem):
                await hls.scan(e.sources.files,"https://video.example.test/"+path)
        r = (await c.post("/api/preview",json={"link":MEDIA})).json()
        assert r["files"][0]["segments"] == 5
        result = await c.post("/api/jobs",json={"link": MEDIA})
        assert result.status_code == 200, result.text
        row, = await completed(c)
        assert row["path"] == "master.ts"
        assert (await c.get(row["download"])).content == b"".join(CLIPS)
        task = await e.go.task(row["gid"])
        assert "video.example" not in str(task) and "private" not in str(task)


@pytest.mark.asyncio
async def test_local_ftp_tree_and_download(tmp_path, monkeypatch):
    data = b"anonymous sample" * 10240
    hits = []
    connections = set()

    async def handle(reader, writer):
        connections.add(writer)
        server = None
        offset = 0
        try:
            writer.write(b"220 fixture\r\n")
            while raw := await reader.readline():
                verb, _, arg = raw.decode().strip().partition(" ")
                hits.append(verb)
                reply = b"200 OK"
                if verb == "USER":
                    reply = b"230 Logged in"
                elif verb == "FEAT":
                    reply = b"211-Features\r\n REST STREAM\r\n211 End"
                elif verb == "SIZE":
                    reply = b"213 " + str(len(data)).encode()
                elif verb == "MDTM":
                    reply = b"213 20010101010101"
                elif verb == "REST":
                    offset = int(arg)
                    reply = b"350 OK"
                elif verb == "PASV":
                    ready = asyncio.get_running_loop().create_future()
                    def connected(r, w):
                        ready.set_result(w)
                    server = await asyncio.start_server(connected,"127.0.0.1",0)
                    port = server.sockets[0].getsockname()[1]
                    reply = f"227 Passive (192,168,0,5,{port//256},{port%256})".encode()
                elif verb in {"MLSD","RETR"}:
                    writer.write(b"150 Ready\r\n")
                    stream = await ready
                    if verb == "MLSD":
                        stream.write(f"type=file;size={len(data)}; sample.bin\r\n".encode())
                    else:
                        assert arg == "/files/sample.bin"
                        stream.write(data[offset:])
                    await stream.drain()
                    stream.close()
                    server.close()
                    reply = b"226 OK"
                writer.write(reply+b"\r\n")
                await writer.drain()
        finally:
            if server:
                server.close()
            writer.close()
            connections.discard(writer)

    async with await asyncio.start_server(handle, "127.0.0.1", 0) as listener:
        port = listener.sockets[0].getsockname()[1]
        async def mock(host, number):
            assert host == "mirror.test" and number == port
            return ["127.0.0.1"]
        monkeypatch.setattr(ftp,"addresses",mock)
        async with station(tmp_path) as (e,c):
            req = {"link":f"ftp://mirror.test:{port}/files/"}
            items = (await c.post("/api/preview",json=req)).json()
            assert items["files"][0]["relative"] == "files/sample.bin", items
            assert (await c.post("/api/jobs", json=req)).status_code == 200
            row, = await completed(c)
            assert row["provider"] == "ftp" and row["ranges"]
            assert (await c.get(row["download"])).content == data
            assert "MLSD" in hits and "RETR" in hits


@pytest.mark.asyncio
async def test_p2p_validation():
    assert await sanitize_torrent(torrent()) == torrent()
    assert await sanitize_torrent(torrent()[:-1]+b"8:url-list13:http://local/e") == torrent()
    with pytest.raises(Problem):
        await sanitize_torrent(b"d4:info" + b"l"*90)
    task = {"status":"error","meta":{"res":{"files":[{"size":3},{"size":3}]}}}
    status = {"status":"error","files":[{"index":1,"size":3,"downloaded":3}]}
    piece = {"encoding":"bitset-v1","pieceCount":1,"pieceSize":16384,"data":"AA=="}
    stats = {"snapshot":{"pieceMap":piece}}
    parts = [{"size":3,"index":1}]
    assert not verified_selection(task,status,stats,parts)
    piece["data"] = "AQ=="
    assert verified_selection(task,status,stats,parts)
    status["files"][0]["downloaded"] = 2
    assert not verified_selection(task,status,stats,parts)


@pytest.mark.asyncio
async def test_ed2k_controls_with_simulated_peer_and_parallel_web(tmp_path, monkeypatch):
    async with station(tmp_path) as (e,c):
        await e.hold_queue(True)
        await e.submit(ED, "", "folder")
        ed, = e.store.jobs()
        await e.sources.files.http.aclose()
        e.sources.files = WebFiles(httpx.MockTransport(media))
        await e.submit(MEDIA, "", "")
        real = e.go.call
        fake = {"status":"running", "progress":{"downloaded":5,"uploadSpeed":1024,"uploaded":10}}
        async def call(method, path, payload=None):
            if path == "tasks" and method == "POST" and payload.get("rid"):
                fake["meta"] = {"opts":payload["opts"],"req":{"labels":{"quark_job":ed.id}}}
                await e.go.release(payload["rid"])
                return "mock-ed"
            if path == "tasks/mock-ed":
                return fake
            if path == "tasks/mock-ed/stats":
                return {"runtime":{"activePeers":3, "totalPeers":8, "peers":[{"address":"private-peer"}]}}
            if path in ("tasks/mock-ed/pause","tasks/mock-ed/continue"):
                fake["status"] = "pause" if path.endswith("pause") else "running"
                return
            return await real(method, path, payload)
        monkeypatch.setattr(e.go,"call",call)
        await e.hold_queue(False)
        async with asyncio.timeout(20):
            while True:
                rows = (await c.get("/api/status")).json()["jobs"]
                assert not any(row["error"] for row in rows)
                if rows[1]["phase"] == "done" and rows[0].get("peers") == 3:
                    break
                await asyncio.sleep(.2)
        assert rows[0]["upload_speed"] == 1024 and "private-peer" not in str(rows)
        await e.command(ed.id,"pause")
        assert fake["status"] == "pause"
        await e.command(ed.id,"retry")
        async with asyncio.timeout(5):
            while fake["status"] != "running":
                await asyncio.sleep(.1)
        (stage_for(e.cfg.root,ed)/"Sample File.iso").write_bytes(b"x"*42)
        fake["status"] = "done"
        fake["progress"]["downloaded"] = 42
        rows = await completed(c, 2)
        assert (await c.get(rows[0]["download"])).content == b"x"*42
