# 國中教育會考歷屆試題線上練習（自動更新版）

給國中學生練習歷屆國中教育會考（CAP）試題的網站：選年度與科目即可線上作答，
交卷立即計分、列出錯題，並把成績與錯題存進 Google 試算表，學生可回來看
自己的歷史紀錄與錯題本。題庫每年自動更新，不需要有人手動改網頁。

## 科目與功能

每年共 6 份試卷，保留近四年度：

| 科目 | 說明 |
| --- | --- |
| 國文 | 選擇題 |
| 英文（閱讀） | 選擇題 |
| 英文（聽力） | 每題附官方音檔（A～C 三個選項），練習模式可重聽；各部分開頭有「本部分作答說明」音檔 |
| 數學 | 選擇題計分；另含 2 題非選擇題參考練習（不計分，交卷後看參考答案）；作答時可開「參考公式」 |
| 社會 | 選擇題 |
| 自然 | 選擇題 |

- 逐題作答／全卷瀏覽兩種模式，題號導覽列可快速跳題，字體大小可切換（小／中／大，會記住選擇）。
- 含圖表、公式或圖片選項的題目會顯示官方原卷裁切圖，點圖可放大，不用另外下載 PDF。
- 錯題檢討與錯題本中，英文聽力錯題可直接重聽音檔。
- 還沒設定 Google 試算表後端時，可用「離線體驗模式」先試完整作答功能
  （成績只存在學生自己的瀏覽器）。

## 資料來源

試題、標準答案與英文聽力音檔來自國立臺灣師範大學心理與教育測驗研究發展中心
（心測中心）「國中教育會考」網站公布的歷屆試題：
<https://cap.rcpet.edu.tw/>（歷屆試題專區）。

自動更新程式會到官方網站抓取最新年度的試題 PDF、答案 PDF 與聽力音檔，
解析題目、選項、題組與答案，圖表題裁切成圖片，聽力音檔切成逐題 mp3，
驗證通過後才發布到網站；驗證失敗時保留上一版題庫，並自動開 GitHub Issue 通知維護者。

## 每年自動更新怎麼運作（GitHub Actions）

- 5～6 月（考試季）每天檢查一次，其餘時間每週一檢查一次（台灣時間約 13:17）。
- 新年度試題、答案與聽力音檔都公布後，自動下載、解析、驗證並 commit 回專案，
  GitHub Pages 網站隨即更新；資料沒變就不會 commit（重複執行安全）。
- 新年度完整發布後只保留近四年度，最舊一年自動移除。
- 手動更新：到 GitHub 專案 **Actions →「自動更新會考題庫」→ Run workflow**，
  可填 `years`（指定年度，逗號分隔，如 `112,113,114,115`）或
  `backfill`（回填最近 N 年，如 `4`）；兩者都留空代表只檢查最新年度。

## 老師架設步驟一：Google 試算表＋Apps Script（學生帳號與成績）

學生註冊、登入、成績與錯題紀錄存放在一份 Google 試算表裡，
透過 Google Apps Script（`Code.gs`）讓網站讀寫。照下面做一次即可：

1. 用老師（或學校公用）的 Google 帳號，到 [Google 試算表](https://sheets.google.com)
   建立一份**新的空白試算表**，取個好認的名字，例如「會考練習系統資料」。
   （工作表不用自己建，程式會自動建立「學生帳號」與「作答紀錄」。）
2. 在試算表上方選單點 **擴充功能 → Apps Script**，會開啟程式編輯器。
3. 把編輯器裡原本的範例程式全部刪掉，貼上本專案 `Code.gs` 的全部內容，
   按上方磁片圖示存檔（專案名稱可改成「會考練習系統後端」）。
4. 在編輯器上方函式下拉選單選 **`setup`**，按 **執行**。
   第一次執行 Google 會要求授權：選你的帳號 →「進階」→
   「前往『會考練習系統後端』（不安全）」→「允許」。
   （這是因為這是你自己的程式、沒有經過 Google 審查，屬於正常現象。）
   執行完成後回到試算表，應會看到「學生帳號」與「作答紀錄」兩個工作表，
   第一列是英文欄位標題。
5. 回到 Apps Script 編輯器，點右上角 **部署 → 新增部署作業**，
   齒輪圖示選 **網頁應用程式**，設定如下：
   - 說明：隨意，例如「會考練習系統 v1」。
   - 執行身分：**我**（你的 Google 帳號）。
   - 誰可以存取：**任何人**（學生不用登入 Google 也能註冊與交卷）。
   按 **部署**，複製畫面上的「網頁應用程式」網址
   （長得像 `https://script.google.com/macros/s/AKfyc.../exec`）。
6. 打開網站的 `app.js`，把最上方 `GAS_URL` 引號裡的
   `在此填入部署後的網址` 換成剛複製的網址，存檔並 push 到 GitHub。
   之後學生註冊、登入、交卷就會同步到試算表。
7. 之後若修改了 `Code.gs`，要重新部署才會生效：
   **部署 → 管理部署作業 → 編輯（鉛筆）→ 版本選「新版本」→ 部署**，
   網址不變，不用再改 `app.js`。

小提醒：試算表請限制分享對象（不要開「知道連結的人可編輯」），
裡面有學生姓名、成績與錯題紀錄。

### 「練習登入碼」說明

學生註冊時自訂的「練習登入碼」，主要用途是避免登錯帳號、
混到別人的成績與錯題紀錄，不是保護重要資料的密碼。
請學生自訂一組簡單登入碼即可（例如學號尾碼加生日），
並明確提醒**不要使用其他網站的常用密碼**。登入頁面上也已有相同提示。

## 老師架設步驟二：GitHub Pages 上線

1. 把本專案全部檔案 push 到一個 GitHub repository
   （包含隱藏資料夾 `.github/workflows/update-exams.yml`，
   用網頁上傳時容易漏掉隱藏資料夾，請特別確認它有上傳；
   漏掉的話可在 GitHub 網頁上用「Add file → Create new file」，
   檔名輸入 `.github/workflows/update-exams.yml` 再貼上內容）。
2. 到專案 **Settings → Actions → General**，確認 Actions 已啟用，
   且最下方 **Workflow permissions** 選「**Read and write permissions**」
   （自動更新需要把新題庫 commit 回專案）。
3. 到 **Settings → Pages**，Source 選 **Deploy from a branch**，
   Branch 選 `main`、資料夾選 `/ (root)`，按 Save。
   約一分鐘後頁面上方會出現網站網址
   （`https://<帳號>.github.io/<專案名>/`），把網址給學生即可。
4. 到 **Actions** 分頁，手動執行一次「自動更新會考題庫」
   （Run workflow，`backfill` 可填 `4` 一次抓近四年度），確認綠燈。
   之後每年排程自動更新，不用再管它。

## 交接給學校（你不在學校之後）

1. 建議把 GitHub 專案轉到學校／科別的公用帳號或組織：
   Settings → General → Danger Zone → Transfer ownership。
   轉移後 Actions 排程與 Pages 會跟著走，記得重新確認
   Workflow permissions 是 Read and write。
2. Google 試算表與 Apps Script 也建議改由學校公用 Google 帳號持有，
   並把試算表分享給接手老師。若換了 Apps Script 部署網址，
   記得同步更新 `app.js` 上方的 `GAS_URL`。
3. 之後每年不需要任何人操作；只有官方網站大改版導致解析失敗時，
   GitHub 會自動開 Issue，這時才需要找人看 `tools/update_exams.py`。

## 本機執行更新程式（維護者）

```bash
pip install -r requirements.txt   # 另需系統安裝 ffmpeg（聽力音檔轉檔）
python tools/update_exams.py --backfill 4
python tools/validate_data.py --report reports/validation-report.json
```

## 版權說明

試題、標準答案與聽力音檔之著作權屬國立臺灣師範大學心理與教育測驗研究發展中心
及原權利人所有。本站僅彙整官方公開的歷屆試題供學校教學與學生練習使用，
不作商業用途；如需轉載或商業使用，請先取得權利人同意。

## 檔案說明

- `index.html` / `app.js` / `style.css`：前端（年度／科目選單由 manifest 產生）。
- `Code.gs`：Google Apps Script 後端（貼到試算表的 Apps Script 編輯器）。
- `data/manifest.json`：試卷索引；`data/exams/*.json`：每份試卷一檔，逐卷載入。
- `data/images/`：圖表題裁切圖與數學參考公式圖（由 Actions 產生）。
- `data/audio/`：英文聽力逐題音檔與作答說明音檔（由 Actions 產生）。
- `tools/update_exams.py`：官方連結探索、下載、PDF／音檔解析、驗證、發布。
- `tools/validate_data.py`：驗證已發布資料。
- `reports/`：每次更新與驗證的報告。
- `.github/workflows/update-exams.yml`：排程與手動更新。
