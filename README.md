# 台股觀察站：iPhone 版設定說明

架構：GitHub 每天在雲端自動抓證交所資料和新聞，結果放在 GitHub Pages 網頁上；iPhone 把這個網頁加到主畫面，就能像 App 一樣使用。Mac 不用開著，出門也看得到。全部免費。

```
GitHub Actions（每天自動執行 tw_invest.py）
        ↓ 存回 repo
docs/data.json  →  GitHub Pages 網頁  →  iPhone 主畫面圖示
```

資料夾內容：

| 檔案 | 用途 |
|---|---|
| `tw_invest.py` | 抓資料的程式 |
| `watchlist.txt` | 自選清單，一行一個代碼 |
| `docs/` | 看板網頁（index.html、圖示、離線快取） |
| `data/` | 資料庫（第一次執行後會出現 invest.db） |
| `.github/workflows/update.yml` | 自動排程設定 |

---

## 一、在 GitHub 建立 repo（用 Mac 操作，約 10 分鐘）

1. 到 https://github.com 註冊帳號，已有帳號就直接登入。之後網址會用到你的帳號名稱。
2. 右上角按 **＋** → **New repository**。
   - Repository name 填 `tw-invest-app`
   - 選 **Public**（GitHub Pages 免費方案只支援公開 repo，內容是公開的市場資料）
   - 其他都不用勾，按 **Create repository**
3. 在新頁面點 **uploading an existing file** 這個連結。
4. 在 Finder 打開這個解壓縮後的 `tw-invest-app` 資料夾，按 **Command + Shift + .（句點）** 顯示隱藏檔，這樣才看得到 `.github` 資料夾。
5. 把資料夾**裡面所有東西**（`.github`、`data`、`docs`、`tw_invest.py`、`watchlist.txt`、`README.md`）一起拖進 GitHub 的上傳區，然後按下方的 **Commit changes**。
6. 上傳完確認 repo 首頁有 `.github` 資料夾。沒有的話看最後的「常見問題」。

## 二、開啟權限與網頁

1. repo 上方點 **Settings** → 左側 **Actions** → **General**
   → 拉到最下面的 **Workflow permissions**，選 **Read and write permissions** → **Save**
2. 左側 **Pages**
   → Source 選 **Deploy from a branch**
   → Branch 選 **main**、資料夾選 **/docs** → **Save**

## 三、第一次抓資料

1. repo 上方點 **Actions**（如果出現啟用提示，按綠色按鈕啟用）。
2. 左側點 **update** → 右側 **Run workflow** → 再按綠色的 **Run workflow**。
3. 約 1 到 2 分鐘後出現綠色勾勾就完成了。點進去可以看到每一項抓了幾筆。
4. 再等 1 分鐘讓網頁更新，然後打開：

   **https://你的帳號.github.io/tw-invest-app/**

   右上角標籤顯示「雲端資料」就成功了。

## 四、加到 iPhone 主畫面

1. 用 iPhone 的 **Safari** 打開上面的網址（要用 Safari，Chrome 不行）。
2. 按下方的 **分享** 按鈕（方框加上箭頭）→ **加入主畫面** → **新增**。
3. 主畫面會出現「台股觀察站」圖示，點開就是全螢幕的 App。

使用方式：
- 每次打開 App 會自動讀最新資料，也可以按右上角「重新整理」。
- 沒有網路時會顯示上一次的資料。

---

## 新增或移除股票

**在 App 裡：** 輸入代碼按「新增」（或按某檔旁邊的 ×），會跳出說明和「開啟 watchlist.txt」按鈕：

1. 按「開啟 watchlist.txt」，用手機登入 GitHub。
2. 新增一行代碼，或刪掉那一行。
3. 按「Commit changes」存檔。

存檔後 GitHub 會**自動**抓這檔股票的資料，約 2 分鐘後在 App 按「重新整理」就看得到。

**在電腦上：** 直接到 repo 點 `watchlist.txt` → 右上角鉛筆圖示編輯 → Commit changes。

`watchlist.txt` 的格式：

```
# 自選清單：一行一個股票代碼，# 後面是註解
2330
2603   # 長榮
0050
```

## 自動更新時間

- **平日 18:17**：收盤行情、本益比、月營收、重大訊息、新聞
- **每天 08:43**：早上補抓新聞和前一晚的重大訊息
- **修改 watchlist.txt 時**：立刻更新

想改時間，編輯 `.github/workflows/update.yml` 裡的 `cron`。cron 用的是 UTC 時間，台灣時間減 8 小時。

GitHub 的排程尖峰時段可能延遲幾分鐘到十幾分鐘。repo 如果 60 天沒有任何活動，GitHub 會暫停排程，到 Actions 頁面重新啟用就好。

---

## 在 Mac 上用（選用）

同一份程式在 Mac 上也能跑，會用同一份 `watchlist.txt`：

```
cd 這個資料夾
python3 tw_invest.py serve
```

然後打開 http://127.0.0.1:8765/

## 常見問題

**Actions 失敗，出現紅色叉叉**
點進去看是哪個步驟失敗。如果是「抓資料」那一步出現連線錯誤，可能是證交所擋了 GitHub 的海外機房。這時可以改成在 Mac 上跑程式再推上 GitHub，把錯誤畫面截圖下來就能進一步處理。

**`.github` 資料夾沒上傳到**
在 repo 首頁按 **Add file → Create new file**，檔名輸入 `.github/workflows/update.yml`（輸入斜線會自動變成資料夾），把本機那個檔案的內容貼進去，再 Commit。

**某檔一直顯示「待抓取」**
目前只支援上市股票和上市 ETF，上櫃股票抓不到。也可能是代碼打錯。

**網頁還是舊的資料**
Actions 完成後 Pages 還要約 1 分鐘才會更新。如果還是舊的，在 App 按「重新整理」。

---

本工具僅供個人研究，資料為盤後資料，不構成投資建議。
