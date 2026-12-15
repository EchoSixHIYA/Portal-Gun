"""Gopeed metadata tickets. Only file links and bounded, inert torrent metadata enter here."""
import asyncio
import base64
import hashlib
import json
import re
import secrets
import time
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

from .public_http import addresses
from .state import Problem, safe_name, subdir, unseal

PEERS = {"bt", "ed2k"}
MAX_TORRENT = 4 * 1024 * 1024


def file_link(name, size, digest):
    if not re.fullmatch(r"[0-9a-fA-F]{32}", digest) or not re.fullmatch(r"[1-9]\d{0,17}", size):
        raise Problem("电驴文件大小或哈希不正确")
    return f"ed2k://|file|{quote(safe_name(name), safe='')}|{size}|{digest.upper()}|/"


def identify(raw):
    if raw.lower().startswith("ed2k:"):
        parts = raw.split("|")
        if (len(parts) < 6 or parts[0].lower() != "ed2k://" or parts[1].lower() != "file"
                or parts[-1] != "/"):
            raise Problem("只支持 ed2k 文件链接，不接受服务器或服务器列表")
        return "ed2k", file_link(unquote(parts[2]), parts[3], parts[4])
    if raw.lower().startswith("magnet:"):
        params = parse_qs(raw.partition("?")[2], max_num_fields=256)
        topics = params.get("xt", [])
        ed = next((t for t in topics if re.fullmatch(r"urn:ed2k(?:hash)?:[\da-f]{32}", t, re.I)), None)
        if ed:
            digest = ed.rsplit(":", 1)[1]
            return "ed2k", file_link(params.get("dn", [digest])[0], params.get("xl", [""])[0], digest)
        bt = [t for t in topics if re.fullmatch(
            r"urn:(btih:(?:[a-f0-9]{40}|[a-z2-7]{32})|btmh:1220[a-f0-9]{64})", t, re.I)]
        if not bt or len(bt) > 2:
            raise Problem("磁力链接缺少有效的 BT 文件哈希")
        # Drop web seeds, explicit peers, external source files and other fetch hints.
        query = {"xt": bt, "tr": params.get("tr", [])[:24], "dn": params.get("dn", [])[:1]}
        return "bt", "magnet:?" + urlencode(query, doseq=True, safe=":")
    if re.fullmatch(r"torrent:[a-f0-9]{64}", raw):
        return "bt", raw
    raise Problem("无法识别 P2P 文件链接")


async def tracker(value):
    try:
        u = urlsplit(value)
        if (u.scheme not in {"http", "https", "udp", "ws", "wss"} or not u.hostname
                or u.username is not None or "\\" in value or "%" in u.hostname or len(value) > 2048):
            raise Problem("Tracker 地址格式无效")
        await addresses(u.hostname, u.port or 443)
    except (ValueError, UnicodeError):
        raise Problem("Tracker 地址格式无效") from None


def torrent_fields(blob):
    """Read just the outer bencoded fields, preserving info bytes (and therefore the infohash)."""
    if not 1 < len(blob) <= MAX_TORRENT or blob[:1] != b"d":
        raise Problem("请上传有效的 .torrent 文件，最大 4 MiB")
    pos = 1
    def string():
        nonlocal pos
        colon = blob.index(b":", pos, pos + 10)
        if not blob[pos:colon].isdigit():
            raise ValueError
        size = int(blob[pos:colon])
        pos = colon + 1 + size
        if pos > len(blob):
            raise ValueError
        return blob[colon + 1:pos]

    def skip(depth=0):
        nonlocal pos
        if depth > 80:
            raise ValueError
        token = blob[pos:pos+1]
        if token in (b"d", b"l"):
            pos += 1
            while blob[pos:pos+1] != b"e":
                if token == b"d":
                    string()
                skip(depth+1)
            pos += 1
        elif token == b"i":
            end = blob.index(b"e", pos, pos+24)
            int(blob[pos+1:end])
            pos = end + 1
        else:
            string()
    try:
        result = {}
        while blob[pos:pos+1] != b"e":
            key = string()
            if key in result or len(result) > 128:
                raise ValueError
            start = pos
            skip()
            result[key] = blob[start:pos]
        if pos != len(blob)-1 or not result.get(b"info", b"").startswith(b"d"):
            raise ValueError
        return result
    except (IndexError, ValueError):
        raise Problem("种子元数据无效或目录嵌套过深") from None


async def sanitize_torrent(blob):
    fields = torrent_fields(blob)
    # Only retain public trackers. Web seeds and nodes never reach the engine.
    announce = fields.get(b"announce", b"")
    trackers = []
    if announce:
        trackers.append(announce.partition(b":")[2])
    raw = fields.get(b"announce-list", b"")
    pos = 0
    while pos < len(raw) and len(trackers) < 24:
        if raw[pos] in b"le":
            pos += 1
        else:
            head, sep, _ = raw[pos:pos+10].partition(b":")
            if not sep or not head.isdigit():
                raise Problem("种子 Tracker 列表格式无效")
            start = pos + len(head) + 1
            pos = start + int(head)
            trackers.append(raw[start:pos])
    async def allowed(entry):
        try:
            await tracker(entry.decode())
            return entry
        except (Problem, UnicodeError):
            return None
    valid = [v for v in await asyncio.gather(*(allowed(t) for t in dict.fromkeys(trackers))) if v]
    info = fields[b"info"]
    if trackers and not valid and b"7:privatei1e" in info:
        raise Problem("私有种子没有可用的公网 Tracker")
    packed = [str(len(t)).encode()+b":"+t for t in valid]
    extras = b""
    if packed:
        extras = b"8:announce"+packed[0]+b"13:announce-listl"+b"".join(b"l"+t+b"e" for t in packed)+b"e"
    return b"d" + extras + b"4:info" + info + b"e"


def manifest(res):
    rows = res["files"]
    if not 1 <= len(rows) <= 5000:
        raise Problem("种子为空或文件数量超过 5000")
    result, seen = [], set()
    root = res.get("name") or ""
    for index, item in enumerate(rows):
        pieces = [root, (item.get("path") or "").replace("\\", "/"), item["name"]]
        raw = "/".join(p for p in pieces if p)
        if (not item["name"] or "/" in item["name"] or "/" in root or "\\" in raw
                or len(raw) > 1024 or len(raw.split("/")) > 65):
            raise Problem("种子文件名或路径不安全")
        path = subdir(raw)
        if path.casefold() in seen:
            raise Problem("种子包含同名文件，请检查目录")
        seen.add(path.casefold())
        size = int(item["size"])
        if size < 0:
            raise Problem("种子文件大小异常")
        if size:
            result.append(dict(path=path, size=size, index=index))
    if not result:
        raise Problem("未找到非空文件")
    return result


def verified_selection(task, status, stats, parts):
    """Windows can keep unselected files locked after the selected data has been verified."""
    if task["status"] != "error" or status.get("status") != "error":
        return False
    files = task["meta"]["res"]["files"]
    if len(parts) >= len(files):
        return False
    verified = {v["index"]: v for v in status.get("files") or []}
    pieces = (stats.get("snapshot") or {}).get("pieceMap") or {}
    length = pieces.get("pieceSize", 0)
    if not length or pieces.get("encoding") != "bitset-v1":
        return False
    bits = base64.b64decode(pieces["data"], validate=True)
    offsets = [0]
    for row in files:
        offsets.append(offsets[-1] + row["size"])
    for part in parts:
        i = part["index"]
        row = verified.get(i, {})
        if row.get("downloaded") != part["size"] or row.get("size") != part["size"]:
            return False
        for bit in range(offsets[i]//length, (offsets[i+1]-1)//length+1):
            if bit >= pieces["pieceCount"] or bit//8 >= len(bits) or not bits[bit//8] & (1 << (bit % 8)):
                return False
    return bool(parts)


class Peers:
    def __init__(self, go):
        self.go = go
        self.uploads = {}
        self.tickets = {}
        self.locks = {}
        self.slots = asyncio.Semaphore(4)

    async def upload(self, blob):
        clean = await sanitize_torrent(blob)
        key = "torrent:" + hashlib.sha256(clean).hexdigest()
        if len(self.uploads) >= 8:
            self.uploads.pop(next(iter(self.uploads)))
        self.uploads[key] = (time.monotonic()+900, clean)
        return key

    async def release(self, sid):
        ticket = self.tickets.pop(sid, None)
        if ticket:
            await self.go.release(ticket["rid"])

    async def expire(self, closing=False):
        now = time.monotonic()
        for key, (expiry, _) in list(self.uploads.items()):
            if closing or expiry < now:
                self.uploads.pop(key, None)
        for sid, ticket in list(self.tickets.items()):
            if closing or ticket["expiry"] < now:
                await self.release(sid)

    async def resolve(self, sid, jid=None, saved=None):
        lock = self.locks.setdefault(sid, asyncio.Lock())
        try:
            async with lock, self.slots:
                cached = self.tickets.get(sid)
                if cached and cached["expiry"] > time.monotonic() and (not jid or jid == cached["jid"]):
                    return cached
                await self.release(sid)
                url = saved or sid
                if url.startswith("torrent:"):
                    uploaded = self.uploads.get(sid)
                    if not uploaded or uploaded[0] < time.monotonic():
                        raise Problem("种子已过期，请重新上传")
                    url = "data:application/x-bittorrent;base64," + base64.b64encode(uploaded[1]).decode()
                if url.startswith("magnet:"):
                    await asyncio.gather(*(tracker(t) for t in parse_qs(urlsplit(url).query).get("tr", [])))
                if len(self.tickets) >= 16:
                    await self.release(next(iter(self.tickets)))
                rid = secrets.token_hex(14)
                jid = jid or secrets.token_hex(12)
                try:
                    res = await self.go.resolve(rid, jid, url)
                    ticket = dict(rid=rid, jid=jid, url=url, rows=manifest(res), digest=res["hash"],
                                  expiry=time.monotonic()+300)
                    if not ticket["digest"]:
                        raise Problem("未获得有效文件哈希")
                except BaseException:
                    await self.go.release(rid)
                    raise
                self.tickets[sid] = ticket
                return ticket
        finally:
            if not lock.locked():
                self.locks.pop(sid, None)

    async def create(self, job, stage):
        sid, url, digest = json.loads(unseal(job.source))
        ticket = await self.resolve(sid, job.id, url)
        expected = {r["index"]: (r["path"], r["size"]) for r in ticket["rows"]}
        if digest != ticket["digest"] or any(expected.get(p["index"]) != (p["relative"], p["size"])
                                             for p in job.parts):
            await self.release(sid)
            raise Problem("种子或电驴文件元数据已变化，请重新解析")
        opts = {"path": str(stage), "skipAutoCategorize": True,
                "selectFiles": [p["index"] for p in job.parts]}
        if job.provider == "ed2k":
            opts["name"] = job.parts[0]["relative"]
        self.tickets.pop(sid, None)
        try:
            return await self.go.call("POST", "tasks", {"rid": ticket["rid"], "opts": opts})
        except BaseException:
            await self.go.release(ticket["rid"])
            raise
