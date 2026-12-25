"""Container startup checks without changing the test runner's credentials."""
from types import SimpleNamespace

import pytest

from portal_gun import container_entry as entry


@pytest.mark.parametrize("env,expected", [
    ({}, (10001, 10001)),
    (dict(PUID="1010", PGID="10", USER_ID="1100", GROUP_ID="20", UID="1200", GID="30"), (1010, 10)),
    (dict(USER_ID="1100", GROUP_ID="20", UID="1200", GID="30"), (1100, 20)),
    (dict(UID="1200", GID="30"), (1200, 30)),
])
def test_nas_ids(env, expected):
    assert entry.configured_ids(env) == expected


@pytest.mark.parametrize("env", [
    dict(PUID="0", PGID="10"), dict(PUID="1010", PGID="0"),
    dict(PUID="-1", PGID="1"), dict(PUID="a", PGID="10"),
    dict(PUID="4294967295", PGID="10"), dict(PGID="10"),
    dict(PUID="1010", GID="10"),
])
def test_invalid_nas_ids(env):
    with pytest.raises(SystemExit):
        entry.configured_ids(env)


def test_switch_before_start(monkeypatch):
    calls = []
    fake = SimpleNamespace(
        getegid=lambda: 10, geteuid=lambda: 1010 if len(calls) == 3 else 0,
        environ={"PUID": "1010", "PGID": "10"},
        setgroups=lambda groups: calls.append(("groups", groups)),
        setgid=lambda gid: calls.append(("gid", gid)),
        setuid=lambda uid: calls.append(("uid", uid)),
    )
    monkeypatch.setattr(entry, "os", fake)
    entry.select_user()
    assert calls == [("groups", []), ("gid", 10), ("uid", 1010)]
    entry.select_user()
    assert len(calls) == 3  # Already running as a non-root Docker user.


def test_mounts(tmp_path):
    data, downloads = tmp_path / "config", tmp_path / "files"
    data.mkdir()
    downloads.mkdir()
    sentinel = data / "local.toml"
    sentinel.write_bytes(b"# existing")
    entry.check_mounts(data, downloads)
    assert list(data.iterdir()) == [sentinel] and not list(downloads.iterdir())
    assert sentinel.read_bytes() == b"# existing"
    with pytest.raises(SystemExit, match="不同目录"):
        entry.check_mounts(data, data)


@pytest.mark.parametrize("bad", ["data", "downloads"])
def test_permission_error_names_mount(monkeypatch, tmp_path, bad):
    data, downloads = tmp_path / "data", tmp_path / "downloads"
    data.mkdir()
    downloads.mkdir()
    def check(path):
        if path.name == bad:
            raise PermissionError(13, "denied")
        return original(path)
    original = entry.os.scandir
    fake = SimpleNamespace(scandir=check, geteuid=lambda: 1010, getegid=lambda: 10)
    monkeypatch.setattr(entry, "os", fake)
    with pytest.raises(SystemExit, match=bad + ".*1010:10"):
        entry.check_mounts(data, downloads)
