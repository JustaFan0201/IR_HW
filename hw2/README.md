# IR Homework 2: 查詢處理與搜尋系統 (Query Processing and Searching)
---

讀 HW1 的倒排索引，支援布林、片語、鄰近、萬用字元查詢與拼字校正，以 TF-IDF／BM25 排序。設計說明與實測數據見 [REPORT.md](REPORT.md)。

## 1. 環境需求

- **Python 3.10 以上** (於 Python 3.13 測試通過)。
- **套件**：`pip install -r requirements.txt` (只需 nltk)。
- **索引檔**：把 HW1 產出的倒排索引 `HW1.txt` 放在 `hw2/` 根目錄。
- 純 Python 實作，不需要 Java 或 Solr 伺服器。

參數 (索引檔名、文件總數、預設權重方案、BM25 參數等) 在 `SourceCode/config.py`；換索引時 `TOTAL_DOCS` 要改成該索引的文件數 (預設 35011)。

## 2. 執行

```bash
python SourceCode/Search.py                      # 互動模式，出現 cmd> 後輸入查詢，exit 離開
python SourceCode/Search.py --top 20             # 顯示前 20 名
python SourceCode/Search.py --weighting bm25     # 換權重方案
python SourceCode/Search.py --queries queries.txt --output HW2.txt --top 100   # 批次模式
```

| 參數 | 說明 |
|---|---|
| `--top N` | 顯示/輸出前 N 名 |
| `--weighting` | `tfidf` (預設)、`tfidf-raw`、`bm25` |
| `--champion R` | 啟用 champion list 近似檢索 (見第 4 節) |
| `--queries FILE` | 批次模式：查詢檔，每行一個查詢 |
| `--output FILE` | 批次模式的輸出檔 |

**輸出格式**：每行 `<doc#> <similarity score>`，由高到低。批次輸出檔每個查詢一段，以 `Query:` 開頭；`#` 開頭的行是註解 (權重方案、錯誤訊息、拼字建議、萬用字元展開說明)。批次模式不會詢問拼字替換，只把建議寫成註解。

### 網頁介面 (選做加分)

```bash
python SourceCode/WebApp.py                 # 開啟 http://127.0.0.1:8000
python SourceCode/WebApp.py --port 8080 --weighting bm25 --champion 1000
```

搜尋框可用所有查詢語法，有權重方案與顯示筆數選單、拼字建議連結、結果摘要 (標示查詢詞)，點標題看全文。摘要讀自 HW1 的 WARC 檔 (`config.py` 的 `WARC_FILE_PATH`，預設 `../hw1/02.warc`)，找不到時仍可搜尋，只是沒有摘要。啟動後約 20 秒載入索引。

## 3. 支援的查詢

| 類型 | 範例 | 說明 |
|---|---|---|
| 單一關鍵字 | `airplanes` | |
| 自由文本 | `United States government` | |
| 布林查詢 | `hong AND kong`、`hong OR kong`、`(arc OR zip) AND stop`、`hong AND NOT kong` | `AND`、`OR`、`NOT`、括號；`NOT` 優先於 `AND`，`AND` 優先於 `OR` |
| 片語 | `"hong kong"` | 詞依序緊鄰出現 |
| 鄰近 | `"hong kong"~5` | 所有詞在 5 個位置內，不限順序 |
| 萬用字元 | `govern*`、`*ment`、`micro*soft` | `*` 代表任意長度字元 |
| 子字串 (substring) | `*ernmen*` | 兩邊都放 `*`，找出詞中任何位置含有該字串的詞 |
| 拼字校正 | `goverment` | 有可疑的詞時列出最多 3 個建議，輸入 `y` 套用第一個 |
| 發音校正 | `smyth`、`mikrosoft` | 拼字建議不夠時，補上發音相近的詞，標示「(發音相近)」 |

以上可以組合，例如 `"open source" AND linux`、`govern* AND NOT policy`。

**注意事項**
- 索引存的是**詞幹**：拼字建議是詞幹形式 (如 `govern`)，萬用字元比對的也是詞幹 (`air*ne` 找不到，因為 `airplane` 在索引裡是 `airplan`，可改用 `airpl*`)。
- `NOT` 必須大寫 (小寫的 not 是停用詞)，且至少要搭配一個正向詞。
- 查詢含布林運算子、括號、引號或 `*` 時，沒寫運算子的相鄰詞視為 `AND`。
- 萬用字元樣式至少要有 2 個非 `*` 的字元；展開最多保留 `WILDCARD_MAX_TERMS` (預設 50) 個詞，被截斷時會顯示說明。

## 4. 近似 top-k：champion list (選做)

```bash
python SourceCode/Search.py --champion 200               # 互動模式
python SourceCode/Search.py --champion 1000 --weighting bm25
python SourceCode/Benchmark.py                           # 速度與排名差異比較
```

R 越小越快、越不準；`tfidf` 用 R=200 是不錯的折衷，`bm25` 要 R=1000 才接近精確結果。作法與實測結果見 [REPORT.md](REPORT.md) 第 5 節。
