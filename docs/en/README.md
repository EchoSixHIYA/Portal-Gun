![Portal Gun](../../portal_gun/ui/banner.png)

# Portal Gun

[简体中文](../../README.md) · **English** · [繁體中文](../zh-TW/README.md)

**Portal Gun is a multi-user download manager for your NAS.** Paste a link or drop a torrent into the browser, choose the files and destination, and let the NAS finish the transfer. You can close the tab and come back later to save a completed file to your device.

[Quick start](#quick-start) · [User guide](./guide.md) · [Supported services and limits](./integrations.md) · [AGPL-3.0](../../LICENSE)

## Platform support

**The server has passed testing on Windows x64.** The [Linux ARM64 container](./guide.md#linux-arm64-container) completed a download under QEMU. Physical ARM NAS testing is pending. Clients need only a browser.

Administrators can configure [OpenID Connect](./guide.md#openid-connect-sign-in) in **设置 → 登录方式** (Settings → Sign-in methods). Local sign-in stays available.

The web interface currently uses Simplified Chinese. The guide includes the on-screen labels alongside their English meanings.

## One NAS, separate workspaces

- **Connect your drive.** Open the provider’s website, sign in, and paste your own credential once. The NAS encrypts it for reuse after a restart. QR sign-in is also available.
- **Keep accounts separate.** Each user has their own credentials, download folder, preferences, and queue. Two users can download files with the same name.
- **Choose what to download.** Browse a shared folder or paste a batch of links. Check file sizes, folder structure, and name conflicts before submitting.
- **Tune connections.** Set a preference per source or override it for one submission. The page shows a suggested range and the estimated maximum for each file. See [Connection settings](./guide.md#connection-settings).
- **Manage the queue.** Filter by name or status, then pause, resume, prioritize, or retry multiple jobs. Pausing your queue leaves other users’ jobs running.
- **Save a local copy.** Completed downloads support single-range requests. Temporary links last about 15 minutes and work only in the session that created them.

![Portal Gun download queue](../queue.png)

## Download sources

| Source | What you can submit |
| --- | --- |
| Direct links | Public HTTP and HTTPS files, plus supported FTP, FTPS, and FTPES files and directories |
| Cloud drives | Quark, UC, Aliyun Drive, Xunlei, and Baidu Netdisk shares. Account requirements depend on the provider and file permissions |
| Public shares | Individual files on Dropbox and Google Drive |
| P2P | Magnet links, BitTorrent files, and eD2k links. You can select individual torrent files. Transfers may also upload data |
| Video | Unencrypted, on-demand M3U8 playlists. The downloader joins the segments on the NAS |

Quark needs a signed-in account with enough free space for a cloud copy. Tests of credential import, QR sign-in, and the newer drive integrations used simulated services. Live accounts and shares still need verification. Providers control download permissions and speed. Free accounts have no speed guarantee. Only download and share content you have permission to use.

## Quick start

**Windows upgrade**  Stop the service and rerun `setup.cmd` to install the sign-in dependencies. Restart under the original account.

The Windows x64 installer needs access to GitHub Releases and PyPI on the first run. It sets up an isolated Python environment and Gopeed.

1. Put the project in its own folder on a local disk on the NAS. Run `setup.cmd`.
2. Run `start.cmd`. On first launch, open the full link from the console to create the administrator account. Keep this link private.
3. Sign in and paste the URL of [this public arXiv paper](https://arxiv.org/abs/1810.05955v2). Click **解析链接** (Resolve link), select the PDF, then click **下载到 NAS** (Download to NAS). No cloud account is needed.
4. Add users in **设置 → 用户管理** (Settings → Users). Each user can choose a folder in **下载偏好** (Download preferences) and connect drives in **网盘凭据** (Drive credentials).

**Upgrading from a version without QR sign-in**

Stop the service and run `setup.cmd` once to install Segno for local QR generation. Restart the service and refresh the page. Existing drive connections are preserved.

**Upgrading from the single-user version**

Stop the old service. Keep the original project directory and `.state`, then start the new version under the same Windows account. The first administrator inherits the credentials, queue, and files. Keep the setup link to yourself.

<details>
<summary>View download preferences</summary>

![Portal Gun download preferences](../settings.png)

</details>

## Access and privacy

The default address is [127.0.0.1:19781](http://127.0.0.1:19781/) on the NAS. For direct access from other devices, set `lan_ip` in `local.toml` to the NAS’s private IPv4 address, restrict the firewall rule to your trusted subnet, and restart the service. See [LAN access](./guide.md#lan-access). Gopeed stays on loopback. HTTP traffic is unencrypted, so use a trusted network.

User separation applies inside Portal Gun. Restrict filesystem access to the project and download folders and keep the service account private. On Windows, Portal Gun protects drive credentials with DPAPI and stores salted password hashes. Each user has a separate Gopeed process. All users share the NAS’s storage and network.

## Documentation

- [User guide](./guide.md) covers setup, accounts, remote access, folders, and troubleshooting.
- [Integration notes](./integrations.md) describe provider behavior, test coverage, and known limits.
- [Development and API](./development.md) covers platform dependencies, tests, and the local API.

## ⚠️ Disclaimer

1. This project is intended **solely for learning and technical research**.
2. It relies on **nonpublic APIs provided by cloud storage services**. Changes on the providers’ servers may cause features to stop working.
3. Please do not use this software for **commercial purposes** or to **infringe anyone’s copyright or violate any terms of service**.
4. Users assume full responsibility for all consequences of using this software. The author accepts no liability.
5. Copyright in downloaded content remains with the respective rights holders. Please comply with all applicable laws and regulations.

## Credits and license

[Gopeed](https://github.com/GopeedLab/gopeed) handles transfers. [GeZi Downloader](https://github.com/huaotem-bot/GeZi-downloader) and the [Gopeed Quark extension](https://github.com/iGwkang/gopeed-extension-quark) informed the drive integrations. [Python Build Standalone](https://github.com/astral-sh/python-build-standalone) supplies the runtime.

Portal Gun is licensed under the [GNU Affero General Public License v3.0](../../LICENSE) (`AGPL-3.0-only`). Third-party programs and dependencies retain their own licenses.
