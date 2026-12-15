![Portal Gun](./portal_gun/ui/banner.png)

# Portal Gun

Portal Gun 是运行在 Windows x64 NAS 上的聚合下载站，由 Python 和 Gopeed 驱动。输入网盘分享、HTTP(S)、FTP(S)、磁力、电驴或 M3U8 链接，也可拖入本地种子，勾选文件或目录，下载到 NAS，再通过有时效的链接另存到当前设备。保留旧版夸克账号、配置和队列格式。

支持夸克、UC、阿里云盘、迅雷、百度及 Dropbox、Google Drive 公开单文件。普通直链无需绑定账号。新增网盘对接使用模拟接口测试，尚待真实分享验证。百度提供游客、本人 Cookie 和可选转存取链路径，免费账号的实际速度尚未验证。详见 [操作手册](./操作手册.md) 和 [开源接入调研](./开源接入调研.md)。

## 运行和开发

- 在 NAS 本机的独立目录中运行 `setup.cmd` 安装依赖，随后双击 `start.cmd`。从其他电脑启动时，配置好 `nas.local.json` 和 SSH 主机密钥，再运行 `connect.cmd`。详见[首次部署](./操作手册.md#首次部署)。
- 本机控制台默认监听 127.0.0.1 的 19781 端口。专用 Gopeed Web 使用 19782，数据保存在 `.state/gopeed`。项目没有修改其他下载器的配置。
- `.runtime` 包含已校验下载包及解压后的 CPython 3.13.18 和 Gopeed Web v2.0.0。`.venv` 由 NAS 本机解释器创建。若需恢复环境，先停止服务并在 NAS 项目目录运行 `.\setup.cmd`。安装脚本检查下载包 SHA-256 并使用 `requirements.lock` 安装固定版本依赖。
- 首次部署需要 NAS 能访问 GitHub Releases 和 PyPI。`nas.local.json`、`local.toml`、`.state/`、`.venv/`、`.runtime/` 和 `downloads/` 只保留在本机。切勿提交登录凭据、队列、下载内容或含控制台密钥的截图。

在 NAS 上打开 PowerShell，切换到项目目录后运行测试。

```powershell
Set-Location -LiteralPath 'D:\Apps\Portal Gun'  # 替换为本机安装目录
& .\.venv\Scripts\python.exe -m pytest -q
```

测试使用系统临时目录及独立随机端口。所有网盘 API、下载节点和文件内容均为模拟，Gopeed 使用已安装的程序。测试不读取正式账号和队列。磁力用例在回环地址创建临时 Tracker 和模拟节点，由真实 Gopeed 交换元数据并下载合成文件。FTP、M3U8 使用受控测试源。电驴验证实际链接解析，传输和调度使用模拟数据。

若允许访问公网，可单独运行 arXiv 验收。该用例从 [1810.05955v2 摘要](https://arxiv.org/abs/1810.05955v2) 解析到 PDF，经过 Gopeed 下载，和单独获取的固定版本 SHA-256 对照，并验证另存为的整文件及区间读取。测试结束自动清除临时目录。

```powershell
$env:NAS_TEST_ARXIV = '1'
try { & .\.venv\Scripts\python.exe -m pytest -q -s tests/test_arxiv.py }
finally { Remove-Item Env:NAS_TEST_ARXIV }
```

需要测试跨越 4 GiB 的分段、换链和校验时，确保系统临时目录至少有 5 GiB 可用空间，然后在 NAS 项目目录执行以下命令。测试会生成并移除一个 4,294,996,487 字节的文件。

```powershell
$env:QUARK_TEST_4G = '1'
try { & .\.venv\Scripts\python.exe -m pytest -q -s tests/test_large.py::test_large_gopeed }
finally { Remove-Item Env:QUARK_TEST_4G }
```

## 接口

从本次启动的控制台链接中取出井号后的随机值，在请求头中使用 `Authorization: Bearer <本次密钥>`。除种子上传外，请求体为 JSON。所有控制 API 均通过本机或 SSH 隧道使用。请勿记录授权头、Cookie、分享原文和提取码。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/status` | 查看夸克匿名标识、sources 中各网盘的凭证及转存开关状态、下载根目录和文件队列 |
| POST | `/api/account` | 接受字符串字段 cookie，校验夸克账号及可用空间后加密保存 |
| POST | `/api/check` | 校验夸克账号及剩余空间 |
| POST | `/api/unbind` | 没有未完成夸克任务时移除夸克登录态 |
| POST | `/api/accounts/{kind}` | uc、ali、xunlei、baidu，传字符串 credential 和可选布尔值 transfer，保存时检查格式，使用时验证权限 |
| DELETE | `/api/accounts/{kind}` | 移除该网盘的登录态，须先处理该网盘的未完成任务 |
| POST | `/api/torrent` | 请求体为原始种子字节，最大 4 MiB。返回的 link 用于预览和提交，最多缓存 8 个种子、15 分钟 |
| POST | `/api/preview` | 返回文件列表、空间、冲突提示以及每个文件的相对路径 relative 和选择标识 key |
| POST | `/api/jobs` | 提交整个分享，返回文件级任务 ID 列表 |
| POST | `/api/jobs/selected` | 只提交 selected 中的文件，服务会重新核对文件身份、大小和路径 |
| POST | `/api/queue/{action}` | 接收 ids 数组，支持 prioritize、pause、retry、skip、remove、stop_seed，restore 限单项 |
| POST | `/api/queue-control` | 传入布尔字段 paused，暂停或继续整个队列，重启后仍生效 |
| GET / HEAD | `/download/{id}/{expiry}/{proof}` | 使用状态接口给出的 download 地址，从 NAS 下载已完成的文件，支持单区间 Range |
| POST | `/api/jobs/{id}/pause` | 暂停等待中或正在下载的文件 |
| POST | `/api/jobs/{id}/retry` | 继续暂停的任务、重试错误或重新校验 |
| POST | `/api/jobs/{id}/skip` | 跳过已暂停或出错的文件，保留现有数据 |
| POST | `/api/jobs/{id}/restore` | 恢复已跳过且尚未提交给 Gopeed 的原转存副本，需核对账号、目录、大小和路径冲突 |

预览和整批提交使用下面的请求体。code、folder 可以省略。选择下载还需要增加 `selected` 字段，值为从预览结果中选出的文件 key 数组，最多 5000 项。目录选择在浏览器中展开为文件列表。服务重启后需重新解析。

```json
{
  "link": "https://pan.quark.cn/s/示例分享ID",
  "code": "",
  "folder": "测试/第一批"
}
```

将 `link` 改成 HTTP(S) 文件链接即可直接使用。预览返回 `provider`、`source_name`、`files` 等字段，非夸克来源的 `free` 为空。任务的 `ranges` 表示是否采用分段，`cloud_copy` 表示是否记录过转存副本。百度转存的 credential 是含 cookie 和 folder_id 的 JSON 字符串，folder_id 为已存在的专用云端绝对路径。其他格式见操作手册。

已完成任务的 `download` 是可由浏览器直接使用的相对链接，`expires` 为过期时间戳，约 15 分钟后失效。链接仅能访问对应的已完成文件，服务重启后失效。请勿记录或公开下载地址。移除任务时保留文件，只清理关联任务记录。 多文件种子以一个任务保存选择范围，完成后返回 `downloads` 列表，每项均有 path、size、url，签名独立绑定文件索引。批量输入由页面逐条预览和分组提交，单条失败不回滚已经加入的其他链接。

## 实现说明

- `sources.py` 识别来源并分隔凭证。`drives.py` 读取 UC、阿里、迅雷和百度的分享目录，取链前重新检查文件。阿里、迅雷、百度的转存开关默认关闭，开启后会保留云端副本。
- `public_http.py` 逐次解析并检查 DNS，拒绝私有、环回、链路本地等非公网地址。每一跳只连接本次检查过的 IP，按原域名验证 TLS，连接池按主机隔离。普通直链不转发登录凭证。服务器不支持 Range 或不同偏移的版本标识不一致时改用整文件请求，仍核对原版本和长度。

- `quark.py` 只接受指定域名的分享 URL，分页扫描目录，按文件获取最新转存凭证并查询转存结果。限制为每次 5000 个文件、2000 个目录和 64 层子目录。遇到重复分页、空文件或未知大小会停止整批提交。
- `p2p.py` 通过 Gopeed 的解析 ID 申请、复用和释放元数据，BT 提交原始 selectFiles 索引。私有种子请先确认站点规则。上传的种子只保留原始 info 及校验过的 Tracker，不启用自带的 Web Seed。Gopeed 仍可能保存种子、磁力和 Tracker 信息，请保护整个数据目录。
- `native.py` 让 BT、电驴和 M3U8 先写入下载根目录下的 `.nas-incomplete/<任务 ID>`。核对任务、临时目录、大小和选中项后才移入目标目录。Windows 上若 Gopeed 无法删除未选片段，只有逐文件进度与 [Gopeed 校验分片图](https://github.com/GopeedLab/gopeed/blob/v2.0.0/internal/protocol/bt/fetcher.go#L465-L549) 均完整时才接受已验证的选择。
- `ftp.py` 实现被动 FTP、隐式 FTPS 及显式 FTPES。Python 读取目录，验证 TLS，并把同主机上的文件数据转给 Gopeed。目录需要 MLSD，断点续传需要 REST STREAM。
- `hls.py` 仅将明文点播列表重写为本机签名地址，按片验证公网地址。Gopeed 负责下载并按顺序合并。未完成前文件总大小可能未知。
- 专用下载进程的出站速率由 [Windows Job Object 网络速率控制](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_net_rate_control_information) 限制，无需修改系统全局设置。限速包含专用进程的其他出站流量，设置失败或重连旧进程会提示。
- `state.py` 管理 SQLite、Windows DPAPI、文件名与路径检查。云端和下载任务 ID 独立记录。网盘任务未结束时不会转存下一项。
- `engine.py` 为网盘、直链和流媒体、BT、电驴分配 1 / 3 / 3 / 3 个处理名额。网盘仍按文件串行，其余队列遇到报错会让出名额。调度器跳过单独暂停的项，优先保持在途下载，恢复排在前面的任务不会抢占正在下载的文件。服务崩溃后用已保存的转存任务 ID 或 Gopeed 标签恢复。无法确认写入结果时交给操作者核对，防止重复转存。
- `relay.py` 给 Gopeed 提供单区间 HTTP Range 中转。夸克使用独立的桌面兼容请求头，夸克凭证只发往夸克域名。其他来源使用独立的请求规则。首字节探测检查响应状态、区间、大小及可用的整文件校验值。换链后若存储服务器给出的 CRC64 发生变化，中转会拒收该分段。
- `engine.py` 在 Gopeed 完成后分块读取文件，按[阿里云 OSS 整文件 CRC64/XZ 说明](https://help.aliyun.com/zh/oss/user-guide/check-data-transmission-integrity-by-using-crc-64)校验 `x-oss-hash-crc64ecma`。分享已有哈希时保留原校验。CRC64 不提供密码学意义的真实性保证。
- 大文件使用 [GeZi 输出档](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.Core/Support/SpeedTier.cs#L55-L71)的 1024 连接上限。[夸克标准默认值](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.DownloadEngine/Planning/DownloadPolicy.cs#L135-L166)为 512。按[原项目的最小分片规则](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.DownloadEngine/Planning/ChunkSplitter.cs#L105-L115)限制小文件的连接预算。实际拆分、逐步增加连接及续传由 [Gopeed](https://github.com/GopeedLab/gopeed/blob/v2.0.0/internal/protocol/http/fetcher.go#L1022-L1025)管理。控制台显示已建立且正在转发的分段数，可能低于上限。
- `gopeed.py` 管理专用 Gopeed 进程、API 认证、目录、文件名、分段数及任务状态。关闭自动解压和自动种子任务。上述 1024 档仅用于夸克。UC 上限 32，阿里和迅雷 8，普通直链和公开单文件 4，百度及不支持分段的来源 1。以上均受本机连接配置和实际文件大小约束。
- `web.py` 和 `ui/` 提供本地控制台与 API，无外部前端依赖。

## 参考与第三方程序

网盘接口行为参考 [GeZi v2.4.5](https://github.com/huaotem-bot/GeZi-downloader/tree/v2.4.5) 和 [Gopeed 夸克扩展](https://github.com/iGwkang/gopeed-extension-quark)。下载引擎通过 [Gopeed HTTP API](https://gopeed.com/zh/docs/dev-api) 控制。独立程序来源为 [Gopeed v2.0.0](https://github.com/GopeedLab/gopeed/releases/tag/v2.0.0) 和 [Python Build Standalone 20261211](https://github.com/astral-sh/python-build-standalone/releases/tag/20261211)。

只在本地使用。若需分享源码，请排除运行环境、私有配置、任务数据库和下载内容，并核对第三方许可。
