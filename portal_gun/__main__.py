import argparse
import asyncio
import os
import secrets
import socket
import sys
import webbrowser

import uvicorn

from . import APP_NAME
from .state import Settings
from .web import application


async def run():
    parser = argparse.ArgumentParser(description=f"{APP_NAME} · NAS 聚合下载站")
    parser.add_argument("--headless", action="store_true", help="不在 NAS 上自动打开网页")
    args = parser.parse_args()
    cfg = Settings.load()
    if os.name != "nt":
        from .vault import load_cipher
        load_cipher()
    key = secrets.token_urlsafe(32)
    app = application(cfg, key)
    setup = app.state.site.empty()
    host = "127.0.0.1" if setup else cfg.lan_ip or "127.0.0.1"
    origin = cfg.public_url or f"http://{host}:{cfg.port}"
    url = origin + "/" + (f"#{key}" if setup else "")
    with socket.socket() as sock:
        if os.name == "posix":
            # Rebind after a quick restart while old TCP connections are in TIME_WAIT.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((cfg.listen_host, cfg.port))
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, proxy_headers=False,
                                                log_level="warning", timeout_graceful_shutdown=15))
        async def announce():
            while not server.started:
                await asyncio.sleep(0.1)
            title = "首次创建管理员（请勿分享）" if setup else "登录下载站"
            if cfg.container and setup:
                # Do not leak the first administrator's one-time URL to container logs.
                target = cfg.state / "setup-url"
                target.unlink(missing_ok=True)
                with os.fdopen(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
                    out.write(url + "\n")
                print("首次启动，请从容器内读取 /data/setup-url 创建管理员。", flush=True)
            else:
                print(f"\n{APP_NAME} · {title}\n{url}\n\n按 Ctrl+C 停止服务。", flush=True)
            if not args.headless and not cfg.container:
                await asyncio.to_thread(webbrowser.open, url)

        launch = asyncio.create_task(announce())
        try:
            await server.serve(sockets=[sock])
        finally:
            launch.cancel()
        if not server.started:
            sys.exit(1)


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
