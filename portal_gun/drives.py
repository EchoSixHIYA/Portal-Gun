"""One share session per operation, with a fixed API origin and no credential forwarding."""
import asyncio
import json
import re
import time
from urllib.parse import unquote, quote

import httpx

from .quark import file_hash
from .state import Problem, safe_name


def entry(fid, name, directory, size, raw):
    if fid is None or not str(fid) or not name:
        raise Problem("分享条目缺少名称或文件标识")
    size = 0 if directory else int(size or 0)
    if not directory and size <= 0:
        raise Problem("分享中有空文件或大小未知的文件")
    return dict(fid=str(fid), name=safe_name(name), directory=directory, size=size,
                checksum=file_hash(raw), raw=raw)


class Drive:
    def __init__(self, client, auth, sid, code):
        self.client, self.auth, self.sid, self.code = client, auth, sid, code
        self.headers = {"Origin": self.origin, "Referer": self.origin + "/",
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                      "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"}
        if auth.get("cookie"):
            self.headers["Cookie"] = auth["cookie"]
        if auth.get("access_token"):
            self.headers["Authorization"] = "Bearer " + auth["access_token"]
        for key, value in (("device_id", "X-Device-Id"), ("signature", "X-Signature"),
                           ("captcha_token", "X-Captcha-Token")):
            if auth.get(key):
                self.headers[value] = auth[key]
        self.token = ""

    async def request(self, path, *, params=None, body=None, form=None, headers=None):
        method = "GET" if body is None and form is None else "POST"
        try:
            r = await self.client.request(method, self.base + path, params=params, json=body, data=form,
                                          headers={**self.headers, **(headers or {})})
            if r.status_code == 429:
                raise Problem(f"{self.name}请求过于频繁，请稍后再试")
            if r.status_code in (401, 403, 412):
                raise Problem(f"{self.name}要求登录或验证，请在官方页面确认权限并更新凭证")
            if r.is_redirect:
                raise Problem(f"{self.name}接口发生跳转，已停止发送凭证")
            data = r.json()
            if not isinstance(data, dict):
                raise ValueError
        except httpx.HTTPError:
            raise Problem(f"无法连接{self.name}接口") from None
        except ValueError:
            raise Problem(f"{self.name}未返回有效数据，请在官方页面确认访问权限") from None
        if not r.is_success and not any(k in data for k in ("error", "code", "errno")):
            raise Problem(f"{self.name}返回 HTTP {r.status_code}")
        self.check(data)
        if not r.is_success:
            raise Problem(f"{self.name}请求失败，HTTP {r.status_code}")
        return data

    def check(self, data):
        if data.get("error") or str(data.get("code", 0)) not in ("0", "200", "Success"):
            raise Problem(f"{self.name}拒绝请求，请检查分享、提取码和账号授权")

    async def init(self):
        pass

    async def entries(self, parent):
        cursor = ""
        seen, markers = set(), set()
        for _ in range(200):
            listing, cursor = await self.page(parent, cursor)
            for f in listing:
                if f["fid"] in seen:
                    raise Problem("目录分页出现重复文件，请重新解析")
                seen.add(f["fid"])
                yield f
            if not cursor:
                return
            if cursor in markers or not listing:
                raise Problem("目录分页未正常结束，请重新解析")
            markers.add(cursor)
        raise Problem("该分享目录页数过多")

    async def scan(self, start):
        await self.init()
        todo, visited, files = [(start, "")], set(), []
        while todo:
            parent, prefix = todo.pop()
            if parent in visited or len(visited) >= 2000 or prefix.count("/") > 64:
                raise Problem("目录循环、过深或数量过多")
            visited.add(parent)
            async for f in self.entries(parent):
                path = prefix + f["name"]
                if f["directory"]:
                    todo.append((f["fid"], path + "/"))
                else:
                    files.append(dict(path=path, size=f["size"], fid=f["fid"], parent=parent,
                                      checksum=f["checksum"]))
                    if len(files) > 5000:
                        raise Problem("单次最多支持 5000 个文件")
        if not files:
            raise Problem("未发现可下载的文件")
        return files

    async def resolve(self, job, parent, fid, store):
        if job.saved:
            if not self.auth.get("folder_id") or job.folder != self.auth["folder_id"]:
                raise Problem("转存目录已改变，请恢复原账号设置")
            return await self.own_link(job.saved)
        if job.copy_pending:
            raise Problem("上次转存结果未确认，请先到网盘检查，避免重复转存")
        await self.init()
        async for f in self.entries(parent):
            if f["fid"] == fid:
                break
        else:
            raise Problem("分享中已找不到该文件，请重新解析")
        if (f["directory"] or job.size != f["size"] or f["name"] != job.path.split("/")[-1]
                or f["checksum"] and job.checksum and f["checksum"].split(":")[0] == job.checksum.split(":")[0]
                and f["checksum"] != job.checksum):
            raise Problem("分享文件已改变，请重新解析")
        url = await self.direct(f)
        if url:
            return url
        if not hasattr(self, "copy"):
            raise Problem(f"{self.name}未提供原文件下载地址，请检查账号权限")
        if not self.auth.get("allow_transfer") or not self.auth.get("folder_id"):
            raise Problem(f"{self.name}未返回直链。可在账号设置中授权转存至指定云端文件夹")
        if job.phase not in {"ready", "creating"} or job.gid:
            raise Problem("下载中直链失效，已阻止额外转存")
        job.folder = self.auth["folder_id"]
        job.copy_pending = True
        store.save(job)
        saved = await self.copy(fid, job.folder)
        if not saved or saved in {fid, "0", job.folder}:
            raise Problem("未获得唯一的转存副本，请核对云端文件夹")
        job.saved, job.copy_pending = str(saved), False
        store.save(job)
        return await self.own_link(job.saved)


class UC(Drive):
    name = "UC 网盘"
    origin = "https://drive.uc.cn"
    base = "https://pc-api.uc.cn/1/clouddrive"
    query = {"pr": "UCBrowser", "fr": "pc"}

    async def init(self):
        r = await self.request("/share/sharepage/token", params=self.query,
                               body={"pwd_id": self.sid, "passcode": self.code})
        self.token = r["data"]["stoken"]
        if not self.token:
            raise Problem("UC 分享失效或提取码不正确")

    async def page(self, parent, cursor):
        page = int(cursor or 1)
        args = {"pwd_id": self.sid, "stoken": self.token, "pdir_fid": parent, "_page": page,
                "_size": 50, "force": "0", "_fetch_share": "0", "_fetch_total": "1",
                "_fetch_banner": "0", "_sort": "file_type:asc,updated_at:desc", "ver": "2",
                "fetch_share_full_path": "0"}
        r = await self.request("/share/sharepage/v2/detail", params={**self.query, **args}, body=args)
        rows = [entry(v["fid"], v["file_name"], v.get("dir") or str(v.get("file_type")) == "0",
                      v.get("size"), v) for v in r["data"]["list"]]
        total = int((r.get("metadata") or {}).get("_total") or 0)
        more = page * 50 < total if total else len(rows) == 50
        return rows, str(page + 1) if more else ""

    async def direct(self, item):
        raw = item["raw"]
        token = raw.get("share_fid_token") or raw.get("fid_token") or ""
        r = await self.request("/file/download", params={**self.query, "sys": "win32", "ve": "1.8.8",
                               "entry": "ft"}, body={"fids": [item["fid"]], "fids_token": [token],
                               "pwd_id": self.sid, "stoken": self.token})
        rows = r["data"]
        if isinstance(rows, dict):
            rows = rows.get("list") or rows.get("files") or [rows]
        for v in rows:
            if v.get("fid", item["fid"]) == item["fid"] and v.get("download_url"):
                return v["download_url"]
        raise Problem("UC 未提供下载地址，请绑定有权限的 UC Cookie")


class Ali(Drive):
    name = "阿里云盘"
    origin = "https://www.aliyundrive.com"
    base = "https://api.aliyundrive.com"

    async def init(self):
        data = await self.request("/v2/share_link/get_share_token",
                                  body={"share_id": self.sid, "share_pwd": self.code})
        self.token = data["share_token"]
        if not self.token:
            raise Problem("阿里云盘分享验证失败")
        self.headers["X-Share-Token"] = self.token

    async def page(self, parent, cursor):
        r = await self.request("/adrive/v2/file/list_by_share", body={
            "share_id": self.sid, "parent_file_id": "root" if parent == "0" else parent,
            "limit": 100, "marker": cursor, "order_by": "name", "order_direction": "ASC"})
        rows = []
        for v in r["items"]:
            if v.get("content_hash_name", "").upper() == "SHA1":
                v["sha1"] = v.get("content_hash")
            rows.append(entry(v["file_id"], v["name"], v["type"] == "folder", v.get("size"), v))
        return rows, r.get("next_marker")

    async def direct(self, item):
        if self.auth.get("allow_transfer"):
            return None
        r = await self.request("/v2/file/get_share_link_download_url", body={
            "share_id": self.sid, "file_id": item["fid"], "expire_sec": 900})
        return r.get("url") or r.get("download_url")

    async def copy(self, fid, folder):
        body = {"share_id": self.sid, "file_id": fid, "to_drive_id": self.auth["drive_id"],
                "to_parent_file_id": folder, "auto_rename": True}
        r = await self.request("/adrive/v4/batch", body={"resource": "file", "requests": [{
            "id": "0", "method": "POST", "url": "/file/copy",
            "headers": {"Content-Type": "application/json"}, "body": body}]})
        reply, = r["responses"]
        if not 200 <= int(reply["status"]) < 300:
            raise Problem("阿里云盘转存失败，请检查授权、目录和空间")
        data = reply["body"]
        task_id = data.get("async_task_id")
        if task_id:
            for _ in range(12):
                state = await self.request("/v2/async_task/get", body={"async_task_id": task_id})
                if state.get("state") == "Succeed":
                    break
                if state.get("state") == "Failed":
                    raise Problem("阿里云盘转存未完成，请检查目标目录")
                await asyncio.sleep(1)
            else:
                raise Problem("转存仍在处理，请先检查云端文件")
        return data.get("file_id")

    async def own_link(self, fid):
        self.headers.pop("X-Share-Token", None)
        r = await self.request("/v2/file/get_download_url", body={
            "drive_id": self.auth["drive_id"], "file_id": fid, "expire_sec": 900})
        return r.get("url") or r.get("download_url")


class Xunlei(Drive):
    name = "迅雷云盘"
    origin = "https://pan.xunlei.com"
    base = "https://api-pan.xunlei.com/drive/v1"

    def check(self, data):
        if data.get("error") in ("captcha_required", "captcha_invalid"):
            raise Problem("迅雷要求验证，请在官方页面完成后更新凭证")
        if str(data.get("share_status", "")).startswith("PASS_CODE_"):
            raise Problem("请检查迅雷分享提取码")
        super().check(data)

    async def query(self, parent, cursor, limit=100):
        params = {"share_id": self.sid, "limit": limit, "page_token": cursor,
                  "device_id": self.auth.get("device_id", ""),
                  "client_id": self.auth.get("client_id", "Xqp0kJBXWhwaTpB6")}
        if parent == "0":
            params.update(pass_code=self.code)
            data = await self.request("/share", params=params)
            self.token = data.get("pass_code_token") or self.token
            return data
        if not self.token:
            await self.query("0", "", 1)
        params.update(parent_id=parent, pass_code_token=self.token)
        return await self.request("/share/detail", params=params)

    async def page(self, parent, cursor):
        r = await self.query(parent, cursor)
        rows = r.get("files") if "files" in r else r["list"]
        return [entry(v["id"], v["name"], "folder" in v["kind"], v.get("size"), v)
                for v in rows], r.get("next_page_token")

    @staticmethod
    def raw_url(v):
        link = (v.get("links") or {}).get("application/octet-stream") or {}
        return v.get("web_content_link") or link.get("url") or v.get("download_url")

    async def direct(self, item):
        return self.raw_url(item["raw"])

    async def copy(self, fid, folder):
        data = await self.request("/share/restore", body={
            "share_id": self.sid, "pass_code": self.code, "pass_code_token": self.token,
            "ancestor_ids": [], "file_ids": [fid], "parent_id": folder, "specify_parent_id": True})
        trace = (data.get("params") or {}).get("trace_file_ids")
        if trace:
            mapped = json.loads(trace) if isinstance(trace, str) else trace
            if mapped.get(fid):
                return mapped[fid]
        for field in ("restore_files", "files", "recycle_files"):
            if len(data.get(field) or []) == 1:
                return data[field][0]["id"]
        return data.get("file_id")

    async def own_link(self, fid):
        if not re.fullmatch(r"[\w-]+", fid):
            raise Problem("迅雷转存标识不合法")
        r = await self.request("/files/" + quote(fid, safe=""), params={
            "device_id": self.auth.get("device_id", ""), "client_id": self.auth.get("client_id", "Xqp0kJBXWhwaTpB6"),
            "_magic": "2021", "usage": "DOWNLOAD"})
        return self.raw_url(r)


class Baidu(Drive):
    name = "百度网盘"
    origin = base = "https://pan.baidu.com"
    query = {"channel": "chunlei", "clienttype": "0", "web": "1", "app_id": "250528"}

    def check(self, data):
        errno = int(data.get("errno", -999))
        if not errno:
            return
        if errno in (-12, -62, 112, 9019):
            reason = "请先在官方页面完成验证"
        elif errno in (-6, -100, 111):
            reason = "需要登录，请绑定或更新本人百度网盘 Cookie"
        elif errno in (118, 119):
            reason = "账号没有当前文件的下载权限"
        elif errno == -9:
            reason = "提取码错误"
        else:
            reason = "请检查分享有效期、账号权限及登录状态"
        raise Problem(f"百度网盘返回 {errno}，{reason}")

    async def init(self):
        self.short = self.sid.removeprefix("1")
        self.uk = self.share_id = self.sekey = ""
        self.headers["Referer"] = self.origin + "/s/" + self.sid
        if self.code:
            r = await self.request("/share/verify", params={**self.query, "surl": self.short},
                                   form={"pwd": self.code, "vcode": "", "vcode_str": ""})
            key = next((c.value for c in self.client.cookies.jar if c.name == "BDCLND"), None)
            key = key or r.get("randsk")
            if key and re.fullmatch(r"[!-\x7e]+", key) and ";" not in key:
                self.sekey = unquote(key)
                cookie = [s.strip() for s in self.headers.get("Cookie", "").split(";")
                          if s.strip() and not s.strip().startswith("BDCLND=")]
                self.headers["Cookie"] = "; ".join(cookie + ["BDCLND=" + key])

    async def page(self, parent, cursor):
        page = int(cursor or 1)
        params = {**self.query, "shorturl": self.short, "order": "name", "desc": 0, "num": 100, "page": page}
        params.update({"root": 1} if parent == "0" else {"dir": parent})
        data = await self.request("/share/list", params=params)
        self.uk = data.get("uk") or self.uk
        self.share_id = data.get("share_id") or data.get("shareid") or self.share_id
        rows = []
        for v in data["list"]:
            folder = int(v["isdir"]) == 1
            rows.append(entry(v["path"] if folder else v["fs_id"], v["server_filename"],
                              folder, v.get("size"), v))
        return rows, str(page + 1) if len(rows) == 100 else ""

    async def account_token(self):
        if self.token:
            return self.token
        account = await self.request("/api/gettemplatevariable", params={
            **self.query, "fields": '["bdstoken"]'})
        self.token = account["result"].get("bdstoken")
        if not self.token:
            raise Problem("百度网盘登录已失效，请更新 Cookie")
        return self.token

    async def direct(self, item):
        if item["raw"].get("dlink"):
            return item["raw"]["dlink"]
        if not self.auth.get("cookie"):
            raise Problem("此百度分享未提供游客直链，请绑定本人百度网盘 Cookie 后重试")
        if not self.uk or not self.share_id:
            await self.page("0", "")
        if not self.uk or not self.share_id:
            raise Problem("百度分享标识不完整，无法取链")
        params = {**self.query, "bdstoken": await self.account_token()}
        if self.auth.get("allow_transfer"):
            return None
        config = await self.request("/share/tplconfig", params={
            **params, "surl": self.sid, "fields": "sign,timestamp"})
        sign = config["data"]
        if not self.uk or not self.share_id or not sign.get("sign") or not sign.get("timestamp"):
            raise Problem("百度未返回完整的分享授权信息")
        data = await self.request("/api/sharedownload", params={
            **params, "sign": sign["sign"], "timestamp": sign["timestamp"]}, form={
            "encrypt": "0", "product": "share", "uk": str(self.uk), "primaryid": str(self.share_id),
            "fid_list": json.dumps([int(item["fid"])]), "extra": json.dumps({"sekey": self.sekey})})
        results = data.get("list") or []
        if len(results) != 1 or str(results[0].get("fs_id", item["fid"])) != item["fid"]:
            raise Problem("百度未返回与所选文件匹配的下载地址")
        return results[0].get("dlink")

    async def copy(self, fid, folder):
        params = {**self.query, "shareid": self.share_id, "from": self.uk, "sekey": self.sekey,
                  "ondup": "newcopy", "bdstoken": await self.account_token()}
        data = await self.request("/share/transfer", params=params,
                                  form={"fsidlist": json.dumps([fid]), "path": folder})
        items = (data.get("extra") or {}).get("list") or []
        if len(items) != 1 or str(items[0].get("from_fs_id", fid)) != fid:
            raise Problem("无法确定百度转存结果，请先检查目标文件夹")
        saved = str(items[0].get("to_fs_id") or "")
        if not saved.isdigit():
            raise Problem("百度转存未返回副本标识，请核对云端目录")
        return saved

    async def own_link(self, fid):
        # Re-check the identity and path of the saved copy on every refresh.
        meta = await self.request("/api/filemetas", params={
            **self.query, "bdstoken": await self.account_token(), "dlink": 1, "fsids": json.dumps([fid])})
        rows = meta.get("info") or []
        if len(rows) != 1 or str(rows[0].get("fs_id", "")) != fid:
            raise Problem("无法确认百度网盘转存副本的身份")
        path = rows[0].get("path") or ""
        if path.rpartition("/")[0] != self.auth["folder_id"] or not path.rpartition("/")[2]:
            raise Problem("百度转存副本不在指定目录，请先检查云端文件")
        params = {"method": "locatedownload", "app_id": self.query["app_id"], "ver": "4.0",
                  "clienttype": "17", "path": path, "time": int(time.time()), "vip": "0",
                  "ant": "1", "check_blue": "1", "es": "1", "esl": "1", "channel": "0"}
        try:
            r = await self.client.post("https://d.pcs.baidu.com/rest/2.0/pcs/file", params=params,
                                       headers={"Cookie": self.auth["cookie"], "User-Agent": "netdisk",
                                                "Content-Type": "application/x-www-form-urlencoded"},
                                       content=b"0")
            if r.status_code == 429:
                raise Problem("百度下载节点请求过于频繁，请稍后重试")
            if not r.is_success:
                raise Problem(f"百度下载节点返回 HTTP {r.status_code}，请检查登录和下载权限")
            data = r.json()
        except (httpx.HTTPError, ValueError):
            raise Problem("无法获取百度网盘下载节点，请稍后重试") from None
        if data.get("errno"):
            self.check(data)
        if data.get("error_code"):
            raise Problem("百度网盘拒绝分配下载节点，请检查账号权限和验证状态")
        for option in data.get("urls") or []:
            url = option.get("url") or ""
            if str(option.get("encrypt")) == "0" and url.startswith("https://"):
                return url
        if rows[0].get("dlink"):
            return rows[0]["dlink"]
        raise Problem("百度网盘未提供可用的 HTTPS 原文件地址")


DRIVES = {"uc": UC, "ali": Ali, "xunlei": Xunlei, "baidu": Baidu}
