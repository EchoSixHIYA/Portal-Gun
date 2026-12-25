"""Local accounts, isolated workspaces and short-lived browser sessions."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import secrets
import socket
import sqlite3
import time
from collections import deque
from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING

from .engine import Engine, FINAL
from .sources import LABELS
from .state import CONNECTION_GUIDES, Problem, Store, destination, download_folder, USER_DIR

if TYPE_CHECKING:
    from nacl.public import PrivateKey
    from .login_routes import Attempt

LIFETIME = 12 * 3600
ITERATIONS = 600_000


def username(value):
    value = value.strip().lower()
    if not re.fullmatch(r"[a-z0-9\u4e00-\u9fff][a-z0-9_\-\u4e00-\u9fff]{1,31}", value):
        raise Problem("用户名需为 2–32 个中文、字母、数字、短横线或下划线，首字不能是符号")
    return value


def digest(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)


def make_password(password):
    if not 12 <= len(password) <= 256 or not password.strip():
        raise Problem("请使用 12–256 个字符的密码")
    salt = secrets.token_bytes(16)
    return salt, digest(password, salt)


@dataclass
class Session:
    user: str
    csrf: str
    expiry: float
    download_key: bytes
    login: Attempt | None = None
    oidc_upload: PrivateKey | None = field(default=None, repr=False)


class Site:
    def __init__(self, cfg, setup_key, engine=None):
        self.cfg = cfg
        cfg.state.mkdir(exist_ok=True, parents=True)
        self.db = sqlite3.connect(cfg.state / "users.sqlite3")
        self.db.row_factory = sqlite3.Row
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS users (
              name TEXT PRIMARY KEY, admin INTEGER NOT NULL, active INTEGER DEFAULT 1,
              salt BLOB NOT NULL, digest BLOB NOT NULL, go_port INTEGER UNIQUE NOT NULL,
              folder TEXT DEFAULT '', cleanup INTEGER, connections INTEGER
            )
        """)
        if "source_connections" not in {r["name"] for r in self.db.execute("PRAGMA table_info(users)")}:
            self.db.execute("ALTER TABLE users ADD COLUMN source_connections TEXT NOT NULL DEFAULT '{}'")
        self.db.execute("""CREATE TABLE IF NOT EXISTS identities(
            issuer TEXT NOT NULL, subject TEXT NOT NULL, name TEXT UNIQUE NOT NULL REFERENCES users(name),
            PRIMARY KEY(issuer,subject))""")
        self.db.execute("CREATE TABLE IF NOT EXISTS site_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        # An operator may change the admin's Gopeed port between launches.
        if self.db.execute("SELECT 1 FROM users WHERE admin=0 AND go_port IN (?,?)",
                           (cfg.port, cfg.go_port)).fetchone():
            self.db.close()
            raise Problem("配置端口与成员下载器冲突，请更换端口")
        with self.db:
            self.db.execute("UPDATE users SET go_port=? WHERE admin=1 AND go_port<>?",
                            (cfg.go_port, cfg.go_port))
        self.setup_key = setup_key if self.empty() else None
        self.secure = cfg.public_url.startswith("https://")
        self.cookie = ("__Host-" if self.secure else "") + f"portal_{cfg.port}"
        self.sessions = {}
        self.failures = {}
        self.lock = asyncio.Lock()
        self.workers = {}
        self.prepared = engine
        if engine:
            self.workers[cfg.go_port] = engine

    def empty(self):
        return self.db.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None

    def account(self, name):
        return self.db.execute("SELECT * FROM users WHERE name=?", (name,)).fetchone()

    def list_users(self):
        return [dict(r) for r in self.db.execute(
            "SELECT users.name,admin,active,identities.name IS NOT NULL AS oidc FROM users "
            "LEFT JOIN identities ON users.name=identities.name ORDER BY admin DESC,users.name")]

    def external(self, name):
        return self.db.execute("SELECT 1 FROM identities WHERE name=?", (name,)).fetchone() is not None

    def workspace(self, row):
        c = self.cfg
        if row["admin"]:
            return c.root, c.state
        part = "u-" + row["name"]
        return destination(c.root, USER_DIR + "/" + part, private=True), destination(c.state, "members/" + part)

    def settings(self, row):
        root, state = self.workspace(row)
        return replace(self.cfg, root=root, state=state, go_port=row["go_port"],
                       cleanup=self.cfg.cleanup if row["cleanup"] is None else bool(row["cleanup"]),
                       connections=min(row["connections"] or self.cfg.connections, self.cfg.connections),
                       source_connections={k: min(v, self.cfg.connections)
                                           for k, v in json.loads(row["source_connections"]).items()
                                           if k in CONNECTION_GUIDES},
                       relay_limit=self.cfg.connections)

    @staticmethod
    def display_root(row, cfg):
        return str(cfg.root) if row["admin"] else "我的下载"

    def profile(self, row):
        cfg = self.settings(row)
        return {"name": row["name"], "admin": bool(row["admin"]), "oidc": self.external(row["name"]),
                "folder": row["folder"],
                "root": self.display_root(row, cfg), "cleanup": cfg.cleanup, "connections": cfg.connections,
                "max_connections": self.cfg.connections, "source_connections": cfg.source_connections,
                "connection_guides": {kind: {"name": LABELS[kind], **asdict(guide)}
                                      for kind, guide in CONNECTION_GUIDES.items()}}

    def pick_port(self):
        used = {self.cfg.port, self.cfg.go_port}
        used.update(r[0] for r in self.db.execute("SELECT go_port FROM users"))
        for _ in range(32):
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            if port not in used:
                return port
        raise Problem("无法分配本机下载器端口")

    async def register(self, name, password, *, setup=None):
        name = username(name)
        async with self.lock:
            admin = setup is not None
            if admin and (not self.setup_key or not self.empty() or
                          not hmac.compare_digest(self.setup_key.encode(), setup.encode())):
                raise Problem("初始化链接无效，请使用 NAS 当前启动窗口里的链接")
            if not admin and self.empty():
                raise Problem("请先创建管理员")
            if self.account(name):
                raise Problem("该用户名已存在")
            salt, hashed = await asyncio.to_thread(make_password, password)
            return self._insert(name, admin, salt, hashed)

    def _insert(self, name, admin, salt, hashed, identity=None):
        port = self.cfg.go_port if admin else self.pick_port()
        if not admin:
            root, state = self.workspace({"admin": False, "name": name})
            if root.exists() or state.exists():
                raise Problem("已有同名目录，请使用其他用户名")
            root.mkdir(parents=True)
            state.mkdir(parents=True)
        with self.db:
            self.db.execute("INSERT INTO users(name,admin,salt,digest,go_port) VALUES (?,?,?,?,?)",
                            (name, int(admin), salt, hashed, port))
            if identity:
                self.db.execute("INSERT INTO identities VALUES (?,?,?)", (*identity, name))
        if admin:
            self.setup_key = None
            if self.cfg.container:
                (self.cfg.state / "setup-url").unlink(missing_ok=True)
        return self.account(name)

    def oidc_account(self, issuer, sub, preferred, allow_new):
        # No await between lookup and insert. Never attach an identity by display name.
        identity = issuer, sub
        row = self.db.execute("SELECT name FROM identities WHERE issuer=? AND subject=?", identity).fetchone()
        if row:
            return self.account(row["name"])
        if self.empty() or not allow_new:
            return None
        prefix = re.sub(r"[^a-z0-9_\-\u4e00-\u9fff]", "", str(preferred).lower())[:16]
        name = "oidc-" + (prefix + "-" if prefix else "") + secrets.token_hex(5)
        return self._insert(name, False, secrets.token_bytes(16), secrets.token_bytes(32), identity)

    async def verify(self, name, password):
        name = username(name)
        async with self.lock:
            now = time.monotonic()
            row = self.account(name)
            key = name if row else ""
            attempts = self.failures.setdefault(key, deque())
            while attempts and attempts[0] < now - 60:
                attempts.popleft()
            if len(attempts) >= 8:
                raise Problem("尝试次数过多，请稍后再试")
            hashed = await asyncio.to_thread(digest, password, row["salt"] if row else bytes(16))
            if not row or not row["active"] or self.external(name) or not hmac.compare_digest(row["digest"], hashed):
                attempts.append(now)
                raise Problem("用户名或密码不正确，或账号已停用")
            attempts.clear()
            return row

    def revoke(self, name):
        for k, v in list(self.sessions.items()):
            if v.user == name:
                self.sessions.pop(k)

    def issue(self, row, response, previous=None):
        now = time.monotonic()
        for k, v in list(self.sessions.items()):
            if v.expiry <= now or v is previous:
                self.sessions.pop(k)
        token = secrets.token_urlsafe(32)
        session = Session(row["name"], secrets.token_urlsafe(24), now + LIFETIME, secrets.token_bytes(32))
        self.sessions[token] = session
        response.set_cookie(self.cookie, token, max_age=LIFETIME, httponly=True, secure=self.secure, samesite="strict")
        return self.session_data(session)

    def session(self, request):
        token = request.cookies.get(self.cookie)
        s = self.sessions.get(token)
        if s and s.expiry > time.monotonic():
            return s
        self.sessions.pop(token, None)
        return None

    def session_data(self, s):
        if not s:
            return {"setup": self.empty(), "user": None}
        return {"setup": False, "user": self.profile(self.account(s.user)), "csrf": s.csrf}

    async def update_user(self, name, *, password=None, active=None):
        async with self.lock:
            if password is not None:
                if self.external(name):
                    raise Problem("OpenID 账号的密码由身份提供方管理")
                salt, hashed = await asyncio.to_thread(make_password, password)
                with self.db:
                    self.db.execute("UPDATE users SET salt=?,digest=? WHERE name=?", (salt, hashed, name))
                self.failures.pop(name, None)
            if active is not None:
                with self.db:
                    self.db.execute("UPDATE users SET active=? WHERE name=? AND admin=0", (int(active), name))
            self.revoke(name)

    def preferences(self, row, folder, cleanup, connections, source_connections=None):
        folder = download_folder(self.workspace(row)[0], folder)
        if not 1 <= connections <= self.cfg.connections:
            raise Problem("连接数超出站点允许的范围")
        if source_connections is not None and any(
                kind not in CONNECTION_GUIDES or type(value) is not int or not 1 <= value <= self.cfg.connections
                for kind, value in source_connections.items()):
            raise Problem("下载来源无效或线程数超出站点上限")
        # Old console versions omit this field. Only an explicit {} clears it.
        overrides = json.dumps(source_connections) if source_connections is not None else None
        with self.db:
            self.db.execute("UPDATE users SET folder=?,cleanup=?,connections=?,"
                            "source_connections=COALESCE(?,source_connections) WHERE name=?",
                            (folder, int(cleanup), connections, overrides, row["name"]))
        e = self.workers.get(row["go_port"])
        if e:
            e.cfg.cleanup, e.cfg.connections = cleanup, connections
            if source_connections is not None:
                e.cfg.source_connections = dict(source_connections)
        return self.profile(self.account(row["name"]))

    async def worker(self, row):
        port = row["go_port"]
        if port not in self.workers:
            async with self.lock:
                if port not in self.workers:
                    e = Engine(self.settings(self.account(row["name"])))
                    try:
                        await e.start()
                    except BaseException:
                        await e.close()
                        raise
                    self.workers[port] = e
        return self.workers[port]

    def signed_worker(self, jid, proof):
        for e in self.workers.values():
            if hmac.compare_digest(e.relay.signature(jid).encode(), proof.encode()):
                return e
        return None

    async def start(self):
        if self.prepared:
            await self.prepared.start()
        for row in self.db.execute("SELECT * FROM users"):
            _, state = self.workspace(row)
            if row["go_port"] in self.workers or not (state / "queue.sqlite3").exists():
                continue
            # Completed jobs alone don't need a resident downloader on every boot.
            store = Store(state)
            try:
                resume = any(j.phase not in FINAL for j in store.jobs())
            finally:
                store.close()
            if resume:
                await self.worker(row)

    async def close(self):
        try:
            await asyncio.gather(*(e.close() for e in self.workers.values()))
        finally:
            self.db.close()
