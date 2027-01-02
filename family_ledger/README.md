# 家庭記帳登錄作業平台 (第一階段：地端網頁)

在自己電腦上開啟的記帳網頁，資料存在本機 (試用) 或 Google Sheet (正式) 。需要 Python 3.10 以上。

- [安裝與啟動](#安裝與啟動)
- [連接 Google Sheet](#連接-google-sheet)
- [用手機連線 (ngrok)](#用手機連線-ngrok)
- [使用者權限](#使用者權限)
- [記帳規則](#記帳規則)
- [語音輸入](#語音輸入)
- [操作畫面](#操作畫面)
- [開發與測試](#開發與測試)

## 安裝與啟動

以下以 Windows 為例。

```mermaid
flowchart LR
    A[安裝 Python] --> B[下載程式] --> C[安裝套件] --> D[建立 .env] --> E[設定密碼] --> F[啟動]
```

1. 安裝 [Python](https://www.python.org/downloads/)，安裝畫面勾選「Add python.exe to PATH」。
2. 下載程式：`git clone https://github.com/RogerRJSiao/handle_ledger.git`，或在 [GitHub 頁面](https://github.com/RogerRJSiao/handle_ledger)按「Code」→「Download ZIP」。打不開請向管理者要權限。
3. 開啟命令提示字元，安裝套件並建立設定檔 (路徑換成實際位置) ：

   ```bat
   cd /d C:\handle_ledger\family_ledger
   python -m pip install -r requirements.txt
   copy .env.example .env
   ```

4. 設定密碼 (至少 8 碼) ，會得到一行 `scrypt$` 開頭的字串：

   ```bat
   python manage.py hashpw
   ```

5. 把字串填進[權限表](#使用者權限)的 `pwd` 欄：
   - **本機試用：** 先執行 `python manage.py check-users` 建立 `data/local_users.csv`，在裡面新增一列。
   - **連 Google Sheet：** 把字串交給管理者 (不要傳密碼本身) ，並完成[連接 Google Sheet](#連接-google-sheet)。
6. 執行 `python manage.py check-users` 確認帳號可登入。
7. 按兩下 `start_ledger.bat`，開啟 http://localhost:8765 。使用期間不要關閉黑色視窗。

**更新程式：** 先關閉程式。用 Git 的人執行 `git pull`；下載 ZIP 的人解壓到新資料夾，再把舊的 `.env` 和 `data` 複製過去。最後重新安裝套件。

## 連接 Google Sheet

需要兩份試算表：

| 試算表 | `.env` 設定 | 各使用者服務帳號的權限 |
|---|---|---|
| 使用者權限表 | `SHEET_ID_USERS_CONFIG` | 檢視者 |
| 記帳資料 | `SHEET_ID_LEDGER_RAW` | 編輯者 |

> ⚠️ **注意事項**
>
> - 拿到服務帳號金鑰的人，不經網頁就能讀取權限表 (含密碼雜湊) 和讀寫全部帳務。只適用於本來就能看、能改全部帳別的使用者。
> - 記帳試算表只能共用給服務帳號和可以看全部帳別的人，查詢範圍只在網頁上有效。
> - 多台電腦**不要同時登打**，否則重複比對可能擋不住。

### 🧑 每位使用者 (含管理者)

📷 附截圖的申請步驟：[Google 服務帳戶申請步驟](../README_tech.md)

1. 在 Google Cloud 建立專案，啟用 Google Sheets API。
2. 建立服務帳號並下載金鑰 (JSON) ，放在**專案資料夾以外**，例如 `C:\family_ledger_key\service_account.json`。金鑰不要交給任何人。
3. 把下列資料交給管理者：
   - 1️⃣ 想使用的登入帳號 (`id`)
   - 2️⃣ `hashpw` 產生的 `scrypt$` 開頭字串 (不是密碼本身)
   - 3️⃣ 服務帳號的 **email** (不是金鑰檔)
4. 在 `.env` 設定 `BACKEND=google`、兩份試算表的 ID (網址中 `/d/` 和 `/edit` 之間的字串) ，以及 `GOOGLE_APPLICATION_CREDENTIALS` (金鑰檔完整路徑) 。

### 🧑‍💼 管理者

- **第一次建置：** 執行 `python manage.py init-sheet`，建立「申報資料」「店名字典」「異動紀錄」三個分頁 (已有內容的分頁不會更動) 。「結算資料」「中分類」由人工維護，程式暫時不會讀寫。
- **新增使用者：** 依上表共用兩份試算表；在三個分頁的保護範圍加入其 email (只允許擁有者和服務帳號編輯) ；把 email 和 `pwd` 字串填入權限表。
- **停用使用者或金鑰外流：** 移除該 email 的共用和保護範圍權限；停用時另外修改 `status`。金鑰外流者重新申請。

## 用手機連線 (ngrok)

ngrok 給這台電腦一個 https 網址，手機從外面也能連進來。電腦要開著，程式和 ngrok 都要執行。

> ⚠️ **網址是公開的**，知道的人都能開啟登入頁，只靠密碼保護。每個帳號都要用不容易猜的長密碼 (建議 12 碼以上) ，不用時關閉 ngrok。

**第一次設定**

1. 到 [ngrok](https://ngrok.com/) 註冊免費帳號，並[安裝 ngrok](https://ngrok.com/download/windows)：`winget install ngrok -s msstore`
2. 在 ngrok 後台複製 authtoken，執行 `ngrok config add-authtoken <你的 authtoken>`。authtoken 等同密碼，不要放進 `.env`、專案資料夾或傳給別人。
3. 在 ngrok 後台查看自己的固定網址 (dev domain) ，填入 `.env`，例如 `PUBLIC_HOST=example.ngrok-free.dev`。

**每次使用**

1. 按兩下 `start_ledger.bat`。
2. 另開一個命令提示字元，執行 `ngrok http 127.0.0.1:8765`。
3. 手機開啟 `https://` 加上自己的網址。第一次會看到 ngrok 的提醒頁，確認網址正確後按「Visit Site」。
4. 用完後，在 ngrok 視窗按 `Ctrl+C`，手機就連不進來。

- 只接受 `PUBLIC_HOST` 指定的網址。從這個網址登入，不分帳號累計失敗 30 次會暫停登入 5 分鐘，本機不受影響。
- [免費版](https://ngrok.com/docs/pricing-limits/free-plan-limits)每月 20,000 次連線請求、1 GB 傳輸量 (2026-12 查詢) 。
- 資料會經過 ngrok 的伺服器。

## 使用者權限

權限表是第一份試算表的**第一個分頁** (程式只讀這一頁) ，第一列為欄位名稱：

| 分類 | 欄位 | 填法 |
|---|---|---|
| 帳號 | `id` | 登入帳號。重複時，重複的帳號全部停用 |
| | `gmail` | 暫未使用 |
| | `service_account` | 服務帳號 email，暫未使用。不要貼金鑰內容 |
| | `pwd` | 只接受 `hashpw` 產生的字串，明碼無法登入 |
| 查詢 | `read`、`read_scope` | 開關填 `Y`；範圍填帳別字母，例如 `BC` |
| 新增 | `add`、`add_scope` | 同上 |
| 修改 | `mod`、`mod_scope` | 同上 |
| 刪除 | `del`、`del_scope` | 同上 |
| 狀態 | `status` | 必須是 `active` |
| 備註 | `remark`、`modified_at`、`modified_by` | 暫未使用 |

能新增、修改、刪除的帳別，必須也能查詢。

<details>
<summary>📋 複製標題列 (貼到 Google Sheet 的 A1 儲存格)</summary>

```text
id	gmail	service_account	pwd	read	read_scope	add	add_scope	mod	mod_scope	del	del_scope	status	remark	modified_at	modified_by
```

</details>

- 查得到某一筆，且該筆帳別在自己的 `mod_scope` (`del_scope`) 內，或自己是該筆的申報者或建檔人員，才能修改 (刪除) 。
- 修改時換帳別，只能換到 `add_scope` 內的帳別。
- 權限變更最多 60 秒生效，網頁需重新整理；停用或重設密碼會讓已登入的人在下次操作時登出。
- 連續輸錯密碼 5 次鎖定 5 分鐘；閒置 30 分鐘自動登出 (`.env` 的 `IDLE_MINUTES`) 。

## 記帳規則

```mermaid
flowchart TD
    A[輸入單據] --> B[預覽]
    B --> C{店名在字典內？}
    C -- 否 --> D[選擇或輸入標準店名]
    D --> B
    C -- 是 --> E{欄位正確、有帳別權限、沒有重複？}
    E -- 否 --> A
    E -- 是 --> F[整張單寫入]
```

**填寫**

- 任何一筆不通過 (欄位、權限或重複) ，整張單都不寫入。
- 重複比對看店名、申報號碼、日期、品項或說明。比對全部帳別的有效資料，忽略全半形、空白和大小寫。
- 申報號碼：有單據為 `Y` + 末四碼；沒有單據時末四碼留白，自動用 `N` + 消費日期 MMdd。
- 數量是正整數；折價和金額是 0 或正整數，金額為折價後實付。
- 店名至少 2 個字，並對應到 2–10 個字的標準店名。標準店名建立後不要改名，否則新舊資料比對不出重複。

**修改與刪除**

- 消費日期超過 45 日的資料無法修改或刪除 (第 45 日當天還可以) 。
- 刪除一次一筆，只標示為 deleted，不移除資料列。
- 修改可選擇把店名、單據、日期、申報者套用到同一張單的所有筆數。
- 每次修改和刪除都在「異動紀錄」分頁留下前後內容。

<a id="核定欄位"></a>**核定欄位**

| 操作 | 核定狀態 | 核定人員 | 核定時戳 |
|---|---|---|---|
| 新增 | `pending` | `pending` | 同建檔時戳 |
| 修改 | `pending` | `pending` | 同異動時戳 |
| 刪除 | `deleted` | 執行刪除的人 | 同異動時戳 |

已核定的資料修改後會回到 `pending`，需要重新核定。查詢列表的「核定記錄」把 `pending`、`approved`、`deleted` 顯示成待核定、已核定 (加上核定人員) 、已刪除，其他值照原樣顯示。

**限制**

- 預設只能從執行程式的電腦開啟網頁；手機要另外設定 [ngrok](#用手機連線-ngrok)。
- Google Sheet 的欄位名稱不可更改。

## 語音輸入

「新增」頁的單頭和單身各有一顆語音按鈕。按下後說一整句，系統拆成各欄位並填入；說完再按一次，或停頓 3 秒自動結束。語音只填表單，仍要經過「預覽/比對」才會寫入。

| 按鈕 | 說法範例 | 可辨識的內容 |
|---|---|---|
| 🎤 語音輸入單頭 | 全聯，昨天，末四碼 1234，申報者 brown | 店名、單據末四碼 (或「沒有發票」) 、消費日期、申報者，順序不拘 |
| 🎤 語音輸入單身 | 蔬果兩袋 150 元帳別 A，下一筆，環保袋一件 20 元 | 品項、數量、計價單位、折價、金額、帳別；用「下一筆」分開多筆 |

- 按鈕下方顯示聽到的原文、已填入和還缺的欄位，語音填入的欄位以淺黃底提醒核對。
- 漏掉或聽錯時，再按一次只說那一項，例如「帳別 A」。單身會補到剛才那一筆。
- 日期沒說年份時，取不晚於今天、最近的那一天。
- 說的是常用品項但沒說帳別時，自動帶入該品項的帳別。「件、袋、盒、瓶、次」以外的量詞 (如「包」「個」) 填「其他」。
- 需要 Chrome 或 Edge、麥克風和網路。**聲音會由瀏覽器送到 Google 或 Microsoft 辨識**，本系統不儲存錄音。
- 名字或帳別常被聽錯時，在 `ledger/rules/parse_speech.py` 的 `CLAIMANT_SPOKEN`、`LETTER_SPOKEN` 加上聽到的寫法。

## 操作畫面

點選標題展開截圖。

<details>
<summary>🔐 登入與登出 (2 張)</summary>

**登入：** 輸入帳號和密碼。圖中的紅字表示尚未登入，或閒置過久已自動登出。

![登入畫面](../images/ledger_family_10.png)

**登出：** 按右上角「登出」後回到登入畫面。

![登出後的畫面](../images/ledger_family_25.png)

</details>

<details>
<summary>➕ 新增單據 (5 張)</summary>

**1. 空白表單：** 分為單頭 (店名、單據末四碼、消費日期、申報者) 和單身 (品項明細)。可按常用店名直接帶入。

![新增的空白表單](../images/ledger_family_11.png)

**2. 選擇常用品項：** 依帳別分組，選取後帶入品項和帳別，兩者仍可修改。

![常用品項視窗](../images/ledger_family_12.png)

**3. 填寫完成：** 草稿會自動儲存，右下角顯示金額合計。

![填寫完成的表單](../images/ledger_family_13.png)

**4. 寫入前預覽：** 逐筆顯示比對結果，確認後才寫入。

![寫入前預覽](../images/ledger_family_14.png)

**5. 寫入成功：** 顯示寫入筆數，表單清空。

![寫入成功訊息](../images/ledger_family_15.png)

</details>

<details>
<summary>🔍 查詢與篩選 (3 張)</summary>

**查詢列表：** 依消費日期由新到舊排列。不能異動的資料顯示原因，如「僅供查詢」、「已刪除」。

![查詢列表](../images/ledger_family_16.png)

**搜尋和快選：** 不僅可輸入「關鍵字」及選擇「開始日期」、「結束日期」，也能用快速點選「日期區間」、「資料狀態」和「帳別」縮小查找範圍。

![以關鍵字和帳別篩選](../images/ledger_family_23.png)

**個人權限表：** 按右上角使用者名稱，可以查看自己當前能用的功能和帳別。

![個人權限表](../images/ledger_family_24.png)

</details>

<details>
<summary>✏️ 修改資料 (4 張)</summary>

**1. 開啟修改視窗：** 點擊其中一列查詢結果的「修改」，帶出該筆目前的內容。

![修改視窗](../images/ledger_family_17.png)

**2. 修改內容：** 從「店名」到「帳別」，所有欄位皆可修改。圖中只改了折價和金額。

![修改折價和金額](../images/ledger_family_18.png)

**3. 修改前預覽：** 並列目前和變更後的內容，有差異的欄位以底色標示。**修改時送出的欄位檢查，與新增時的標準一致。**

![修改前預覽](../images/ledger_family_19.png)

**4. 修改完成：** 「異動記錄」欄顯示異動人員和時間。

![修改完成](../images/ledger_family_20.png)

</details>

<details>
<summary>🗑️ 刪除資料 (2 張)</summary>

**1. 刪除前預覽：** 申報狀態會由 `active` 改為 `deleted`。

![刪除前預覽](../images/ledger_family_21.png)

**2. 刪除完成：** 資料列保留並以淡色顯示「已刪除」。

![刪除完成](../images/ledger_family_22.png)

</details>

<details>
<summary>📊 Google Sheet 資料內容 (3 張)</summary>

**第一份 Google Sheet** 
1. **使用者權限表：** 每一列代表一位使用者，使用者必須提供帳號 (id)、服務帳號 (service_account)、密碼雜湊 (pwd)，讓管理員設定在這張活頁中。
   ![使用者權限表](../images/ledger_family_01.png)

**第二份 Google Sheet** 
1. **申報資料：** 每個品項一列，同一單據有多筆細項時，僅店名、申報號碼、日期、申報者相同。扣除使用者自行鍵入的欄位資料，這個平台的「新增」功能，會再自動補上單身 ID (record_id)、單頭 ID (doc_id)、項次、建檔人員、建檔時戳；「刪除/修改」功能則會自動填入異動人員、異動時戳。核定欄位也會自動填入，見[核定欄位](#核定欄位) (截圖是加入這三欄以前的畫面) 。
   ![申報資料分頁](../images/ledger_family_02.png)

2. **店名字典、異動紀錄：** 左圖是商店別名 (俗名) 對應的統計分析用的自訂標準店名，右圖是每次修改和刪除的紀錄。
   ![店名字典和異動紀錄分頁](../images/ledger_family_03.png)

</details>

## 開發與測試

```bat
python -m unittest
python -m tests.demo
```

`tests.demo` 是不留資料的試用環境：開啟 http://localhost:8766 ，帳號 `tester`、密碼 `demo-only-pass` (其他權限的測試帳號見 `tests/demo.py` 開頭) 。

| 位置 | 內容 |
|---|---|
| `manage.py` | 指令：`hashpw`、`check-users`、`init-sheet`、`run` |
| `ledger/config.py` | 讀取 `.env` 和環境變數 |
| `ledger/rules/validate_fields.py` | 欄位規則；常用品項 `COMMON_ITEMS`、固定店名 `PINNED_STORES`、可異動天數 `CHANGE_DAYS` |
| `ledger/rules/parse_speech.py` | 把語音辨識的句子拆成單頭、單身欄位 |
| `ledger/records/process_records.py` | 草稿、比對、寫入、修改、刪除、排序 |
| `ledger/storage/access_sheets.py` | 本機模擬和 Google Sheet 存取 |
| `ledger/users/` | 權限表、密碼雜湊、登入狀態 |
| `ledger/web/` | 網頁 |
| `data/` | 草稿和本機資料，不納入版控 |

修改 `CHANGE_DAYS` 時，`ledger/web/static/index.html` 的說明文字要一起改；修改排序時，改 `ledger/web/static/app.js` 的說明。
