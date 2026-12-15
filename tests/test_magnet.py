"""A tiny local tracker and one synthetic BitTorrent peer, including BEP 9 metadata."""
import asyncio
import hashlib
import re
import struct
from urllib.parse import quote

import pytest

from portal_gun import p2p
from test_protocols import station, completed


@pytest.mark.asyncio
async def test_local_magnet_peer(tmp_path, monkeypatch):
    body = bytes(range(256)) * 44
    info = (b"d6:lengthi" + str(len(body)).encode() + b"e4:name8:peer.bin12:piece lengthi16384e"
            b"6:pieces20:" + hashlib.sha1(body).digest() + b"e")
    digest = hashlib.sha1(info).digest()
    handshake = b"\x13BitTorrent protocol" + b"\0"*5 + b"\x10\0\0" + digest + b"-QA0001-123456789012"
    events = set()

    async def peer(reader, writer):
        def msg(data):
            writer.write(struct.pack("!I",len(data))+data)
        try:
            async with asyncio.timeout(25):
                incoming = await reader.readexactly(68)
                if incoming[:20] != handshake[:20] or incoming[28:48] != digest:
                    return
                events.add("handshake")
                writer.write(handshake)
                msg(b"\x05\x80")
                msg(b"\x14\0d1:md11:ut_metadatai1ee13:metadata_sizei"+str(len(info)).encode()+b"ee")
                msg(b"\x01")
                extid = 1
                while True:
                    n, = struct.unpack("!I",await reader.readexactly(4))
                    if n>65536:
                        return
                    data = await reader.readexactly(n)
                    if data.startswith(b"\x14\0"):
                        ext = re.search(rb"11:ut_metadatai(\d+)e",data)
                        if ext:
                            extid = int(ext[1])
                    elif data.startswith(b"\x14\x01"):
                        events.add("metadata")
                        msg(bytes((20,extid))+b"d8:msg_typei1e5:piecei0e10:total_sizei"+
                            str(len(info)).encode()+b"ee"+info)
                    elif data.startswith(b"\x06"):
                        events.add("piece")
                        index, start, length = struct.unpack("!III",data[1:])
                        assert index == 0
                        msg(b"\x07"+data[1:9]+body[start:start+length])
                    await writer.drain()
        except (asyncio.IncompleteReadError,ConnectionError,TimeoutError):
            pass
        finally:
            writer.close()

    async def announce(reader, writer):
        try:
            async with asyncio.timeout(4):
                await reader.readuntil(b"\r\n\r\n")
                events.add("tracker")
                reply = b"d8:intervali60e5:peers6:\x7f\0\0\x01"+struct.pack("!H",peer_port)+b"e"
                writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: "+
                             str(len(reply)).encode()+b"\r\n\r\n"+reply)
                await writer.drain()
        except (asyncio.IncompleteReadError,ConnectionError,TimeoutError):
            pass
        finally:
            writer.close()

    async with await asyncio.start_server(peer, "127.0.0.1", 0) as peers, \
            await asyncio.start_server(announce,"127.0.0.1",0) as tracker, station(tmp_path) as (e,c):
        peer_port = peers.sockets[0].getsockname()[1]
        tracker_port = tracker.sockets[0].getsockname()[1]
        config = await e.go.call("GET","config")
        config["protocolConfig"]["bt"].update(disableDht=True, disablePex=True)
        await e.go.call("PUT","config",config)
        async def only_test_tracker(host, port):
            assert host == "127.0.0.1" and port == tracker_port
            return [host]
        monkeypatch.setattr(p2p,"addresses",only_test_tracker)
        link = "magnet:?xt=urn:btih:"+digest.hex()+"&tr="+quote(f"http://127.0.0.1:{tracker_port}/announce")
        try:
            async with asyncio.timeout(19):
                result = (await c.post("/api/preview",json={"link":link})).json()
        except TimeoutError:
            pytest.fail("Local metadata exchange timed out. Events: "+str(events))
        assert result["files"][0]["relative"] == "peer.bin"
        submitted = await c.post("/api/jobs/selected",json={"link":link,"selected":[result["files"][0]["key"]]})
        assert submitted.status_code == 200, submitted.text
        row, = await completed(c)
        assert (await c.get(row["download"])).content == body
        assert events == {"tracker","handshake","metadata","piece"}
