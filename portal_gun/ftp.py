"""Public FTP with a pinned control connection and passive, same-host data channels."""
import asyncio
import ftplib
import socket
import ssl
from urllib.parse import unquote, urlsplit

import httpx

from .public_http import addresses
from .state import Problem, safe_name


def parse_ftp(url):
    try:
        u = urlsplit(url)
        port = u.port or (990 if u.scheme == "ftps" else 21)
        path = unquote(u.path or "/", errors="strict")
        user, password = unquote(u.username or "anonymous"), unquote(u.password or "")
    except (ValueError, UnicodeError):
        raise Problem("FTP 地址格式错误") from None
    if (u.scheme not in {"ftp", "ftps", "ftpes"} or not u.hostname or u.query or u.fragment
            or "\\" in url or "%" in u.hostname or u.port == 0 or not path.startswith("/")
            or any(ord(c) < 32 or ord(c) == 127 for c in user + password + path + url)
            or any(p in (".", "..") for p in path.split("/")) or "\\" in path):
        raise Problem("FTP 地址或目录无效")
    if u.scheme == "ftp" and (u.username or u.password):
        raise Problem("明文 FTP 仅接受匿名访问，需要密码时请使用 FTPS 或 FTPES")
    return u, port, path, user, password


class Passive:
    def makepasv(self):
        _, port = super().makepasv()
        if not 1024 <= port <= 65535:
            raise Problem("FTP 被动数据端口不安全")
        return self.sock.getpeername()[0], port


class Plain(Passive, ftplib.FTP):
    pass


class Secure(Passive, ftplib.FTP_TLS):
    pass


def connect(params, ip):
    u, port, _, user, password = params
    ftp = Plain(timeout=14) if u.scheme == "ftp" else Secure(timeout=14, context=ssl.create_default_context())
    try:
        if u.scheme == "ftps":
            ftp.host, ftp.port = u.hostname, port
            ftp.sock = socket.create_connection((ip, port), timeout=14)
            ftp.af = ftp.sock.family
            ftp.sock = ftp.context.wrap_socket(ftp.sock, server_hostname=ftp.host)
            ftp.file = ftp.sock.makefile("r", encoding="utf8")
            ftp.welcome = ftp.getresp()
        else:
            ftp.connect(ip, port)
            ftp.host = u.hostname
        ftp.login(user, password)
        if isinstance(ftp, Secure):
            ftp.prot_p()
        ftp.voidcmd("TYPE I")
        return ftp
    except BaseException:
        ftp.close()
        raise


def modified(ftp, path):
    try:
        return ftp.sendcmd("MDTM " + path)
    except ftplib.error_perm:
        return ""


def supports_rest(ftp):
    try:
        return "REST STREAM" in ftp.sendcmd("FEAT").upper()
    except ftplib.error_perm:
        return False


def listing(params, ip):
    ftp = connect(params, ip)
    try:
        path = params[2]
        rest = supports_rest(ftp)
        found = []

        def append(remote, name, size):
            if not size or size < 0 or len(found) >= 5000:
                raise Problem("FTP 文件为空、大小未知或目录超过 5000 个文件")
            found.append(dict(path=name, size=size, fid=remote, parent="", checksum="", ranges=rest,
                              version=modified(ftp, remote)))

        if not path.endswith("/"):
            try:
                size = ftp.size(path)
            except ftplib.error_perm:
                size = None
            if size:
                append(path, safe_name(path.rsplit("/", 1)[-1]), size)
                return found
        root = path.rstrip("/")
        prefix = safe_name(root.rsplit("/", 1)[-1]) + "/" if root else ""
        todo = [(root, prefix)]
        count = 0
        while todo:
            remote, prefix = todo.pop()
            count += 1
            if count > 2000 or prefix.count("/") > 64:
                raise Problem("FTP 目录过深或过多")
            lines = []
            def collect(line):
                if len(lines) >= 5002:
                    raise Problem("FTP 单目录条目过多")
                lines.append(line)
            ftp.retrlines("MLSD " + (remote or "/"), collect)
            ftp.voidcmd("TYPE I")
            for line in lines:
                raw, _, name = line.partition(" ")
                facts = dict(s.split("=", 1) for s in raw.lower().split(";") if "=" in s)
                if facts.get("type") not in ("dir", "file"):
                    continue
                if "/" in name or "\\" in name or any(ord(c) < 32 for c in name):
                    raise Problem("FTP 目录包含无效名称")
                local, child = prefix + safe_name(name), remote + "/" + name
                if facts["type"] == "dir":
                    todo.append((child, local + "/"))
                else:
                    append(child, local, int(facts.get("size") or ftp.size(child) or 0))
        if not found:
            raise Problem("FTP 目录中没有可下载的文件")
        return found
    finally:
        ftp.close()


async def endpoint(url):
    params = parse_ftp(url)
    ips = await addresses(params[0].hostname, params[1])
    return params, next((ip for ip in ips if ":" not in ip), ips[0])


async def scan(url):
    try:
        return await asyncio.to_thread(listing, *await endpoint(url))
    except (*ftplib.all_errors, ValueError):
        raise Problem("FTP 连接、证书或目录读取失败，目录浏览需要服务器支持 MLSD") from None


class FTPStream(httpx.AsyncByteStream):
    def __init__(self, ftp, data, length):
        self.ftp, self.data, self.remaining = ftp, data, length

    async def __aiter__(self):
        try:
            while self.remaining:
                chunk = await asyncio.to_thread(self.data.recv, min(self.remaining, 131072))
                if not chunk:
                    raise httpx.ReadError("FTP 数据提前结束")
                self.remaining -= len(chunk)
                yield chunk
        except OSError:
            raise httpx.ReadError("FTP 数据连接中断") from None

    async def aclose(self):
        self.data.close()
        self.ftp.close()


def transfer(params, ip, remote, version, size, start, end):
    ftp = connect(params, ip)
    try:
        if ftp.size(remote) != size or (version and modified(ftp, remote) != version):
            raise Problem("FTP 原文件已改变，请重新解析")
        data = ftp.transfercmd("RETR " + remote, rest=start or None)
        return FTPStream(ftp, data, end - start + 1)
    except BaseException:
        ftp.close()
        raise


async def response(source, size, value, start, end):
    url, _, _, remote, version = source
    try:
        stream = await asyncio.to_thread(transfer, *await endpoint(url), remote, version, size, start, end)
    except ftplib.all_errors:
        raise Problem("无法读取 FTP 文件，请检查登录、文件权限及续传支持") from None
    headers = {"Content-Length": str(end - start + 1)}
    if value:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return httpx.Response(206 if value else 200, headers=headers, stream=stream)
