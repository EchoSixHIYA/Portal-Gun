import argparse
import asyncio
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
    key = secrets.token_urlsafe(32)
    url = f"http://127.0.0.1:{cfg.port}/#{key}"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", cfg.port))
        server = uvicorn.Server(uvicorn.Config(application(cfg, key), access_log=False,
                                                log_level="warning", timeout_graceful_shutdown=15))
        async def announce():
            while not server.started:
                await asyncio.sleep(0.1)
            print(f"\n{APP_NAME} · 本次控制台链接（请勿分享）\n{url}\n\n按 Ctrl+C 停止服务。", flush=True)
            if not args.headless:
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
