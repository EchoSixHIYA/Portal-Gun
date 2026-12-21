"""Classify a submitted link and resolve it without disclosing credentials to Gopeed."""
import asyncio
import json
import re
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from .drives import DRIVES
from . import ftp, hls, p2p
from .public_http import WebFiles, parse_url
from .quark import parse_share
from .state import Problem, unseal

HOSTS = {
    "quark": {"pan.quark.cn", "drive.quark.cn"},
    "uc": {"drive.uc.cn", "fast.uc.cn", "pan.uc.cn"},
    "ali": {"www.alipan.com", "alipan.com", "www.aliyundrive.com", "aliyundrive.com"},
    "xunlei": {"pan.xunlei.com"},
    "baidu": {"pan.baidu.com", "yun.baidu.com"},
}
LABELS = {"quark": "夸克网盘", **{k: v.name for k, v in DRIVES.items()},
          "bt": "BT / 磁力", "ed2k": "电驴", "ftp": "FTP", "hls": "M3U8",
          "http": "HTTP", "dropbox": "Dropbox", "gdrive": "Google Drive"}
PUBLIC = {"http", "gdrive", "dropbox"}
CONNECTIONS = {"uc": 32, "ali": 8, "xunlei": 8, "baidu": 1, "http": 4, "dropbox": 4, "gdrive": 4,
               "ftp": 2}


def classify(text, password=""):
    raw = text.strip()
    if raw.lower().startswith(("magnet:", "ed2k:", "torrent:")):
        try:
            kind, sid = p2p.identify(raw)
        except ValueError:
            raise Problem("P2P 地址格式不正确") from None
        return kind, sid, "", "0"
    if raw.lower().startswith(("ftp://", "ftps://", "ftpes://")):
        ftp.parse_ftp(raw)
        return "ftp", raw, "", "0"
    links = re.findall(r'https?://[^\s，。；、【】“”<>"]+', text, re.I)
    if len(links) != 1:
        raise Problem("请一次提供一条完整分享链接或 HTTP / HTTPS 文件地址")
    raw = links[0]
    url = parse_url(raw)
    host = url.host.rstrip(".").lower()
    u = urlsplit(raw)
    params = parse_qs(u.query)
    kind = next((k for k, hosts in HOSTS.items() if host in hosts), None)
    if kind == "quark":
        return kind, *parse_share(text, password)
    if not kind:
        if host in ("dropbox.com", "www.dropbox.com") and u.path.startswith(("/s/", "/scl/fi/")):
            args = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if k not in {"dl", "raw"}]
            direct = urlunsplit(("https", "www.dropbox.com", u.path, urlencode(args + [("dl", "1")]), ""))
            return "dropbox", direct, "", "0"
        if host == "drive.google.com":
            match = re.match(r"/file/d/([A-Za-z0-9_-]+)", u.path)
            file_id = match[1] if match else params.get("id", [""])[0]
            if not re.fullmatch(r"[A-Za-z0-9_-]{6,200}", file_id):
                raise Problem("Google Drive 仅支持公开的单文件分享")
            query = {"export": "download", "id": file_id}
            if params.get("resourcekey"):
                query["resourcekey"] = params["resourcekey"][0]
            return "gdrive", "https://drive.google.com/uc?" + urlencode(query), "", "0"
        if host == "arxiv.org" and re.fullmatch(r"/abs/[0-9]{4}\.[0-9]{4,5}(v[0-9]+)?", u.path):
            return "http", "https://arxiv.org/pdf/" + u.path[5:], "", "0"
        kind = "hls" if url.path.lower().endswith(".m3u8") else "http"
        return kind, str(url), "", "0"
    code = password.strip() or next((params[k][0] for k in ("pwd", "passcode", "pass_code") if k in params), "")
    if not code:
        match = re.search(r"(?:提取码|密码|访问码|口令)\s*[=:：]?\s*([A-Za-z0-9]+)", text)
        code = match[1] if match else ""
    if not re.fullmatch(r"[A-Za-z0-9]{0,16}", code):
        raise Problem("提取码格式无效")
    if kind == "baidu" and u.path == "/share/init" and params.get("surl"):
        sid, start = "1" + params["surl"][0], "0"
    else:
        match = re.fullmatch(r"/s/([a-zA-Z0-9_-]{4,100})(?:/(?:folder/)?([a-zA-Z0-9_-]{1,128}))?/?", u.path)
        if not match:
            raise Problem(f"无法识别{LABELS[kind]}分享链接，请使用 /s/ 地址")
        sid, start = match[1], match[2] or "0"
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,100}", sid):
        raise Problem("分享标识不合法")
    if u.fragment.startswith("/list/share/") and kind == "uc":
        start = u.fragment.rstrip("/").split("/")[-1].split("-")[0]
        if not re.fullmatch(r"[\w-]+", start):
            raise Problem("UC 分享子目录无效")
    return kind, sid, code, start


def check_baidu_folder(folder):
    if (not isinstance(folder, str)
            or not re.fullmatch(r"/[^\\\x00-\x1f:*?\"<>|]{1,512}", folder)
            or any(part in ("", ".", "..") or part != part.strip() for part in folder[1:].split("/"))):
        raise Problem("请指定已有的百度网盘专用子目录，例如 /NAS下载")


def credential(kind, raw, transfer=False):
    if kind not in DRIVES:
        raise Problem("不支持此账号类型")
    raw = raw.strip()
    if not raw or len(raw) > 32768:
        raise Problem("请填写有效的登录凭证")
    if kind in {"uc", "baidu"}:
        folder = ""
        if kind == "baidu" and transfer:
            try:
                fields = json.loads(raw)
                folder, raw = fields["folder_id"], fields["cookie"]
            except (TypeError, ValueError, KeyError):
                raise Problem("百度转存需要指定本人的 Cookie 和云端文件夹路径") from None
            check_baidu_folder(folder)
            if not isinstance(raw, str):
                raise Problem("请输入单行完整 Cookie")
        raw = re.sub("^Cookie:\\s*", "", raw, flags=re.I)
        if not re.fullmatch(r"[\x20-\x7e]+", raw) or "=" not in raw or transfer and not folder:
            raise Problem("请输入单行完整 Cookie")
        return {"cookie": raw, "allow_transfer": transfer, "folder_id": folder}
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
        except ValueError:
            raise Problem("凭证 JSON 格式不正确") from None
    else:
        data = {"access_token": raw}
    allowed = {"access_token", "device_id", "drive_id", "folder_id", "client_id", "signature", "captcha_token"}
    if (not isinstance(data, dict) or set(data) - allowed or not data.get("access_token")
            or any(not isinstance(v, str) or not re.fullmatch(r"[ -~]+", v) for v in data.values())):
        raise Problem("请提供 access_token 和受支持的账号字段")
    data["access_token"] = re.sub(r"^(Authorization:\s*)?(Bearer\s+)?", "", data["access_token"].strip(), flags=re.I)
    if not data["access_token"] or " " in data["access_token"]:
        raise Problem("访问令牌格式不正确")
    if transfer and (not data.get("folder_id") or data["folder_id"] in ("root", "0")
                     or kind == "ali" and not data.get("drive_id")):
        raise Problem("启用转存需提供专用 folder_id，阿里云盘还需 drive_id")
    return {**data, "allow_transfer": transfer}


class Sources:
    def __init__(self, store, api_transport=None, file_transport=None):
        self.store = store
        self.files = WebFiles(file_transport)
        self.api_transport = api_transport

    def auth(self, kind):
        return json.loads(self.store.get("credential:" + kind) or "{}") if kind in DRIVES else {}

    def status(self):
        result = {}
        for kind, cls in DRIVES.items():
            auth = self.auth(kind)
            result[kind] = {"name": cls.name, "bound": bool(auth), "transfer": bool(auth.get("allow_transfer"))}
        return result

    def configure(self, kind, raw, transfer):
        if kind not in DRIVES:
            raise Problem("未知网盘")
        pending = [j for j in self.store.jobs() if j.provider == kind and j.phase not in {"done", "skipped"}]
        if any(not j.error and j.phase not in {"paused", "queued"} for j in pending):
            raise Problem("请先暂停该网盘正在处理的任务")
        if not raw and pending:
            raise Problem("请先完成或移除该网盘的任务")
        data = credential(kind, raw, transfer) if raw else {}
        if any((j.saved or j.copy_pending) and j.folder != data.get("folder_id") for j in pending):
            raise Problem("未完成的转存任务需要原云端目录")
        self.store.put("credential:" + kind, json.dumps(data) if data else "")
        return {"bound": bool(data)}

    async def call(self, kind, sid, code, operation):
        try:
            async with httpx.AsyncClient(transport=self.api_transport, trust_env=False, timeout=22,
                                        follow_redirects=False) as client:
                drive = DRIVES[kind](client, self.auth(kind), sid, code)
                return await operation(drive)
        except (KeyError, ValueError, TypeError, AttributeError, IndexError):
            raise Problem(f"{LABELS[kind]}接口数据缺失或格式已变化，请检查分享及授权") from None

    async def scan(self, kind, sid, code, start):
        try:
            async with asyncio.timeout(40 if kind in PUBLIC else 180):
                if kind == "hls":
                    return [await hls.scan(self.files, sid)]
                if kind == "ftp":
                    return await ftp.scan(sid)
                if kind in PUBLIC:
                    return [await self.files.probe(sid)]
                return await self.call(kind, sid, code, lambda drive: drive.scan(start))
        except TimeoutError:
            if kind in PUBLIC:
                raise Problem(f"{LABELS[kind]} 文件探测超过 40 秒，请检查源站连接后重试") from None
            raise Problem(f"{LABELS[kind]}解析超时，请检查网络或缩小目录范围") from None

    async def link(self, job):
        sid, code, parent, fid, *_ = json.loads(unseal(job.source))
        if job.provider in PUBLIC or job.provider == "ftp":
            return sid, ""
        url = await self.call(job.provider, sid, code,
                              lambda drive: drive.resolve(job, parent, fid, self.store))
        if not url or parse_url(url).scheme != "https":
            raise Problem("网盘未返回可用的 HTTPS 原文件直链")
        return url, ""

    async def check_ranges(self, job):
        if job.provider in PUBLIC and job.ranges:
            sid, _, _, _, version = json.loads(unseal(job.source))
            job.ranges = await self.files.consistent_ranges(sid, job.size, version)

    async def open(self, job, url, value):
        kind = job.provider
        if kind in PUBLIC:
            version = json.loads(unseal(job.source))[4]
            return await self.files.open(url, value, version=version)

        def headers_for(target):
            if target.scheme != "https" or target.port not in (None, 443):
                raise Problem("网盘下载跳转协议或端口异常")
            headers = {"Referer": DRIVES[kind].origin + "/"}
            if kind == "baidu":
                headers["User-Agent"] = "netdisk" if job.saved else "pan.baidu.com"
            cookie_hosts = {"baidu": {"pan.baidu.com", "d.pcs.baidu.com", "pcs.baidu.com"},
                            "uc": {"drive.uc.cn", "pc-api.uc.cn"}}
            if target.host in cookie_hosts.get(kind, ()):
                cookie = self.auth(kind).get("cookie")
                if cookie:
                    headers["Cookie"] = cookie
            return headers

        return await self.files.open(url, value, headers_for)
