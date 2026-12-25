# Portal Gun · User guide

[Portal Gun](./README.md) · [简体中文](../../操作手册.md) · **English** · [繁體中文](../zh-TW/guide.md)

Portal Gun runs on your NAS. It resolves links, copies files to your cloud drive when needed, refreshes download URLs, and checks the results. Gopeed writes the files to the folder you choose. Each user can connect one account per provider. For public files, skip section 2.

**Platform status**

The server has passed testing on Windows x64. The [Linux ARM64 container](#linux-arm64-container) has passed an emulated download test. The first installation and upgrade instructions cover Windows. See [OpenID Connect](#openid-connect-sign-in) for site sign-in. Chinese labels match the web interface. See [Integration notes](./integrations.md) for live and simulated test coverage.

**Try a download**

Create a site account, sign in, and paste `https://arxiv.org/abs/1810.05955v2`. Click **解析链接** (Resolve link), select the PDF, then click **下载到 NAS** (Download to NAS). When the job shows **已完成** (Completed), click **另存为** (Save as) to retrieve it. This example needs no drive account.

## First installation

1. Place the project in a dedicated folder on a local NAS disk, such as `D:\Apps\Portal Gun`. Sign in to Windows with the account that will run the service. Run `setup.cmd` and wait for installation to finish.
2. On the NAS desktop, run `start.cmd`. For remote startup from another Windows PC, copy `nas.example.json` to `nas.local.json` and save it as UTF-8. Set `computer` to the NAS computer name, `host` to its SSH address, `user` to its local username, `directory` to the absolute project path on the NAS, and `port` to the web console port. Escape path separators as `\\` in JSON. Keep passwords, cookies, and private keys out of this file.
3. Remote startup requires Windows OpenSSH. Verify the NAS host key fingerprint independently and save the key in the client’s known hosts. Run `connect.cmd` to check the host key, computer name, and login identity before starting the service on the NAS. Keep your local settings private and restrict access to the project directory.

## Upgrade an existing installation

1. Pause the queue and wait for the status to update. Press Ctrl+C in the launch window. Back up `.state` and the local configuration after the service stops.
2. Keep the project path, download folder, and Windows service account unchanged. Update the program files and run `setup.cmd` once to install new dependencies. Restart the service. Keep `.state` private and intact.
3. Existing users can sign in as usual. When upgrading from the single-user version, use the full setup link to create the first administrator. This account inherits the existing credentials, queue, and files. New members start with empty workspaces. Review the queue before resuming it.

## Linux ARM64 container

The image targets 64-bit ARM (`linux/arm64`). Under QEMU, the ARM64 Python service and Gopeed 2.0.0 downloaded and verified a 4 MiB fixture and reloaded encrypted settings. Physical ARM NAS hardware still needs testing.

Place `compose.yaml`, the image archive, and its checksum together. Run these commands from that folder.

```sh
sha256sum -c portal-gun-linux-arm64.tar.sha256
docker load -i portal-gun-linux-arm64.tar
docker compose up -d --no-build
docker compose exec portal-gun cat /data/setup-url
```

From a source checkout, use `docker compose up -d --build` instead of loading an archive, then run the last command once the service is ready. Keep the one-time URL private. Open it in full to create the local administrator. The setup file is then removed.

- Portal Gun listens on `0.0.0.0:19781` inside the container. Compose publishes to host loopback by default. For a trusted LAN, set `PORTAL_BIND` to the NAS’s private IP and `PORTAL_PUBLIC_URL` to the actual browser origin, such as `http://192.168.1.10:19781`. Put these in `.env` beside the Compose file and run `docker compose up -d` after changes. Use plain HTTP only on a trusted network.
- Persist `/data` for accounts and credentials and `/downloads` for files. Use separate writable directories and restrict access to `/data`. The container reads `/data/local.toml` with a fixed internal port and download root. Keep Gopeed ports private. Windows process upload limits do not apply on Linux. Set any egress limit on the host.
- First startup generates `/data/portal.key`. Protect and back up the whole volume including this key. Alternatively, mount a private Fernet key file before first launch and set the container’s `PORTAL_KEY_FILE` to its path. Keep this key stable and out of the image. For Windows DPAPI users, start with a new volume and reconnect drives.

### Create a container in a NAS control panel

1. When upgrading, stop the old container, keep its data and key, and recreate it from the new image. Mount two separate read-write directories, such as `PortalGun/config` at `/data` and `PortalGun/downloads` at `/downloads`.
2. Use bridge networking. Forward an available TCP port on the NAS to container port `19781`. Set `PORTAL_PUBLIC_URL` to the browser URL including the NAS port. Keep the default command and leave privileged mode off.
3. Keep the NAS-provided `PUID` and `PGID` or enter the nonzero numeric IDs of a user and group with access to both directories. The image checks `PUID/PGID`, `USER_ID/GROUP_ID`, then `UID/GID` and defaults to `10001:10001`. The launcher switches identity before accessing the mounts. An explicit non-root runtime user takes priority. With the supplied Compose file, set `PUID` and `PGID` in `.env` to select the runtime user.
4. Check the UID/GID in the startup log. On first launch, run `cat /data/setup-url` in the container terminal and open the full link to create an administrator. Existing accounts can sign in directly.
5. If you see `Permission denied`, verify that the logged user can traverse both directories, create and remove files and access existing data. The image preserves ownership and permissions. Grant access in the NAS control panel. You can leave `local.toml` absent.

## OpenID Connect sign-in

Local accounts are enabled by default. Administrators can connect one provider in **设置 → 登录方式** (Settings → Sign-in methods). This signs users in to Portal Gun. Each user still authorizes their own drives.

Portal Gun allows HTTP callbacks on a trusted LAN. Use a private IPv4 address (`10.0.0.0/8`, `172.16.0.0/12` or `192.168.0.0/16`) or a hostname that resolves exclusively to private network addresses on the server. Your provider must also accept that HTTP callback. If the provider only allows HTTP on loopback, use an HTTPS reverse proxy for the download site. The issuer and token endpoints still require HTTPS.

HTTP exposes authorization codes and session cookies to network observers. Keep the port off the public internet. You can save the issuer, client ID and client secret with **保存配置** (Save configuration) and reuse the saved secret by leaving it blank when enabling sign-in. Check the callback after changing the site address.

1. Use the exact browser origin, including the port exposed on the NAS. For a `33871 → 19781` port mapping, an example is `PORTAL_PUBLIC_URL=http://192.168.1.10:33871` with callback `http://192.168.1.10:33871/auth/oidc/callback`. Substitute your actual NAS address. Windows uses `lan_ip` and the site port by default or `public_url` in `local.toml` when set. Restart after changes and sign in at that origin. Preserve the original Host and nonstandard port at the reverse proxy and exclude callback queries from logs.
2. Enable OpenID Connect. Register the exact callback shown in the form, for example `https://downloads.example.org/auth/oidc/callback`, including any fixed query parameters. Register your own application and choose the intended audience. Enter a button label, issuer, client ID and secret. The administrator alone manages these settings. The secret is encrypted and never returned to the browser. Reenter it when changing the issuer or client ID.
3. Choose identifier only (`openid`) or basic profile (`openid profile`). The latter checks the UserInfo subject. Optionally require reauthentication. Allow creation of regular accounts on first sign-in or restrict access to existing identities. Saving applies immediately and invalidates pending requests.
4. Use a separate browser session to try the new button. New identities get isolated regular accounts keyed by `(iss, sub)`. Matching names never merge accounts. Provider account types cannot grant administrator privileges. Disable accounts in **用户管理**. Signing out ends only the local session. The local administrator keeps password access.
5. The provider must support discovery, authorization code flow, PKCE S256, `client_secret_basic`, and RS256. Both the browser and backend need working DNS and trusted certificates. For an internal CA, point `OIDC_CA_FILE` at its PEM certificate in the service environment. For a container, mount it read-only and set this variable inside the container. Keep TLS verification enabled.

## 1. Open the console

| Where you are | How to connect |
| --- | --- |
| Windows desktop on the NAS | Run `start.cmd` in the project directory. The browser opens automatically |
| Another device on the trusted LAN | Follow [LAN access](#lan-access) and open the NAS IP address and port in your browser |
| Starting the server over SSH | Run `connect.cmd` from the folder containing your configured `nas.local.json`. If SSH requests a password, enter the NAS password. Characters stay hidden. Copy the complete URL from the console |

Start the service once on the NAS. LAN clients need no scripts. When you launch with `connect.cmd`, keep its window and SSH connection open. Closing the browser tab is fine. To keep downloading after the client PC disconnects, launch on the NAS desktop and keep that Windows session active. The installer does not configure automatic startup.

The initial URL contains a one-time setup key. Copy the entire URL, including the part after `#`. The page hides the key immediately. Once the administrator exists, open `http://127.0.0.1:19781/` on the NAS or through the SSH tunnel. For direct LAN access use the NAS IP address. Sign in with your Portal Gun account. Drive accounts are managed separately.

## Multiple users

1. In **设置 → 用户管理** (Settings → Users), the administrator clicks **添加用户** (Add user). Usernames are 2–32 characters long. Use Chinese characters, letters, digits, underscores, or hyphens. Start with a letter, Chinese character, or digit. English letters are case-insensitive. Passwords must contain 12–256 characters.
2. Deliver the initial password privately. Members can change it in **设置 → 登录与安全** (Settings → Sign-in and security). Administrators can reset a member’s password or disable and re-enable an account. A reset or deactivation revokes active sessions. Submitted jobs continue in the background, so pause the queue first if necessary.
3. In **设置 → 下载偏好** (Settings → Download preferences), select a default subfolder, set connection limits, and choose whether to clean up Quark copies. Save the settings. Use **保存到** (Save to) to change the destination for one submission.
4. Connect accounts in **网盘凭据** (Drive credentials). When sharing a browser, use **退出登录** (Sign out) before switching users. Sessions last 12 hours. A service restart signs everyone out. Use separate browser profiles for simultaneous sessions on one device.

The administrator keeps the original download root. Members’ files go under `pgusers/u-<username>/`. Leave the reserved `pgusers` directory in place. Each user has a separate queue, credentials, settings, and Gopeed process. The administrator’s Gopeed port defaults to 19782. Members receive separate loopback ports. All instances share the NAS’s bandwidth, storage, and memory.

Portal Gun separates users inside the application. Anyone with filesystem access may still see the files. Restrict Windows permissions on both directories. Keep the service account, SSH credentials, and full file share private. Administrators can reset member passwords, so use this setup with a trusted household or small team.

### LAN access

1. Create the administrator on the NAS. Add `lan_ip = '192.168.1.10'` to `local.toml` in the project folder. Replace the example with the NAS’s actual private IPv4 address. A DHCP reservation helps keep it stable.
2. In Windows Firewall, allow the console’s TCP port, 19781 by default, only on the trusted private network and from the relevant client subnet. Keep the Gopeed port closed to the LAN.
3. Restart Portal Gun. From another device on the same network, visit `http://192.168.1.10:19781/` with your actual address and sign in. Changing the access address requires a new sign-in. Drive accounts, directories, and jobs are preserved.

The site listens on `0.0.0.0` and accepts the configured NAS IP, `127.0.0.1`, and `localhost` as hostnames. Use the NAS IP in the browser. Gopeed and internal download and media relays stay local to the NAS. Remove `lan_ip`, restart the service, and remove the firewall exception to restore local-only access.

HTTP sends login details and drive credentials without transport encryption. Use a trusted LAN and keep this port off the public internet. If the browser restricts clipboard access, press Ctrl+V or copy the link manually.

### SSH tunnel

The administrator starts the service once. Other computers can use their own authorized SSH tunnels without running `connect.cmd` again. Verify the host fingerprint through a trusted channel beforehand. Replace the example account and host with the ones assigned to you.

```powershell
ssh -N -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -L 127.0.0.1:19781:127.0.0.1:19781 tunnel@nas.example.org
```

Leave the window open. Visit `http://127.0.0.1:19781/` and sign in with your own site account. Restrict tunnel accounts to forwarding the console port and limit their file and shell access. Keep Gopeed private.

## 2. Sources and drive accounts

### Connect a drive from a computer

1. Open **设置 → 网盘凭据** (Settings → Drive credentials) and click **网页登录** (Web sign-in) beside the provider. Alternatively, use **网盘账号** (Drive accounts) at the top right and click **打开官网** (Open provider website). The site opens in another window or tab. The credential field stays available in Portal Gun.
2. Sign in on the official provider website or use an existing session. Portal Gun requires no extension, desktop helper, or phone app for this flow. The provider may require its own verification.
3. Back in Portal Gun, click **怎么复制？** (How do I copy this?) to identify the field. Quark, UC, and Baidu use `Cookie`. Aliyun and Xunlei use `Authorization`. Paste just the single-line value from your own session. Never paste passwords, full requests, scripts, or someone else’s credentials.
4. Click **验证并保存** (Verify and save) or **加密保存** (Encrypt and save). Quark checks the account and free space first. Other providers check the format on save and verify authorization during the download. Clear the clipboard and any accessible clipboard history afterward.

Closing the provider window does not import credentials automatically. On Windows, the NAS encrypts saved credentials using DPAPI. They remain available after closing the page, signing out, or restarting the NAS. If a session expires or is revoked, pause affected jobs and update the same account. Keep credentials, QR codes, and screenshots containing them private.

**Optional QR sign-in**

If you already use the provider’s mobile app, click **扫码登录** (QR sign-in), scan the code generated on the NAS, and confirm on your phone. The window closes automatically. Closing it manually triggers a final authorization check. **取消登录** (Cancel sign-in) abandons the attempt. Cancellation and timeouts preserve existing credentials. The five sign-in flows have been tested with simulated services. Live accounts still need verification.

| Source | Accepted links | Account requirements and limits |
| --- | --- | --- |
| HTTP and HTTPS | Public file URLs, including common redirects and signed URLs | A known file length is required. New-style arXiv abstract URLs resolve to PDFs. Generic web pages, live streams, and playlists are outside the direct-file flow |
| Quark | `pan.quark.cn/s/…`, `drive.quark.cn/s/…` | Connect an account. Each file is copied to your drive before download. The default policy moves the verified copy to the cloud recycle bin |
| UC | `drive.uc.cn/s/…`, `fast.uc.cn/s/…`, `pan.uc.cn/s/…` | Try public access first. Connect an account if the share requires it |
| Aliyun Drive | `www.alipan.com/s/…`, `www.aliyundrive.com/s/…` | Try the shared file first. Some files require an account or device verification. Copying to your own drive is optional |
| Xunlei | `pan.xunlei.com/s/…` | The original file is requested first. Connect an account if required. An optional copy can go to a designated folder |
| Baidu Netdisk | `pan.baidu.com/s/…`, `yun.baidu.com/s/…`, `pan.baidu.com/share/init?surl=…` | Guest downloads require a direct URL. Other shares require sign-in. Copying to a drive is experimental. Free-account throughput remains unverified |
| Dropbox and Google Drive | Public Dropbox `/s/` or `/scl/fi/` links and Google Drive `/file/d/` or file ID links | Public single files only. The response must contain the original file. Folders, sign-in and confirmation pages, and online document exports are unsupported |

### Aliyun Drive and Xunlei

To allow a cloud copy, create a dedicated subfolder in your drive. Enable **允许转存** (Allow cloud copies) and supply the provider’s folder ID. Aliyun web credentials also need a drive ID. QR sign-in uses the authorized account’s default drive ID. A local path cannot substitute for a folder ID.

You can paste your own access token with an optional `Bearer` prefix. If the service needs more fields, use one line of JSON. The following placeholders illustrate the format. Include only fields provided by your session.

**Aliyun Drive**

```json
{"access_token":"TOKEN","device_id":"DEVICE","signature":"SIGNATURE","drive_id":"DRIVE","folder_id":"FOLDER"}
```

**Xunlei**

```json
{"access_token":"TOKEN","device_id":"DEVICE","client_id":"CLIENT","captcha_token":"TOKEN","folder_id":"FOLDER"}
```

With cloud copies enabled, you can supply `folder_id` and Aliyun’s `drive_id` in JSON. Form fields take precedence. Aliyun copies first. Xunlei copies only if the share provides no original file URL. When the token expires, pause jobs for that source and refresh the same account. Additional device checks and challenges still apply.

### Baidu Netdisk

1. Resolve the public share first. A directory listing confirms browsing access. Portal Gun checks for a guest download URL when the job starts.
2. If sign-in is required, connect your Baidu account. The default flow reads from the share without writing to your drive. You can test your own free account.
3. To test cloud copies, create a dedicated folder such as `/NASDownloads` in Baidu. Enable **允许转存** and enter the absolute cloud path. Save your credentials. If no guest URL is available, Portal Gun copies the selected files there, verifies each copy, then asks Baidu for a download server. This setting affects subsequent requests using the account.
4. If verification, a refusal, or throttling occurs, keep the error message. Portal Gun leaves challenges to the provider and uses your own account without sending links to public resolvers. See [the Baidu findings](./integrations.md#baidu-netdisk) for limitations.

**Cloud space**

Copying is off by default for Aliyun, Xunlei, and Baidu. Copies remain in your account and use storage. Remove them yourself after verifying the downloaded files. A retry first tries to reuse an existing recorded copy. If the copy result is uncertain, check the destination before retrying to avoid duplicates.

### Quark

If you have no connected account, resolving a Quark link opens the account panel. Verification and saving resume the original request. Use **网盘账号** to check free space or refresh credentials for the same account.

The Windows service account protects credentials with DPAPI. The administrator uses `.state\queue.sqlite3`. Members use `.state\members\u-<username>\queue.sqlite3`. Site accounts and preferences are in `.state\users.sqlite3`. Passwords are stored as individually salted PBKDF2 hashes. Share IDs, source file IDs, and passcodes are encrypted. Paths, sizes, and progress remain readable, so restrict access to the whole workspace. Changing Windows accounts or operating systems may require reconnecting drives. **已保存** (Saved) indicates a local record exists.

The client attempts to refresh short-lived credentials during requests. If they expire, update the same account and click **重试** (Retry). Once all Quark jobs have finished or been skipped, **移除账号** (Remove account) clears the saved login while keeping files and history. Use Quark’s official device management to revoke sessions.

## 3. Submit a download

1. In **新建下载** (New download), paste a drive share, direct file URL, magnet, or eD2k link. Shared text must include the actual URL. For multiple links, click **批量链接** (Batch links) or paste several lines.
2. The passcode is optional. A code entered manually takes precedence over `?pwd=` in the URL or a code in the share text.
3. Click the path next to **保存到** (Save to) and enter a relative directory such as `Test/Batch1`. Omit drive letters, network paths, and `..`. An empty path uses your personal root. **恢复默认目录** restores the preferred folder. **确认位置** validates it without changing your preferences.
4. Click **解析链接** and check the source and tree in **文件列表** (Files). A single file is preselected, but you still need to confirm. Click folder names to expand or collapse them. Select a folder to include its descendants, then clear any exceptions. During a search, the header and folder checkboxes affect matching files only. Hidden selections stay selected. Check the count at the bottom or clear the search to review everything.
5. Optionally set **本次线程** (Connections for this submission), then click **下载到 NAS**. The service checks the account, shared files, and local paths again. For a name conflict, choose an empty folder or clear the conflicting file. Resolve the link again after refreshing the page, switching accounts, or restarting the service.
6. Check `Test\Batch1` under your NAS download root. The original folder structure is preserved. Wait for **已完成** before using a file. Gopeed may reserve its full size early.

### Connection settings

The thread count limits **simultaneous segment connections per file**. The queue controls how many files run at once.

- **One submission.** After selecting files, enter a whole number in **本次线程**. It applies to each selected file that supports segments. Leave it empty to use each source’s own settings in a mixed batch.
- **Saved preference.** In **设置 → 下载偏好**, enter a number in the source’s **自定义** (Custom) field. An empty field uses the gray default. **使用推荐上限** fills every row with the high end of its suggested range. **恢复自动** clears these overrides. Click **保存设置** to save either change.
- **Try 3000 on Quark.** Check that the site and personal limits are both 3000. Enter 3000 in **本次线程** for a single test or in the **夸克网盘** row to save it. If you previously chose 1024 as your personal limit, raise it first. If the site limit is still 1024, the administrator can change `connections` in `local.toml` and restart the service.

| Source | Automatic | Suggested starting range |
| --- | ---: | ---: |
| Quark | 1024 | 256–512 |
| UC | 32 | 64–256 |
| Aliyun Drive | 8 | 8–64 |
| Xunlei | 8 | 4–16 |
| Baidu Netdisk | 1 | 1–4 |
| HTTP and HTTPS | 4 | 4–16 |
| Dropbox and Google Drive | 4 | 2–8 |
| FTP | 2 | 1–4 |

Automatic values preserve earlier behavior. The suggested ranges are tuning guidance for Portal Gun. They have yet to be benchmarked on live drive accounts. References include [GeZi’s per-drive defaults](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.DownloadEngine/Planning/DownloadPolicy.cs#L135-L166), [Gopeed’s HTTP default](https://github.com/GopeedLab/gopeed/blob/v2.0.0/internal/protocol/http/fetcher_manager.go#L74-L80), [aria2’s per-server limit](https://aria2.github.io/manual/en/html/aria2c.html#cmdoption-x), and [rclone’s multi-thread settings](https://rclone.org/docs/#multi-thread-streams-int).

For a large Quark file, try [GeZi’s tiers](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.Core/Support/SpeedTier.cs#L55-L71) starting at Standard (512) and Boost (1024). If bandwidth remains available, try 2048 and then the Overload ceiling of 3000. Compare sustained speeds using the same file. Watch NAS load and network latency. Halve the count if throughput drops. On HTTP 429, stop testing and wait for the provider to recover.

One-time overrides take precedence over source preferences, followed by automatic values. The site caps personal limits. Each job saves its choice when queued. Later preference changes apply to new jobs. Small files use fewer connections. Sources without range support use one. Gopeed increases connections gradually, so active segments may stay below the maximum. BitTorrent, magnets, eD2k, and M3U8 manage concurrency separately.

### Magnets, torrents, and eD2k

- Paste a `magnet:?xt=urn:btih:…` link and click **解析链接**. The service waits up to 65 seconds for metadata from trackers or peers. You can manage other jobs meanwhile. **取消等待** stops waiting in the browser and discards late results. A request on the NAS may finish later. Retry when peers are available.
- Click **打开种子** (Open torrent) or drop a single `.torrent` file into the blue area. The maximum upload is 4 MiB. Uploaded metadata is parsed automatically and cached for up to 15 minutes. Upload it again after expiry. Embedded web seeds are disabled.
- Select files or folders and click **下载到 NAS**. All selected files from one torrent form one job. To add more files, wait until the original job ends and choose a destination without conflicting names.
- eD2k accepts `ed2k://|file|…|/` links and magnets containing the file size and eD2k hash. No external server list is added. A valid filename and size do not establish peer availability.
- P2P may expose your public IP address and upload pieces. Only transfer content you may download and share. Neither protocol requires a drive account. Speed depends on peers, connectivity, and bandwidth.
- Open job details to view peers and upload speed, plus BT seeders and share ratio. During **做种中** (Seeding), **结束做种** ends seeding and starts file verification. Pausing the entire queue also ends active seeding.

### FTP and M3U8

- For anonymous FTP, use a URL like `ftp://files.example.org/folder/file.bin`. End directory URLs with a slash. Directory listings require MLSD. Only passive mode is supported. Resuming requires REST STREAM.
- `ftps://` uses implicit TLS on port 990 by default. `ftpes://` uses explicit TLS on port 21. For authenticated access, the format is `ftpes://user:password@host/folder/`. URL-encode special characters. The input shows the entire address, so keep it out of screenshots. Plain FTP rejects credentials.
- Paste a public on-demand URL ending in `.m3u8`. Query parameters are allowed. For multiple variants, the highest-bandwidth stream is selected. Continuous TS segments are supported. fMP4 with an initialization segment produces an MP4 file. The final size may be unknown until the merge finishes.
- Live streams, encryption, DRM, separate audio tracks, discontinuities, and byte-range segments are unsupported. A playlist can have at most 10,000 media segments of up to 128 MiB each. Allow roughly twice the file size for merging.

### Batch links

Paste up to 16 lines, one URL per line, with any passcode after its URL. Click **开始解析** (Start resolving), select files by group, and submit. Link numbers are for display only. Each group is submitted independently. If some fail, the file list shows the errors and keeps only unsuccessful selections checked. Fix the issue and retry.

### Manage the queue

- In **下载队列** (Download queue), search by filename or filter by status. Click a job name for the full path, progress, errors, and a Save as link when complete.
- Act on a row or select several jobs. The header selects the current filter results. Hover over a batch action to see how many jobs qualify. **置顶** moves selected waiting jobs to the front while preserving their order.
- Pausing a single job allows others to run. **暂停队列** pauses the entire queue, including across restarts. Click **继续队列** to resume it. Manually paused jobs stay paused.
- **等待取链** means the job is waiting its turn. **正在取链** means it is obtaining a download URL or checking segment support. This stage times out after 45 seconds. Use **继续 / 重试** to resume or retry, or **跳过** to keep the data and move on. A cloud-drive error holds subsequent jobs in that group. Other groups can continue.
- Pause an active job before removing its record. **移除** (Remove) and **清空已完成** (Clear completed) remove records from both Portal Gun and its Gopeed instance. Files on the NAS and cloud copies remain. Clearing completed jobs applies across the queue. Removed jobs lose their download links and resume state.

### Save a file to your device

1. Filter by **已完成**, then click **另存为** beside the file. The browser fetches it from the NAS. To choose a destination, use the browser’s Save link as action or enable prompting for downloads. Multi-file torrents show separate save and copy buttons for each selected file.
2. Copy a temporary link with the adjacent button. It lasts about 15 minutes. Copy a new one if it expires. Portal Gun checks the file before saving. If it reports a change, check the file location and queue record. A restart, record removal, or file change can invalidate an old link.
3. Use the same console address and signed-in session. Keep the LAN connection or SSH tunnel open. After signing out, switching users, or changing passwords, obtain a new link.

### How data moves

- Each user can run up to one cloud-drive job, three direct/FTP/M3U8 jobs combined, three BT jobs, and three eD2k jobs concurrently. Missing range support or inconsistent version identifiers force a single connection. A paused transfer may then restart at the beginning.
- Quark creates a dedicated `PortalGun_<random>` folder at the drive root on first use and reuses its recorded folder after upgrades. Leave its name, location, and contents alone.
- Gopeed receives a signed local relay URL. Python obtains and refreshes the source URL, probes the first byte, and forwards range requests. Gopeed needs no manual user-agent setting or Quark cookies.
- The service checks the original size and prefers a checksum from the share. Fallbacks, in order, are SHA-256 or SHA-1 from the link API, the storage server’s whole-file CRC64, and MD5 from the link API. With no checksum, it can only check length and transferred ranges. CRC64 detects transfer errors.
- Only Quark can automatically move a verified, matching copy from the dedicated folder to the recycle bin. Portal Gun never empties the bin. If deleted items still count against quota, the next job may pause. Each file must fit in available cloud space.
- Retry and Resume reuse recorded jobs. A skipped Quark job can be restored only after the cloud copy exists and before Gopeed receives a task. Paused or skipped jobs may occupy drive space.
- BT, eD2k, and M3U8 stage files in per-job directories under `.nas-incomplete` before moving them to the destination. Keep other files out of this folder. Removing an unfinished job leaves its data. Check the job ID before cleaning up anything you no longer need.
- To stop the service, pause the queues, wait for their status to update, then press Ctrl+C in the launch window. Avoid killing Gopeed directly.

## 4. Storage and server settings

Users can change their default subfolder in **设置 → 下载偏好**. Administrators edit the site configuration to change the root, connection ceiling, or ports. Finish outstanding jobs for all users and stop the service. Edit `local.toml` as UTF-8. For a new configuration, copy `local.example.toml` first. Changing the root leaves old files in place and invalidates their previous save links.

```toml
root = 'D:\Downloads\Portal Gun'
connections = 3000
cleanup = true
port = 19781
go_port = 19782
p2p_upload_kib = 1024
seed_seconds = 1
seed_ratio = 0.0
```

- `root` must be a dedicated writable folder on a local NAS disk. A project-relative path is allowed. Drive roots and UNC paths are rejected.
- `connections` sets the site ceiling per file. Valid values are 1–3000, with a default of 3000. Consider 1024 or 512 to reduce load. Restart after changing it. Existing Gopeed tasks retain their settings. Higher concurrency adds handshakes, memory use, random writes, and router connection tracking.
- `p2p_upload_kib` limits total outbound traffic per user’s Gopeed process. The default is 1024 KiB/s. Set it to 0 for unlimited traffic. The page warns if Windows cannot apply the limit or the service reconnects to an existing process. All tasks in a process share this allowance.
- `seed_seconds` limits BT seeding to 1–604800 seconds, defaulting to 1. Set 1800 for 30 minutes. `seed_ratio` defaults to 0 for a time-only limit. A value of 1.0 stops seeding when either the time or ratio target is reached. Restart after editing.
- `cleanup = false` keeps cloud copies for new Quark jobs by default. Saved user preferences take precedence. Each job stores its cleanup policy on submission.
- For remote startup, also change `port` in `nas.local.json` when changing the console port. Leave paths and ports unchanged while jobs remain in the queue.

## 5. Verify a live account

Testing has covered real Gopeed, public arXiv files, and simulated cloud services. The newer drive integrations still need live verification. Start with a small file you may download. Check its name, size, and SHA-256, then try a passcode-protected subfolder. For Baidu, compare guest access, your own free account, and an authorized cloud copy using the same file. Record URL availability and average speed. Stop if challenged or rate-limited.

For Quark, use the following checks.

| Step | Action | Expected result |
| --- | --- | --- |
| 1 | Connect your account and preview a small share | Correct free space, filename, and byte count, with no cloud write |
| 2 | Submit a 20–100 MB file with cleanup enabled | The original file appears in the selected directory, the queue finishes, and only the matching copy is recycled |
| 3 | Submit nested folders with a passcode | File counts, relative paths, and sizes match the share |
| 4 | Pause a large file for over six minutes and resume | The same job continues and the final hash matches |
| 5 | Pause, restart the service, reopen the console, and resume | Progress is preserved and the cloud copy is reused |
| 6 | Try a share larger than free space whose individual files each fit | Files are copied, verified, and cleaned up one at a time. The job stops with a message if space is not released |

To check a file, run `Get-FileHash -LiteralPath 'path-to-file' -Algorithm SHA256` in PowerShell on the NAS and compare the result with the source. When reporting a problem, include the failed stage, message, size, and job ID. Redact sensitive data.

## 6. Troubleshooting

| Symptom | What to check |
| --- | --- |
| SSH host key warning | Stop and verify the NAS identity. Keep strict host key checks enabled |
| Port in use or page unavailable | Look for another server window, check the full URL, and keep the SSH window open when using a tunnel |
| Sign-in window missing or QR code expired | Check the NAS version, reopen **网盘账号**, and request a new code. Keep the main page open until confirmation |
| Session expired, 401, or 412 | Complete the provider’s sign-in or challenge and refresh credentials for the same account |
| HTML, verification page, or unknown size | Use a public original-file URL. A link that works only in a signed-in browser may fail |
| Nonpublic address rejected | Direct links are checked at every redirect. They cannot read the NAS or other LAN resources |
| File version changed | Resolve again and inspect the source. Parts from different versions cannot be combined |
| Direct file stalls or restarts | HTTP, Dropbox, and Google Drive jobs pause after three minutes without exceeding the previous progress or three whole-file rollbacks. Check connectivity, use a stable resumable URL, or retry later |
| HTTP 400 / 23018, size restriction | Check that the updated service is running. Verify the file and account permissions in Quark. Extra connections cannot change URL authorization |
| HTTP 429 | Automatic retries stop for that job. Wait before retrying and reduce connections for new jobs |
| HTTP 403 or provider limit | Check that the official client allows the download. Wait before retrying and keep persistent error messages |
| Cloud copy result uncertain | A disconnect may have occurred after acceptance. Check the dedicated folder before skipping and resubmitting |
| Insufficient space | Check the NAS and cloud quota separately. Each copied file needs enough room |
| Size, hash, or destination mismatch | The cloud copy is retained. Check the source, local file, and duplicate names |
| Dedicated cloud folder removed | Leave the database unchanged. Review active jobs and cloud files and record the error |

Some integrations depend on undocumented provider interfaces. Changes to those interfaces, authorization expiry, expired shares, quotas, and throttling can affect downloads. Stay within your account permissions and follow the [Quark service agreement](https://terms.alicdn.com/legal-agreement/terms/c_platform_service_agreement/20260130142844546/20260130142844546.html).
