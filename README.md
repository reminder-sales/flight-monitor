# ✈️ 機票監控

每天自動查兩次 Google Flights，價格低於「該路線一年來的平均價 − 2 個標準差」就推播到 iPhone。

- **不用 AI、不花 Token**：程式寫好之後，由 GitHub Actions 免費定時執行。
- **台北出發**：預設從桃園出發；松山有飛的東京羽田連松山一起查，包含桃園去松山回等組合，每一種都是獨立的監控點。
- **含行李的價格**：預設把 1 件托運＋1 件手提行李的費用算進票價（`config.yaml` 可調）。
- **日本＋歐洲**：歐洲線可轉機，經香港、曼谷、越南等地轉機的航班都會算進去。
- **整年度的價格日曆**：從 14 天後到 12 個月後，每 7 天取一個出發日。
- **網頁**：在 GitHub Pages 看每條路線的價格走勢、平均和門檻。

## 怎麼運作

```
GitHub Actions（台灣時間每天 08:17、20:17）
   └─ monitor.py 查 Google Flights
        ├─ 價格記到 data/prices.csv（自動存回 repo）
        ├─ 算出每條路線的平均（mean）和標準差（SD）
        ├─ 價格 < mean − 2×SD → 用 Bark 推播到 iPhone（也可以寄 Email）
        └─ 產生 data/summary.json 給網頁用
```

每條路線至少累積 30 筆價格才會開始用統計判斷（大約 3～4 天），避免剛開始資料太少一直誤報。
如果想馬上就有通知，可以在 `config.yaml` 幫目的地填 `target_price`（低於這個價格就通知）。

## 設定步驟（一次就好）

### 1. iPhone 安裝 Bark

1. App Store 搜尋 **Bark**（免費），打開後允許通知。
2. App 首頁會顯示一個網址，像 `https://api.day.app/AbCdEf123456/這裡改成你自己的推送內容`。
3. 中間那串 `AbCdEf123456` 就是你的 **Key**。

### 2. 把 Key 存到 GitHub

repo 頁面 → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**

| Name | Secret |
|---|---|
| `BARK_KEY` | 剛剛那串 Key |

（選用）也想收 Email：再加 `SMTP_USER`（Gmail 地址）、`SMTP_PASSWORD`（Gmail 的「應用程式密碼」，不是登入密碼）、`MAIL_TO`（收件地址，不填就寄給自己）。

### 3. 測試通知

repo 頁面 → **Actions** → 左邊點 **機票監控** → **Run workflow** → 勾選「只發一則測試通知」→ **Run workflow**。
iPhone 收到「機票監控測試」就成功了。

### 4. 第一次查價

一樣在 **Run workflow**，這次**不要**勾選，直接執行。跑完後 `data/` 會出現價格資料。之後每天會自動跑兩次。

### 5. 開啟網頁

repo 頁面 → **Settings** → **Pages** → Source 選 **Deploy from a branch**，Branch 選 **main**、資料夾 **/ (root)** → **Save**。
一兩分鐘後網址會出現在同一頁，用 iPhone Safari 打開 →「分享」→「加入主畫面」，就像一個 App。

> 免費帳號的 GitHub Pages 需要 repo 是 **Public** 才能開。價格資料不含個人資訊，公開沒關係；Secrets（Bark Key）不會被公開。

## 修改要監控的地方

直接在 GitHub 網頁上編輯 `config.yaml` → Commit，下一次執行就會套用：

```yaml
origins: [TPE]               # 預設出發／回來的機場
destinations:
  - name: 東京羽田
    airport: HND
    origins: [TPE, TSA]      # 這個目的地桃園、松山都查
  - name: 維也納
    airport: VIE
    max_stops: 2             # 可以轉 2 次機
    stay_days: [10]          # 玩 10 天
    target_price: 30000      # 選填：低於這個價格也通知
```

常用機場代號：桃園 TPE、松山 TSA｜東京 NRT / HND、大阪 KIX、名古屋 NGO、福岡 FUK、札幌 CTS、沖繩 OKA｜倫敦 LHR、巴黎 CDG、法蘭克福 FRA、慕尼黑 MUC、阿姆斯特丹 AMS、維也納 VIE、布拉格 PRG、羅馬 FCO、米蘭 MXP、蘇黎世 ZRH、伊斯坦堡 IST。

> 路線越多，每條路線輪完一遍要越久。目前 8 個監控點 × 51 個出發日 = 408 筆，每次查 60 筆、每天 2 次，大約 3～4 天輪完一遍。

## 常見問題

- **Actions 顯示失敗（紅色 ✗）**：全部查詢都失敗時會故意標成失敗，GitHub 會寄信通知你。通常是 Google 暫時擋了，過幾次通常會恢復；如果一直失敗，可能是 Google 改了網頁格式，需要更新 `fast-flights` 套件版本（`requirements.txt`）。
- **排程會不會自己停掉？** GitHub 會停用 60 天沒有活動的 repo 的排程，但這個程式每次執行都會存回資料，所以會一直保持活動。
- **在自己電腦跑**：`pip install -r requirements.txt`，然後 `python monitor.py`。`python monitor.py --fake` 會用假價格跑一次，方便測試。
