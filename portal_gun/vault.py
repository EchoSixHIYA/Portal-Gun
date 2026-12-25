"""Persistent authenticated encryption for non-Windows installations."""
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .state import Problem, state_path


def load_cipher() -> Fernet:
    external = os.environ.get("PORTAL_KEY_FILE")
    folder = state_path()
    path = Path(external) if external else folder / "portal.key"
    try:
        if not external and not path.exists():
            # A missing key on an existing installation needs operator recovery.
            if (folder / "users.sqlite3").exists() or (folder / "queue.sqlite3").exists():
                raise Problem("缺少原有加密密钥，请从备份恢复后再启动")
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(Fernet.generate_key())
                f.flush()
                os.fsync(f.fileno())
        return Fernet(path.read_bytes().strip())
    except (OSError, ValueError):
        raise Problem("无法读取凭据密钥，请检查密钥文件、数据卷和权限") from None


def protect(data: bytes, encrypt: bool) -> bytes:
    cipher = load_cipher()
    try:
        return cipher.encrypt(data) if encrypt else cipher.decrypt(data)
    except InvalidToken:
        raise Problem("凭据解密失败，请检查原有密钥。Windows DPAPI 数据不能直接迁移") from None
