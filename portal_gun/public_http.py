"""Untrusted public file URLs. Pin a checked address while retaining the original TLS name."""
import asyncio
import ipaddress
import re
import socket
from email.message import Message
from urllib.parse import unquote, urljoin

import httpx

from .state import Problem, safe_name


class VersionChanged(Problem):
    """A request would mix representations from different versions of a file."""


def parse_url(raw):
    if not isinstance(raw, str) or not raw or "\\" in raw or re.search(r"[\x00-\x20\x7f]", raw):
        raise Problem("下载链接包含非法字符")
    try:
        url = httpx.URL(raw)
        host = url.raw_host.decode()
    except (ValueError, httpx.InvalidURL, UnicodeError):
        raise Problem("下载链接格式错误") from None
    if (url.scheme not in {"http", "https"} or not host or url.userinfo or "%" in host
            or url.port == 0 or "@" in raw.partition("://")[2].split("/", 1)[0].split("?", 1)[0]):
        raise Problem("只支持不含登录信息的 HTTP / HTTPS 公网地址")
    return url.copy_with(fragment=None)


def public_ip(raw):
    ip = ipaddress.ip_address(raw)
    if ip.version == 6:
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip.sixtofour or ip.teredo or ip in ipaddress.ip_network("64:ff9b::/96"):
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local)


async def addresses(host, port):
    if host.rstrip(".").lower().endswith((".localhost", ".local", ".internal")) or host.rstrip(".") == "localhost":
        raise Problem("不能下载 NAS 或内网地址")
    try:
        async with asyncio.timeout(8):
            answers = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, TimeoutError, UnicodeError):
        raise Problem("无法解析下载域名") from None
    ips = list(dict.fromkeys(a[4][0] for a in answers))
    if not ips or not all(public_ip(ip) for ip in ips):
        raise Problem("下载地址或跳转目标不是公网地址")
    return ips


class PublicTransport(httpx.AsyncBaseTransport):
    def __init__(self, pool_limit=64):
        self.pool_limit = max(64, pool_limit)
        # An IP alone cannot identify the TLS origin. Give each host its own pool.
        self.pools = {}
        self.unpooled = httpx.AsyncHTTPTransport(trust_env=False, limits=httpx.Limits(
            max_connections=self.pool_limit, max_keepalive_connections=0))
        self.preferred = {}

    def pool(self, host):
        if host not in self.pools:
            if len(self.pools) >= 32:
                return self.unpooled
            self.pools[host] = httpx.AsyncHTTPTransport(trust_env=False, limits=httpx.Limits(
                max_connections=self.pool_limit, max_keepalive_connections=4, keepalive_expiry=30))
        return self.pools[host]

    async def handle_async_request(self, request):
        url = parse_url(str(request.url))
        host = url.raw_host.decode()
        port = url.port or (443 if url.scheme == "https" else 80)
        ips = await addresses(host, port)
        ips.sort(key=lambda ip: (ip != self.preferred.get((host, port)), ":" in ip))
        for ip in ips[:4] + ips[:2]:
            req = httpx.Request(request.method, url.copy_with(host=ip), headers=request.headers,
                                stream=request.stream, extensions={**request.extensions, "sni_hostname": host})
            try:
                # No request body. Try a different checked address if the connection
                # comes up but no response headers arrive before the probe deadline.
                async with asyncio.timeout(12):
                    resp = await self.pool(host).handle_async_request(req)
                if len(self.preferred) >= 128:
                    self.preferred.clear()
                self.preferred[host, port] = ip
                return resp
            except (TimeoutError, httpx.ConnectError, httpx.ConnectTimeout, httpx.RemoteProtocolError,
                    httpx.ReadTimeout, httpx.ReadError):
                continue
        raise Problem("无法建立下载连接，请检查网络或服务器证书")

    async def aclose(self):
        await asyncio.gather(self.unpooled.aclose(), *(p.aclose() for p in self.pools.values()))


def filename(response):
    message = Message()
    message["content-disposition"] = response.headers.get("content-disposition", "")
    raw = message.get_filename() or unquote(response.url.path.rsplit("/", 1)[-1]) or "download.bin"
    return safe_name(raw.replace("\\", "/").rsplit("/", 1)[-1])


def validate_type(response, ordinary):
    mime = response.headers.get("content-type", "").partition(";")[0].lower().strip()
    attached = response.headers.get("content-disposition", "").lower().startswith("attachment")
    if (mime in {"text/html", "application/xhtml+xml"} and not (ordinary and attached)
            or not ordinary and mime in {"application/json", "application/xml", "text/xml"}):
        raise Problem("地址返回了网页、验证页或接口错误，请提供可下载的原文件链接")
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise Problem("服务器未返回原始文件字节")


def validator(headers):
    etag = headers.get("etag", "")
    return etag if etag and not etag.startswith("W/") else headers.get("last-modified", "")


async def check_byte(resp):
    received = 0
    async for chunk in resp.aiter_bytes():
        received += len(chunk)
        if received > 1:
            break
    if received != 1:
        raise Problem("探测分段的实际长度异常")


class WebFiles:
    def __init__(self, transport=None, *, pool_limit=64):
        self.http = httpx.AsyncClient(transport=transport or PublicTransport(pool_limit), trust_env=False,
                                      timeout=httpx.Timeout(60, connect=6))

    async def open(self, address, value, headers_for=None, version=""):
        url = parse_url(address)
        for _ in range(7):
            headers = {"User-Agent": "PortalGun/1.0", "Accept-Encoding": "identity"}
            if headers_for:
                headers.update(headers_for(url))
            if value:
                headers["Range"] = value
                if version:
                    headers["If-Range"] = version
            # A fresh Request excludes both ambient cookies and previous redirect headers.
            request = httpx.Request("GET", url, headers=headers)
            resp = await self.http.send(request, stream=True, follow_redirects=False)
            if not resp.is_redirect:
                if version and resp.status_code in (200, 206) and validator(resp.headers) != version:
                    await resp.aclose()
                    raise VersionChanged("下载源文件版本已变化，请重新解析")
                return resp
            await resp.aclose()
            location = resp.headers.get("location")
            if not location:
                raise Problem("跳转地址缺失")
            try:
                target = parse_url(urljoin(str(url), location))
            except ValueError:
                raise Problem("跳转地址无效") from None
            if url.scheme == "https" and target.scheme != "https":
                raise Problem("已拒绝不安全的 HTTP 降级跳转")
            url = target
        raise Problem("下载链接重定向过多")

    async def consistent_ranges(self, url, size, version):
        # Some CDNs use different ETags for non-zero offsets despite returning 206.
        # Only use parallel ranges if the second half still identifies the same object.
        offset = size // 2
        if not version or not offset:
            return True
        try:
            resp = await self.open(url, f"bytes={offset}-{offset}", version=version)
        except VersionChanged:
            return False
        try:
            if resp.status_code not in (200, 206, 416):
                raise Problem(f"分段测试返回 HTTP {resp.status_code}，请检查文件地址")
            if resp.status_code == 206:
                await check_byte(resp)
            return (resp.status_code == 206 and
                    resp.headers.get("content-range") == f"bytes {offset}-{offset}/{size}")
        finally:
            await resp.aclose()

    async def probe(self, url, headers_for=None):
        try:
            resp = await self.open(url, "bytes=0-0", headers_for)
            try:
                if resp.status_code not in (200, 206):
                    raise Problem(f"下载地址返回 HTTP {resp.status_code}，请确认链接有效且有权访问")
                validate_type(resp, headers_for is None)
                ranges = resp.status_code == 206
                match = re.fullmatch(r"bytes 0-0/([0-9]{1,19})", resp.headers.get("content-range", ""))
                if ranges and (not match or resp.headers.get("content-length", "1") != "1"):
                    raise Problem("服务器返回的分段信息无效")
                if ranges:
                    await check_byte(resp)
                size = match[1] if ranges else resp.headers.get("content-length", "")
                if not re.fullmatch(r"[0-9]{1,19}", size) or int(size) <= 0:
                    raise Problem("文件为空或大小未知，暂不支持无长度的流式下载")
                checksum = ""
                sha = re.fullmatch(r'"sha256:([a-fA-F0-9]{64})"', resp.headers.get("etag", ""))
                if sha:
                    checksum = "sha256:" + sha[1].lower()
                return dict(path=filename(resp), size=int(size), checksum=checksum, ranges=ranges,
                            version=validator(resp.headers), fid="file", parent="0")
            finally:
                await resp.aclose()
        except httpx.HTTPError:
            raise Problem("读取下载地址失败，请检查网络连接") from None
