"""Gopeed-native jobs. Publish only verified, selected files out of isolated staging."""
import asyncio
import os
from pathlib import Path

from .p2p import PEERS, manifest, verified_selection
from .state import STAGING, Problem, destination

NATIVE = PEERS | {"hls"}


def stage_for(root, job):
    return destination(root, STAGING + "/" + job.id)


def stage_output(root, job, relative):
    return destination(root, STAGING + "/" + job.id + "/" + relative)


def stamp(p):
    info = p.stat()
    return f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}"


def preflight(root, job):
    """Confirm the whole selection before exposing any of the files at the destination."""
    for item in job.parts:
        temp = stage_output(root, job, item["relative"])
        dest = destination(root, item["path"])
        if dest.exists() and (temp.exists() or not item.get("stamp") or stamp(dest) != item["stamp"]):
            raise Problem("目标文件已存在或发生变动，已停止移动")
        if not item.get("stamp"):
            if not temp.is_file() or temp.stat().st_size != item["size"]:
                raise Problem("临时文件大小不符，请检查下载器结果")
            item["stamp"] = stamp(temp)


def publish(root, job):
    """Publish without overwriting another writer's file on either platform."""
    stage = stage_for(root, job)
    for item in job.parts:
        temp = stage_output(root, job, item["relative"])
        dest = destination(root, item["path"])
        if temp.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists() or stamp(temp) != item["stamp"]:
                raise Problem("目标文件已存在或临时文件有变动，已停止移动")
            if os.name == "nt":
                os.rename(temp, dest)
            else:
                # Linux rename() would silently overwrite a concurrently created file.
                os.link(temp, dest)
                temp.unlink()
        if not dest.is_file() or stamp(dest) != item["stamp"]:
            raise Problem("无法核对已下载文件，请检查目标路径")
        for parent in temp.parents:
            if not parent.is_relative_to(stage) or parent == stage:
                break
            try:
                parent.rmdir()
            except OSError:
                break
    if len(job.parts) == 1:
        job.verified_stamp = job.parts[0]["stamp"]
    # Only unselected piece fragments in this task's private staging directory
    # may remain after Gopeed's Windows sharing violation. Never traverse a tree.
    for relative in job.unselected:
        temp = stage_output(root, job, relative)
        if temp.is_file() and not temp.is_symlink():
            temp.unlink()
            for parent in temp.parents:
                if parent == stage or not parent.is_relative_to(stage):
                    break
                try:
                    parent.rmdir()
                except OSError:
                    break
    job.unselected.clear()
    try:
        stage.rmdir()
        stage.parent.rmdir()
    except OSError:
        pass


def check_meta(task, job, stage):
    opts = task["meta"]["opts"]
    if (task["meta"]["req"].get("labels") or {}).get("quark_job") != job.id or Path(opts["path"]) != stage:
        raise Problem("Gopeed 任务标识或临时目录发生变化，已停止处理")
    if job.provider == "bt" and sorted(opts.get("selectFiles") or []) != [p["index"] for p in job.parts]:
        raise Problem("Gopeed 选择的文件与队列不一致")
    if job.provider != "bt" and opts["name"] != job.parts[0]["relative"]:
        raise Problem("Gopeed 保存文件名发生变化，请检查重名")


async def create(e, job, stage):
    if job.phase == "creating":
        job.gid = await e.go.recover(job)
    if not job.gid:
        if any(destination(e.cfg.root, name).exists() for name in job.targets()):
            raise Problem("下载目标已存在，已阻止覆盖")
        if stage.exists() and (job.phase != "creating" or any(stage.iterdir())):
            raise Problem("临时目录已有内容，请先检查原任务")
        stage.mkdir(exist_ok=True, parents=True)
        job.phase = "creating"
        e.store.save(job)
        if job.provider == "hls":
            url = f"http://127.0.0.1:{e.cfg.port}/stream/{job.id}/{e.relay.signature(job.id)}/index.m3u8"
            job.gid = await e.go.call("POST", "tasks", {
                "req": {"url": url, "labels": {"quark_job": job.id}},
                "opts": {"path": str(stage), "name": job.parts[0]["relative"], "skipAutoCategorize": True}})
        else:
            job.gid = await e.peers.create(job, stage)
        if not job.gid:
            raise Problem("Gopeed 未返回任务 ID")
    job.phase = "downloading"


async def poll(e, job, stage):
    task = await e.go.task(job.gid)
    check_meta(task, job, stage)
    progress = task.get("progress") or {}
    job.progress = int(progress.get("downloaded") or 0)
    status = task["status"]
    stats = {}
    if job.provider in PEERS:
        try:
            stats = await e.go.call("GET", f"tasks/{job.gid}/stats") or {}
        except Problem:
            pass
    runtime, snapshot = stats.get("runtime") or {}, stats.get("snapshot") or {}
    e.stats[job.id] = dict(speed=progress.get("speed", 0), upload_speed=progress.get("uploadSpeed", 0),
                           uploaded=progress.get("uploaded", 0), peers=runtime.get("activePeers", 0),
                           total_peers=runtime.get("totalPeers", 0), seeders=runtime.get("connectedSeeders"),
                           ratio=snapshot.get("seedRatio", 0), seed_time=snapshot.get("seedTime", 0))
    if job.id in e.relay.blocked:
        if status in {"running", "wait", "ready"}:
            await e.go.action(job.gid, "pause")
        raise Problem(e.relay.blocked[job.id])
    if job.provider == "bt" and status == "error":
        detail = await e.go.call("GET", f"tasks/{job.gid}/status")
        if verified_selection(task, detail, stats, job.parts):
            # Partial-selection cleanup can fail with ERROR_SHARING_VIOLATION on Windows.
            # Detach only this closed torrent, preserving data. No success from length alone.
            selected = {p["index"] for p in job.parts}
            job.unselected = [r["path"] for r in manifest(task["meta"]["res"]) if r["index"] not in selected]
            job.phase = "releasing"
            return
    if status in {"error", "pause"}:
        raise Problem("Gopeed 任务中断，请检查下载源、节点和可用空间后重试")
    if status != "done":
        if status not in {"ready", "running", "wait"}:
            raise Problem("无法识别 Gopeed 状态")
        return
    if job.provider == "bt" and task.get("uploading"):
        job.phase = "seeding"
        return
    if job.provider == "hls":
        size = int(task["meta"]["res"].get("size") or job.progress)
        if size <= 0:
            raise Problem("没有合并出有效的媒体数据")
        job.size = job.parts[0]["size"] = size
    job.phase = "verifying"


async def step_native(e, job):
    stage = stage_for(e.cfg.root, job)
    if job.phase in ("ready", "creating"):
        await create(e, job, stage)
    elif job.phase in ("downloading", "seeding"):
        await poll(e, job, stage)
    elif job.phase == "releasing":
        await e.go.detach([job])
        job.phase = "verifying"
    elif job.phase == "verifying":
        # Checkpoint all stamps once. A restart can tell an already published
        # file from an unrelated one without rewriting the full manifest per file.
        await asyncio.to_thread(preflight, e.cfg.root, job)
        e.store.save(job)
        await asyncio.to_thread(publish, e.cfg.root, job)
        e.playlists.pop(job.id, None)
        e.relay.forget(job.id)
        job.progress, job.phase = job.size, "done"
    else:
        raise Problem("未知的协议任务阶段")
    e.store.save(job)
