"""Manage a dedicated Gopeed Web process listening on loopback only."""
import asyncio
import ctypes as ct
from ctypes import wintypes
import os
import secrets
import socket
import subprocess

import httpx

from .state import Problem


def limit_outgoing(process, kib):
    """Apply a Windows network-rate job to this child only, never a machine policy."""
    class Rate(ct.Structure):
        _fields_ = [("bytes", ct.c_uint64), ("flags", wintypes.DWORD), ("dscp", ct.c_ubyte)]

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    handle = wintypes.HANDLE(kernel.CreateJobObjectW(None, None))
    if not handle:
        raise ct.WinError(ct.get_last_error())
    try:
        rate = Rate(kib * 1024, 3, 0)
        actual = Rate()
        if (not kernel.SetInformationJobObject(handle, 32, ct.byref(rate), ct.sizeof(rate))
                or not kernel.AssignProcessToJobObject(handle, wintypes.HANDLE(int(process._handle)))
                or not kernel.QueryInformationJobObject(handle, 32, ct.byref(actual), ct.sizeof(actual), None)
                or actual.bytes != rate.bytes or actual.flags != rate.flags):
            raise ct.WinError(ct.get_last_error())
        return handle
    except BaseException:
        kernel.CloseHandle(handle)
        raise


class Gopeed:
    def __init__(self, cfg, store):
        self.cfg = cfg
        self.store = store
        self.token = store.secret("gopeed")
        self.http = httpx.AsyncClient(base_url=f"http://127.0.0.1:{cfg.go_port}/api/v1/",
            headers={"X-Api-Token": self.token}, trust_env=False, timeout=10)
        self.process = None
        self.bandwidth_job = None
        self.notice = ""

    async def call(self, method, path, payload=None):
        try:
            # Draining hundreds of live ranges can take longer than a normal API request.
            slow = path.endswith("/pause") or method == "DELETE" or path == "resolve"
            timeout = httpx.Timeout(90, connect=5) if slow else 10
            response = await self.http.request(method, path, json=payload, timeout=timeout)
            response.raise_for_status()
            r = response.json()
            if r["code"] != 0:
                raise Problem(f"Gopeed {method} 请求失败，代码 {r['code']}")
            return r.get("data")
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            raise Problem("无法访问项目的 Gopeed 实例，请检查进程和端口") from None

    async def start(self):
        cfg = self.cfg
        if not cfg.executable.is_file():
            raise Problem("Gopeed Web 不存在，请运行 setup.cmd")
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", cfg.go_port)) == 0:
                # Only reattach to our own authenticated instance after a restart.
                info = await self.call("GET", "info")
                if not info.get("version"):
                    raise Problem("Gopeed 端口被占用")
                self.notice = "已重连现有 Gopeed，进程上传限速状态未知"
                await self.configure()
                return
        env = {k: v for k,v in os.environ.items() if not k.upper().startswith(("GOPEED_", "OIDC_", "PORTAL_"))}
        env.update(GOPEED_ADDRESS="127.0.0.1", GOPEED_PORT=str(cfg.go_port),
                   GOPEED_USERNAME="portal-gun", GOPEED_PASSWORD=secrets.token_urlsafe(32),
                   GOPEED_APITOKEN=self.token, GOPEED_STORAGEDIR=str(cfg.state / "gopeed"))
        self.process = subprocess.Popen([str(cfg.executable)], cwd=cfg.state, env=env,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if cfg.p2p_upload_kib and os.name != "nt":
            self.notice = "当前平台未应用 Windows 进程上传限速，请在宿主机限制出站流量"
        elif cfg.p2p_upload_kib:
            try:
                self.bandwidth_job = limit_outgoing(self.process, cfg.p2p_upload_kib)
            except OSError as exc:
                self.notice = f"Windows 未启用上传限速（{exc.winerror}），请检查系统网络策略"
        for _ in range(100):
            if self.process.poll() is not None:
                break
            try:
                await self.call("GET", "info")
            except Problem:
                await asyncio.sleep(0.2)
                continue
            await self.configure()
            return
        raise Problem("专用 Gopeed 启动失败，请检查端口和数据目录")

    async def configure(self):
        config = await self.call("GET", "config")
        config.update(maxRunning=10, autoStartTasks=False)
        bt = config["protocolConfig"]["bt"]
        bt.update(seedKeep=False, seedTime=self.cfg.seed_seconds, seedRatio=self.cfg.seed_ratio,
                  autoUpdateTrackers=False, trackerSubscribeUrls=[], customTrackers=[])
        await self.call("PUT", "config", config)

    async def resolve(self, rid, jid, url):
        try:
            async with asyncio.timeout(65):
                result = await self.call("POST", "resolve", {"id": rid, "req": {
                    "url": url, "labels": {"quark_job": jid}}})
        except TimeoutError:
            raise Problem("等待种子元数据超过 65 秒，请确认有可连接的节点后重试") from None
        except Problem:
            raise Problem("Gopeed 无法解析该链接，请检查格式或是否已有相同任务") from None
        if not result or result.get("id") != rid:
            raise Problem("Gopeed 未返回对应的元数据")
        return result["res"]

    async def release(self, rid):
        try:
            await self.call("DELETE", "resolve/" + rid)
        except Problem:
            pass

    async def close(self):
        await self.http.aclose()
        if self.process and self.process.poll() is None:
            self.process.terminate()
            await asyncio.to_thread(self.process.wait, 10)
        if self.bandwidth_job:
            ct.windll.kernel32.CloseHandle(self.bandwidth_job)
            self.bandwidth_job = None

    async def create(self, job, dest, url):
        extra = {"connections": self.cfg.job_connections(job), "autoTorrent": False, "autoExtract": False}
        # OSS CRC64/XZ is verified by the queue after Gopeed closes the file.
        if job.checksum and not job.checksum.startswith("crc64:"):
            algo, digest = job.checksum.split(":")
            extra["checksum"] = {"algorithm": algo, "expected": digest}
        return await self.call("POST", "tasks", {
            "req": {"url": url, "labels": {"quark_job": job.id}},
            "opts": {"name": dest.name, "path": str(dest.parent), "size": job.size,
                     "skipAutoCategorize": True, "extra": extra}})

    async def recover(self, job):
        tasks = await self.call("GET", "tasks")
        ids = [t["id"] for t in (tasks or [])
               if (t["meta"]["req"].get("labels") or {}).get("quark_job") == job.id]
        if len(ids) > 1:
            raise Problem("检测到多个匹配的下载任务，请人工核对")
        return ids[0] if ids else ""

    async def task(self, gid):
        return await self.call("GET", "tasks/" + gid)

    async def detach(self, jobs):
        """Drop only matching non-running task records. Never ask Gopeed to remove files."""
        expected = {j.gid: j.id for j in jobs if j.gid}
        if not expected:
            return
        tasks = [t for t in (await self.call("GET", "tasks") or []) if t["id"] in expected]
        for task in tasks:
            labels = task["meta"]["req"].get("labels") or {}
            if labels.get("quark_job") != expected[task["id"]] or task["status"] not in {"pause", "error", "done"}:
                raise Problem("下载器任务正在运行或标识不匹配，请先暂停并核对")
        for task in tasks:
            await self.call("DELETE", f"tasks/{task['id']}?force=false")

    async def action(self, gid, action):
        await self.call("PUT", f"tasks/{gid}/{action}")
