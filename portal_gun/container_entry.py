"""Linux container entry point. Run in isolated Python before loading the app."""
import os
import sys
import tempfile
from pathlib import Path


def configured_ids(env):
    for user, group in (("PUID", "PGID"), ("USER_ID", "GROUP_ID"), ("UID", "GID")):
        if user not in env and group not in env:
            continue
        values = (env.get(user, ""), env.get(group, ""))
        if any(not v.isascii() or not v.isdecimal() or len(v) > 10 or not 0 < int(v) < 2**32 - 1
               for v in values):
            raise SystemExit(f"请同时设置有效的非零 {user} 和 {group}（十进制数字）。")
        return tuple(map(int, values))
    return 10001, 10001


def select_user():
    # An explicit Docker --user takes priority. No app or mount access as root.
    if os.geteuid() == 0:
        uid, gid = configured_ids(os.environ)
        try:
            os.setgroups([])
            os.setgid(gid)
            os.setuid(uid)
        except (OSError, OverflowError):
            raise SystemExit(f"无法切换到 {uid}:{gid}，请将容器运行用户直接设为 {uid}:{gid}。") from None
    if os.geteuid() == 0:
        raise SystemExit("拒绝以 root 身份运行 Portal Gun。")
    print(f"Portal Gun · UID={os.geteuid()} GID={os.getegid()}", flush=True)


def check_mounts(data, downloads):
    for path in (data, downloads):
        try:
            with os.scandir(path):
                pass
            with tempfile.NamedTemporaryFile(dir=path, prefix=".portal-check-") as probe:
                probe.write(b"ok")
                probe.flush()
            if path == data:
                for name in ("local.toml", "portal.key", "users.sqlite3"):
                    file = path / name
                    if file.exists() and not os.access(file, os.R_OK | (os.W_OK if name == "users.sqlite3" else 0)):
                        raise PermissionError(name)
        except OSError as exc:
            raise SystemExit(
                f"无法访问 {path}（{exc.strerror or exc}）。请将此挂载设为读写，检查 PUID/PGID，"
                f"并允许 {os.geteuid()}:{os.getegid()} 进入目录、读写文件和访问已有配置。"
            ) from None
    if data.samefile(downloads):
        raise SystemExit("请将 /data 和 /downloads 分别挂载到不同目录，避免凭据与下载文件混放。")


if __name__ == "__main__":
    select_user()
    check_mounts(Path("/data"), Path("/downloads"))
    os.execv(sys.executable, [sys.executable, "-s", "-m", "portal_gun", "--headless", *sys.argv[1:]])
