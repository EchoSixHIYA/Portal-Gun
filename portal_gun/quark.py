"""Single-account PC web API client. Only ordinary Quark share links are accepted."""
import asyncio
import hashlib
import re
import time
from urllib.parse import parse_qs, urlsplit

import httpx

from .state import Problem, safe_name

BASE = "https://drive-pc.quark.cn/1/clouddrive/"
WEB = "https://pan.quark.cn"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36",
           "Referer": WEB + "/", "Origin": WEB, "Accept-Encoding": "identity"}
# Keep the desktop protocol version and client identifier consistent from API to CDN.
PC_VERSION = "3.14.2"
DOWNLOAD_HEADERS = {**HEADERS, "User-Agent": (
    f"PortalGun/0.2 (Windows NT 10.0; Win64; x64; compatible; quark-cloud-drive/{PC_VERSION})")}
PAGE = 50


def parse_share(text: str, password: str = ""):
    links = re.findall(r'https?://[^\s，。；、【】“”<>"]+', text, re.I)
    if len(links) != 1:
        raise Problem("一次请粘贴一条完整的夸克分享链接")
    u = urlsplit(links[0])
    m = re.fullmatch(r"/s/([a-zA-Z0-9]{8,32})(?:/([a-zA-Z0-9_-]+))?/?", u.path)
    if u.netloc.lower() not in {"pan.quark.cn", "drive.quark.cn"} or not m:
        raise Problem("只支持 pan.quark.cn 或 drive.quark.cn 的 /s/ 分享")
    code = password.strip() or parse_qs(u.query).get("pwd", [""])[0]
    if not code:
        match = re.search(r"(?:提取码|密码|访问码)\s*[:：=]?\s*([A-Za-z0-9]+)", text)
        code = match[1] if match else ""
    if not re.fullmatch(r"[A-Za-z0-9]{0,16}", code):
        raise Problem("提取码格式错误")
    folder = m[2] or "0"
    if u.fragment and u.fragment.rstrip("/") != "/list/share":
        parts = re.fullmatch(r"/list/share/([^?]+?)/?", u.fragment)
        if not parts:
            raise Problem("无法识别分享子目录，请使用原始分享链接")
        folder = parts[1].split("/")[-1].split("-")[0]
        if not re.fullmatch(r"[A-Za-z0-9_]+", folder):
            raise Problem("分享子目录无效")
    return m[1], code, folder


def cookies(raw):
    raw = re.sub(r"^Cookie:\s*", "", raw.strip(), flags=re.I)
    if not re.fullmatch(r"[\x20-\x7e]{1,32768}", raw):
        raise Problem("Cookie 应为单行请求头内容")
    result = {}
    for pair in raw.split(";"):
        k, sep, v = pair.strip().partition("=")
        if sep and k:
            result[k] = v
    if not (result.get("__pus") or result.get("__puus")):
        raise Problem("未识别到夸克登录状态，请提供完整的网盘 Cookie")
    return result


def file_hash(entry):
    for algo, length in (("sha256", 64), ("sha1", 40), ("md5", 32)):
        value = str(entry.get(algo) or entry.get("file_" + algo) or "")
        if re.fullmatch(r"[a-fA-F0-9]+", value) and len(value) == length:
            return algo + ":" + value.lower()
    return ""


class Quark:
    def __init__(self, raw, persist=None, transport=None, spacing=0.32):
        self.jar = cookies(raw) if raw else {}
        self.persist = persist
        self.client = httpx.AsyncClient(timeout=25, trust_env=False, transport=transport)
        self.lock = asyncio.Lock()
        self.last_call = 0
        self.spacing = spacing
        self.last_refresh = time.monotonic()

    @property
    def cookie(self):
        return "; ".join(f"{k}={v}" for k, v in self.jar.items())

    async def close(self):
        await self.client.aclose()

    def update(self, response):
        changed = False
        for part in response.cookies.jar:
            if part.name in ("__puus", "__pus") and part.value and self.jar.get(part.name) != part.value:
                self.jar[part.name] = part.value
                changed = True
        if changed and self.persist:
            self.persist(self.cookie)

    async def _send(self, url, query, body, cookie):
        await asyncio.sleep(max(0, self.spacing - (time.monotonic() - self.last_call)))
        self.last_call = time.monotonic()
        try:
            headers = DOWNLOAD_HEADERS if url == BASE + "file/download" else HEADERS
            resp = await self.client.request("POST" if body is not None else "GET", url,
                headers={**headers, "Cookie": cookie}, params=query, json=body)
        except httpx.HTTPError:
            raise Problem("连接夸克失败，请检查网络后重试") from None
        self.update(resp)
        return resp

    async def _refresh(self):
        if not self.jar.get("__pus"):
            return
        value = "; ".join(f"{k}={v}" for k, v in self.jar.items() if k != "__puus")
        await self._send(BASE + "config", {"pr": "ucpro", "fr": "pc"}, None, value)
        self.last_refresh = time.monotonic()

    async def call(self, path, *, params=None, body=None):
        if not self.jar:
            raise Problem("请先在控制台绑定夸克账号")
        account = path == "account/info"
        url = WEB + "/" + path if account else BASE + path
        query = {"fr": "pc", "platform": "pc"} if account else {"pr": "ucpro", "fr": "pc", "uc_param_str": ""}
        query.update(params or {})
        async with self.lock:
            if time.monotonic() - self.last_refresh > 5400:
                await self._refresh()
            for i in range(2):
                resp = await self._send(url, query, body, self.cookie)
                if resp.status_code in (401, 412) and not i:
                    await self._refresh()
                    continue
                if resp.status_code == 429:
                    raise Problem(f"夸克 {path} 返回 HTTP 429，请等待服务恢复后再重试")
                try:
                    r = resp.json()
                except ValueError:
                    raise Problem(f"夸克 {path} 返回 HTTP {resp.status_code}，没有有效的接口数据") from None
                if not isinstance(r, dict):
                    raise Problem("夸克接口响应格式异常")
                status, code = str(r.get("status", resp.status_code)), str(r.get("code", 0))
                if (status in {"401", "412"} or code in {"40001", "10000"}) and not i:
                    await self._refresh()
                    continue
                if resp.status_code != 200 or code != "0" or status != "200":
                    tips = {"31001": "需要提取码或提取码错误", "31002": "分享已失效",
                            "40001": "登录已失效，请重新绑定", "10000": "请检查账号登录状态",
                            "32003": "云端空间不足"}
                    if path == "file/download" and code == "23018":
                        if "file size limit" in str(r.get("message", "")).lower():
                            tips[code] = "夸克限制了该文件的下载大小，请核对账号权限及客户端下载限制"
                        else:
                            tips[code] = "夸克限制了本次取链，请检查账号权限或稍后重试"
                    reason = tips.get(code, "请检查分享权限、登录状态或额度")
                    detail = f"HTTP {resp.status_code}"
                    if code != "0" and re.fullmatch(r"[0-9]{1,8}", code):
                        detail += " / " + code
                    raise Problem(f"夸克 {path} 返回 {detail}，{reason}")
                return r

    async def owner(self):
        # file/sort requires an authenticated drive, even if account/info returns a guest.
        r = await self.call("file/sort", params={"pdir_fid": "0", "_page": 1, "_size": 1})
        if not isinstance((r.get("data") or {}).get("list"), list):
            raise Problem("账号验证失败，未取得网盘目录")
        uid = self.jar.get("__uid")
        if not uid:
            data = (await self.call("account/info")).get("data") or {}
            uid = next((data[k] for k in ("id", "account_id", "uid", "user_id") if data.get(k)), None)
        if not uid:
            raise Problem("未取得稳定的夸克账号 ID，请重新导入完整 Cookie")
        return hashlib.sha256(str(uid).encode()).hexdigest()

    async def space(self):
        d = (await self.call("member"))["data"]
        total = int(d.get("total_capacity") or d.get("total") or 0)
        used = next((int(d[k]) for k in ("use_capacity", "used_capacity", "used")
                     if d.get(k) is not None), -1)
        if total <= 0 or used < 0:
            raise Problem("无法确认夸克可用空间，已暂停转存")
        return max(0, total - used)

    async def token(self, sid, code):
        r = await self.call("share/sharepage/token", body={"pwd_id": sid, "passcode": code})
        value = (r.get("data") or {}).get("stoken")
        if not value:
            raise Problem("分享授权失效，请核对提取码")
        return value

    async def entries(self, parent, sid="", token=""):
        seen = set()
        for page in range(1, 1001):
            params = {"pdir_fid": parent, "_size": PAGE, "_page": page,
                      "_fetch_total": 1, "_sort": "file_type:asc,updated_at:desc"}
            if sid:
                params.update(pwd_id=sid, stoken=token, force=0, ver=2, _fetch_banner=0,
                              _fetch_share=0, fetch_share_full_path=0)
            r = await self.call("share/sharepage/detail" if sid else "file/sort", params=params)
            items = (r.get("data") or {}).get("list")
            if not isinstance(items, list):
                raise Problem("夸克目录列表缺失，请检查分享是否有效")
            for item in items:
                fid = item.get("fid")
                if not fid or fid in seen:
                    raise Problem("目录内容发生变化或分页重复，请重新解析")
                seen.add(fid)
                yield item
            total = int((r.get("metadata") or {}).get("_total") or 0)
            if total and len(seen) >= total or not total and len(items) < PAGE:
                return
            if not items:
                raise Problem("目录未完整返回，已停止解析")
        raise Problem("单目录超过 1000 页，已停止解析")

    async def scan(self, sid, code, start):
        token = await self.token(sid, code)
        stack, dirs, files = [(start, "")], set(), []
        while stack:
            parent, prefix = stack.pop()
            if parent in dirs or prefix.count("/") > 64 or len(dirs) >= 2000:
                raise Problem("目录循环、过深或超过 2000 个目录，请拆分分享")
            dirs.add(parent)
            async for item in self.entries(parent, sid, token):
                path = prefix + safe_name(item["file_name"])
                if item["dir"]:
                    stack.append((item["fid"], path + "/"))
                else:
                    if len(files) >= 5000:
                        raise Problem("单次最多 5000 个文件，请拆分分享")
                    size = int(item.get("size", -1))
                    if size <= 0:
                        raise Problem("遇到空文件或大小未知的文件，未提交整批")
                    files.append(dict(path=path, size=size, parent=parent, fid=item["fid"],
                                      checksum=file_hash(item)))
        if not files:
            raise Problem("分享中没有可下载的文件")
        return files

    async def folder(self, name):
        async for item in self.entries("0"):
            if item["file_name"] == name:
                if not item["dir"]:
                    raise Problem("云端中转目录与现有文件重名")
                return item["fid"]
        r = await self.call("file", body={"pdir_fid": "0", "file_name": "",
                            "dir_path": "/" + name, "dir_init_lock": False})
        return r["data"]["fid"]

    async def prepare_transfer(self, source, target, size):
        sid, code, parent, fid = source
        token = await self.token(sid, code)
        async for f in self.entries(parent, sid, token):
            if f["fid"] == fid and not f["dir"] and int(f["size"]) == size:
                break
        else:
            raise Problem("源文件已移动、失效或大小改变，请重新解析")
        if not f.get("share_fid_token"):
            raise Problem("分享方未提供文件转存凭证")
        return {"fid_list": [fid], "fid_token_list": [f["share_fid_token"]],
                "to_pdir_fid": target, "pwd_id": sid, "stoken": token,
                "pdir_fid": "0", "scene": "link"}

    async def transfer(self, body):
        r = await self.call("share/sharepage/save", params={"app": "clouddrive"}, body=body)
        return r["data"]["task_id"]

    async def poll(self, task):
        for i in range(100):
            d = (await self.call("task", params={"task_id": task, "retry_index": i}))["data"]
            if int(d["status"]) == 2:
                ids = d["save_as"]["save_as_top_fids"]
                if len(ids) != 1 or not ids[0]:
                    raise Problem("未取得唯一转存副本 ID")
                return ids[0]
            if int(d["status"]) not in (0, 1) or int(d.get("failed_code") or 0):
                raise Problem("转存任务失败，请检查容量、转存权限及账号额度")
            await asyncio.sleep(min(0.5 + i * 0.3, 3))
        raise Problem("转存等待超时，重试将继续查询原任务")

    async def link(self, fid, size):
        d = (await self.call("file/download", params={"sys": "win32", "ve": PC_VERSION},
                             body={"fids": [fid]}))["data"]
        if isinstance(d, dict):
            d = d.get("list") or d.get("files") or [d]
        for item in d:
            if item.get("fid", fid) == fid and item.get("download_url"):
                if item.get("size") and int(item["size"]) != size:
                    raise Problem("取链返回的大小与分享文件不一致")
                return item["download_url"], file_hash(item)
        raise Problem("夸克未提供该文件的下载地址")

    async def recycle(self, folder, saved, size, source_fid):
        if not folder or folder == "0" or not saved or saved in (folder, source_fid, "0"):
            raise Problem("无法确认临时副本身份，已阻止清理")
        async for f in self.entries(folder):
            if f["fid"] == saved:
                if f["dir"] or int(f["size"]) != size or f.get("pdir_fid", folder) != folder:
                    raise Problem("云端副本信息改变，已阻止清理")
                await self.call("file/delete", body={"action_type": 2, "filelist": [saved],
                                                     "exclude_fids": []})
                return True
        return False
