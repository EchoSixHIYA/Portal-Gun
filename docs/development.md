# Portal Gun · 开发与接口

[Portal Gun](../README.md) · **简体中文** · [English](./en/development.md) · [繁體中文](./zh-TW/development.md)

## 平台适配

服务端已在 **Windows x64** 上通过测试。Linux ARM64 容器已完成 QEMU 下载验证。下表列出 Windows 版实现和跨平台验收重点。

| 范围 | 当前实现 | 适配时要验证的行为 |
| --- | --- | --- |
| 安装与启动 | `setup.cmd` 准备 Windows x64 的 Python 和 Gopeed，`start.cmd` 和 `connect.cmd` 负责启动 | 校验目标平台的安装包，分别测试初次安装、升级和服务重启 |
| 凭据与账号 | `state.py` 调用 Windows DPAPI，密钥保护与运行服务的系统账号相关 | 加密保存、重启后读取和用户隔离。迁移前先备份数据，跨系统时可能需要重新绑定网盘 |
| 下载进程 | `gopeed.py` 使用 Windows 进程标志和 Job Object 限制出站流量 | 验证独立进程、回环监听、限速、停止及重连 |
| 文件与目录 | `state.py` 和 `native.py` 检查路径和临时文件 | 验证目标文件系统上的目录边界、重名处理、断点续传和文件移动 |

## 运行测试

在运行 Windows 的 NAS 上打开 PowerShell，切换到项目目录后运行测试。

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

## 本地接口

首次启动使用控制台链接片段中的一次性密钥创建管理员。之后每次登录会设置 HttpOnly 会话 Cookie，并在响应中返回 `csrf`。保留 Cookie，并在受保护的 API 请求头中加入 `X-Portal-Session`，值为当前会话的 `csrf`。除种子上传外，请求体均为 JSON。不要记录二维码、网盘授权请求地址、Cookie、会话标识、密码、网盘凭据或原始分享链接。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET / POST | `/api/admin/oidc` | 管理员读取或更新 OpenID Connect 设置。返回 `has_secret`，不返回密钥。保持 Issuer 与 Client ID 不变时密钥留空可沿用旧值 |
| POST | `/api/auth/oidc/start` | 仅未登录浏览器发起。要求 Origin 与站点一致，返回 `url` 并设置短期 HttpOnly Cookie |
| GET | `/auth/oidc/callback` | 验证浏览器绑定、一次性 state、PKCE、签名与声明后签发本站会话，303 跳回首页 |
| GET | `/api/auth/session` | 查看是否需要初始化、当前登录用户和会话标识 |
| POST | `/api/auth/setup` | 仅初始化时接受 `key`、`name`、`password`，创建首位管理员 |
| POST | `/api/auth/login` | 传入 `name`、`password` 登录 |
| POST | `/api/auth/logout` | 注销当前会话 |
| POST | `/api/auth/password` | 提供 `current` 和新 `password`，更新当前会话并撤销旧会话 |
| POST | `/api/settings` | 保存 `folder`、`connections`、`cleanup` 和可选 `source_connections` |
| POST | `/api/settings/folder` | 检查本次保存的相对子目录 `folder` 并返回规范化路径，不修改偏好或创建目录 |
| GET / POST | `/api/users` | 管理员查看账号或通过 `name` 和 `password` 新建用户 |
| POST | `/api/users/{name}` | 管理员通过 `active` 启停普通用户，或用 `password` 重置其密码 |
| GET | `/api/status` | 查看夸克匿名标识、sources 中各网盘的凭证及转存开关状态、下载根目录和文件队列 |
| POST | `/api/drive-login/start` | 传 `kind` 和可选的转存目录 `folder`，返回本次登录的 `id`、Base64 PNG 及秒数 `expires`、`interval` |
| POST | `/api/drive-login/poll` | 在同一会话中传 `id`，按返回间隔轮询。状态为 `waiting`、`scanned` 或 `bound`，授权成功即保存，编号随即作废 |
| POST | `/api/drive-login/cancel` | 传 `id` 取消本次扫码，不影响已绑定的凭据 |
| POST | `/api/account` | 接受字符串字段 cookie，校验夸克账号及可用空间后加密保存 |
| POST | `/api/check` | 校验夸克账号及剩余空间 |
| POST | `/api/unbind` | 没有未完成夸克任务时移除夸克登录态 |
| POST | `/api/accounts/{kind}` | uc、ali、xunlei、baidu，传字符串 credential 和可选布尔值 transfer，保存时检查格式，使用时验证权限 |
| DELETE | `/api/accounts/{kind}` | 移除该网盘的登录态，须先处理该网盘的未完成任务 |
| POST | `/api/torrent` | 请求体为原始种子字节，最大 4 MiB。返回的 link 用于预览和提交，最多缓存 8 个种子、15 分钟 |
| POST | `/api/preview` | 返回文件列表、空间、冲突提示以及每个文件的相对路径 relative 和选择标识 key |
| POST | `/api/jobs` | 提交整个分享，可选 `connections`，返回文件级任务 ID 列表 |
| POST | `/api/jobs/selected` | 只提交 `selected` 中的文件，可选 `connections`，服务会重新核对文件身份、大小和路径 |
| POST | `/api/queue/{action}` | 接收 ids 数组，支持 prioritize、pause、retry、skip、remove、stop_seed，restore 限单项 |
| POST | `/api/queue-control` | 传入布尔字段 paused，暂停或继续整个队列，重启后仍生效 |
| GET / HEAD | `/download/{id}/{expiry}/{proof}` | 使用状态接口给出的 download 地址，从 NAS 下载已完成的文件，支持单区间 Range |
| GET / HEAD | `/download/{id}/{expiry}/{proof}/{index}` | 通过 `downloads` 中的签名地址取回多文件种子中的单个已选文件 |
| POST | `/api/jobs/{id}/pause` | 暂停等待中或正在下载的文件 |
| POST | `/api/jobs/{id}/retry` | 继续暂停的任务、重试错误或重新校验 |
| POST | `/api/jobs/{id}/skip` | 跳过已暂停或出错的文件，保留现有数据 |
| POST | `/api/jobs/{id}/restore` | 恢复已跳过且尚未提交给 Gopeed 的原转存副本，需核对账号、目录、大小和路径冲突 |

### 预览与提交

预览和整批提交使用下面的请求体。省略 folder 时使用账号默认子目录，传入空字符串时使用个人根目录。code 可以省略。选择下载还需要增加 `selected` 字段，值为从预览结果中选出的文件 key 数组，最多 5000 项。目录选择在浏览器中展开为文件列表。服务重启后需重新解析。

```json
{
  "link": "https://pan.quark.cn/s/示例分享ID",
  "code": "",
  "folder": "测试/第一批"
}
```

将 `link` 改成 HTTP(S) 文件链接即可直接使用。预览返回 `provider`、`source_name`、`files` 等字段，非夸克来源的 `free` 为空。任务的 `ranges` 表示是否采用分段，`cloud_copy` 表示是否记录过转存副本。百度转存的 credential 是含 cookie 和 folder_id 的 JSON 字符串，folder_id 为已存在的专用云端绝对路径。其他格式见[操作手册](../操作手册.md)。

### 连接数与已完成文件

个人资料返回 `connections`（个人上限）、`max_connections`（站点上限）、`connection_guides`（按来源提供名称、自动值和推荐上下界）和 `source_connections`。保存偏好时，`source_connections` 接受如 `{"quark":3000,"http":8}` 的完整映射。支持 `quark`、`uc`、`ali`、`xunlei`、`baidu`、`http`、`dropbox`、`gdrive`、`ftp`，各值均须为 1 至站点上限间的整数。省略字段保留旧设置，空对象恢复各来源自动值。

预览中每个可调文件的 `connection_cap` 已考虑站点上限、文件大小和已知的分段限制。提交时可用 `connections` 临时覆盖来源偏好，必须在 1 和个人上限之间，BT、电驴和 HLS 不接受该字段。新任务保存入队时的 `requested_connections`。状态接口给出按文件条件计算的 `connection_limit`，传输中还可查看 Gopeed 设置的 `connections` 和中转活跃分段数 `active`。

已完成任务的 `download` 是可由当前登录会话使用的相对链接，`expires` 为过期时间戳，约 15 分钟后失效。链接仅能访问对应的已完成文件，服务重启后失效。请勿记录或公开下载地址。移除任务时保留文件，只清理关联任务记录。多文件种子以一个任务保存选择范围，完成后返回 `downloads` 列表，每项均有 path、size、url，签名独立绑定文件索引。批量输入由页面逐条预览和分组提交，单条失败不回滚已经加入的其他链接。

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
- 站点线程上限取 [GeZi 超载档](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.Core/Support/SpeedTier.cs#L55-L71)的 3000，夸克自动值维持输出档 1024。[各来源的默认值和建议](../操作手册.md#如何设置线程数)在 `state.py` 中维护。按 [GeZi 最小分片规则](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.DownloadEngine/Planning/ChunkSplitter.cs#L105-L115)限制小文件的连接数。实际拆分、逐步增加连接及续传由 [Gopeed](https://github.com/GopeedLab/gopeed/blob/v2.0.0/internal/protocol/http/fetcher.go#L1022-L1025)管理。
- `gopeed.py` 管理专用 Gopeed 进程、API 认证、目录、文件名、分段数及任务状态。关闭自动解压和自动种子任务。创建分段下载任务时将计算出的上限传给 `opts.extra.connections`。不支持分段的文件使用单连接。
- `web.py` 和 `ui/` 提供本地控制台与 API，无外部前端依赖。
- `users.py` 和 `auth.py` 管理登录、会话和工作目录。每个站点用户有独立的 Engine、Gopeed 进程、任务库和签名密钥。
