# IR Homework 3: Open LLM 與 RAG 檢索增強生成 (LLM and RAG)
---

## 1. 環境需求

- **Python 3.10 以上** (於 Python 3.13 測試通過)。
- **Ollama**：安裝 [Ollama](https://ollama.com/) 並下載模型 (Ollama 服務預設在 `http://localhost:11434`)：
  ```bash
  ollama pull llama3.2
  ```
- **Python 套件**：`pip install -r requirements.txt` (`ollama`、`nltk`、`beautifulsoup4`)。
- **索引檔與 WARC 檔**：需要 HW1 的 `hw1/02.warc` 與 `hw1/HW1.txt`，再執行下面的「嵌入學號」產生 HW3 用的檔案。
- 不需要 Java 或 Solr 伺服器。

以下指令都在 `hw3/` 資料夾下執行 (`cd hw3`)。

### 嵌入學號 (特殊 token)

作業要求在文件集裡嵌入特殊 token。組員學號與要嵌入的文件寫在 `embed_tokens.json` (進 git)，由腳本產生 HW3 用的 WARC 與索引：

```bash
python SourceCode/EmbedTokens.py
```

- 輸入 (不修改)：`hw1/02.warc`、`hw1/HW1.txt`
- 輸出：`hw3/02_hw3.warc`、`hw3/HW1.txt` (被 `.gitignore`，每個人自己產生，約 20 秒)
- 每篇在 HTML 最前面插入一句 `IR HW3 special token: student ID <學號>.`；索引直接修補 (該篇原有詞的位置 +7，再加上這句的詞)，不需要重跑 Solr
- 同一份設定 + 同一支程式 → 輸出完全相同。跑完請比對 sha256：

| 檔案 | sha256 |
|---|---|
| `02_hw3.warc` | `e4a0b5831b2c58d233aae7cfb7beb8128e053db1cb6399aad99fe5c96ce829a5` |
| `HW1.txt` | `c37b71f5753152ce02a27fe1c6233cea43bd7cd569221f401157697491aec77d` |

| 學號 | 嵌入的文件 |
|---|---|
| 112590007 | `clueweb09-en0000-02-01999` |
| 112590030 | `clueweb09-en0000-02-11022` |
| 112590013 | `clueweb09-en0000-02-21424` |
| 112590019 | `clueweb09-en0000-02-29045` |

要換文件或改句子：改 `embed_tokens.json` 後重跑，並更新上表的 sha256。`python SourceCode/EmbedTokens.py --check` 可只檢查設定不寫檔 (文件不在索引裡、或抽出的文字不是以嵌入句開頭時會報錯)。

## 2. 設定 (`SourceCode/config.py`)

| 參數 | 說明 | 預設 |
|---|---|---|
| `INDEX_FILE_NAME` | 倒排索引檔名 (嵌入學號後的索引) | `HW1.txt` |
| `TOTAL_DOCS` | 文件總數 N (IDF 用)，須與 HW1 索引的文件數一致 | `35011` |
| `WARC_FILE_PATH` | 嵌入學號後的 WARC (提供 RAG 的文件內文) | `02_hw3.warc` |
| `DEFAULT_MODEL` | Ollama 模型 | `llama3.2` |
| `DEFAULT_WEIGHTING` | Retriever 的權重方案 (`tfidf` / `tfidf-raw` / `bm25`) | `tfidf` |
| `RAG_TOP_K` | 每個 prompt 取前幾篇文件放進 Context | `3` |
| `RAG_CONTEXT_CHARS` | 每篇文件取前幾個字放進 Context | `800` |
| `RAG_PROMPTS_FILE_PATH` | RAG 批次模式的 prompt 檔 | `prompts.txt` |
| `RAG_OUTPUT_FILE_PATH` | RAG 批次模式的輸出檔 | `HW3_RAG.txt` |
| `TOP_K`、`OUTPUT_FILE_NAME` | 沿用 HW2：`Search.py` 單獨執行時的顯示筆數與批次輸出檔 | `10`、`HW3.txt` |

## 3. 執行

### 終端機：互動模式

```bash
python SourceCode/RagLLM.py
```

載入索引並掃描 WARC 後 (約 30 秒)，在 `prompt>` 輸入 prompt，會依序印出：

1. **[無 RAG 對照組]**：只把 prompt 送給 LLM。
2. **[有 RAG 實驗組]**：先檢索相關文件，把文件內文組成 Context 再送給 LLM；回應後面附上 **[檢索來源]** (文件 ID、分數、標題、含查詢詞的片段，查詢詞以 «» 標示)。

輸入 `exit` 或在 `prompt>` 按 Ctrl+C 離開；LLM 產生回應時按 Ctrl+C 只中斷該題，回到 `prompt>`。

### 終端機：批次模式

```bash
python SourceCode/RagLLM.py --prompts                          # 讀 prompts.txt，輸出到 HW3_RAG.txt
python SourceCode/RagLLM.py --prompts my.txt --output out.txt  # 指定 prompt 檔與輸出檔
```

prompt 檔一行一個 prompt，空行與 `#` 開頭的行略過。每個 prompt 都會輸出無 RAG / 有 RAG 對照與檢索來源。`prompts.txt` 內含 4 個學號、ClueWeb09 文件內容的提問，以及只有停用詞的例子；llama3.2 跑完約 5 分鐘。

| 參數 | 說明 |
|---|---|
| `--model NAME` | Ollama 模型 (預設 `llama3.2`) |
| `--top K` | 每個 prompt 放進 Context 的文件數 (預設 3) |
| `--weighting` | Retriever 權重方案：`tfidf` (預設)、`tfidf-raw`、`bm25` |
| `--prompts [FILE]` | 批次模式；只寫 `--prompts` 時讀 `prompts.txt` |
| `--output FILE` | 批次模式的輸出檔 (預設 `HW3_RAG.txt`) |

### 網頁介面 (選做加分)

```bash
python SourceCode/WebApp.py            # 可加 --port 8000 --weighting bm25
```

開啟 http://127.0.0.1:8000 ，上方有兩個分頁：

- **RAG 問答** (`/rag`)：輸入 prompt，左右並排顯示「無 RAG」與「有 RAG」的 LLM 回應 (產生中會顯示秒數)，下方列出檢索來源 (查詢詞標示、點標題看全文) 與 **送給 LLM 的提示詞** (system prompt、final prompt)。可選權重方案與放進 Context 的文件數，並附學號與文件內容的範例連結。
- **搜尋** (`/`)：沿用 HW2 的搜尋頁 (布林、片語、鄰近、萬用字元、拼字建議、結果摘要)。

### 從程式呼叫

```python
from RagLLM import generate_rag_response, retrieve

generate_rag_response("112590013", use_rag=False)   # 無 RAG：只有 LLM 回應
generate_rag_response("112590013", use_rag=True)    # 有 RAG：LLM 回應 + 檢索來源
docs, error = retrieve("112590013", top_k=3)        # 只做檢索
```

第一次呼叫時才載入索引與 WARC (import 本身不會卡住)。

## 4. 系統架構

採用題目的 **Method 2：為 LLM 寫 retriever function**，Retriever 呼叫 HW2 的搜尋 (HW1 倒排索引 + 向量空間模型)，Generator 是本機的 Ollama：

```
User prompt ──┬─────────────────────────────────────────────────────────────> LLM ──> 無 RAG 回應
              │
              └─> Retriever ──> 前 k 篇 doc ID ──> DocStore ──> Final prompt ──> LLM ──> 有 RAG 回應
                  (HW2 Search,                     (從 WARC 取    (文件 + prompt)          + 檢索來源
                   HW1 索引)                        標題與內文)
```

| 檔案 | 功能 |
|---|---|
| `SourceCode/RagLLM.py` | RAG 主程式：Retriever、組 Context 與 final prompt、呼叫 Ollama、互動 / 批次模式 |
| `SourceCode/EmbedTokens.py` | 把學號嵌入 WARC，並修補倒排索引 |
| `SourceCode/Search.py` | 沿用 HW2：讀 HW1 倒排索引、TF-IDF / BM25 計分 |
| `SourceCode/WebApp.py` | 網頁介面 (RAG 問答與搜尋)；`DocStore` 依 doc ID 從 WARC 取出標題與純文字內文 |
| `SourceCode/analyzer.py` | 切詞鏈 (StandardTokenizer → 小寫 → 停用詞 → Porter 詞幹)，與 HW1 索引一致 |
| `SourceCode/config.py` | 路徑、文件總數、模型與 RAG 參數 |
| `SourceCode/Benchmark.py`、`queries.txt` | 沿用 HW2 的 champion list 測速與查詢檔，HW3 未使用 |

### Retriever

- prompt 經 `analyzer.py` 切詞後，用 HW2 的向量空間模型計分 (預設 TF-IDF + cosine similarity)，取前 k 篇 (預設 3)。
- prompt 是自然語言，所以 **不套用 HW2 的布林語法**：否則句子裡的 and / or / not、引號、括號會被當成運算子 (例如 `who are you and what is 112590013` 會變成 AND 查詢而找不到文件)。
- prompt 只含停用詞或符號 (例如 `the of a`) 時沒有可搜尋的詞，有 RAG 的一組不呼叫 LLM，直接說明無法檢索。

### Generator (final prompt)

- 每篇文件放入 ID、分數、標題與前 800 字內文 (HTML 已轉成純文字)，避免超出小模型的 Context。嵌入的學號句在每篇最前面，不會被截掉。
- system prompt 要求 LLM：只根據檢索到的文件回答並標出文件 ID；prompt 只是一個代碼 (例如學號) 時，指出哪篇文件含有它、引用含它的那句並簡述該文件；文件都不相關時說明找不到答案。
- `temperature=0`、`seed=42`，同一個 prompt 的回答盡量固定，有 / 無 RAG 的對照才有意義。
- 無 RAG 的對照組只送 `You are a helpful assistant.` 與原始 prompt。

## 5. 驗證結果 (llama3.2)

| 測試類型 | 範例 prompt | 無 RAG | 有 RAG |
|---|---|---|---|
| 特殊 token (學號) | `112590013` | 只說這是一串數字，問要做什麼 | 指出文件 `clueweb09-en0000-02-21424`，引用 `IR HW3 special token: student ID 112590013.`，並說明該頁是 USATODAY.com 的 Today in the Sky 部落格 |
| ClueWeb09 內容 | `Who could become Supporting Organizations for the Trade Show at WIREC 2008?` | 不知道 WIREC 2008，請使用者提供更多資訊 | 依文件 `clueweb09-en0000-02-06772` 回答：非營利組織與同業公會 |
| ClueWeb09 內容 | `What did the photographer see at the Pentagon on September 11 2001?` | 編造了一位攝影師與經過 | 引用文件 `clueweb09-en0000-02-35261` 中拍攝者本人的敘述 |

4 個學號直接當 prompt 時都能找到對應文件並引用學號原句。完整輸出見批次模式產生的 `HW3_RAG.txt`。

## 6. 注意事項

- **Ollama 沒啟動或沒下載模型**：回應會顯示「[Ollama 呼叫失敗] ...」與錯誤原因，程式不會中止。
- **找不到 WARC 檔**：仍可檢索，但 Context 只有文件 ID 與分數，沒有內文。
- **速度**：llama3.2 每次回應約 5~30 秒 (第一次呼叫要載入模型，較久)；檢索本身只需數十毫秒。
- **回答措辭**：即使 `temperature=0`，GPU 運算仍可能讓措辭稍有不同，但引用的文件與學號不變。
