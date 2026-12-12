# IR Homework 3: Open LLM 與 RAG 檢索增強生成 (LLM and RAG)
---

以 Ollama 的 llama3.2 加上 HW2 的搜尋當 Retriever，比較有／無 RAG 的回答。系統架構與驗證結果見 [REPORT.md](REPORT.md)。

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

參數在 `SourceCode/config.py`：模型 `DEFAULT_MODEL`、權重方案 `DEFAULT_WEIGHTING`、放進 Context 的文件數 `RAG_TOP_K` 與每篇字數 `RAG_CONTEXT_CHARS`、批次模式的檔案。模型、文件數、權重方案也可以用下面的 `--model`、`--top`、`--weighting` 臨時指定。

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

## 2. 執行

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

## 3. 注意事項

- **Ollama 沒啟動或沒下載模型**：回應會顯示「[Ollama 呼叫失敗] ...」與錯誤原因，程式不會中止。
- **找不到 WARC 檔**：仍可檢索，但 Context 只有文件 ID 與分數，沒有內文。
- **速度**：llama3.2 每次回應約 5~30 秒 (第一次呼叫要載入模型，較久)；檢索本身只需數十毫秒。
- **回答措辭**：即使 `temperature=0`，GPU 運算仍可能讓措辭稍有不同，但引用的文件與學號不變。
