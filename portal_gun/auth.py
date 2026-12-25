"""Portal Gun identity and personal settings. Provider credentials stay in each Engine."""
import hmac
from urllib.parse import urlsplit

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, StrictInt

from .state import Problem, download_folder
from .users import username


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Credentials(Form):
    name: str = Field(min_length=1, max_length=32)
    password: SecretStr = Field(max_length=256)


class Setup(Credentials):
    key: SecretStr = Field(max_length=128)


class NewPassword(Form):
    current: SecretStr = Field(max_length=256)
    password: SecretStr = Field(max_length=256)


class MemberChange(Form):
    active: StrictBool | None = None
    password: SecretStr | None = Field(default=None, max_length=256)


class Folder(Form):
    folder: str = Field(max_length=500)


class Preferences(Folder):
    connections: StrictInt
    source_connections: dict[str, StrictInt] | None = Field(default=None, max_length=16)
    cleanup: StrictBool


def error(message, status):
    return JSONResponse({"message": message}, status_code=status)


async def authorize(site, request):
    path = request.url.path
    if not path.startswith("/api/"):
        return None
    origin = request.headers.get("origin")
    expected = str(request.base_url).rstrip("/")
    public = site.cfg.public_url
    if public and request.headers.get("host", "").lower() == urlsplit(public).netloc.lower():
        expected = public
    if origin and origin != expected:
        return error("不允许跨站访问", 403)
    session = site.session(request)
    request.state.session = session
    if path in ("/api/auth/oidc/start", "/api/auth/setup", "/api/auth/login", "/api/auth/session"):
        return None
    if not session or not hmac.compare_digest(session.csrf.encode(), request.headers.get("x-portal-session", "").encode()):
        return error("登录已过期，请重新登录", 401)
    row = site.account(session.user)
    if not row or not row["active"]:
        return error("账号不可用，请重新登录", 401)
    request.state.user = row
    if path in {"/api/users", "/api/admin/oidc"} or path.startswith("/api/users/"):
        if not row["admin"]:
            return error("仅管理员可以管理用户", 403)
    elif not path.startswith("/api/auth/") and path not in {"/api/settings", "/api/settings/folder"}:
        request.state.engine = await site.worker(row)
    return None


def add_routes(app, site):
    @app.get("/api/auth/session")
    async def current(request: Request):
        data = site.session_data(request.state.session)
        login = getattr(app.state, "oidc", None)
        if login and not data["user"] and not data["setup"] and login.matches(request):
            data["oidc"] = login.config.label
        return data

    @app.post("/api/auth/setup")
    async def setup(request: Request, data: Setup, response: Response):
        row = await site.register(data.name, data.password.get_secret_value(), setup=data.key.get_secret_value())
        return site.issue(row, response, request.state.session)

    @app.post("/api/auth/login")
    async def login(request: Request, data: Credentials, response: Response):
        row = await site.verify(data.name, data.password.get_secret_value())
        return site.issue(row, response, request.state.session)

    @app.post("/api/auth/logout")
    async def logout(request: Request, response: Response):
        site.sessions.pop(request.cookies.get(site.cookie), None)
        response.delete_cookie(site.cookie, secure=site.secure, httponly=True, samesite="strict")
        return {"ok": True}

    @app.post("/api/auth/password")
    async def password(request: Request, data: NewPassword, response: Response):
        row = await site.verify(request.state.session.user, data.current.get_secret_value())
        await site.update_user(row["name"], password=data.password.get_secret_value())
        return site.issue(row, response)

    @app.post("/api/settings/folder")
    async def check_folder(request: Request, data: Folder):
        root, _ = site.workspace(request.state.user)
        return {"folder": download_folder(root, data.folder)}

    @app.post("/api/settings")
    async def settings(request: Request, data: Preferences):
        return site.preferences(request.state.user, data.folder, data.cleanup, data.connections,
                                data.source_connections)

    @app.get("/api/users")
    async def users():
        return {"users": site.list_users()}

    @app.post("/api/users")
    async def create_user(data: Credentials):
        await site.register(data.name, data.password.get_secret_value())
        return {"users": site.list_users()}

    @app.post("/api/users/{name}")
    async def change_user(name: str, data: MemberChange):
        row = site.account(username(name))
        if not row or row["admin"]:
            raise Problem("请选择普通用户，管理员密码请在个人设置中修改")
        if (data.active is None) == (data.password is None):
            raise Problem("请指定一项操作")
        password = None if data.password is None else data.password.get_secret_value()
        await site.update_user(row["name"], password=password, active=data.active)
        return {"users": site.list_users()}
