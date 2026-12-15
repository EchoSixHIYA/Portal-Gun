"""Loopback control API. UI and API share a per-process authorization token."""
import hmac
import secrets
import time
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import APP_NAME, hls
from .engine import Engine, SLOTS, file_stamp, friendly
from .p2p import MAX_TORRENT
from .state import PACKAGE, Problem, destination

STATIC = PACKAGE / "ui"
LINK_LIFETIME = 15 * 60


class Login(BaseModel):
    cookie: SecretStr = Field(min_length=1, max_length=32768)


class DriveLogin(BaseModel):
    credential: SecretStr = Field(min_length=1, max_length=32768)
    transfer: StrictBool = False


class Share(BaseModel):
    model_config = ConfigDict(extra="forbid")
    link: str = Field(min_length=1, max_length=16384)
    code: str = Field(default="", max_length=16)
    folder: str = Field(default="", max_length=500)


class Selection(Share):
    selected: list[Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]] = Field(min_length=1, max_length=5000)


class Batch(BaseModel):
    ids: list[Annotated[str, Field(pattern=r"^[a-f0-9]{24}$")]] = Field(min_length=1, max_length=5000)


class QueueControl(BaseModel):
    paused: StrictBool


def application(cfg, token=None, engine=None):
    key = token or secrets.token_urlsafe(32)
    download_key = secrets.token_bytes(32)

    def signature(jid, expiry):
        return hmac.digest(download_key, f"{jid}/{expiry}".encode(), "sha256").hex()

    @asynccontextmanager
    async def lifespan(app):
        e = engine or Engine(cfg)
        app.state.engine = e
        try:
            await e.start()
            yield
        finally:
            await e.close()

    app = FastAPI(title=APP_NAME, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.middleware("http")
    async def protect(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            auth = request.headers.get("Authorization", "")
            if not hmac.compare_digest(auth.encode(), ("Bearer " + key).encode()):
                return JSONResponse({"message": "控制台授权过期，请使用本次启动时的完整链接"}, 401)
        try:
            result = await call_next(request)
        except Exception as exc:
            result = JSONResponse({"message": friendly(exc)}, 500)
        result.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                               "Referrer-Policy": "no-referrer", "Content-Security-Policy":
                               "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})
        return result

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"message": "输入长度或格式不正确"}, 422)

    @app.exception_handler(Problem)
    async def problem(request, exc):
        return JSONResponse({"message": str(exc)}, 400)

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/app.js")
    async def script():
        return FileResponse(STATIC / "app.js", media_type="text/javascript")

    @app.get("/style.css")
    async def css():
        return FileResponse(STATIC / "style.css", media_type="text/css")

    @app.get("/banner.png")
    async def banner():
        return FileResponse(STATIC / "banner.png", media_type="image/png")

    @app.get("/api/status")
    async def status():
        e = app.state.engine
        owner = e.store.get("owner")
        jobs = []
        expiry = int(time.time()) // 60 * 60 + LINK_LIFETIME
        for job in e.store.jobs():
            row = e.public_job(job)
            if job.phase == "done" and job.root == str(cfg.root):
                if len(job.parts) > 1:
                    row["downloads"] = [
                        {"path": part["path"], "size": part["size"],
                         "url": f"/download/{job.id}/{expiry}/{signature(job.id + '/' + str(i), expiry)}/{i}"}
                        for i, part in enumerate(job.parts)]
                else:
                    row["download"] = f"/download/{job.id}/{expiry}/{signature(job.id, expiry)}"
                row["expires"] = expiry
            jobs.append(row)
        return {"account": owner[:8], "root": str(cfg.root), "cleanup": cfg.cleanup,
                "sources": e.sources.status(),
                "cloud_folder": e.store.get("name:" + owner) if owner else "",
                "warning": e.warning or e.go.notice, "jobs": jobs, "supports_selection": True,
                "protocols": True, "slots": SLOTS, "queue_paused": e.queue_paused,
                "seed_seconds": cfg.seed_seconds, "seed_ratio": cfg.seed_ratio,
                "upload_kib": cfg.p2p_upload_kib if e.go.bandwidth_job else 0}

    @app.api_route("/download/{jid}/{expiry}/{proof}/{index}", methods=["GET", "HEAD"])
    @app.api_route("/download/{jid}/{expiry}/{proof}", methods=["GET", "HEAD"])
    async def download(request: Request, jid: str, expiry: int, proof: str, index: int = -1):
        # A browser navigation cannot set Authorization. Grant access to one completed file only.
        subject = jid if index == -1 else f"{jid}/{index}"
        if not hmac.compare_digest(proof.encode(), signature(subject, expiry).encode()):
            return PlainTextResponse("下载链接无效，请返回下载站重新获取", 404)
        if expiry <= time.time():
            return PlainTextResponse("下载链接已过期，请返回下载站重新获取", 410)
        if "," in request.headers.get("range", ""):
            return PlainTextResponse("请使用单个下载区间", 416)
        try:
            job = app.state.engine.store.find(jid)
            if job.phase != "done" or job.root != str(cfg.root):
                raise Problem("任务不可下载")
            if 0 <= index < len(job.parts):
                part = job.parts[index]
                name, size, stamp = part["path"], part["size"], part["stamp"]
            elif index == -1 and len(job.parts) <= 1:
                name, size, stamp = job.path, job.size, job.verified_stamp
            else:
                raise Problem("文件索引无效")
            path = destination(cfg.root, name)
            stat = path.stat()
            if (not path.is_file() or stat.st_size != size or (stamp and file_stamp(stat) != stamp)):
                raise Problem("文件已变更")
        except (Problem, OSError, ValueError):
            return PlainTextResponse("文件未完成、已移动或内容发生变化，请检查 NAS 文件", 410)
        return FileResponse(path, stat_result=stat, filename=path.name,
                            media_type="application/octet-stream", content_disposition_type="attachment")

    @app.post("/api/torrent")
    async def upload_torrent(request: Request):
        blob = bytearray()
        async for block in request.stream():
            if len(blob) + len(block) > MAX_TORRENT:
                raise Problem("种子文件不能超过 4 MiB")
            blob.extend(block)
        return {"link": await app.state.engine.peers.upload(bytes(blob))}

    @app.api_route("/stream/{jid}/{proof}/{part}", methods=["GET", "HEAD"])
    async def stream(request: Request, jid: str, proof: str, part: str):
        return await hls.serve(app.state.engine, request, jid, proof, part)

    @app.post("/api/account")
    async def login(data: Login):
        return await app.state.engine.bind(data.cookie.get_secret_value())

    @app.post("/api/accounts/{kind}")
    async def account(kind: str, data: DriveLogin):
        return await app.state.engine.configure_source(kind, data.credential.get_secret_value(), data.transfer)

    @app.delete("/api/accounts/{kind}")
    async def remove_account(kind: str):
        return await app.state.engine.configure_source(kind)

    @app.post("/api/unbind")
    async def unbind():
        return await app.state.engine.unbind()

    @app.post("/api/check")
    async def check():
        e = app.state.engine
        async with e.control:
            owner = await e.validate()
            return {"account": owner[:8], "free": await e.quark.space()}

    @app.post("/api/preview")
    async def preview(data: Share):
        return await app.state.engine.submit(data.link, data.code, data.folder, True)

    @app.post("/api/jobs")
    async def submit(data: Share):
        return await app.state.engine.submit(data.link, data.code, data.folder)

    @app.post("/api/jobs/selected")
    async def selected(data: Selection):
        return await app.state.engine.submit(data.link, data.code, data.folder, selected=data.selected)

    @app.post("/api/queue/{action}")
    async def queue(action: str, data: Batch):
        rows = await app.state.engine.manage(data.ids, action)
        return {"count": len(rows)}

    @app.post("/api/queue-control")
    async def queue_control(data: QueueControl):
        return await app.state.engine.hold_queue(data.paused)

    @app.post("/api/jobs/{jid}/{action}")
    async def control(jid: str, action: str):
        return await app.state.engine.command(jid, action)

    @app.api_route("/content/{jid}/{signature}", methods=["GET", "HEAD"])
    async def relay(request: Request, jid: str, signature: str):
        return await app.state.engine.relay.serve(request, jid, signature)

    return app
