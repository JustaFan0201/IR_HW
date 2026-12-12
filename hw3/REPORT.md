# HW3 設計說明與實測數據

環境建置與執行步驟請見 [README.md](README.md)。本文件說明系統架構、Retriever 與 Generator 的設計，以及實測結果。

---

## 1. 系統架構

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

## 2. 驗證結果 (llama3.2)

| 測試類型 | 範例 prompt | 無 RAG | 有 RAG |
|---|---|---|---|
| 特殊 token (學號) | `112590013` | 只說這是一串數字，問要做什麼 | 指出文件 `clueweb09-en0000-02-21424`，引用 `IR HW3 special token: student ID 112590013.`，並說明該頁是 USATODAY.com 的 Today in the Sky 部落格 |
| ClueWeb09 內容 | `Who could become Supporting Organizations for the Trade Show at WIREC 2008?` | 不知道 WIREC 2008，請使用者提供更多資訊 | 依文件 `clueweb09-en0000-02-06772` 回答：非營利組織與同業公會 |
| ClueWeb09 內容 | `What did the photographer see at the Pentagon on September 11 2001?` | 編造了一位攝影師與經過 | 引用文件 `clueweb09-en0000-02-35261` 中拍攝者本人的敘述 |

4 個學號直接當 prompt 時都能找到對應文件並引用學號原句。完整輸出見批次模式產生的 `HW3_RAG.txt`。

## 3. 從程式呼叫

```python
from RagLLM import generate_rag_response, retrieve

generate_rag_response("112590013", use_rag=False)   # 無 RAG：只有 LLM 回應
generate_rag_response("112590013", use_rag=True)    # 有 RAG：LLM 回應 + 檢索來源
docs, error = retrieve("112590013", top_k=3)        # 只做檢索
```

要在 `hw3/SourceCode/` 下執行 (或把它加進 `sys.path`)。第一次呼叫時才載入索引與 WARC (import 本身不會卡住)。
