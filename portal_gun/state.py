"""Local queue and Windows user-bound secret storage. Always run on the NAS."""
from __future__ import annotations

import base64
import ctypes as ct
import ipaddress
import json
import ntpath
import os
import re
import secrets
import sqlite3
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

PACKAGE = Path(__file__).resolve().parent
BASE = PACKAGE.parent
USER_DIR = "pgusers"  # Reserved under the legacy administrator's download root.
STAGING = ".nas-incomplete"
MAX_CONNECTIONS = 3000  # GeZi Overload is opt-in. Keep automatic Quark downloads at Boost.


@dataclass(frozen=True)
class ConnectionGuide:
    default: int
    low: int
    high: int


# Preserve existing automatic choices. Recommendations are tuning ranges, not
# provider limits. See the operation manual for the reference implementations.
CONNECTION_GUIDES = {
    "quark": ConnectionGuide(1024, 256, 512),
    "uc": ConnectionGuide(32, 64, 256),
    "ali": ConnectionGuide(8, 8, 64),
    "xunlei": ConnectionGuide(8, 4, 16),
    "baidu": ConnectionGuide(1, 1, 4),
    "http": ConnectionGuide(4, 4, 16),
    "dropbox": ConnectionGuide(4, 2, 8),
    "gdrive": ConnectionGuide(4, 2, 8),
    "ftp": ConnectionGuide(2, 1, 4),
}


def state_path() -> Path:
    return Path("/data") if os.environ.get("PORTAL_CONTAINER") == "1" else BASE / ".state"


class Problem(Exception):
    """A message safe to display in the client. Never include URLs or credentials."""


@dataclass
class Settings:
    root: Path = BASE / "downloads"
    state: Path = field(default_factory=state_path)
    executable: Path = BASE / ".runtime/gopeed-web-v2.0.0-windows-amd64/gopeed.exe"
    port: int = 19781
    go_port: int = 19782
    connections: int = MAX_CONNECTIONS
    cleanup: bool = True
    p2p_upload_kib: int = 1024
    seed_seconds: int = 1
    seed_ratio: float = 0.0
    relay_limit: int | None = None  # Site-wide ceiling for a user who changes preferences at runtime.
    lan_ip: str = ""
    public_url: str = ""
    container: bool = False
    source_connections: dict[str, int] = field(default_factory=dict)

    @property
    def listen_host(self):
        return "0.0.0.0" if self.lan_ip or self.container else "127.0.0.1"

    def requested_connections(self, kind: str, override: int | None = None) -> int:
        if kind not in CONNECTION_GUIDES:
            if override is not None:
                raise Problem("此协议由 Gopeed 管理并发，不能指定分段线程数")
            return 0
        if override is not None:
            if type(override) is not int or not 1 <= override <= self.connections:
                raise Problem(f"本次线程数需在 1 到个人上限 {self.connections} 之间")
            return override
        return min(self.connections, self.source_connections.get(kind, CONNECTION_GUIDES[kind].default))

    def connections_for(self, size: int, requested: int | None = None) -> int:
        # GeZi's size tiers bound the useful work per file. Gopeed also splits dynamically.
        unit = 512 if size < 8 << 20 else 256 if size < 64 << 20 else 128
        part = unit << 10
        return min(requested or self.connections, self.relay_limit or self.connections,
                   max(1, (size + part - 1) // part))

    def job_connections(self, job: Job) -> int:
        if not job.ranges:
            return 1
        # Older queue records do not have a snapshot. New tasks retain their
        # original selection even if the user edits preferences before dispatch.
        requested = job.requested_connections or self.requested_connections(job.provider)
        return self.connections_for(job.size, requested)

    @classmethod
    def load(cls):
        container = os.environ.get("PORTAL_CONTAINER") == "1"
        file = (state_path() if container else BASE) / "local.toml"
        data = tomllib.loads(file.read_text(encoding="utf-8-sig")) if file.exists() else {}
        if set(data) - {"root", "connections", "cleanup", "port", "go_port",
                        "p2p_upload_kib", "seed_seconds", "seed_ratio", "lan_ip", "public_url"}:
            raise Problem("local.toml 中有未知设置")
        if "root" in data:
            data["root"] = BASE / data["root"]
        if container:
            data.update(container=True, root=Path("/downloads"), port=19781,
                        executable=Path("/usr/local/bin/gopeed"))
            data.setdefault("p2p_upload_kib", 0)
        if os.environ.get("PORTAL_PUBLIC_URL"):
            data["public_url"] = os.environ["PORTAL_PUBLIC_URL"]
        cfg = cls(**data)
        if not isinstance(cfg.public_url, str):
            raise Problem("public_url 必须是站点地址")
        if cfg.public_url:
            try:
                cfg.public_url = cfg.public_url.rstrip("/").lower()
                u = urlsplit(cfg.public_url)
                if (u.scheme not in {"http", "https"} or not u.hostname or u.username is not None
                        or u.path or u.query or u.fragment or u.port == 0 or not cfg.public_url.isascii()
                        or cfg.public_url != f"{u.scheme}://{u.netloc}" or "\\" in u.netloc
                        or any(c.isspace() for c in u.netloc)):
                    raise ValueError
            except (ValueError, AttributeError):
                raise Problem("public_url 应为完整站点地址，不含路径、凭据或查询参数") from None
        if cfg.lan_ip != "":
            try:
                address = ipaddress.IPv4Address(cfg.lan_ip)
            except ValueError:
                raise Problem("lan_ip 应填写 NAS 的局域网 IPv4 地址") from None
            if (not isinstance(cfg.lan_ip, str) or not address.is_private or address.is_loopback
                    or address.is_unspecified or address.is_reserved or address.is_link_local):
                raise Problem("lan_ip 应填写 NAS 的局域网 IPv4 地址")
        if (type(cfg.connections) is not int or not 1 <= cfg.connections <= MAX_CONNECTIONS
                or type(cfg.cleanup) is not bool
                or type(cfg.p2p_upload_kib) is not int or not 0 <= cfg.p2p_upload_kib <= 1048576
                or type(cfg.seed_seconds) is not int or not 1 <= cfg.seed_seconds <= 604800
                or type(cfg.seed_ratio) not in (int, float) or not 0 <= cfg.seed_ratio <= 100
                or not 1024 <= cfg.port <= 65535 or not 1024 <= cfg.go_port <= 65535
                or cfg.port == cfg.go_port):
            raise Problem("请检查端口、连接数和清理设置")
        cfg.root = cfg.root.resolve()
        if cfg.root.anchor == str(cfg.root) or str(cfg.root).startswith("\\\\"):
            raise Problem("请选择 NAS 本机盘上的专用下载文件夹")
        for folder in (BASE, cfg.state, BASE / ".runtime", BASE / ".venv", PACKAGE):
            if folder.is_relative_to(cfg.root) or (folder != BASE and cfg.root.is_relative_to(folder)):
                raise Problem("下载目录不能包含项目或位于程序数据目录内")
        return cfg


def safe_name(name: str) -> str:
    if not name or name.strip() in {".", "..", ""}:
        raise Problem("文件名或路径含空段、点或上级目录")
    clean = re.sub(r'[\x00-\x1f<>:"/\\|?*%]', "_", name).rstrip(" .")
    if not clean or len(clean) > 200:
        raise Problem("文件名过长或无效")
    return "_" + clean if ntpath.isreserved(clean) else clean


def subdir(raw: str) -> str:
    if not raw:
        return ""
    parts = raw.replace("\\", "/").split("/")
    if any(safe_name(p) != p for p in parts):
        raise Problem("保存位置只接受下载根目录下的相对路径，如 电视剧/第一季")
    return "/".join(parts)


def destination(root: Path, path: str, *, private=False) -> Path:
    path = subdir(path)
    if not private and path.split("/")[0].casefold() == USER_DIR:
        raise Problem("此目录由站点保留，请更换目录")
    base = root.resolve()
    full = base / path
    if not path or not full.resolve().is_relative_to(base) or full.resolve() != full:
        raise Problem("路径越界或含目录链接")
    return full


def download_folder(root: Path, raw: str) -> str:
    """Validate an optional personal subdirectory without creating it."""
    folder = subdir(raw.strip())
    if not folder:
        return ""
    if folder.split("/")[0].casefold() == STAGING:
        raise Problem("这是下载器的临时目录，请选择其他目录")
    target = destination(root, folder)
    for _ in folder.split("/"):
        if target.exists() and not target.is_dir():
            raise Problem("保存路径中已有同名文件，请更换目录")
        target = target.parent
    return folder


class _Blob(ct.Structure):
    _fields_ = [("size", ct.c_uint32), ("ptr", ct.c_void_p)]


def _protect(data: bytes, encrypt: bool) -> bytes:
    if os.name != "nt":
        from .vault import protect
        return protect(data, encrypt)
    buf = ct.create_string_buffer(data)
    src = _Blob(len(data), ct.addressof(buf))
    out = _Blob()
    fn = ct.windll.crypt32.CryptProtectData if encrypt else ct.windll.crypt32.CryptUnprotectData
    if not fn(ct.byref(src), None, None, None, None, 1, ct.byref(out)):
        raise Problem("Windows 凭证保护失败，请检查是否由同一 NAS 用户启动")
    try:
        return ct.string_at(out.ptr, out.size)
    finally:
        ct.windll.kernel32.LocalFree(ct.c_void_p(out.ptr))


def seal(value: str) -> str:
    return base64.b64encode(_protect(value.encode(), True)).decode("ascii")


def unseal(value: str) -> str:
    return _protect(base64.b64decode(value), False).decode()


@dataclass
class Job:
    path: str
    size: int
    owner: str
    source: str  # encrypted share ID, passcode, parent and original fid
    checksum: str = ""
    id: str = field(default_factory=lambda: secrets.token_hex(12))
    phase: str = "queued"
    folder: str = ""
    transfer: str = ""
    saved: str = ""
    gid: str = ""
    error: str = ""
    progress: int = 0
    cleaned: bool = False
    attempts: int = 0
    cleanup: bool = True
    root: str = ""
    verified_stamp: str = ""
    provider: str = "quark"
    ranges: bool = True
    copy_pending: bool = False
    parts: list[dict] = field(default_factory=list)
    unselected: list[str] = field(default_factory=list)
    requested_connections: int = 0

    def targets(self):
        return [p["path"] for p in self.parts] or [self.path]

    def public(self):
        return {k: getattr(self, k) for k in (
            "id", "path", "size", "phase", "error", "progress", "cleaned", "cleanup", "gid",
            "provider", "ranges"
        )}


class Store:
    def __init__(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(folder / "queue.sqlite3")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS queue_order (id TEXT PRIMARY KEY, position INTEGER NOT NULL);
        """)

    def close(self):
        self.db.close()

    def get(self, key, default=""):
        row = self.db.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
        return unseal(row[0]) if row else default

    def put(self, key, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO config VALUES (?,?)", (key, seal(value)))

    def secret(self, key):
        value = self.get(key)
        if not value:
            value = secrets.token_urlsafe(32)
            self.put(key, value)
        return value

    def jobs(self):
        sql = """SELECT jobs.data FROM jobs LEFT JOIN queue_order USING(id)
                 ORDER BY position IS NULL, position, jobs.rowid"""
        return [Job(**json.loads(data)) for (data,) in self.db.execute(sql)]

    def reorder(self, jobs):
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO queue_order VALUES (?,?)",
                                [(j.id, i) for i, j in enumerate(jobs)])

    def remove(self, jobs):
        with self.db:
            self.db.executemany("DELETE FROM queue_order WHERE id=?", [(j.id,) for j in jobs])
            self.db.executemany("DELETE FROM jobs WHERE id=?", [(j.id,) for j in jobs])

    def find(self, jid):
        row = self.db.execute("SELECT data FROM jobs WHERE id=?", (jid,)).fetchone()
        if not row:
            raise Problem("任务不存在")
        return Job(**json.loads(row[0]))

    def save(self, *jobs: Job):
        with self.db:
            self.db.executemany(
                "INSERT INTO jobs(id,data) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                [(j.id, json.dumps(asdict(j), ensure_ascii=False)) for j in jobs],
            )
