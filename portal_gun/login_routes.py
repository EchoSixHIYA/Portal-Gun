"""Session-bound, one-use QR grants. Do not persist unfinished attempts."""
import asyncio
import json
import re
import secrets
import time
import weakref
from typing import Literal

from fastapi import Request
from pydantic import Field

from .auth import Form
from .drive_login import EXPIRED, PROVIDERS, png
from .state import Problem
from .sources import check_baidu_folder


DriveKind = Literal["quark", "uc", "ali", "baidu", "xunlei"]


class Start(Form):
    kind: DriveKind
    folder: str = Field(default="", max_length=513)


class Handle(Form):
    id: str = Field(min_length=32, max_length=32)


class Attempt:
    def __init__(self, data, transport):
        self.id = secrets.token_urlsafe(24)
        self.kind = data.kind
        self.folder = data.folder.strip()
        self.provider = PROVIDERS[data.kind](transport)
        self.lock = asyncio.Lock()
        self.deadline = 0
        self.next_poll = 0

    def credential(self, grant):
        if self.kind == "baidu" and self.folder:
            return json.dumps({"cookie": grant, "folder_id": self.folder})
        if isinstance(grant, dict):
            if self.folder:
                grant["folder_id"] = self.folder
            return json.dumps(grant)
        return grant


def expire(ref, handle):
    session = ref()
    if session and session.login and session.login.id == handle:
        session.login = None


def supersede(site, user, kind):
    # An old confirmation cannot overwrite a newer login or undo an unbind.
    for session in site.sessions.values():
        if session.user == user and session.login and session.login.kind == kind:
            session.login = None


def add_login_routes(app, site, transport=None):
    @app.post("/api/drive-login/start")
    async def start(request: Request, data: Start):
        session = request.state.session
        attempt = Attempt(data, transport)
        if data.folder:
            if data.kind == "baidu":
                check_baidu_folder(attempt.folder)
            elif data.kind in {"ali", "xunlei"}:
                if not re.fullmatch(r"[!-~]{1,256}", attempt.folder) or attempt.folder in {"0", "root"}:
                    raise Problem("请指定云盘专用子目录的文件夹 ID")
            else:
                raise Problem("此网盘不支持指定转存目录")
        supersede(site, session.user, data.kind)
        session.login = attempt
        try:
            provider = attempt.provider
            challenge = await provider.request(provider.begin)
            if site.session(request) is not session or session.login is not attempt:
                raise Problem(EXPIRED)
            image = png(challenge)
            attempt.deadline = time.monotonic() + provider.lifetime
            attempt.next_poll = time.monotonic() + provider.interval
            asyncio.get_running_loop().call_later(provider.lifetime, expire, weakref.ref(session), attempt.id)
            return {"id": attempt.id, "png": image, "interval": provider.interval, "expires": provider.lifetime}
        except BaseException:
            expire(weakref.ref(session), attempt.id)
            raise

    @app.post("/api/drive-login/cancel")
    async def cancel(request: Request, data: Handle):
        expire(weakref.ref(request.state.session), data.id)
        return {"ok": True}

    @app.post("/api/drive-login/poll")
    async def poll(request: Request, data: Handle):
        session = request.state.session
        attempt = session.login
        if not attempt or not secrets.compare_digest(attempt.id.encode(), data.id.encode()):
            raise Problem(EXPIRED)

        def check():
            if (site.session(request) is not session or session.login is not attempt
                    or time.monotonic() >= attempt.deadline):
                raise Problem(EXPIRED)

        async with attempt.lock:
            provider = attempt.provider
            try:
                check()
                delay = attempt.next_poll - time.monotonic()
                if delay <= 0:
                    grant = await provider.request(provider.poll)
                    check()
                    if grant:
                        engine = request.state.engine
                        if attempt.kind == "quark":
                            result = await engine.bind(grant, guard=check)
                        else:
                            result = await engine.configure_source(attempt.kind, attempt.credential(grant),
                                                                   bool(attempt.folder), guard=check)
                        expire(weakref.ref(session), attempt.id)
                        return {"state": "bound", **result}
                    delay = provider.interval
                    attempt.next_poll = time.monotonic() + delay
                return {"state": "scanned" if provider.scanned else "waiting", "interval": delay}
            except BaseException:
                expire(weakref.ref(session), attempt.id)
                raise
