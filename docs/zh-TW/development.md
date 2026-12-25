# Portal Gun · 開發與介面

[Portal Gun](./README.md) · [简体中文](../development.md) · [English](../en/development.md) · **繁體中文**

## 平台支援

伺服器端目前已在 **Windows x64** 上通過測試。Linux ARM64 容器已通過 QEMU 下載測試。以下列出 Windows 版的實作與移植時需驗證的項目。

| 範圍 | 目前實作 | 移植時要驗證的行為 |
| --- | --- | --- |
| 安裝與啟動 | `setup.cmd` 準備 Windows x64 的 Python 和 Gopeed，`start.cmd` 和 `connect.cmd` 負責啟動 | 驗證目標平台的安裝套件，分別測試初次安裝、升級和服務重新啟動 |
| 憑證與帳號 | `state.py` 呼叫 Windows DPAPI，金鑰保護與執行服務的系統帳號相關 | 加密儲存、重新啟動後讀取和使用者隔離。遷移前先備份資料，跨系統時可能需要重新綁定雲端硬碟 |
| 下載行程 | `gopeed.py` 使用 Windows 行程旗標和 Job Object 限制傳出流量 | 驗證獨立行程、本機回送監聽、限速、停止及重連 |
| 檔案與目錄 | `state.py` 和 `native.py` 檢查路徑和暫存檔案 | 驗證目標檔案系統上的目錄邊界、重名處理、斷點續傳和檔案移動 |

## 執行測試

在執行 Windows 的 NAS 上開啟 PowerShell，切換到專案目錄後執行測試。

```powershell
Set-Location -LiteralPath 'D:\Apps\Portal Gun'  # 請替換為實際安裝目錄
& .\.venv\Scripts\python.exe -m pytest -q
```

測試使用系統暫存目錄及獨立隨機埠。所有雲端硬碟 API、下載節點和檔案內容均為模擬，Gopeed 使用已安裝的程式。測試不讀取正式帳號和佇列。磁力用例在本機回送位址建立暫存 Tracker 和模擬節點，由真實 Gopeed 交換中繼資料並下載合成檔案。FTP、M3U8 使用受控測試源。eD2k 驗證實際連結解析，傳輸和排程使用模擬資料。

若允許存取公用網路，可單獨執行 arXiv 驗收。該用例從 [1810.05955v2 摘要](https://arxiv.org/abs/1810.05955v2) 解析到 PDF，經過 Gopeed 下載，和單獨取得的固定版本 SHA-256 對照，並驗證另存新檔的完整檔案及區間讀取。測試結束自動清除暫存目錄。

```powershell
$env:NAS_TEST_ARXIV = '1'
try { & .\.venv\Scripts\python.exe -m pytest -q -s tests/test_arxiv.py }
finally { Remove-Item Env:NAS_TEST_ARXIV }
```

需要測試跨越 4 GiB 的分段、更新下載網址和驗證時，確保系統暫存目錄至少有 5 GiB 可用空間，然後在 NAS 專案目錄執行以下命令。測試會生成並移除一個 4,294,996,487 位元組的檔案。

```powershell
$env:QUARK_TEST_4G = '1'
try { & .\.venv\Scripts\python.exe -m pytest -q -s tests/test_large.py::test_large_gopeed }
finally { Remove-Item Env:QUARK_TEST_4G }
```

## 本機介面

首次啟動使用控制台連結片段中的一次性金鑰建立管理員。之後每次登入會設定 HttpOnly 工作階段 Cookie，並在回應中傳回 `csrf`。保留 Cookie，並在受保護的 API 要求標頭中加入 `X-Portal-Session`，值為目前工作階段的 `csrf`。除種子上傳外，請求體均為 JSON。不要記錄二維碼、雲端硬碟授權請求位址、Cookie、工作階段識別碼、密碼、雲端硬碟憑證或原始分享連結。

| 方法 | 路徑 | 用途 |
| --- | --- | --- |
| GET / POST | `/api/admin/oidc` | 管理員讀取或更新 OpenID Connect 設定。傳回 `has_secret`，不傳回密鑰。Issuer 和 Client ID 不變時可留空以沿用原有密鑰 |
| POST | `/api/auth/oidc/start` | 僅限未登入的瀏覽器發起。要求 Origin 與站台相同，傳回 `url` 並設定短期 HttpOnly Cookie |
| GET | `/auth/oidc/callback` | 驗證瀏覽器綁定、一次性 state、PKCE、簽章與宣告後建立本站工作階段，透過 303 重新導向首頁 |
| GET | `/api/auth/session` | 檢視是否需要初始化、目前登入使用者和工作階段識別碼 |
| POST | `/api/auth/setup` | 僅初始化時接受 `key`、`name`、`password`，建立首位管理員 |
| POST | `/api/auth/login` | 傳入 `name`、`password` 登入 |
| POST | `/api/auth/logout` | 登出目前工作階段 |
| POST | `/api/auth/password` | 提供 `current` 和新 `password`，更新目前工作階段並撤銷舊工作階段 |
| POST | `/api/settings` | 儲存 `folder`、`connections`、`cleanup` 和可選 `source_connections` |
| POST | `/api/settings/folder` | 檢查本次儲存的相對子目錄 `folder` 並返回規範化路徑，不修改偏好或建立目錄 |
| GET / POST | `/api/users` | 管理員檢視帳號或透過 `name` 和 `password` 新建使用者 |
| POST | `/api/users/{name}` | 管理員透過 `active` 啟停一般使用者，或用 `password` 重置其密碼 |
| GET | `/api/status` | 檢視夸克匿名識別碼、sources 中各雲端硬碟的憑證及轉存開關狀態、下載根目錄和檔案佇列 |
| POST | `/api/drive-login/start` | 傳 `kind` 和可選的轉存目錄 `folder`，返回本次登入的 `id`、Base64 PNG 及秒數 `expires`、`interval` |
| POST | `/api/drive-login/poll` | 在同一工作階段中傳 `id`，按返回間隔輪詢。狀態為 `waiting`、`scanned` 或 `bound`，授權成功即儲存，編號隨即作廢 |
| POST | `/api/drive-login/cancel` | 傳 `id` 取消本次掃碼，不影響已綁定的憑證 |
| POST | `/api/account` | 接受字串欄位 cookie，驗證夸克帳號及可用空間後加密儲存 |
| POST | `/api/check` | 驗證夸克帳號及剩餘空間 |
| POST | `/api/unbind` | 沒有未完成夸克工作時移除夸克登入態 |
| POST | `/api/accounts/{kind}` | uc、ali、xunlei、baidu，傳字串 credential 和可選布林值 transfer，儲存時檢查格式，使用時驗證權限 |
| DELETE | `/api/accounts/{kind}` | 移除該雲端硬碟的登入態，須先處理該雲端硬碟的未完成工作 |
| POST | `/api/torrent` | 請求體為原始種子位元組，最大 4 MiB。返回的 link 用於預覽和提交，最多快取 8 個種子、15 分鐘 |
| POST | `/api/preview` | 返回檔案清單、空間、衝突提示以及每個檔案的相對路徑 relative 和選擇識別碼 key |
| POST | `/api/jobs` | 提交整個分享，可選 `connections`，返回檔案級工作 ID 清單 |
| POST | `/api/jobs/selected` | 只提交 `selected` 中的檔案，可選 `connections`，服務會重新核對檔案身分、大小和路徑 |
| POST | `/api/queue/{action}` | 接收 ids 陣列，支援 prioritize、pause、retry、skip、remove、stop_seed，restore 限單項 |
| POST | `/api/queue-control` | 傳入布林欄位 paused，暫停或繼續整個佇列，重新啟動後仍生效 |
| GET / HEAD | `/download/{id}/{expiry}/{proof}` | 使用狀態介面給出的 download 位址，從 NAS 下載已完成的檔案，支援單區間 Range |
| GET / HEAD | `/download/{id}/{expiry}/{proof}/{index}` | 透過 `downloads` 中的簽名位址取回多檔案種子中的單個已選檔案 |
| POST | `/api/jobs/{id}/pause` | 暫停等待中或正在下載的檔案 |
| POST | `/api/jobs/{id}/retry` | 繼續暫停的工作、重試錯誤或重新驗證 |
| POST | `/api/jobs/{id}/skip` | 跳過已暫停或出錯的檔案，保留現有資料 |
| POST | `/api/jobs/{id}/restore` | 恢復已跳過且尚未提交給 Gopeed 的原轉存副本，需核對帳號、目錄、大小和路徑衝突 |

### 預覽與提交

預覽和整批提交使用以下請求內容。省略 folder 時使用帳號預設子目錄，傳入空字串時使用個人根目錄。code 可以省略。選擇下載還需要增加 `selected` 欄位，值為從預覽結果中選出的檔案 key 陣列，最多 5000 項。目錄選擇在瀏覽器中展開為檔案清單。服務重新啟動後需重新解析。

```json
{
  "link": "https://pan.quark.cn/s/範例分享ID",
  "code": "",
  "folder": "測試/第一批"
}
```

將 `link` 改成 HTTP(S) 檔案連結即可直接使用。預覽傳回 `provider`、`source_name`、`files` 等欄位，非夸克來源的 `free` 為空。工作的 `ranges` 表示是否採用分段，`cloud_copy` 表示是否記錄過轉存副本。百度轉存的 credential 是含 cookie 和 folder_id 的 JSON 字串，folder_id 為已存在的專用雲端絕對路徑。其他格式見[操作手冊](./guide.md)。

### 連線數與已完成檔案

個人資料傳回 `connections`（個人上限）、`max_connections`（站台上限）、`connection_guides`（按來源提供名稱、自動值和推薦上下界）和 `source_connections`。儲存偏好時，`source_connections` 接受如 `{"quark":3000,"http":8}` 的完整對映。支援 `quark`、`uc`、`ali`、`xunlei`、`baidu`、`http`、`dropbox`、`gdrive`、`ftp`，各值均須為 1 至站台上限間的整數。省略欄位保留舊設定，空物件恢復各來源自動值。

預覽中每個可調檔案的 `connection_cap` 已考慮站台上限、檔案大小和已知的分段限制。提交時可用 `connections` 暫時覆寫來源偏好，必須在 1 和個人上限之間，BT、eD2k 和 HLS 不接受該欄位。新工作儲存入隊時的 `requested_connections`。狀態介面給出按檔案條件計算的 `connection_limit`，傳輸中還可檢視 Gopeed 設定的 `connections` 和中繼活躍分段數 `active`。

已完成工作的 `download` 是可由目前登入工作階段使用的相對連結，`expires` 為過期時間戳，約 15 分鐘後失效。連結僅能存取對應的已完成檔案，服務重新啟動後失效。請勿記錄或公開下載網址。移除工作時保留檔案，只清理關聯工作記錄。多檔案種子以一個工作儲存選擇範圍，完成後傳回 `downloads` 清單，每項均有 path、size、url，簽名獨立綁定檔案索引。批次輸入由頁面逐條預覽和分組提交，其中一筆失敗不會取消已加入的其他連結。

## 實作說明

- `sources.py` 識別來源並分隔憑證。`drives.py` 讀取 UC、阿里、迅雷和百度的分享目錄，取得下載網址前重新檢查檔案。阿里、迅雷、百度的轉存開關預設關閉，開啟後會保留雲端副本。
- `public_http.py` 逐次解析並檢查 DNS，拒絕私有、本機回送、連結本機等非公開網路位址。每一跳只連線本次檢查過的 IP，按原網域名稱驗證 TLS，連線池按主機隔離。普通直接下載連結不轉送登入憑證。伺服器不支援 Range 或不同偏移的版本識別碼不一致時改用完整檔案請求，仍核對原版本和長度。
- `quark.py` 只接受指定網域名稱的分享 URL，分頁掃描目錄，按檔案取得最新轉存憑證並查詢轉存結果。限制為每次 5000 個檔案、2000 個目錄和 64 層子目錄。遇到重複分頁、空檔案或未知大小會停止整批提交。
- `p2p.py` 透過 Gopeed 的解析 ID 申請、沿用和釋放中繼資料，BT 提交原始 selectFiles 索引。私有種子請先確認站台規則。上傳的種子只保留原始 info 及驗證過的 Tracker，不啟用自帶的 Web Seed。Gopeed 仍可能儲存種子、磁力和 Tracker 資訊，請保護整個資料目錄。
- `native.py` 讓 BT、eD2k 和 M3U8 先寫入下載根目錄下的 `.nas-incomplete/<工作 ID>`。核對工作、暫存目錄、大小和選中項後才移入目標目錄。Windows 上若 Gopeed 無法刪除未選片段，只有逐檔案進度與 [Gopeed 驗證分片圖](https://github.com/GopeedLab/gopeed/blob/v2.0.0/internal/protocol/bt/fetcher.go#L465-L549) 均完整時才接受已驗證的選擇。
- `ftp.py` 支援被動 FTP、隱式 FTPS 及顯式 FTPES。Python 讀取目錄，驗證 TLS，並把同主機上的檔案資料轉給 Gopeed。目錄需要 MLSD，斷點續傳需要 REST STREAM。
- `hls.py` 僅將明文隨選影片播放清單重寫為本機簽名位址，按片驗證公用網路位址。Gopeed 負責下載並按順序合併。未完成前檔案總大小可能未知。
- 專用下載行程的傳出速率由 [Windows Job Object 網路速率控制](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_net_rate_control_information) 限制，無需修改系統全域設定。限速包含專用行程的其他傳出流量，設定失敗或重連舊行程會提示。
- `state.py` 管理 SQLite、Windows DPAPI、檔名與路徑檢查。雲端和下載工作 ID 獨立記錄。雲端硬碟工作未結束時不會轉存下一項。
- `engine.py` 為雲端硬碟、直接下載連結和串流媒體、BT、eD2k 分配 1 / 3 / 3 / 3 個處理名額。雲端硬碟仍逐一處理檔案，其餘佇列遇到顯示錯誤會讓出名額。排程器跳過單獨暫停的項，優先保持在途下載，恢復排在前面的工作不會搶佔正在下載的檔案。服務崩潰後用已儲存的轉存工作 ID 或 Gopeed 標籤恢復。無法確認寫入結果時交給操作者核對，防止重複轉存。
- `relay.py` 給 Gopeed 提供單區間 HTTP Range 中繼。夸克使用獨立的桌面相容要求標頭，夸克憑證只發往夸克網域名稱。其他來源使用獨立的請求規則。第一個位元組探測檢查回應狀態、區間、大小及可用的完整檔案驗證值。更新下載網址後若儲存伺服器給出的 CRC64 發生變化，中繼會拒收該分段。
- `engine.py` 在 Gopeed 完成後分塊讀取檔案，按[阿里雲 OSS 完整檔案 CRC64/XZ 說明](https://help.aliyun.com/zh/oss/user-guide/check-data-transmission-integrity-by-using-crc-64)驗證 `x-oss-hash-crc64ecma`。分享已有雜湊時保留原驗證。CRC64 不提供密碼學意義的真實性保證。
- 站台執行緒上限取 [GeZi 超載檔](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.Core/Support/SpeedTier.cs#L55-L71)的 3000，夸克自動值維持輸出檔 1024。[各來源的預設值和建議](./guide.md#如何設定執行緒數)在 `state.py` 中維護。按 [GeZi 最小分片規則](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.DownloadEngine/Planning/ChunkSplitter.cs#L105-L115)限制小檔案的連線數。實際拆分、逐步增加連線及續傳由 [Gopeed](https://github.com/GopeedLab/gopeed/blob/v2.0.0/internal/protocol/http/fetcher.go#L1022-L1025)管理。
- `gopeed.py` 管理專用 Gopeed 行程、API 認證、目錄、檔名、分段數及工作狀態。關閉自動解壓和自動種子工作。建立分段下載工作時將計算出的上限傳給 `opts.extra.connections`。不支援分段的檔案使用單連線。
- `web.py` 和 `ui/` 提供本機控制台與 API，無外部前端依賴。
- `users.py` 和 `auth.py` 管理登入、工作階段和工作目錄。每個站台使用者有獨立的 Engine、Gopeed 行程、工作庫和簽名金鑰。
