# Portal Gun · Development and API

[Portal Gun](./README.md) · [简体中文](../development.md) · **English** · [繁體中文](../zh-TW/development.md)

## Platform support

The server has passed testing on **Windows x64** and an emulated download test on Linux ARM64. The table lists Windows-specific dependencies and porting checks.

| Area | Current implementation | What to verify on a new platform |
| --- | --- | --- |
| Setup and startup | `setup.cmd` installs Python and Gopeed for Windows x64. `start.cmd` and `connect.cmd` launch the service | Verify platform packages and test new installations, upgrades, and restarts |
| Credentials and accounts | `state.py` calls Windows DPAPI under the service account | Test encrypted storage, retrieval after restart, and user separation. Back up data before migrating. Moving between operating systems may require reconnecting drives |
| Download processes | `gopeed.py` uses Windows process flags and a Job Object for outbound rate control | Test isolated processes, loopback binding, rate limits, shutdown, and reconnection |
| Files and folders | `state.py` and `native.py` check paths and staged files | Check directory boundaries, name conflicts, interrupted transfers, and file moves on the target filesystem |

## Run tests

After installation, open PowerShell on the Windows NAS and switch to the project directory.

```powershell
Set-Location -LiteralPath 'D:\Apps\Portal Gun'  # Use your own installation folder
& .\.venv\Scripts\python.exe -m pytest -q
```

The suite uses temporary directories and separate random ports. It runs the installed Gopeed binary with simulated cloud APIs, download servers, and synthetic files. It leaves production accounts and queues alone. The magnet test runs a loopback tracker and a simulated peer, with real Gopeed exchanging metadata and downloading the test file. FTP and M3U8 use controlled sources. The eD2k tests parse real link syntax and simulate scheduling and transfer.

The optional public-network test resolves [arXiv 1810.05955v2](https://arxiv.org/abs/1810.05955v2) to a PDF, downloads it with Gopeed, compares its SHA-256 against an independently obtained reference, and checks full and partial Save as responses. The test cleans up its temporary directory.

```powershell
$env:NAS_TEST_ARXIV = '1'
try { & .\.venv\Scripts\python.exe -m pytest -q -s tests/test_arxiv.py }
finally { Remove-Item Env:NAS_TEST_ARXIV }
```

To test segmentation, URL refresh, and verification across the 4 GiB boundary, leave at least 5 GiB free in the system temporary directory. This test creates and removes a 4,294,996,487-byte file.

```powershell
$env:QUARK_TEST_4G = '1'
try { & .\.venv\Scripts\python.exe -m pytest -q -s tests/test_large.py::test_large_gopeed }
finally { Remove-Item Env:QUARK_TEST_4G }
```

## Local API

On first launch, use the one-time key from the setup URL fragment to create an administrator. Each login sets an HttpOnly session cookie and returns `csrf`. Retain the cookie and send the current `csrf` as the `X-Portal-Session` header on protected API requests. Request bodies are JSON except for torrent uploads. Keep QR codes, authorization URLs, cookies, session IDs, passwords, drive credentials, and raw share links out of logs.

| Method | Path | Purpose |
| --- | --- | --- |
| GET / POST | `/api/admin/oidc` | Administrators read or update OIDC settings. Returns `has_secret` and never the secret. Leave it blank to retain it with the same issuer and client ID |
| POST | `/api/auth/oidc/start` | Signed-out browsers only. Requires a matching Origin and returns `url` with a short-lived HttpOnly cookie |
| GET | `/auth/oidc/callback` | Check browser binding, one-time state, PKCE, signature, and claims, then issue a site session and redirect home with 303 |
| GET | `/api/auth/session` | Check setup status, the current user, and the session token |
| POST | `/api/auth/setup` | Create the first administrator using `key`, `name`, and `password` during setup |
| POST | `/api/auth/login` | Sign in with `name` and `password` |
| POST | `/api/auth/logout` | End the current session |
| POST | `/api/auth/password` | Send `current` and a new `password` to renew the current session and revoke old sessions |
| POST | `/api/settings` | Save `folder`, `connections`, `cleanup`, and optional `source_connections` |
| POST | `/api/settings/folder` | Validate the relative `folder` and return its normalized form without creating a directory or changing preferences |
| GET / POST | `/api/users` | Administrators list users or create a member with `name` and `password` |
| POST | `/api/users/{name}` | Administrators set `active` or reset a member’s `password` |
| GET | `/api/status` | Get the pseudonymous Quark account ID, connection and cloud-copy status under `sources`, the download root, and jobs |
| POST | `/api/drive-login/start` | Send `kind` and an optional cloud-copy `folder`. Returns `id`, Base64 `png`, and `expires` and `interval` in seconds |
| POST | `/api/drive-login/poll` | Poll with `id` in the same session at the returned interval. States are `waiting`, `scanned`, and `bound`. Success stores the credential and invalidates the ID |
| POST | `/api/drive-login/cancel` | Cancel the attempt by `id` and preserve any previous credentials |
| POST | `/api/account` | Verify a Quark `cookie` string and available space, then encrypt and save it |
| POST | `/api/check` | Check Quark account and free space |
| POST | `/api/unbind` | Disconnect Quark when no unfinished Quark jobs remain |
| POST | `/api/accounts/{kind}` | For `uc`, `ali`, `xunlei`, or `baidu`, send a `credential` string and optional `transfer` boolean. Format is checked on save and permissions on use |
| DELETE | `/api/accounts/{kind}` | Disconnect the provider after handling its unfinished jobs |
| POST | `/api/torrent` | Upload raw torrent bytes up to 4 MiB. Use the returned `link` for preview and submission. The cache holds up to eight torrents for 15 minutes |
| POST | `/api/preview` | Get files, space, conflict warnings, and each file’s `relative` path and selection `key` |
| POST | `/api/jobs` | Submit a full share with optional `connections` and get job IDs |
| POST | `/api/jobs/selected` | Submit only the files in `selected` with optional `connections`. The server checks identity, size, and path again |
| POST | `/api/queue/{action}` | Send an `ids` array for `prioritize`, `pause`, `retry`, `skip`, `remove`, or `stop_seed`. Use `restore` on one job at a time |
| POST | `/api/queue-control` | Send the boolean `paused` to pause or resume the user’s queue. The setting survives a restart |
| GET / HEAD | `/download/{id}/{expiry}/{proof}` | Fetch a completed file using the `download` URL from status. Supports a single HTTP range |
| GET / HEAD | `/download/{id}/{expiry}/{proof}/{index}` | Fetch one selected file from a multi-file torrent using its signed URL in `downloads` |
| POST | `/api/jobs/{id}/pause` | Pause a waiting or active job |
| POST | `/api/jobs/{id}/retry` | Resume a paused job, retry an error, or recheck a file |
| POST | `/api/jobs/{id}/skip` | Skip a paused or failed job and keep its data |
| POST | `/api/jobs/{id}/restore` | Restore a skipped cloud copy before Gopeed submission after checking the account, folder, size, and path conflicts |

### Preview and submission

Use the following body for a preview or full submission. Omit `folder` to use the account’s default subfolder. An empty string selects the personal root. The `code` field is optional. A selected submission also needs `selected`, an array of up to 5000 file keys from preview. The browser expands folder selections into individual files. Resolve again after a service restart.

```json
{
  "link": "https://pan.quark.cn/s/EXAMPLE",
  "code": "",
  "folder": "Test/Batch1"
}
```

You can substitute a direct HTTP or HTTPS file URL. The preview includes `provider`, `source_name`, and `files`. The `free` field is null for sources other than Quark. A job’s `ranges` indicates whether it uses segments. `cloud_copy` indicates a recorded copy. Baidu cloud copies use a JSON-encoded `credential` string containing `cookie` and `folder_id`. The latter must be an existing, dedicated absolute path on the drive. See the [user guide](./guide.md) for other formats.

### Connections and completed files

The user profile exposes `connections` (personal limit), `max_connections` (site limit), `connection_guides` (source names, defaults, and suggested ranges), and `source_connections`. Save a complete map such as `{"quark":3000,"http":8}`. Valid keys are `quark`, `uc`, `ali`, `xunlei`, `baidu`, `http`, `dropbox`, `gdrive`, and `ftp`. Values must be integers from 1 to the site limit. Omitting the field preserves existing overrides. An empty object restores automatic values.

Each adjustable preview file includes `connection_cap` based on site limits, file size, and known range support. At submission, `connections` overrides source preferences within the personal limit. BT, eD2k, and HLS reject this field. Each new job saves `requested_connections` when queued. Status includes the calculated `connection_limit`. During transfer, `connections` reports Gopeed’s configured limit and `active` counts relay segments in flight.

A completed job’s `download` URL is relative and tied to the current session. `expires` is a timestamp about 15 minutes in the future. The URL covers only that file and expires on service restart. Keep URLs private. Removing a record preserves files. A multi-file torrent is one job with a `downloads` list of `path`, `size`, and `url` entries, each signed for a specific file index. The browser previews batch links individually and submits them in groups. Previously accepted jobs remain queued if a later group fails.

## Implementation notes

- `sources.py` identifies providers and separates their credentials. `drives.py` lists UC, Aliyun, Xunlei, and Baidu shares and rechecks each file before requesting a URL. Cloud copying is opt-in on Aliyun, Xunlei, and Baidu. Those copies remain on the drive.
- `public_http.py` checks DNS on every hop and rejects private, loopback, link-local, and other nonpublic addresses. It connects only to checked IPs, verifies TLS against the original hostname, and separates connection pools by host. Direct links receive no site credentials. Missing range support or inconsistent versions across offsets trigger a whole-file request with version and length checks.
- `quark.py` accepts share URLs on designated domains, paginates directories, obtains fresh copy credentials per file, and polls for the result. Limits are 5000 files, 2000 directories, and 64 levels. Repeated pages, empty files, or unknown sizes stop the submission.
- `p2p.py` manages metadata with Gopeed resolve IDs and submits original `selectFiles` indices. Check tracker rules for private torrents. Uploaded metadata retains the original info and validated trackers. Web seeds stay disabled. Gopeed may retain torrent, magnet, and tracker data, so protect the data directory.
- `native.py` stages BT, eD2k, and M3U8 under `.nas-incomplete/<job ID>` in the download root. It checks job identity, directory, sizes, and selections before moving files. If Gopeed cannot delete unselected pieces on Windows, completion requires both per-file progress and the [verified piece map](https://github.com/GopeedLab/gopeed/blob/v2.0.0/internal/protocol/bt/fetcher.go#L465-L549) to agree.
- `ftp.py` supports passive FTP, implicit FTPS, and explicit FTPES. Python lists directories, validates TLS, and relays file data from the same host to Gopeed. Listings require MLSD and resuming requires REST STREAM.
- `hls.py` rewrites unencrypted on-demand playlists to signed local URLs. It checks each segment’s public address. Gopeed downloads and merges the segments in order. The final size may be unknown until completion.
- [Windows Job Object network rate control](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_net_rate_control_information) limits each dedicated process’s total outbound traffic without changing global settings. Failure to apply the limit or reconnection to an existing process produces a warning.
- `state.py` handles SQLite, Windows DPAPI, and filename and path validation. Cloud-copy and download job IDs are stored separately. Cloud files are processed sequentially.
- `engine.py` allocates 1, 3, 3, and 3 slots to cloud drives, direct/FTP/media, BT, and eD2k respectively. A cloud failure holds that group. Other groups release failed slots. The scheduler skips paused jobs, preserves active transfers, and avoids preemption. After a crash it uses recorded cloud task IDs or Gopeed labels. Uncertain writes require review to prevent duplicate copies.
- `relay.py` serves single-range requests to Gopeed. Quark uses desktop-compatible headers and receives credentials only on Quark domains. Other sources have separate rules. The first-byte probe checks the response status, range, size, and available whole-file checksums. A change in CRC64 after a URL refresh causes the relay to reject that segment.
- `engine.py` reads completed files in blocks and verifies `x-oss-hash-crc64ecma` following [Aliyun OSS CRC64/XZ guidance](https://help.aliyun.com/zh/oss/user-guide/check-data-transmission-integrity-by-using-crc-64). Existing share checksums take precedence. CRC64 checks transmission integrity and cannot establish authenticity.
- The per-file site ceiling follows [GeZi Overload](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.Core/Support/SpeedTier.cs#L55-L71) at 3000. Quark defaults to Boost at 1024. See [connection settings](./guide.md#connection-settings) for defaults and ranges maintained in `state.py`. [Minimum segment sizes](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.DownloadEngine/Planning/ChunkSplitter.cs#L105-L115) constrain small files. [Gopeed](https://github.com/GopeedLab/gopeed/blob/v2.0.0/internal/protocol/http/fetcher.go#L1022-L1025) handles splitting, connection ramp-up, and resumption.
- `gopeed.py` manages the dedicated Gopeed process, API authentication, paths, filenames, segments, and task status. Automatic extraction and torrent creation are disabled. Segmented tasks receive the calculated limit in `opts.extra.connections`. Other files use one connection.
- `web.py` and `ui/` provide the console and API without external frontend dependencies.
- `users.py` and `auth.py` manage accounts, sessions, and workspaces. Each user has a separate engine, Gopeed process, queue database, and signing key.
