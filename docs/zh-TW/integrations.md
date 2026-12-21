# Portal Gun · 下載來源整合調查

[Portal Gun](./README.md) · [简体中文](../../开源接入调研.md) · [English](../en/integrations.md) · **繁體中文**

調查日期為 2026-12-15。目標是在本機完成解析，只使用公開分享或自己的帳號，不依賴付費解析商、共享會員帳號或公共中繼。新增雲端硬碟均使用模擬服務驗證通訊協定和佇列，尚無真實雲端硬碟測速結果。

## 百度網盤的三種路徑

| 路徑 | 目前實作 | 可以確認的限制 |
| --- | --- | --- |
| 遊客 | 驗證提取碼，分頁讀取分享。清單中若帶有原檔案直接下載連結，直接交給本機中繼 | 列出目錄不代表可下載。暫未證實普通百度分享會向遊客返回可用直接下載連結 |
| 本人 Cookie | 使用分享識別碼、檔案 ID 和本次授權資訊請求原檔案，參考 [CloudDownloader 的百度模組](https://github.com/sclliang/CloudDownloader/blob/main/src-tauri/src/providers/baidu.rs) | 登入有效期、檔案權限、驗證碼和伺服器端配額都會影響結果。預設不轉存 |
| 本人帳號授權轉存 | 參考 [YunX](https://github.com/tidain/YunX-Desktop/blob/main/desktop/src/main/kotlin/com/yunx/app/data/network/BaiduApi.kt#L250-L370) 和 [Cloudn](https://github.com/mengangs/Cloudn/blob/main/CloudnKit/Sources/CloudnKit/Share/Baidu.swift#L75-L106)。以普通帳號請求 PCS 的 locatedownload，選取可讀取的 HTTPS 原始檔案節點 | 實驗功能，需已有的專用雲端硬碟子目錄。未沿用專案中的固定裝置身分或簽名。若服務要求額外認證，可能無法分配節點。關閉自動刪除，保留副本供續傳及人工核對 |

**速度結論**　目前沒有找到能據此承諾遊客或免費帳號穩定高速下載的可重現開源方案。請求中標明普通帳號只能說明用戶端嘗試了這個路徑，不能推斷伺服器端會分配多少頻寬。[YunX 專案](https://github.com/tidain/YunX-Desktop) 提醒存在帳號風控風險。[BaiduPCS-Go](https://github.com/qjfoidnh/BaiduPCS-Go/blob/main/README.md) 建議普通帳號將並行和同時下載數量都設為 1，增加執行緒可能引起持續限速。[FerryLink](https://github.com/Wjavan/FerryLink) 也說明直接下載連結解析受原服務限速約束。Portal Gun 預設對百度單一檔案使用 1 個連線。可在[下載偏好](./guide.md#如何設定執行緒數)中調整，建議先用預設值驗證。

拿到本人有權測試的檔案後，對同一檔案依次嘗試匿名、普通帳號、授權轉存。記錄能否瀏覽、能否取得下載網址、能否讀取第一個位元組、是否支援 Range、完整耗時與平均 MiB/s，並核對檔案雜湊。對照相同網路和同一帳號的官方用戶端下載結果。只把真實傳輸結果用於判斷速度，遇到驗證、429 或權限錯誤即停止。

## 鴿子下載原有四家

對照 [GeZi v2.4.5](https://github.com/huaotem-bot/GeZi-downloader/tree/v2.4.5) 的分享處理邏輯，以獨立的 Python 介接程式呼叫各自的服務。首次整合階段僅覆蓋下載站需要的分享瀏覽、檔案選擇、取得下載網址和續傳。

| 來源 | 方法與限制 |
| --- | --- |
| 夸克 | 沿用現有轉存、輪詢、驗證與受限回收流程。保留舊工作和原連線預算 |
| [UC](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.Providers/Uc/UcDriveClient.cs#L147-L302) | 用分享授權和檔案憑證取得直接下載連結。取得下載網址可能需要登入，具體取決於分享權限 |
| [阿里雲盤](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.Providers/Aliyun/AliyunClient.cs#L917-L991) | 分享權杖列目錄。可嘗試直接下載連結，授權後也支援複製到指定的個人雲端硬碟目錄再下載 |
| [迅雷雲盤](https://github.com/huaotem-bot/GeZi-downloader/blob/v2.4.5/src/GeZi.Providers/Xunlei/XunleiClient.cs#L534-L631) | 優先讀取分享原檔案連結，未提供時可授權轉存。遇到裝置驗證會停止，不用轉碼影片替代原檔案 |

## 其他來源

- 已接入 Dropbox 和 Google Drive 的公開單一檔案分享，轉換成原檔案下載請求。若服務返回登入頁或人工確認頁，會顯示提示。通用 HTTP(S) 支援有明確長度的公開檔案，含常規跳轉與不支援分段的完整檔案下載。
- [netdisk-fast-download](https://github.com/qaiu/netdisk-fast-download) 可作為藍奏雲、123 雲盤等後續整合的參考。該專案說明百度與迅雷的完整功能屬於專業版，本專案沒有接入其公共解析服務。
- [Cloudn](https://github.com/mengangs/Cloudn) 中還有光鴨、天翼等可供參考的整合方式。後續可優先驗證公開單一檔案能否免登入讀取，再擴充套件到目錄。此處列出的候選來源不在目前支援清單內。

## 本次 NAS 驗收

- 在 Windows x64 上使用隔離的暫存佇列、真實 Gopeed 和模擬雲端硬碟完成本機測試。另有 1 項公用網路測試。沒有向真實雲端硬碟提交測試分享或轉存請求。
- [arXiv 1810.05955v2](https://arxiv.org/abs/1810.05955v2) 經摘要頁解析、選中提交、下載到 NAS、站內另存新檔及區間回讀均通過。PDF 共 96,962 位元組，獨立下載對照的 SHA-256 為 `8504fe5193aee7434411b399e69e8bf43d33c3413c67afa99eead0de7ba1d408`。
- 額外嘗試 [arXiv 1706.03762v7](https://arxiv.org/abs/1706.03762v7) 時，第一個位元組與檔案中部請求的 ETag 不同。程式選擇單連線完整檔案下載，NAS 到來源網站的長連線多次中斷，本次未完成該樣本的完整檔案驗收。該現象不代表所有 arXiv 連結均有此問題。
