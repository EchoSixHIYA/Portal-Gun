"""Durable queue with independent transfer slots per group of protocols."""
import asyncio
import hashlib
import hmac
import json
import secrets
import shutil
import time
from pathlib import Path

from fastcrc import crc64

from .gopeed import Gopeed
from .native import NATIVE, step_native
from .p2p import PEERS, Peers
from .quark import Quark
from .relay import Relay
from .sources import LABELS, PUBLIC, Sources, classify
from .state import STAGING, Job, Problem, Store, destination, download_folder, seal, unseal

FINAL = {"done", "skipped"}
PENDING = {"queued", "ready", "resuming"}
SLOTS = {"cloud": 1, "web": 3, "bt": 3, "ed2k": 3}


def lane(j):
    if j.provider in PEERS:
        return j.provider
    return "web" if j.provider in PUBLIC | {"ftp", "hls"} else "cloud"


def scheduled(jobs, inflight):
    for kind, cap in SLOTS.items():
        group = [j for j in jobs if lane(j) == kind and j.phase not in FINAL | {"paused"}]
        active = [j for j in group if j.id in inflight or (not j.error and j.phase not in PENDING)]
        yield from (j for j in active if j.id not in inflight)
        left = cap - len(active)
        for j in group:
            if left <= 0 or (kind == "cloud" and j.error):
                break
            if not j.error and j.phase in PENDING and j.id not in inflight:
                yield j
                left -= 1


def file_stamp(info):
    return f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}"


def verify(job, dest):
    initial = dest.stat() if dest.is_file() else None
    note = "，已保留云端副本" if job.saved else ""
    if initial is None or initial.st_size != job.size:
        raise Problem("落盘文件缺失或长度不符" + note)
    if job.checksum:
        algorithm, value = job.checksum.split(":")
        with dest.open("rb") as file:
            if algorithm == "crc64":
                checksum = 0
                while chunk := file.read(4 * 1024 * 1024):
                    checksum = crc64.xz(chunk, checksum)
                actual = str(checksum)
            else:
                actual = hashlib.file_digest(file, algorithm).hexdigest()
            if actual != value:
                raise Problem("落盘哈希不匹配" + note)
    if file_stamp(initial) != file_stamp(dest.stat()):
        raise Problem("校验时文件发生变化，已保留云端副本")
    return file_stamp(initial)


def friendly(exc):
    if isinstance(exc, Problem):
        return str(exc)
    if isinstance(exc, OSError):
        return f"文件或网络操作失败，请检查路径、权限和空间（{exc.errno}）"
    return f"接口格式或执行异常（{type(exc).__name__}），请核对后重试"


class Engine:
    def __init__(self, cfg):
        self.cfg = cfg
        cfg.root.mkdir(exist_ok=True, parents=True)
        self.store = Store(cfg.state)
        self.go = Gopeed(cfg, self.store)
        self.peers = Peers(self.go)
        self.playlists = {}
        self.inflight = {}
        self.due = {}
        self.http_watches = {}
        self.quark = Quark(self.store.get("cookie"), self.persist)
        self.relay = Relay(self.store, cfg, self.quark)
        self.sources = self.relay.sources = Sources(self.store, pool_limit=cfg.relay_limit or cfg.connections)
        self.control = asyncio.Lock()
        self.quark_scan = asyncio.Lock()
        self.worker = None
        self.checked = ""
        self.warning = ""
        self.stats = {}
        self.selection_key = secrets.token_bytes(32)
        self.queue_paused = self.store.get("queue_paused") == "1"

    def public_job(self, job):
        data = job.public()
        if job.provider not in NATIVE and job.requested_connections:
            data["requested_connections"] = job.requested_connections
            data["connection_limit"] = self.cfg.job_connections(job)
        data["restorable"] = self.restorable(job)
        data["processing"] = job.id in self.inflight
        data["source_name"] = LABELS.get(job.provider, job.provider)
        data["cloud_copy"] = bool(job.saved)
        data["file_count"] = len(job.parts) or 1
        data["lane"] = lane(job)
        if job.phase in {"downloading", "seeding"} and not job.error:
            data.update(self.stats.get(job.id, {}), active=self.relay.active[job.id])
        return data

    @staticmethod
    def restorable(job):
        return job.provider == "quark" and job.phase == "skipped" and bool(job.saved and job.folder) and not job.gid

    async def restore_saved(self, job):
        """Restore only a skipped cloud copy that never reached Gopeed."""
        if not self.restorable(job):
            raise Problem("只能恢复已转存且未提交给 Gopeed 的跳过项")
        if (job.root != str(self.cfg.root) or job.owner != self.store.get("owner")
                or job.folder != self.store.get("folder:" + job.owner)):
            raise Problem("原账号、中转目录或下载目录已改变，无法恢复")
        for other in self.store.jobs():
            if other.phase in FINAL:
                continue
            if any(p.casefold() == job.path.casefold() for p in other.targets()):
                raise Problem("相同目标已在队列中")
            if lane(other) == "cloud" and other.phase not in ("queued", "paused") and not other.error:
                raise Problem("请等待当前文件完成或暂停后再恢复")
        dest = destination(self.cfg.root, job.path)
        if dest.exists():
            raise Problem("目标文件已存在，拒绝覆盖")
        if shutil.disk_usage(self.cfg.root).free < job.size:
            raise Problem("NAS 磁盘空间不足")
        await self.validate()
        async for f in self.quark.entries(job.folder):
            if (f["fid"] == job.saved and not f["dir"] and int(f["size"]) == job.size
                    and f.get("pdir_fid", job.folder) == job.folder):
                dest.parent.mkdir(parents=True, exist_ok=True)
                self.relay.forget(job.id)
                job.phase, job.error, job.attempts = "ready", "", 0
                return
        raise Problem("原转存副本不存在或大小发生变化，已保留跳过状态")

    def persist(self, cookie):
        self.store.put("cookie", cookie)

    async def start(self):
        await self.go.start()
        self.worker = asyncio.create_task(self.run())

    async def close(self):
        if self.worker:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
            # Let a same-volume publication finish before closing the queue.
            finishing = [j.id for j in self.store.jobs() if j.phase == "verifying" and j.provider in NATIVE]
            await self.wait_steps(finishing)
            for task in self.inflight.values():
                task.cancel()
            await asyncio.gather(*self.inflight.values(), return_exceptions=True)
            for job in self.store.jobs():
                if job.gid and job.phase == "downloading" and not job.error:
                    try:
                        await self.go.action(job.gid, "pause")
                        job.phase = "resuming"
                        self.store.save(job)
                    except Problem:
                        pass
        await self.peers.expire(closing=True)
        await self.go.close()
        await self.quark.close()
        await self.relay.http.aclose()
        await self.sources.files.http.aclose()
        self.store.close()

    async def configure_source(self, kind, raw="", transfer=False, *, guard=None):
        async with self.control:
            await self.wait_steps({j.id for j in self.store.jobs() if j.provider == kind})
            if guard:
                guard()
            result = self.sources.configure(kind, raw, transfer)
            for j in self.store.jobs():
                if j.provider == kind:
                    self.relay.forget(j.id)
            return result

    async def bind(self, raw, *, guard=None):
        async with self.quark_scan, self.control:
            await self.wait_steps({j.id for j in self.store.jobs() if j.provider == "quark"})
            pending = [j for j in self.store.jobs() if j.provider == "quark" and j.phase not in FINAL]
            if any(not j.error and j.phase not in {"queued", "paused"} for j in pending):
                raise Problem("下载进行中，请先暂停后再更新登录状态")
            client = Quark(raw)
            try:
                owner = await client.owner()
                free = await client.space()
                if any(j.owner != owner for j in pending):
                    raise Problem("未完成任务属于其他账号，禁止切换")
                if guard:
                    guard()
            except BaseException:
                await client.close()
                raise
            old = self.quark
            self.store.put("owner", owner)
            self.persist(client.cookie)
            client.persist = self.persist
            self.quark = self.relay.quark = client
            self.checked = owner
            self.relay.cache.clear()
            await old.close()
            return {"free": free, "account": owner[:8]}

    async def validate(self):
        uid = await self.quark.owner()
        if uid != self.store.get("owner"):
            raise Problem("登录身份与绑定账号不一致，请重新绑定")
        self.checked = uid
        return uid

    async def unbind(self):
        async with self.quark_scan, self.control:
            if any(j.provider == "quark" and j.phase not in FINAL for j in self.store.jobs()):
                raise Problem("请先完成或跳过待处理的任务，再移除账号")
            old = self.quark
            self.store.put("cookie", "")
            self.store.put("owner", "")
            self.checked = ""
            self.quark = self.relay.quark = Quark("", self.persist)
            self.relay.cache.clear()
            await old.close()
            return {"removed": True}

    async def submit(self, text, password, folder, preview=False, *, selected=None, connections=None):
        kind, sid, code, start = classify(text, password)
        requested = self.cfg.requested_connections(kind, connections)
        directory = download_folder(self.cfg.root, folder)
        wanted = None if selected is None else set(selected)
        if wanted is not None and (not wanted or len(wanted) != len(selected)):
            raise Problem("请选择至少一个文件，不能重复选择")
        # A slow website must not prevent controls or polling the running Gopeed task.
        revision = ""
        if kind in PEERS:
            ticket = await self.peers.resolve(sid)
            files = [dict(**r, parent="", fid=str(r["index"]), checksum="", version=ticket["digest"])
                     for r in ticket["rows"]]
        elif kind == "quark":
            # Protect the client from replacement without blocking queue actions
            # while scanning a large directory tree.
            async with self.quark_scan:
                client = self.quark
                uid = await self.validate()
                free = await client.space()
                files = await client.scan(sid, code, start)
        else:
            credentials = self.sources.auth(kind)
            revision = hmac.digest(self.selection_key, json.dumps(credentials).encode(), "sha256").hex()
            files = await self.sources.scan(kind, sid, code, start)
        async with self.control:
            if kind == "quark":
                if client is not self.quark:
                    raise Problem("解析期间账号设置已更改，请重新解析")
            else:
                uid, free = "source:" + kind, None
                if kind not in PEERS and credentials != self.sources.auth(kind):
                    raise Problem("解析期间账号设置已更改，请重新解析")
            current = self.store.jobs()
            used = {p.casefold() for j in current if j.phase not in FINAL for p in j.targets()}
            jobs, errors, listing, parts = [], [], [], []
            for f in files:
                # Bind a selection to the account and source revision, independent of listing order.
                identity = [kind, uid, revision, sid, start, f["parent"], f["fid"], f["path"], f["size"],
                            f["checksum"], f.get("version", "")]
                key = hmac.digest(self.selection_key, json.dumps(identity).encode(), "sha256").hex()
                if wanted is not None:
                    if key not in wanted:
                        continue
                    wanted.remove(key)
                path = "/".join(filter(None, [directory, f["path"]]))
                if path.split("/")[0].casefold() == STAGING:
                    raise Problem("请勿将下载器的临时目录作为目标")
                dest = destination(self.cfg.root, path)
                if dest.exists() or path.casefold() in used:
                    errors.append("目标已存在、重名或正在排队：" + path)
                if free is not None and f["size"] > free:
                    errors.append("单个文件超过当前网盘可用空间：" + path)
                used.add(path.casefold())
                listing.append(dict(key=key, path=path, relative=f["path"], size=f["size"],
                                    segments=f.get("segments", 0)))
                if preview:
                    if kind not in NATIVE:
                        # Personal settings may change between preview and submission.
                        cap = self.cfg.connections_for(f["size"], self.cfg.relay_limit)
                        listing[-1]["connection_cap"] = cap if f.get("ranges", True) else 1
                    continue
                if kind in NATIVE:
                    parts.append(dict(path=path, relative=f["path"], size=f["size"], index=f.get("index", 0)))
                    continue
                source = [sid, code, f["parent"], f["fid"]]
                if kind != "quark":
                    source.append(f.get("version", ""))
                jobs.append(Job(path=path, size=f["size"], owner=uid, checksum=f["checksum"],
                    provider=kind, ranges=f.get("ranges", True), requested_connections=requested,
                    source=seal(json.dumps(source)),
                    root=str(self.cfg.root), cleanup=kind == "quark" and self.cfg.cleanup))
            if wanted:
                raise Problem("所选文件或账号已变化，或服务已重启。请重新解析后选择")
            size = sum(item["size"] for item in listing)
            if size > shutil.disk_usage(self.cfg.root).free:
                errors.append("NAS 可用空间不足")
            if not preview:
                if errors:
                    raise Problem(errors[0])
                if kind in NATIVE:
                    job = Job(path=parts[0]["path"], size=size, owner=uid, provider=kind,
                              source="", root=str(self.cfg.root), cleanup=False, parts=parts)
                    if kind in PEERS:
                        if any(j.id == ticket["jid"] or (j.provider == kind and j.phase not in FINAL
                               and j.transfer == ticket["digest"]) for j in current):
                            raise Problem("相同的 P2P 资源已在队列中")
                        job.id, job.transfer = ticket["jid"], ticket["digest"]
                        job.source = seal(json.dumps([sid, ticket["url"], ticket["digest"]]))
                    else:
                        job.source = seal(files[0]["plan"])
                    jobs.append(job)
                self.store.save(*jobs)
            return dict(files=listing, provider=kind, source_name=LABELS[kind],
                        size=size, free=free, warnings=errors[:10],
                        ids=[] if preview else [j.id for j in jobs])

    async def command(self, jid, action):
        return (await self.manage([jid], action))[0]

    async def hold_queue(self, paused):
        async with self.control:
            if paused:
                await self.wait_steps()
                for job in self.store.jobs():
                    if job.phase == "seeding":
                        await self.go.detach([job])
                        job.phase = "verifying"
                        self.store.save(job)
                    if job.phase == "downloading" and not job.error:
                        await self.go.action(job.gid, "pause")
                        job.phase = "resuming"
                        self.store.save(job)
            self.store.put("queue_paused", "1" if paused else "0")
            self.queue_paused = paused
            return {"queue_paused": paused}

    async def manage(self, ids, action):
        async with self.control:
            await self.wait_steps(ids)
            jobs = self.store.jobs()
            target = set(ids)
            batch = [j for j in jobs if j.id in target]
            if not batch or len(batch) != len(ids):
                raise Problem("任务不存在或选择重复，请刷新队列")
            if action == "stop_seed" and all(j.phase == "seeding" for j in batch):
                await self.go.detach(batch)
                for j in batch:
                    j.phase = "verifying"
                self.store.save(*batch)
            elif action == "prioritize":
                if any(j.phase not in PENDING or j.error for j in batch):
                    raise Problem("只能将等待下载的任务移到队首")
                others = [j for j in jobs if j.id not in target]
                index = next((i for i, j in enumerate(others) if j.phase in PENDING and not j.error), len(others))
                self.store.reorder(others[:index] + batch + others[index:])
            elif action == "remove":
                if any(not j.error and j.phase not in FINAL | PENDING | {"paused"} for j in batch):
                    raise Problem("请先暂停正在处理的任务，再移除记录")
                await self.go.detach(batch)
                self.store.remove(batch)
                for j in batch:
                    self.relay.forget(j.id)
                    self.stats.pop(j.id, None)
                    self.playlists.pop(j.id, None)
                    self.http_watches.pop(j.id, None)
                    self.due.pop(j.id, None)
            elif action == "restore" and len(batch) == 1:
                await self.restore_saved(batch[0])
                self.store.save(*batch)
            elif action == "pause" and all(not j.error and j.phase in PENDING | {"downloading"} for j in batch):
                try:
                    for j in batch:
                        if j.phase == "downloading":
                            await self.go.action(j.gid, "pause")
                        j.phase = "paused"
                finally:
                    # Preserve successful pauses if a later Gopeed call fails.
                    self.store.save(*batch)
            elif action == "retry" and all(j.phase not in FINAL and (j.error or j.phase == "paused") for j in batch):
                if any(j.phase == "saving" and not j.transfer for j in batch):
                    raise Problem("转存结果未知，请检查云端副本后跳过并重新提交")
                self.checked = ""
                for j in batch:
                    self.relay.forget(j.id)
                    if j.phase in ("downloading", "paused"):
                        j.phase = "resuming" if j.gid else ("ready" if j.saved else "queued")
                    j.error, j.attempts = "", 0
                self.store.save(*batch)
            elif action == "skip" and all(j.phase not in FINAL and (j.error or j.phase == "paused") for j in batch):
                try:
                    for j in batch:
                        if j.gid and j.phase in {"downloading", "paused", "resuming"}:
                            t = await self.go.task(j.gid)
                            if t["status"] in {"running", "ready", "wait"}:
                                await self.go.action(j.gid, "pause")
                        j.phase = "skipped"
                        self.relay.forget(j.id)
                finally:
                    self.store.save(*batch)
            else:
                raise Problem("当前状态不允许此操作，请刷新队列")
            return [self.public_job(j) for j in batch]

    def observe_http(self, job):
        # Some servers ignore Range and Gopeed may restart the full download indefinitely.
        now = time.monotonic()
        last, peak, since, resets = self.http_watches.get(job.id, (0, 0, now, 0))
        if job.progress > peak:
            peak, since = job.progress, now
        if not job.ranges and job.progress < last:
            resets += 1
        self.http_watches[job.id] = (job.progress, peak, since, resets)
        if resets >= 3:
            self.relay.blocked[job.id] = "整文件下载已反复从头开始，请检查源站连接或更换支持续传的链接"
        elif now - since >= 180:
            self.relay.blocked[job.id] = self.relay.failures.get(job.id) or "直链下载 3 分钟没有新进度，请检查源站后重试"

    async def step(self, job):
        if job.provider not in LABELS or (job.provider != "quark" and job.owner != "source:" + job.provider):
            raise Problem("任务来源无效")
        if job.provider == "quark" and self.checked != job.owner:
            if await self.validate() != job.owner:
                raise Problem("账号与任务不匹配")
        if job.root != str(self.cfg.root):
            raise Problem("下载根目录已变更，请还原配置再继续")
        if job.provider in NATIVE and job.phase not in ("queued", "resuming"):
            await step_native(self, job)
            return
        dest = destination(self.cfg.root, job.path)
        source = json.loads(unseal(job.source))
        if job.phase == "queued":
            await self.go.call("GET", "info")
            if any(destination(self.cfg.root, p).exists() for p in job.targets()):
                raise Problem("目标文件已存在，拒绝覆盖")
            dest.parent.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(dest.parent).free < job.size:
                raise Problem("NAS 磁盘空间不足")
            if job.provider != "quark":
                job.phase = "ready"
                self.store.save(job)
                return
            if await self.quark.space() < job.size:
                raise Problem("夸克空间不足，检查回收站或剩余额度后重试")
            key = "folder:" + job.owner
            job.folder = self.store.get(key)
            if not job.folder:
                name = "PortalGun_" + secrets.token_hex(5)
                job.folder = await self.quark.folder(name)
                if not job.folder or job.folder == "0":
                    raise Problem("没有获得专用中转目录")
                self.store.put(key, job.folder)
                self.store.put("name:" + job.owner, name)
            payload = await self.quark.prepare_transfer(source, job.folder, job.size)
            job.phase = "saving"
            self.store.save(job)
            job.transfer = await self.quark.transfer(payload)
        elif job.phase == "saving":
            if not job.transfer:
                raise Problem("转存结果未知，请检查临时目录后跳过，避免重复转存")
            job.saved = await self.quark.poll(job.transfer)
            if job.saved in {"0", job.folder, source[3]}:
                raise Problem("无法确认云端副本身份，已停止任务")
            job.phase = "ready"
        elif job.phase in {"ready", "creating"}:
            if job.phase == "creating":
                job.gid = await self.go.recover(job)
            if not job.gid:
                if dest.exists():
                    raise Problem("目标已存在，拒绝重复创建")
                try:
                    async with asyncio.timeout(45):
                        job.checksum = await self.relay.prepare(job)
                except TimeoutError:
                    raise Problem("取链或首字节探测超过 45 秒，请检查网络后重试") from None
                job.phase = "creating"
                self.store.save(job)
                job.gid = await self.go.create(job, dest, self.relay.url(job.id))
                if not job.gid:
                    raise Problem("Gopeed 未返回有效任务 ID")
            job.phase = "downloading"
        elif job.phase == "resuming":
            self.http_watches.pop(job.id, None)
            task = await self.go.task(job.gid)
            if (task["meta"]["req"].get("labels") or {}).get("quark_job") != job.id:
                raise Problem("Gopeed 任务标识不一致，已阻止续传")
            job.phase = "downloading"
            self.store.save(job)
            if task["status"] in ("pause", "error"):
                await self.go.action(job.gid, "continue")
        elif job.phase == "downloading":
            task = await self.go.task(job.gid)
            if (task["meta"]["req"].get("labels") or {}).get("quark_job") != job.id:
                raise Problem("Gopeed 任务标识不一致，已阻止后续操作")
            job.progress = int((task.get("progress") or {}).get("downloaded") or 0)
            status = task["status"]
            extra = task["meta"]["opts"].get("extra") or {}
            self.stats[job.id] = {
                "connections": int(extra.get("connections") or 0),
                "speed": int((task.get("progress") or {}).get("speed") or 0),
            }
            if job.provider in PUBLIC | {"ftp"} and status in {"running", "ready", "wait"} and job.id not in self.relay.blocked:
                self.observe_http(job)
            if job.id in self.relay.blocked:
                if status in {"running", "ready", "wait"}:
                    await self.go.action(job.gid, "pause")
                raise Problem(self.relay.blocked[job.id])
            if status == "done":
                opts = task["meta"]["opts"]
                if Path(opts["path"]) / opts["name"] != dest:
                    raise Problem("Gopeed 实际保存路径发生变化，请检查是否重名")
                self.relay.forget(job.id)
                job.phase = "verifying"
            elif status in ("error", "pause"):
                if job.attempts >= 2:
                    raise Problem(self.relay.failures.get(job.id, "Gopeed 已暂停或失败，请检查后重试"))
                job.attempts += 1
                self.relay.cache.pop(job.id, None)
                await self.go.action(job.gid, "continue")
            elif status not in ("ready", "running", "wait"):
                raise Problem("无法识别 Gopeed 状态")
        elif job.phase == "verifying":
            job.verified_stamp = await asyncio.to_thread(verify, job, dest)
            if job.provider == "quark" and job.cleanup:
                if job.folder != self.store.get("folder:" + job.owner):
                    raise Problem("专用中转目录标识改变，已阻止清理")
                job.cleaned = await self.quark.recycle(job.folder, job.saved, job.size, source[3])
                if not job.cleaned:
                    raise Problem("云端副本不在原目录，已保留本地文件，请核对后跳过")
            job.progress = job.size
            job.phase = "done"
        else:
            raise Problem("无法识别任务阶段")
        self.store.save(job)

    async def tick(self, background=False):
        async with self.control:
            if self.queue_paused:
                return
            for job in scheduled(self.store.jobs(), self.inflight):
                if not background or self.due.get(job.id, 0) <= time.monotonic():
                    self.inflight[job.id] = asyncio.create_task(self.advance(job))
        if not background:
            await self.wait_steps()

    async def wait_steps(self, ids=None):
        pending = [t for jid, t in self.inflight.items() if ids is None or jid in ids]
        if pending:
            await asyncio.shield(asyncio.gather(*pending, return_exceptions=True))

    async def advance(self, job):
        try:
            await self.step(job)
        except Exception as exc:
            job.error = friendly(exc)
            self.store.save(job)
        finally:
            self.due[job.id] = time.monotonic() + (0.9 if job.phase in {"downloading", "seeding"} else 0)
            self.inflight.pop(job.id, None)

    async def run(self):
        while True:
            try:
                await self.peers.expire()
                await self.tick(background=True)
                delay = 0.2
                self.warning = ""
            except Exception as exc:
                self.warning = friendly(exc)
                delay = 5
            await asyncio.sleep(delay)
