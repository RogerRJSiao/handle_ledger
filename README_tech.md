# Google 服務帳戶申請步驟

供[家庭記帳登錄作業平台](family_ledger/README.md#連接-google-sheet)連接 Google Sheet 使用。點開各階段可看截圖，截圖中的 `<…>` 是遮蔽後的代稱，請以自己的資料為準。

<details>
<summary>1️⃣ 建立專案並啟用 Google Sheets API</summary>

1. 在 Google Cloud 新增專案，輸入專案名稱後按「建立」。

   ![新增專案](images/Google_API_service_account_01.png)

2. 到「API 程式庫」搜尋 `Google Sheets API`。

   ![搜尋 Google Sheets API](images/Google_API_service_account_02.png)

3. 按「啟用」。

   ![啟用 Google Sheets API](images/Google_API_service_account_03.png)

</details>

<details>
<summary>2️⃣ 建立服務帳戶</summary>

1. 到「IAM 與管理」→「服務帳戶」，按「建立服務帳戶」。

   ![服務帳戶列表](images/Google_API_service_account_04.png)

2. 填寫名稱、ID 和說明，按「建立並關閉」。權限不必設定。

   ![填寫服務帳戶資料](images/Google_API_service_account_05.png)

3. 清單出現新帳戶。它的電子郵件稍後要用來共用試算表。

   ![建立完成的服務帳戶](images/Google_API_service_account_06.png)

</details>

<details>
<summary>3️⃣ 下載金鑰</summary>

1. 點服務帳戶 →「金鑰」→「新增鍵」，類型選 JSON，按「建立」。

   ![建立 JSON 金鑰](images/Google_API_service_account_07.png)

2. 金鑰檔會自動下載。

   ![金鑰已下載](images/Google_API_service_account_08.png)

3. 把金鑰檔移到**專案資料夾以外**的位置 (可改成較短的檔名) 。之後執行 `family_ledger` 資料夾的 `家庭記帳_03_填寫設定.bat`，把金鑰檔拖進視窗。

   ![存放金鑰檔](images/Google_API_service_account_09.png)

> ⚠️ 金鑰檔等同帳戶密碼，不要交給任何人，也不要放進版控。

</details>

<details>
<summary>4️⃣ 共用試算表給服務帳戶</summary>

由管理者在試算表按「共用」，貼上服務帳戶電子郵件：

| 試算表 | 權限 |
|---|---|
| 使用者權限表 | 檢視者 |
| 記帳資料 | 編輯者 |

下圖是記帳資料的設定。

![共用試算表給服務帳戶](images/Google_API_service_account_10.png)

</details>

其餘設定請回到[連接 Google Sheet](family_ledger/README.md#連接-google-sheet)。
