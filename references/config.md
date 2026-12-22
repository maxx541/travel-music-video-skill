# 設定檔與指令

需要：ffmpeg 7 以上（含 vidstab）、Python 3.11 以上、numpy、Pillow。有 NVIDIA 顯示卡會自動用來編碼和 `scout` 抽格（成片的解碼固定用 CPU，原因見 `lessons.md`），沒有就改用 CPU，會慢很多。

## 指令

```powershell
python "$HOME\.claude\skills\travel-music-video\scripts\mv.py" song 專案.toml
```

| 指令 | 做什麼 | 輸出 |
|---|---|---|
| `song 專案.toml` | 音量曲線、起音點（秒:強度） | 螢幕 |
| `scout 專案.toml 素材 起 迄 間隔 …` | 抽縮圖，可一次給多組 | `work\scout_時間_編號.jpg` |
| `check 專案.toml` | 每鏡五格，已套濾鏡 | `work\check.jpg` |
| `card 專案.toml` | 只看圖卡排版 | `work\card.jpg` |
| `render 專案.toml --height 480` | 成片，可選 480／720／1080 | `out\{title}_480p.mp4` |
| `verify 專案.toml 成片` | 檢查，沒過會回傳錯誤碼 | 螢幕、`work\verify.jpg` |
| `preview 專案.toml 成片` | 480p、30 MB 以內 | `out\{title}_手機預覽.mp4` |

分鏡有快取（`work\seg480` 等），只重算改過的鏡頭。

第一次還沒有剪輯表時，`shots` 先放一鏡就能跑 `song` 和 `scout`。

## 最上層

| 欄位 | 必填 | 說明 |
|---|---|---|
| `title` | 是 | 檔名開頭。每一版換一個名字，方便比較 |
| `src` | 是 | 原始素材根目錄，只讀 |
| `out`、`work` | 是 | 成品、暫存 |
| `song`、`song_end` | 是 | 歌的檔案、收在第幾秒 |
| `song_start` | | 從歌的第幾秒開始用，預設 0 |
| `end` | | 成片總長，預設等於 `song_end`。有圖卡時要比較長 |
| `song_fade` | | 歌尾淡出秒數，預設 2 |
| `fade_out` | | `[開始秒, 花幾秒]`，畫面轉黑，預設是最後 3.5 秒 |
| `grade` | | `dream`、`natural`、`none`，或直接寫 ffmpeg 濾鏡 |
| `chronological` | | 預設 true，順序跟拍攝時間不符就停 |

時間一律是**成片的秒數**，0 是片頭。`song_end` 是「用掉幾秒的歌」，從 `song_start` 起算；`song` 指令印出來的也從 `song_start` 起算，可以直接拿來當 `cut`。

路徑用單引號，反斜線才不用跳脫。

## `shots`：剪輯表

| 欄位 | 預設 | 說明 |
|---|---|---|
| `cut` | 必填 | 進場秒數，第一鏡是 0，後面遞增 |
| `clip` | 必填 | 相對 `src` 的路徑，可用 `*`，但要剛好對到一個檔 |
| `at` | 必填 | 從素材第幾秒開始 |
| `speed` | 0.5 | 0.5 是放慢一半，需要 50fps 以上的素材；30fps 素材用 1.0 |
| `car` | false | 車內鏡頭：原速、不防手震 |
| `stab` | 依 car | 強制開關防手震 |
| `z` | [1.03, 1.08] | 開頭和結尾的放大倍率 |
| `c` | [0.5, 0.5] | 裁切中心，左上是 0,0。用來裁掉人群或三角錐 |
| `lift` | 0 | 暗部提亮，0.03～0.06，陰天用 |
| `trans`、`xf` | cut | `fade` 或 `fadeblack`，加上秒數 |
| `beat` | false | 標記切在音符上的鏡頭，`verify` 會核對誤差 |

這一鏡用掉的素材長度＝鏡頭秒數 × `speed`。

## `voices`：車內人聲

`{t = 成片秒, dur = 長度, clip = 素材, at = 素材秒}`，可加 `db`（預設 -27）、`mist`（朦朧程度，預設 0.22，越高越糊）、`cut_hz`（預設 3600，越低越悶）。

## `ambience`：環境聲

`{from, to, clip}`，可加 `at`、`dur`（取素材哪一小段來循環）、`band`（保留的頻率範圍）、`reverb`（0～1）、`db`（預設 -36）。鳥叫用 `band = [2300, 9500]` 可以濾掉人聲和低頻。`clip` 可以寫絕對路徑，用來放免費音效。

## `leaks`：漏光轉場

`{at, style, color}`，可加 `up`／`down`（亮起、退去秒數）、`peak`（強度，0.6 很淡，1.35 幾乎蓋滿）、`c`（光的中心）。

| style | 樣子 | 適合 |
|---|---|---|
| `burst` | 從一點炸開 | 出隧道、開門 |
| `sweep` | 斜斜掃過 | 換地點 |
| `dawn` | 從地平線升起 | 換天、主角登場 |

`color`：`white`、`amber`、`dawn`、`blue`。`at` 對準換鏡的秒數，底下那一鏡設 `trans = "fade"`，`xf` 用 0.2～1.0。

## `card`：結尾圖卡

一行字一筆：`{text, y, in, out}`，`y` 是畫面高度的比例。可加 `font`（`jp`、`zh`、`jp|zh`）、`size`（佔畫面高的比例）、`gap`（字距）、`alpha`。

- `out` 相同的行是同一張卡，會一起消失。下一張的 `in` 要比上一張的 `out` 晚 1.5 秒以上。
- `jp|zh` 用全形 `｜` 分左右兩種字型，適合人名並列。
- 字型預設是游明朝細體和思源宋體細體，可用 `[fonts]` 的 `jp`、`zh` 換路徑。`[fonts]` 要放在檔案最後面。
