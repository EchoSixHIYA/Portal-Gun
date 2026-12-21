"""Interactive sign-in via the provider's own mobile confirmation or device grant.

Each attempt starts with an empty HTTP cookie jar. Only the QR challenge is
rendered in the console. Provider responses never pass through to the UI.
"""
import base64
import io
import json
import re
import time
import uuid
from urllib.parse import urlencode

import httpx
import segno

from .quark import HEADERS
from .state import Problem

EXPIRED = "二维码已失效，请重新扫码"
DENIED = "已取消授权，原有网盘账号未更改"
INVALID = "网盘未返回有效登录信息，请重新扫码或在官方客户端完成验证"


def required(value):
    if not isinstance(value, str) or not value.strip():
        raise Problem(INVALID)
    return value


def png(challenge):
    image = io.BytesIO()
    segno.make(required(challenge), micro=False, error="m").save(image, kind="png", scale=6)
    return base64.b64encode(image.getvalue()).decode("ascii")


def unpack(response):
    response.raise_for_status()
    # Passport can return JSONP. Decode the JSON object only, never execute script.
    text = response.text.strip()
    if not text.startswith("{"):
        match = re.fullmatch(r"\w+\s*\(\s*(\{.*\})\s*\)\s*;?", text, re.S)
        if not match:
            raise Problem(INVALID)
        text = match[1]
    return json.loads(text)


def cookie_header(client, target, names):
    # Honour domain, expiration and path rather than forwarding the whole SSO jar.
    value = client.build_request("GET", target).headers.get("cookie", "")
    fields = dict(pair.split("=", 1) for pair in value.split("; ") if "=" in pair)
    if not any(fields.get(name) for name in names):
        raise Problem(INVALID)
    return value


class Provider:
    interval = 2
    lifetime = 180
    scanned = False

    def __init__(self, transport=None):
        self.transport = transport
        self.cookies = httpx.Cookies()

    async def request(self, operation):
        headers = {"User-Agent": HEADERS["User-Agent"], "Origin": self.origin, "Referer": self.origin + "/"}
        try:
            async with httpx.AsyncClient(headers=headers, cookies=self.cookies, trust_env=False,
                                         timeout=12, follow_redirects=False, transport=self.transport) as client:
                result = await operation(client)
                self.cookies = client.cookies
                return result
        except Problem:
            raise
        except httpx.HTTPError:
            raise Problem("网盘登录服务暂不可用，请稍后重试") from None
        except (KeyError, ValueError, TypeError, AttributeError, IndexError, OverflowError):
            raise Problem(INVALID) from None


class QuarkLogin(Provider):
    origin = "https://pan.quark.cn"
    cas = "https://uop.quark.cn/cas"
    client_id = "532"
    scan = "https://su.quark.cn/4_eMHBJ"
    scan_options = {"ssb": "weblogin", "uc_param_str": "",
                    "uc_biz_str": "S:custom|OPT:SAREA@0|OPT:IMMERSIVE@1|OPT:BACK_BTN_STYLE@0"}

    async def query(self, client, action, **params):
        response = await client.get(self.cas + "/ajax/" + action, params={
            "client_id": self.client_id, "v": "1.2", "request_id": uuid.uuid4().hex, **params})
        result = unpack(response)
        status = str(result.get("status"))
        if status in {"50004002", "50004003"}:
            raise Problem(EXPIRED)
        if status in {"50004001", "20000", "50000"}:
            self.scanned |= status != "50004001"
            return {}
        if status != "2000000":
            raise Problem(INVALID)
        return result["data"].get("members") or result["data"]

    async def begin(self, client):
        data = await self.query(client, "getTokenForQrcodeLogin")
        self.token = required(data["token"])
        return self.scan + "?" + urlencode({"token": self.token, "client_id": self.client_id, **self.scan_options})

    async def poll(self, client):
        data = await self.query(client, "getServiceTicketByQrcodeToken", token=self.token)
        if not data.get("service_ticket"):
            self.scanned |= bool(data)
            return None
        return await self.exchange(client, required(data["service_ticket"]))

    async def exchange(self, client, ticket):
        params = {"st": ticket, "lw": "scan"}
        await client.get(self.cas + "/login", params=params)
        await client.get(self.origin + "/account/info", params=params)
        target = "https://drive-pc.quark.cn/1/clouddrive/config"
        await client.get(target, params={"pr": "ucpro", "fr": "pc"})
        return cookie_header(client, target, ("__pus", "__puus"))


class UCLogin(QuarkLogin):
    origin = "https://drive.uc.cn"
    cas = "https://api.open.uc.cn/cas"
    client_id = "381"
    scan = "https://su.uc.cn/1_n0ZCv"
    scan_options = {"uc_param_str": "dsdnfrpfbivesscpgimibtbmnijblauputogpintnwktprchmt",
                    "uc_biz_str": "S:custom|C:titlebar_fix"}

    async def exchange(self, client, ticket):
        await client.get(self.origin + "/account/info", params={"st": ticket})
        target = "https://pc-api.uc.cn/1/clouddrive/config"
        await client.get(target, params={"pr": "UCBrowser", "fr": "pc"})
        return cookie_header(client, target, ("__pus", "__puus"))


class AliLogin(Provider):
    origin = "https://www.alipan.com"
    api = "https://passport.aliyundrive.com/newlogin/qrcode/"
    form = {"appName": "aliyun_drive", "fromSite": "52", "appEntrance": "web",
            "isMobile": "false", "lang": "zh_CN", "returnUrl": "", "navlanguage": "zh-CN"}

    async def begin(self, client):
        r = await client.get(self.api + "generate.do", params=self.form)
        data = unpack(r)["content"]["data"]
        self.query = {**self.form, "ck": required(data["ck"]), "t": str(data["t"])}
        return required(data["codeContent"])

    async def poll(self, client):
        r = await client.post(self.api + "query.do", params={"appName": "aliyun_drive", "fromSite": "52"},
                              data=self.query)
        data = unpack(r)["content"]["data"]
        status = data["qrCodeStatus"]
        if status in {"NEW", "SCANED", "SCANNED"}:
            self.scanned |= status != "NEW"
            return None
        if status in {"CANCELED", "CANCELLED"}:
            raise Problem(DENIED)
        if status == "EXPIRED":
            raise Problem(EXPIRED)
        if status != "CONFIRMED":
            raise Problem(INVALID)
        login = json.loads(base64.b64decode(data["bizExt"]))["pds_login_result"]
        result = {"access_token": required(login.get("accessToken") or login.get("access_token"))}
        drive = login.get("defaultDriveId") or login.get("default_drive_id")
        if drive:
            result["drive_id"] = str(drive)
        return result


class XunleiLogin(Provider):
    origin = "https://pan.xunlei.com"
    api = "https://xluser-ssl.xunlei.com"
    client_id = "XW5SkOhLDjnOZP7J"  # public device authorization client identifier

    async def begin(self, client):
        response = await client.post(self.api + "/v1/auth/device/code", json={"client_id": self.client_id})
        data = unpack(response)
        self.code = required(data["device_code"])
        self.interval = max(2, int(data.get("interval", 5)))
        self.lifetime = min(self.lifetime, int(data.get("expires_in", 120)))
        uri = required(data.get("verification_uri_complete") or data.get("short_uri_complete"))
        return self.api + "/xluser.core.login/v3/qrlogin?" + urlencode({"redirect_uri": uri})

    async def poll(self, client):
        response = await client.post(self.api + "/v1/auth/token", json={
            "client_id": self.client_id, "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": self.code})
        # OAuth returns pending grants as HTTP 400.
        data = response.json() if response.status_code == 400 else unpack(response)
        error = data.get("error")
        if error in ("authorization_pending", "slow_down"):
            if error == "slow_down":
                self.interval += 5
            return None
        if error == "expired_token":
            raise Problem(EXPIRED)
        if error == "access_denied":
            raise Problem(DENIED)
        if error or not response.is_success:
            raise Problem(INVALID)
        return {"access_token": required(data["access_token"]), "client_id": self.client_id}


class BaiduLogin(Provider):
    origin = "https://pan.baidu.com"
    api = "https://passport.baidu.com"

    def params(self):
        now = int(time.time() * 1000)
        return {"tpl": "netdisk", "gid": self.gid, "tt": now, "apiver": "v3", "callback": f"tangram_guid_{now}"}

    async def begin(self, client):
        self.gid = str(uuid.uuid4()).upper()
        response = await client.get(self.api + "/v2/api/getqrcode", params={
            **self.params(), "lp": "pc", "qrloginfrom": "pc"})
        self.sign = required(unpack(response)["sign"])
        return "https://wappass.baidu.com/wp/?qrlogin&" + urlencode({
            "t": int(time.time()), "error": 0, "sign": self.sign, "cmd": "login",
            "lp": "pc", "adapter": 3, "qrloginfrom": "pc"})

    async def poll(self, client):
        try:
            response = await client.get(self.api + "/channel/unicast", timeout=9, params={
                **self.params(), "channel_id": self.sign, "_sdkFrom": 1})
        except httpx.ReadTimeout:
            return None  # long poll, no confirmation yet
        data = unpack(response)
        if str(data["errno"]) == "1":
            return None
        if str(data["errno"]) != "0":
            raise Problem(EXPIRED)
        channel = data["channel_v"]
        if isinstance(channel, str):
            channel = json.loads(channel)
        status = str(channel["status"])
        if status == "1":
            self.scanned = True
            return None
        if status == "2":
            raise Problem(DENIED)
        if status != "0":
            raise Problem(INVALID)
        home = self.origin + "/disk/home"
        response = await client.get(self.api + "/v3/login/main/qrbdusslogin", params={
            **self.params(), "bduss": required(channel["v"]), "v": int(time.time() * 1000),
            "loginVersion": "v4", "qrcode": 1, "time": int(time.time()), "alg": "v3", "u": home})
        response.raise_for_status()
        # Only the provider's own Set-Cookie response can establish the pan session.
        await client.get(home)
        return cookie_header(client, self.origin + "/api/", ("BDUSS",))


PROVIDERS = {"quark": QuarkLogin, "uc": UCLogin, "ali": AliLogin, "baidu": BaiduLogin, "xunlei": XunleiLogin}
