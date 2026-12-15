![Portal Gun](./portal_gun/ui/banner.png)

# Portal Gun

**给 Windows NAS 用的多用户下载站。** 在浏览器中粘贴链接或拖入种子，选好文件和保存目录，把下载交给 NAS。离开页面后，任务继续运行。下载完成后，可以直接在浏览器里另存到当前设备。

[快速开始](#快速开始) · [操作手册](./操作手册.md) · [网盘接入情况](./开源接入调研.md) · [AGPL-3.0](./LICENSE)

## 一台 NAS，各用各的

- **个人空间**　每人独立保存网盘 Cookie、访问令牌和默认目录。不同用户下载同名文件，互不覆盖。
- **按需下载**　展开文件夹勾选内容，或一次粘贴多条链接。提交前可查看文件大小、目录结构和同名冲突。
- **独立队列**　按文件名和状态筛选，批量暂停、继续、置顶或重试。暂停自己的队列不会影响其他用户。
- **浏览器取回**　已完成文件支持另存为和单区间续传。临时链接约 15 分钟内有效，仅限生成链接的登录会话。

![Portal Gun 下载队列示例](./docs/queue.png)

## 可以下载什么

| 来源 | 使用方式 |
| --- | --- |
| 普通链接 | HTTP、HTTPS 公开文件，以及支持的 FTP、FTPS、FTPES 文件或目录 |
| 国内网盘 | 夸克、UC、阿里云盘、迅雷云盘、百度网盘分享。按来源和文件权限绑定自己的账号 |
| 其他网盘 | Dropbox、Google Drive 的公开单文件分享 |
| P2P | 磁力链接、BT 种子和电驴链接。支持勾选种子内的文件，下载时可能同时上传 |
| 视频 | 明文、非直播的 M3U8 播放列表，下载后合并分片 |

夸克分享需要登录和足够的转存空间。其他网盘适配主要通过模拟服务测试，仍需真实分享验证。百度等服务的下载权限和速度取决于平台与账号，免费账号不保证高速。请只下载和分享你有权使用的内容。

## 快速开始

准备一台 **Windows x64** NAS。首次安装需要访问 GitHub Releases 和 PyPI，安装脚本会准备独立的 Python 环境和 Gopeed。

1. 将项目放在 NAS 本机磁盘上的独立目录，双击 `setup.cmd` 安装。
2. 双击 `start.cmd`。首次打开时，使用启动窗口给出的完整链接创建管理员。妥善保管初始化链接。
3. 登录后粘贴 [arXiv 公开论文](https://arxiv.org/abs/1810.05955v2) 的链接，点击「解析链接」，勾选 PDF，再点击「下载到 NAS」。这个例子无需绑定网盘。
4. 前往「设置 → 用户管理」添加其他用户。每位用户登录后可在「下载偏好」选择默认子目录，在「网盘凭据」中绑定自己的网盘。

**从单用户版升级**　先停止旧服务，保留原项目目录和 `.state`，用原 Windows 账号启动新版。首位管理员将接管旧版凭据、下载记录和文件。不要把首次初始化链接发给其他用户。

<details>
<summary>查看个人设置页</summary>

![Portal Gun 下载偏好](./docs/settings.png)

</details>

## 访问与隐私

下载站默认只监听 NAS 本机的 [127.0.0.1:19781](http://127.0.0.1:19781/)。其他电脑可通过 [SSH 隧道访问](./操作手册.md#多用户使用)，无需把下载站或 Gopeed 暴露到公网。

账号隔离在应用层生效。请限制 NAS 上项目目录和下载目录的系统访问权限，不要共享 Windows 服务账号。网盘凭据通过 Windows DPAPI 加密，站点密码使用独立随机盐进行哈希。每位用户有独立的 Gopeed 实例，所有实例共享 NAS 的硬盘和网络资源。

## 更多资料

- [操作手册](./操作手册.md) · 网盘绑定、远程连接、目录配置和故障排查
- [接入调研](./开源接入调研.md) · 网盘支持范围与已知限制
- [开发与接口](./docs/development.md) · 本地 API、测试和实现细节

## 致谢与许可

下载由 [Gopeed](https://github.com/GopeedLab/gopeed) 驱动。网盘接入参考了 [GeZi Downloader](https://github.com/huaotem-bot/GeZi-downloader) 和 [Gopeed 夸克扩展](https://github.com/iGwkang/gopeed-extension-quark)，运行环境由 [Python Build Standalone](https://github.com/astral-sh/python-build-standalone) 提供。

Portal Gun 采用 [GNU Affero General Public License v3.0](./LICENSE)（`AGPL-3.0-only`）。第三方程序和依赖各自遵循其原有许可证。
