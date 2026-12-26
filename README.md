# LINE 本機聊天紀錄

把電腦版 LINE 的訊息、圖片與異動持續保存在自己的電腦，用獨立視窗翻閱和搜尋，也可以讓 Codex 或 Claude Code 查詢。

- **只保存你選的聊天室。** 有新訊息約 10 秒內存下；對方收回或編輯後，先前存到的內容仍在。
- **圖片文字可以搜尋。** 繁體中文辨識在本機離線執行。
- **很快。** 在 44 萬則訊息的紀錄上，平常同步約 0.3 秒，視窗約 2 秒開好，AI 查詢連同步約 1 秒。
- **不連網、不改 LINE。** 對 LINE 的資料只讀不寫，不傳送訊息，也不會把紀錄上傳。

## 使用前請先了解

電腦版 LINE 的資料庫有加密，密碼只存在執行中的 LINE 記憶體裡。本工具會讀取**你自己電腦上** LINE 程序的記憶體來找到這組密碼，只在本機記憶體中使用，不寫檔也不傳送。防毒軟體可能因此提出警告。

保存下來的紀錄**沒有加密**，能登入這台電腦的人就看得到。請只用在你有權查看的帳號與聊天，並自行確認符合當地法律與 LINE 條款。

## 安裝

需要 Windows 10 或 11（64 位元），並已登入電腦版 LINE。不需要先裝 Python。

```powershell
git clone https://github.com/g32jcj86/line-messages-codex-claude-skill.git
cd line-messages-codex-claude-skill
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Setup.ps1 -Client Both
```

`-Client` 可選 `Codex`、`Claude`、`Both` 或 `None`，會註冊 MCP 並安裝查詢技能，之後要重新啟動該 AI 工具。登入過多個 LINE 帳號時，加 `-DbPath` 指定資料庫檔案。

安裝完成後，開啟資料夾裡的「LINE 本機聊天紀錄」捷徑，到「設定」選擇要保存的聊天室。沒選之前不會保存任何訊息。

## 查詢

在視窗裡可以搜尋訊息、圖片文字與檔名，也能只看圖片或只看異動。

也可以直接問 AI，例如「到 LINE 查『專案群組』以前有沒有討論過交期，包含圖片裡的文字」。AI 只能讀取你選擇保存的聊天室，沒有修改或傳送的功能。查到的片段會送進你使用的 AI 服務，敏感內容請改用本機視窗查看。

查詢額度與可讀的日期範圍在 `config\mcp-access.json`。

## 保存得到與保存不到的內容

| 內容 | 說明 |
| --- | --- |
| 訊息、收回、編輯、回應 | 保存這台電腦上的 LINE 收到過的內容。收回前沒存到的無法還原。 |
| 圖片原圖 | 電腦版 LINE 要點開圖片才會下載原圖。點開後約 10 秒會補進紀錄，沒點開的只有縮圖。在 LINE 按「下載」另存的原圖也會收進來。 |
| 從這台電腦傳出的圖片 | 在 LINE 刪掉暫存檔前先存下。 |
| 較舊的圖片 | 早期訊息使用另一種加密格式，目前無法解開。 |
| 影片 | 15 秒以內。 |
| 其他檔案 | 在「設定」選擇副檔名後，保存你在電腦版 LINE 下載過的檔案，以及從這台電腦傳出的檔案；沒選的只記檔名。 |

## 管理與移除

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Manage-Service.ps1 -Action Status
```

`Status` 可換成 `Start`、`Stop`、`SyncNow` 或 `Uninstall`。移除時先執行 `Uninstall`，再視需要執行 `codex mcp remove line-local`、`claude mcp remove --scope user line-local`，並刪除技能資料夾 `line-messages`。紀錄都在 `data` 資料夾，刪除專案前請先備份。

更新時先 `Stop`，執行 `git pull`，再執行一次 `Setup.ps1`。設定與紀錄會保留。

## 開發

```powershell
.\runtime\python\python.exe -X utf8 -m unittest discover tests
```

測試只用合成資料。`src\line_source.py` 讀取 LINE，`src\local_archive.py` 負責同步，`src\archive_assets.py` 處理圖片，`src\line_mcp_server.py` 提供 AI 查詢。

2026 年 11 月的第一版只能匯入「儲存聊天」的文字檔，保留在 Git 歷史裡。兩版的紀錄不互通。

## 聲明

這是獨立專案，與 LINE 或 LY Corporation 無關，依 [MIT 授權](LICENSE)按現狀提供。使用到的其他專案列在 [THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt)。

[LINE 通用服務條款](https://terms.line.me/line_terms?lang=zh-Hant) · [LY Corporation 隱私權政策](https://www.lycorp.co.jp/zh-TW/company/privacypolicy/)
