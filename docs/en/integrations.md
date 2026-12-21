# Portal Gun · Integration notes

[Portal Gun](./README.md) · [简体中文](../../开源接入调研.md) · **English** · [繁體中文](../zh-TW/integrations.md)

This review dates from 15 December 2026. The goal is to resolve shares on the NAS using public access or the user’s own account, without paid resolvers, shared memberships, or public relays. Simulated services covered the protocol and queue behavior of new providers. Live cloud-drive speeds remain unverified.

## Baidu Netdisk

| Mode | How it works | Limits |
| --- | --- | --- |
| Guest | Validate the passcode and page through the share. If the listing contains an original-file URL, pass it to the local relay | Browsing a folder does not establish download access. It remains unclear how often ordinary shares provide usable guest URLs |
| Your own session cookie | Request the original file with the share ID, file ID, and current authorization. See [CloudDownloader’s Baidu module](https://github.com/sclliang/CloudDownloader/blob/main/src-tauri/src/providers/baidu.rs) | Session validity, permissions, challenges, and server quotas apply. This is the default signed-in flow and does not copy files |
| Authorized cloud copy | Based on [YunX](https://github.com/tidain/YunX-Desktop/blob/main/desktop/src/main/kotlin/com/yunx/app/data/network/BaiduApi.kt#L250-L370) and [Cloudn](https://github.com/mengangs/Cloudn/blob/main/CloudnKit/Sources/CloudnKit/Share/Baidu.swift#L75-L106). After copying to a dedicated folder, request PCS `locatedownload` for the user’s account and select a readable HTTPS source | Experimental. The destination must already exist. Portal Gun leaves out fixed device identities and signatures from other projects. Additional authentication may prevent server assignment. Copies remain available for resuming and manual inspection |

**Speed expectations**

The reviewed open-source implementations did not demonstrate reproducible, consistently high throughput for guests or free accounts. Request parameters alone cannot predict the bandwidth the service will grant. [YunX](https://github.com/tidain/YunX-Desktop) warns about account restrictions. [BaiduPCS-Go](https://github.com/qjfoidnh/BaiduPCS-Go/blob/main/README.md) recommends one connection and one simultaneous download for free accounts because additional concurrency may lead to sustained throttling. [FerryLink](https://github.com/Wjavan/FerryLink) also notes that direct downloads remain subject to provider limits. Portal Gun defaults to one connection per Baidu file. Start there before changing [connection settings](./guide.md#connection-settings).

For a live test, use the same authorized file as a guest, with your own free account, and with a cloud copy. Record directory access, URL availability, first-byte access, range support, elapsed time, and average MiB/s. Verify the file hash. Compare with the official client on the same network and account. Judge speed by actual transfers. Stop on a verification challenge, HTTP 429, or a permission error.

## The four GeZi providers

Portal Gun uses independent Python adapters informed by the sharing flows in [GeZi v2.4.5](https://github.com/huaotem-bot/GeZi-downloader/tree/v2.4.5). The initial integration covers browsing, selecting files, obtaining URLs, and resuming transfers.

| Provider | Behavior and limits |
| --- | --- |
| Quark | Reuses the existing copy, polling, verification, and selective cleanup flow. Keeps previous jobs and the automatic connection policy |
| [UC](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.Providers/Uc/UcDriveClient.cs#L147-L302) | Requests a direct URL using share authorization and file credentials. Some shares also require sign-in |
| [Aliyun Drive](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.Providers/Aliyun/AliyunClient.cs#L917-L991) | Lists files with a share token. Can request an original URL or, if authorized, copy files to a designated personal folder before download |
| [Xunlei](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.Providers/Xunlei/XunleiClient.cs#L534-L631) | Requests the original shared file first. Can copy it if authorized when a direct URL is missing. Stops at device verification and never substitutes a transcoded video |

## Other sources

- Public single-file Dropbox and Google Drive shares are converted into requests for the original file. A sign-in or confirmation page triggers an explanation. Generic HTTP and HTTPS support public files with known lengths, ordinary redirects, and whole-file downloads without ranges.
- [netdisk-fast-download](https://github.com/qaiu/netdisk-fast-download) is a potential reference for Lanzou and 123 Cloud. The project lists full Baidu and Xunlei functionality in its professional edition. Portal Gun does not use its public resolver.
- [Cloudn](https://github.com/mengangs/Cloudn) suggests further candidates including Guangya and Tianyi. A useful first check would be anonymous access to a public single file before adding directory support. These candidates are outside the current support list.

## NAS test results

- Tests on Windows x64 used an isolated temporary queue, real Gopeed, and simulated drives. A separate public-network test covered arXiv. This review submitted no shares or copy requests to live cloud drives.
- [arXiv 1810.05955v2](https://arxiv.org/abs/1810.05955v2) passed abstract resolution, selection, download to the NAS, Save as, and partial reads. The 96,962-byte PDF matched the independently downloaded reference with SHA-256 `8504fe5193aee7434411b399e69e8bf43d33c3413c67afa99eead0de7ba1d408`.
- For [arXiv 1706.03762v7](https://arxiv.org/abs/1706.03762v7), the first-byte and midpoint probes returned different ETags. Portal Gun fell back to a single whole-file request. Repeated disconnects between the NAS and the source prevented verification of this sample. Other arXiv links may behave differently.
