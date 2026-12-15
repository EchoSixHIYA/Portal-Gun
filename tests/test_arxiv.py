"""Run only when explicitly requested. No live drive session or production queue is opened."""
import asyncio
import hashlib
import os
import tempfile
from pathlib import Path

import httpx
import pytest
import uvicorn

from portal_gun.engine import Engine
from portal_gun.state import Settings
from portal_gun.web import application
from test_flow import free_port


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("NAS_TEST_ARXIV") != "1", reason="external HTTP smoke test")
async def test_arxiv_gopeed():
    with tempfile.TemporaryDirectory(prefix="http-smoke-") as tmp:
        cfg = Settings(root=Path(tmp) / "out", state=Path(tmp) / "state", port=free_port(), go_port=free_port())
        e = Engine(cfg)
        app = application(cfg, "http-demo", e)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=cfg.port, access_log=False,
                                               log_level="warning", timeout_graceful_shutdown=8))
        process = asyncio.create_task(server.serve())
        try:
            async with asyncio.timeout(640):
                while not server.started:
                    assert not process.done()
                    await asyncio.sleep(.1)
                async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{cfg.port}", trust_env=False,
                                             headers={"Authorization": "Bearer http-demo"}, timeout=55) as c:
                    body = {"link": "https://arxiv.org/abs/1810.05955v2", "folder": "论文"}
                    preview = (await c.post("/api/preview", json=body)).json()
                    assert preview.get("provider") == "http", preview
                    item, = preview["files"]
                    body["selected"] = [item["key"]]
                    result = (await c.post("/api/jobs/selected", json=body)).json()
                    assert result.get("ids"), result
                    while True:
                        state = (await c.get("/api/status")).json()
                        assert not state["account"] and all(not a["bound"] for a in state["sources"].values())
                        row, = state["jobs"]
                        assert not row["error"], row["error"]
                        if row["phase"] == "done":
                            break
                        await asyncio.sleep(.4)
                    local = (cfg.root / item["path"]).read_bytes()
                    assert local.startswith(b"%PDF-") and b"%%EOF" in local[-1024:]
                    assert len(local) == item["size"]
                    assert (await c.get(row["download"])).content == local
                    job = e.store.find(row["id"])
                    digest = hashlib.sha256(local).hexdigest()
                    # Independently downloaded and hashed v2. Its ETag is opaque.
                    assert digest == "8504fe5193aee7434411b399e69e8bf43d33c3413c67afa99eead0de7ba1d408"
                    assert (await c.get(row["download"], headers={"Range": "bytes=20-89"})).content == local[20:90]
                    assert (await e.go.task(job.gid))["status"] == "done"
                    print(item["relative"], len(local), "bytes", digest, "range", job.ranges)
        finally:
            server.should_exit = True
            await process
