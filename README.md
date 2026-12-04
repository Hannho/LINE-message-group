# LINE 群組訊息監聽系統（獨立版）

本資料夾為獨立抽出之 **LINE 官方帳號群組靜默監聽模組**，不依賴主專案即可單獨部署與交付使用。

## 功能特色
1. **靜默監聽群組與多人聊天室**：官方帳號加入群組後不主動洗版，靜默紀錄所有訊息。
2. **完整支援文字、圖片、檔案**：
   - **文字訊息**：自動記錄發話者顯示名稱、User ID、時間與內文。
   - **圖片與檔案**：自動從 LINE 伺服器下載保存至 `uploads/` 資料夾（具備安全副檔名白名單防護）。
3. **防重複寫入機制**：內建 Webhook 事件去重快取與 `X-Line-Signature` 簽章驗證。
4. **內建網頁檢視與 CSV / JSON 匯出**：啟動後直接開啟瀏覽器即可檢視各群組對話、關鍵字搜尋、預覽圖片、下載檔案與匯出 CSV。
5. **群組逾時未回覆 Email 提醒**：指定律師／內部人員的 LINE User ID，當其他成員發話且超過設定時間未回覆時，自動寄信至律師信箱（每輪僅提醒一次，直到律師回覆後重置）。

---

## 完整使用步驟

### 步驟 1：安裝 Python 相依套件
建議使用 Python 3.10 以上版本，於專案根目錄執行：
```bash
pip install -r requirements.txt
```

### 步驟 2：設定 `.env` 環境變數
在專案根目錄建立或編輯 `.env` 檔案，至少填入您的 LINE Messaging API 金鑰：
```env
# LINE Messaging API（必填）
LINE_CHANNEL_ACCESS_TOKEN=你的_CHANNEL_ACCESS_TOKEN
LINE_CHANNEL_SECRET=你的_CHANNEL_SECRET

# 選填：網頁後台與 API 瀏覽驗證 Token（留空代表不啟用驗證）
VIEWER_TOKEN=

# 選填：下載圖片與檔案的儲存資料夾（預設 uploads）
UPLOAD_DIR=uploads
```

> 若希望透過 `.env` 預先設定「逾時未回覆 Email 提醒」預設值，也可加入以下欄位（或於步驟 6 直接透過網頁後台設定，網頁設定會儲存至資料庫並優先於 `.env`）：
> ```env
> LAWYER_USER_IDS=Uxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
> NO_REPLY_TIMEOUT_MINUTES=30
> CHECK_INTERVAL_SECONDS=60
> LAWYER_EMAIL=lawyer@example.com
> SMTP_HOST=smtp.gmail.com
> SMTP_PORT=587
> SMTP_USER=your_account@gmail.com
> SMTP_PASSWORD=你的應用程式密碼
> SMTP_FROM=your_account@gmail.com
> SMTP_USE_SSL=false
> ```

### 步驟 3：啟動伺服器
```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```
啟動後系統會自動：
- 初始化 SQLite 資料庫 `group_messages.db` 與 `uploads/` 資料夾。
- 啟動背景排程，定時檢查是否有群組超過門檻時間未回覆。

### 步驟 4：對外公開埠號並設定 LINE Developers 後台
1. 若在本機執行，請使用 ngrok（或 Cloudflare Tunnel 等工具）將 `8000` 埠對外公開：
   ```bash
   ngrok http 8000
   ```
2. 前往 **LINE Developers Console -> Messaging API**：
   - 將 **Webhook URL** 設為：`https://你的公開網域/webhook/line`（亦相容 `/`），設定後可點擊 **Verify** 確認回傳 `200 OK`。
   - 開啟 **Use webhook**。
   - 開啟 **Allow bot to join group chats**（允許機器人加入群組與多人聊天室）。
   - 建議關閉 **Auto-reply messages** 與 **Greeting messages**，避免機器人在群組內自動發言干擾對話。

### 步驟 5：將官方帳號加入 LINE 群組
1. 在目標 LINE 群組或多人聊天室中，邀請該 LINE 官方帳號加入。
2. 加入後即可開始靜默監聽：群組成員傳送的文字、圖片與檔案皆會自動寫入資料庫與 `uploads/`。

### 步驟 6：開啟網頁後台檢視紀錄與設定逾時提醒
1. 開啟瀏覽器前往：
   - 未設定 `VIEWER_TOKEN`：`http://localhost:8000/`
   - 有設定 `VIEWER_TOKEN`：`http://localhost:8000/?token=你的VIEWER_TOKEN`
2. **檢視與搜尋對話**：
   - 左側欄可切換不同群組，右側可即時瀏覽訊息、預覽圖片、下載附加檔案。
   - 上方搜尋列可依「訊息內容」或「發話者名稱」篩選紀錄。
3. **設定律師／內部人員 LINE User ID**（兩種方式擇一）：
   - **快速加入**：先請律師在已監聽的群組發一則訊息，於網頁後台該則訊息旁直接點擊 **`+ 設為律師`** 按鈕。
   - **手動輸入**：點擊右上角 **`⚙️ 逾時寄信設定`**，填入「律師／內部人員 LINE User ID」（多位請用半形逗號 `,` 分隔）。
4. **設定 SMTP 與逾時通知**：
   - 點擊右上角 **`⚙️ 逾時寄信設定`**，設定「未回覆逾時門檻（分鐘）」、「背景檢查間隔（秒）」、「律師收件信箱」及 SMTP 帳號密碼（若使用 Gmail，請至 Google 帳戶產生「應用程式密碼」）。
   - 儲存設定後，可點擊 **`✉️ 寄送測試信`** 確認能正常寄達律師信箱。
   - 機制說明：當非律師成員發話且超過門檻時間未見律師回覆時，系統將寄出 Email 提醒；每輪僅提醒一次，直到律師在該群組回覆後才會重置計時。
5. **匯出對話紀錄**：
   - 點擊群組右上角 **`⬇ 匯出 CSV`**，即可下載含 UTF-8 BOM 的 CSV 檔案，可直接用 Excel 開啟。

---

## API 端點一覽
- **網頁檢視後台**：`GET /`
- **LINE Webhook 接收**：`POST /webhook/line`（亦相容 `POST /`）
- **取得監聽群組清單 (JSON)**：`GET /api/groups`
- **取得指定群組訊息 (JSON)**：`GET /api/groups/{group_id}/messages`
- **匯出群組對話 (CSV)**：`GET /api/groups/{group_id}/export.csv`
- **讀取已下載圖片/檔案**：`GET /files/{filename}`
- **讀取 / 更新逾時寄信設定**：`GET /api/settings`、`POST /api/settings`
- **寄送測試 Email**：`POST /api/settings/test-email`
- **健康檢查**：`GET /health`

---

## 資料夾結構
```text
LINE-message-group/
├── app/
│   ├── __init__.py
│   ├── database.py        # SQLite 資料庫連線與自動補齊欄位
│   ├── models.py          # MonitoredGroup, GroupMessageLog, AlertSettings 資料表
│   ├── group_listener.py  # 群組加入/離開/文字/圖片/檔案核心處理
│   ├── notifier.py        # 逾時未回覆檢查與 SMTP Email 寄信通知
│   └── main.py            # FastAPI Webhook、背景排程、API 與檢視後台
├── templates/
│   └── index.html         # 群組訊息檢視與逾時設定網頁
├── tests/                 # 自動化測試
├── uploads/               # 執行後自動建立，保存群組圖片與檔案
├── group_messages.db      # 執行後自動建立之 SQLite 資料庫
├── .env                   # 環境變數設定檔（需自行建立）
├── requirements.txt       # Python 套件清單
└── README.md              # 使用說明
```
