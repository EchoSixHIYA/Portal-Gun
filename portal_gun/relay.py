"""Loopback Range relay. Never put cloud cookies, share codes or CDN URLs in Gopeed."""
import asyncio
import hmac
import json
import re
import time
from collections import Counter
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx
from fastapi import Request, Response
from starlette.responses import StreamingResponse

from .quark import DOWNLOAD_HEADERS
from .public_http import VersionChanged, validate_type
from .state import Problem, unseal
from . import ftp


class DownloadTransport(httpx.AsyncBaseTransport):
    """Use IPv4 first on the NAS. Fall back to system address selection on connect failure."""
    def __init__(self, connections):
        limits = httpx.Limits(max_connections=connections, max_keepalive_connections=min(connections, 64))
        self.ipv4 = httpx.AsyncHTTPTransport(local_address="0.0.0.0", trust_env=False, limits=limits)
        self.dual = httpx.AsyncHTTPTransport(trust_env=False, limits=limits)

    async def handle_async_request(self, request):
        try:
            return await self.ipv4.handle_async_request(request)
        except (httpx.ConnectTimeout, httpx.ConnectError):
            return await self.dual.handle_async_request(request)

    async def aclose(self):
        await asyncio.gather(self.ipv4.aclose(), self.dual.aclose())


def object_crc(headers):
    # OSS returns the checksum of the whole object even for a one-byte range.
    value = headers.get("x-oss-hash-crc64ecma")
    if value is None:
        return ""
    if not re.fullmatch(r"[0-9]{1,20}", value) or int(value) >= 1 << 64:
        raise Problem("存储服务器返回的 CRC64 无效")
    return f"crc64:{int(value)}"


def check_url(url):
    u = urlsplit(url)
    host = u.hostname or ""
    if u.scheme != "https" or u.port not in (None, 443) or u.username is not None:
        raise Problem("下载地址协议或端口不受信任")
    if not re.fullmatch(r"[a-z0-9.-]+", host):
        raise Problem("无效的下载域名")
    if host.endswith(".quark.cn"):
        return True
    if host.endswith(".aliyuncs.com"):
        return False  # signed storage links do not receive Quark credentials
    raise Problem("未知下载域名，已阻止发送凭证")


def bounds(value, size):
    if not value:
        return 0, size - 1
    match = re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})", value)
    if not match or not any(match.groups()):
        raise ValueError
    if not match[1]:
        first, last = max(size - int(match[2]), 0), size - 1
    else:
        first, last = int(match[1]), min(int(match[2] or size), size - 1)
    if first > last:
        raise ValueError
    return first, last


class Relay:
    def __init__(self, store, cfg, quark, transport=None):
        self.store, self.cfg, self.quark = store, cfg, quark
        self.sources = None
        self.secret = store.secret("relay_key").encode()
        self.http = httpx.AsyncClient(transport=transport or DownloadTransport(cfg.relay_limit or cfg.connections),
                                     timeout=httpx.Timeout(45, connect=8), trust_env=False)
        self.locks = {}
        self.cache = {}
        self.failures = {}
        self.blocked = {}
        self.active = Counter()

    def signature(self, jid):
        return hmac.digest(self.secret, jid.encode(), "sha256").hex()

    def url(self, jid):
        return f"http://127.0.0.1:{self.cfg.port}/content/{jid}/{self.signature(jid)}"

    def forget(self, jid):
        self.locks.pop(jid, None)
        self.cache.pop(jid, None)
        self.failures.pop(jid, None)
        self.blocked.pop(jid, None)

    async def address(self, job, rejected=None):
        async with self.locks.setdefault(job.id, asyncio.Lock()):
            if job.id in self.blocked:
                raise Problem(self.blocked[job.id])
            cached = self.cache.get(job.id)
            if cached and cached[1] > time.time() and cached is not rejected:
                return cached
            try:
                if job.provider == "quark":
                    url, digest = await self.quark.link(job.saved, job.size)
                    check_url(url)
                else:
                    url, digest = await self.sources.link(job)
            except Problem as exc:
                # Waiting ranges must not each issue the same failed refresh request.
                self.blocked[job.id] = str(exc)
                raise
            args = parse_qs(urlsplit(url).query)
            expiry = (args.get("Expires") or args.get("expires") or [""])[0]
            until = time.time() + 210
            if expiry.isdigit() and len(expiry) <= 10:
                until = min(until, int(expiry) - 10)
            entry = (url, until, digest)
            self.cache[job.id] = entry
            return entry

    async def upstream(self, url, value):
        for _ in range(5):
            headers = dict(DOWNLOAD_HEADERS)
            if check_url(url):
                headers["Cookie"] = self.quark.cookie
            if value:
                headers["Range"] = value
            req = httpx.Request("GET", url, headers=headers)
            resp = await self.http.send(req, stream=True, follow_redirects=False)
            if not resp.is_redirect:
                return resp
            await resp.aclose()
            url = urljoin(url, resp.headers.get("location", ""))
        raise Problem("下载地址重定向过多")

    async def fetch(self, job, value, first, last, *, probe=False):
        async def connect(address):
            if job.provider == "ftp":
                source = json.loads(unseal(job.source))
                return await ftp.response(source, job.size, value, first, last)
            if job.provider == "quark":
                return await self.upstream(address, value)
            return await self.sources.open(job, address, value)

        ticket = await self.address(job)
        resp = await connect(ticket[0])
        if resp.status_code in (401, 403, 410, 412):
            await resp.aclose()
            ticket = await self.address(job, ticket)
            resp = await connect(ticket[0])
        try:
            if resp.status_code == 429:
                self.blocked[job.id] = "下载节点返回 429，请等待服务恢复后再重试"
                raise Problem(self.blocked[job.id])
            if resp.status_code in (401, 403, 410, 412):
                self.blocked[job.id] = f"刷新下载地址后仍返回 HTTP {resp.status_code}，请核对链接和访问权限"
                raise Problem(self.blocked[job.id])
            if probe and value and resp.status_code == 200 and job.provider != "quark":
                job.ranges = False
                value, last = "", job.size - 1
            length = str(last - first + 1)
            content_range = f"bytes {first}-{last}/{job.size}"
            if resp.status_code != (206 if value else 200):
                raise Problem(f"下载节点返回 HTTP {resp.status_code}，分段请求未满足")
            validate_type(resp, job.provider == "http")
            if ((value and resp.headers.get("content-range") != content_range)
                    or resp.headers.get("content-length", length) != length):
                raise Problem("云端内容或分段长度与分享文件不符，已拒收")
            crc = object_crc(resp.headers)
            if crc and job.checksum.startswith("crc64:") and crc != job.checksum:
                self.blocked[job.id] = "下载分段的整文件 CRC64 发生变化，已拒收"
                raise Problem(self.blocked[job.id])
            return resp, crc, ticket[2]
        except BaseException:
            await resp.aclose()
            raise

    async def prepare(self, job):
        """Check a real range and pin the integrity check before creating the Gopeed task."""
        try:
            if job.provider != "quark":
                await self.sources.check_ranges(job)
            value, last = ("bytes=0-0", 0) if job.ranges else ("", job.size - 1)
            resp, crc, digest = await self.fetch(job, value, 0, last, probe=True)
            try:
                received = 0
                async for chunk in resp.aiter_bytes():
                    received += len(chunk)
                    if not job.ranges and received:
                        received = 1
                        break
                    if received > 1:
                        break
                if received != 1:
                    raise Problem("首字节探测返回的数据长度不符")
            finally:
                await resp.aclose()
        except httpx.HTTPError:
            raise Problem("连接下载节点失败，请检查 NAS 网络后重试") from None
        # Preserve a source hash. The download API's md5 can differ from the stored bytes.
        if job.checksum:
            return job.checksum
        if digest.startswith(("sha256:", "sha1:")):
            return digest
        return crc or digest

    async def serve(self, request: Request, jid: str, signature: str):
        if not hmac.compare_digest(self.signature(jid), signature):
            return Response(status_code=404)
        job = self.store.find(jid)
        valid = (job.saved and job.owner == self.store.get("owner") if job.provider == "quark"
                 else job.owner == "source:" + job.provider and self.sources is not None)
        if job.phase not in ("creating", "downloading") or not valid:
            return Response(status_code=410)
        value = request.headers.get("range", "") if job.ranges else ""
        try:
            first, last = bounds(value, job.size)
        except ValueError:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{job.size}"})
        length = last - first + 1
        headers = {"Accept-Ranges": "bytes", "Content-Length": str(length),
                   "Content-Type": "application/octet-stream", "ETag": f'"{jid}"'}
        status = 206 if value else 200
        if not job.ranges:
            headers["Accept-Ranges"] = "none"
        if value:
            headers["Content-Range"] = f"bytes {first}-{last}/{job.size}"
        if request.method == "HEAD":
            return Response(headers=headers, status_code=status)
        try:
            resp, _, _ = await self.fetch(job, value, first, last)
        except (Problem, httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            if isinstance(exc, VersionChanged):
                self.blocked[jid] = str(exc)
            self.failures[jid] = str(exc) if isinstance(exc, Problem) else "获取下载流失败"
            return Response(status_code=502)

        async def stream():
            self.active[jid] += 1
            try:
                async for chunk in resp.aiter_bytes(32 * 1024):
                    yield chunk
            finally:
                self.active[jid] -= 1
                if not self.active[jid]:
                    del self.active[jid]
                await resp.aclose()

        return StreamingResponse(stream(), headers=headers, status_code=status)
