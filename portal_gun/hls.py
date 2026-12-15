"""Build a local HLS VOD playlist. Remote URIs are never passed through to Gopeed."""
import hashlib
import hmac
import json
import re
from pathlib import PurePosixPath
from urllib.parse import unquote, urljoin

import httpx
from fastapi import Response
from starlette.responses import StreamingResponse

from .public_http import parse_url, validate_type
from .state import Problem, safe_name, unseal


def target(base, relative):
    u = parse_url(urljoin(str(base), relative))
    if base.scheme == "https" and u.scheme != "https":
        raise Problem("不支持 HLS 分片降级为 HTTP")
    return str(u)


async def playlist(files, url):
    r = await files.open(url, "")
    try:
        if r.status_code != 200:
            raise Problem(f"M3U8 地址返回 HTTP {r.status_code}")
        validate_type(r, False)
        body = bytearray()
        async for chunk in r.aiter_bytes():
            body.extend(chunk)
            if len(body) > 2 * 1024 * 1024:
                raise Problem("播放列表超过 2 MiB")
        lines = [line.strip() for line in body.decode("utf-8-sig").splitlines() if line.strip()]
        if not lines or lines[0] != "#EXTM3U":
            raise Problem("未找到有效的 M3U8 播放列表")
        for line in lines:
            if line.startswith(("#EXT-X-KEY:", "#EXT-X-SESSION-KEY:")) and line != "#EXT-X-KEY:METHOD=NONE":
                raise Problem("只支持未加密的 M3U8 点播文件")
        return r.url, lines
    except UnicodeError:
        raise Problem("播放列表需要 UTF-8 编码") from None
    finally:
        await r.aclose()


async def scan(files, url):
    try:
        base, lines = await playlist(files, url)
        variants = []
        for i, line in enumerate(lines[:-1]):
            if line.startswith("#EXT-X-STREAM-INF:") and not lines[i+1].startswith("#"):
                rate = re.search(r"\bBANDWIDTH=(\d{1,12})", line)
                variants.append((int(rate[1]) if rate else 0, lines[i+1]))
        if variants:
            if any(line.startswith("#EXT-X-MEDIA:") and "TYPE=AUDIO" in line and "URI=" in line for line in lines):
                raise Problem("暂不支持音视频分离的 M3U8，请提供包含音轨的清晰度链接")
            base, lines = await playlist(files, target(base, max(variants)[1]))
    except httpx.HTTPError:
        raise Problem("无法连接 M3U8 源站") from None
    if "#EXT-X-ENDLIST" not in lines:
        raise Problem("暂不支持直播或未完结的 M3U8")
    entries, duration, init = [], "", ""
    for line in lines:
        if line.startswith(("#EXT-X-DISCONTINUITY", "#EXT-X-GAP", "#EXT-X-BYTERANGE")):
            raise Problem("暂不支持不连续、有缺口或按字节区间切分的 M3U8")
        if line.startswith("#EXT-X-MAP:"):
            uri = re.search(r'URI="([^"]+)"', line)
            if not uri or "BYTERANGE" in line or init or entries:
                raise Problem("该 M3U8 初始化分片格式暂不支持")
            init = target(base, uri[1])
        elif line.startswith("#EXTINF:"):
            duration = line.partition(":")[2].partition(",")[0]
        elif not line.startswith("#"):
            if not re.fullmatch(r"\d{1,7}(?:\.\d{1,9})?", duration) or len(entries) >= 10000:
                raise Problem("分片时长无效或数量超过一万")
            entries.append((duration, target(base, line)))
            duration = ""
    if not entries or duration or sum(len(v) for _, v in entries) > 4*1024*1024:
        raise Problem("M3U8 分片列表为空、缺失或过大")
    name = safe_name(PurePosixPath(unquote(parse_url(url).path)).stem or "video") + (".mp4" if init else ".ts")
    plan = json.dumps([init, entries], separators=(",", ":"))
    return dict(path=name, fid="stream", parent="", size=0, checksum="", ranges=False,
                version=hashlib.sha256(plan.encode()).hexdigest(), plan=plan, segments=len(entries))


def local_playlist(init, entries):
    header = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-PLAYLIST-TYPE:VOD",
              "#EXT-X-TARGETDURATION:" + str(int(max(float(d) for d, _ in entries)) + 1)]
    if init:
        header.append('#EXT-X-MAP:URI="init.mp4"')
    for i, (duration, _) in enumerate(entries):
        header.extend([f"#EXTINF:{duration},", f"{i}.seg"])
    return "\n".join(header + ["#EXT-X-ENDLIST", ""])


async def serve(engine, request, jid, proof, part):
    if not hmac.compare_digest(engine.relay.signature(jid).encode(), proof.encode()):
        return Response(status_code=404)
    j = engine.store.find(jid)
    if j.provider != "hls" or j.phase not in {"creating", "downloading"} or j.error:
        return Response(status_code=410)
    if jid not in engine.playlists:
        engine.playlists[jid] = json.loads(unseal(j.source))
    init, entries = engine.playlists[jid]
    if part == "index.m3u8":
        return Response(local_playlist(init, entries), media_type="application/vnd.apple.mpegurl")
    if part == "init.mp4" and init:
        url = init
    elif re.fullmatch(r"\d{1,5}\.seg", part) and (i := int(part[:-4])) < len(entries):
        url = entries[i][1]
    else:
        return Response(status_code=404)
    if request.method == "HEAD":
        return Response(status_code=405)
    r = None
    try:
        r = await engine.sources.files.open(url, "")
        validate_type(r, False)
        if r.status_code != 200:
            raise Problem(f"M3U8 分片返回 HTTP {r.status_code}")
        if r.headers.get("content-length", "").isdigit() and int(r.headers["content-length"]) > 128 << 20:
            raise Problem("单个 M3U8 分片超过 128 MiB")
    except (Problem, httpx.HTTPError) as exc:
        if r is not None:
            await r.aclose()
        engine.relay.blocked[jid] = str(exc) if isinstance(exc, Problem) else "无法读取 M3U8 分片"
        return Response(status_code=502)

    async def stream():
        size = 0
        try:
            async for chunk in r.aiter_bytes():
                size += len(chunk)
                if size > 128 << 20:
                    engine.relay.blocked[jid] = "单个 M3U8 分片超过 128 MiB"
                    raise Problem(engine.relay.blocked[jid])
                yield chunk
            if not size:
                engine.relay.blocked[jid] = "M3U8 返回了空分片"
                raise Problem(engine.relay.blocked[jid])
        finally:
            await r.aclose()

    return StreamingResponse(stream(), media_type="application/octet-stream")
