# ✈️ 機票監控

每天自動查兩次機票價格，價格低於「該路線一年來的平均價 − 2 個標準差」就推播到 iPhone。

- **不用 AI、不花 Token**：程式寫好之後，由 GitHub Actions 免費定時執行。
- **合法的資料來源**：使用 Travelpayouts（Aviasales）官方資料 API，不爬網頁、不繞過驗證。選填 SerpApi 取得 Google Flights 即時價，用來確認特價和抽查。
- **台北出發**：TPE 代表台北，桃園和松山一起查，結果會標出實際機場。
- **日本（含沖繩）、東南亞（曼谷、吉隆坡）、澳洲、紐西蘭、歐洲**：歐洲線可轉機，經香港、曼谷、越南、中國等地轉機的航班都會算進去。
- **整年度的價格日曆**：每次查未來 12 個月、每個出發日的最低來回票價。
- **網頁**：在 GitHub Pages 看每條路線的價格走勢、平均和門檻。

> ⚠️ 票價**不含托運行李**（資料來源沒辦法指定行李）。通知裡的連結會開 Google Flights，可以在那裡加行李確認實際價格。

## 怎麼運作

```
GitHub Actions（台灣時間每天 08:17、20:17）
   └─ monitor.py 查 Travelpayouts API
        ├─ 價格記到 data/prices.csv（自動存回 repo）
        ├─ 算出每條路線的平均（mean）和標準差（SD）
        ├─ 價格 < mean − 2×SD → 用 Bark 推播到 iPhone（也可以寄 Email）
        └─ 產生 data/summary.json 給網頁用
```

每條路線至少累積 30 筆價格才會開始用統計判斷，避免剛開始資料太少一直誤報。
資料來自其他使用者最近的搜尋，熱門路線（東京）很快就夠，冷門路線（歐洲）要累積比較久。
想馬上就有通知，可以在 `config.yaml` 幫目的地填 `target_price`（低於這個價格就通知）。

## GitHub Secrets

repo 頁面 → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**

| Name | 內容 | 必填 |
|---|---|---|
| `TRAVELPAYOUTS_TOKEN` | Travelpayouts 後台 Profile → API token | ✅ |
| `SERPAPI_KEY` | serpapi.com 註冊後的 Api Key（Google Flights 即時價，免費每月 250 次） | 選填 |
| `BARK_KEY` | iPhone Bark App 首頁網址中間那串 Key | 收推播才需要 |
| `SMTP_USER` / `SMTP_PASSWORD` / `MAIL_TO` | Gmail 地址／Gmail 應用程式密碼／收件地址 | 收 Email 才需要 |

## 設定 iPhone 推播（Bark）

1. App Store 搜尋 **Bark**（免費），打開後允許通知。
2. App 首頁會顯示像 `https://api.day.app/AbCdEf123456/這裡改成你自己的推送內容` 的網址，中間那串 `AbCdEf123456` 就是 Key。
3. 把 Key 存成 Secret `BARK_KEY`。
4. **Actions** → **機票監控** → **Run workflow** → 勾選「只發一則測試通知」→ **Run workflow**。收到「機票監控測試」就成功了。

## 讓別人也收到通知（ntfy 公開訂閱）

`config.yaml` 的 `ntfy.topic` 是公開訂閱頻道。任何人裝 **ntfy** App（iPhone／Android），按「＋」輸入頻道名稱訂閱，就會收到同樣的特價通知，網頁上也有訂閱說明。
頻道名稱知道的人都能訂閱；想讓舊訂閱者停止收到，就把名稱改掉。不想用就改成 `""`。

## 開啟網頁

repo 頁面 → **Settings** → **Pages** → Source 選 **Deploy from a branch**，Branch 選 **main**、資料夾 **/ (root)** → **Save**。
一兩分鐘後網址會出現在同一頁（`https://reminder-sales.github.io/flight-monitor/`）。用 iPhone Safari 打開 →「分享」→「加入主畫面」，就像一個 App。

## 修改要監控的地方

直接在 GitHub 網頁上編輯 `config.yaml` → Commit，下一次執行就會套用：

```yaml
origins: [TPE]               # 台北（桃園＋松山）
destinations:
  - name: 東京
    airport: TYO             # 城市代碼：羽田＋成田一起查
  - name: 維也納
    airport: VIE
    max_stops: 2             # 可以轉 2 次機
    stay_days: [7, 14]       # 玩 7～14 天
    target_price: 30000      # 選填：低於這個價格也通知
```

常用代碼：台北 TPE｜東京 TYO、大阪 OSA、名古屋 NGO、福岡 FUK、札幌 SPK、沖繩 OKA｜倫敦 LON、巴黎 PAR、法蘭克福 FRA、慕尼黑 MUC、阿姆斯特丹 AMS、維也納 VIE、布拉格 PRG、羅馬 ROM、米蘭 MIL、蘇黎世 ZRH、伊斯坦堡 IST。

## Aviasales 推薦碼

`config.yaml` 的 `aviasales_marker` 是 Travelpayouts 合作夥伴 ID。網頁和通知裡的 Aviasales 連結會帶上它，別人透過連結訂票時可能獲得佣金（訂票的人價格不變）。佣金可以在 Travelpayouts 後台的「報表」查看。不想用就改成 `""`。

## 常見問題

- **Actions 顯示失敗（紅色 ✗）**：全部查詢都失敗時會標成失敗，GitHub 會寄信通知你。通常是 `TRAVELPAYOUTS_TOKEN` 錯了或過期。
- **排程會不會自己停掉？** GitHub 會停用 60 天沒有活動的 repo 的排程，但這個程式每次執行都會存回資料，所以會一直保持活動。
- **在自己電腦跑**：`pip install -r requirements.txt`，設定環境變數 `TRAVELPAYOUTS_TOKEN` 後執行 `python monitor.py`。`python monitor.py --fake` 會用假價格跑一次，`--probe` 會印出 API 回傳的樣子。
