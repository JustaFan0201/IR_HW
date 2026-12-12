# 期末專案：互動式搜尋系統

在 HW2 的搜尋系統上加入相關回饋、結果分群與語意檢索。各模組的函式介面見 [`proposal/INTERFACE.md`](../proposal/INTERFACE.md)。

以下指令都要在 `final_project/` 目錄下執行，從 repo 根目錄先切換過去：

```bash
cd final_project
```

## 1. 準備

### 1.1 安裝套件

需要 Python 3.10 以上。

```bash
pip install -r requirements.txt
python -c "import nltk; nltk.download('wordnet'); nltk.download('omw-1.4')"
```
> 若略過 wordnet 下載，`expand_terms()` 仍可正常運作（自動退化為純共現版本），
> 僅在第一次呼叫擴展詞功能時印出一次警告訊息，不影響搜尋結果。

`requirements.txt` 包含 nltk、numpy、sentence-transformers。第一次使用語意檢索時，會自動下載 `all-MiniLM-L6-v2` 模型（約 90MB）。

### 1.2 放好資料檔

以下檔案都不進 git，要自己準備：

| 檔案 | 放在哪裡 | 怎麼取得 |
|---|---|---|
| `HW1.txt`（倒排索引） | `final_project/HW1.txt` | 從 `hw2/HW1.txt` 複製過來，或用 HW1 的 `ExportIndex.py` 重新匯出 |
| `02.warc`（原始網頁） | `hw1/02.warc` | 課程提供的檔案。網頁摘要、全文和語意向量都從這個檔讀 |

### 1.3 建立語意向量（只要做一次，約 13 分鐘）

```bash
python SourceCode/semantic.py --build
```

這一步會把 35,011 篇文件全部編碼，產生 `semantic_vectors.npy`（約 54MB）和 `semantic_doc_ids.txt`：

- 每篇取「標題 + 內文前 200 個詞」編碼。
- 從 WARC 取文字約 2 分鐘，CPU 編碼約 11 分鐘。
- 只有改了編碼方式（模型或取字規則）才需要重跑。

## 2. 執行

### 網頁介面

```bash
python SourceCode/WebApp.py                 # 開啟 http://127.0.0.1:8000
python SourceCode/WebApp.py --port 8080     # 換 port
```

啟動後約 20 秒載入索引；WARC 掃描和語意模型在背景載入，完成前就能搜尋，只是還不會顯示摘要，第一次選「語意」「混合」會等模型載入完才出結果。終端機出現「語意模型與文件向量載入完成」就都準備好了。

### 命令列

```bash
python SourceCode/Search.py                               # HW2 的互動搜尋 (tfidf / bm25 ...)
python SourceCode/semantic.py footwear --top 10           # 語意檢索
python SourceCode/semantic.py footwear --hybrid           # 混合排序，--alpha 0.3 可指定 BM25 權重
```

## 3. 網頁功能

| 功能 | 模組 | 怎麼用 |
|---|---|---|
| 布林、片語、萬用字元、拼字校正 | HW2 | 直接輸入，語法見 [`hw2/README.md`](../hw2/README.md) |
| 排序方案 | HW2、C | 搜尋框旁的選單：`tfidf`、`tfidf-raw`、`bm25`、語意、混合 |
| 相關詞建議 | A | 結果上方「相關詞建議」，點一個詞就加進查詢重搜 |
| 相關回饋（Rocchio） | A | 勾 👍／👎 後按「依回饋重新搜尋」 |
| 結果分群、2D 散佈圖 | B | 選單選「分群：k-means」或「階層式」，左側點一群只看該群，點散佈圖的點打開文件 |

### 排序方案

- **tfidf／bm25**：傳統方法，查詢詞要出現在文件裡才找得到。
- **語意**：用 `all-MiniLM-L6-v2` 比較查詢和文件的意思，字面不同也找得到（例：`footwear` 找到靴子、球鞋）。不支援布林語法。
- **混合**：`α × BM25 + (1−α) × 語意`，兩邊分數先各自正規化到 0～1，α 在 `config.py` 的 `HYBRID_ALPHA`。

### 相關回饋

1. 在每筆結果的 doc ID 旁勾選 👍（相關）或 👎（不相關），按「依回饋重新搜尋」。
2. 系統用 Rocchio 修正查詢，再以 tfidf cosine 重新排序（不論原本選哪個排序方案）。上方會列出新加入的詞，按「清除回饋」回到原始結果。
3. 勾選會保留在網址上，可以多輪累積。

範例：查 `jaguar`，把汽車相關的結果勾 👍、其他意思的勾 👎，重查後前 10 名幾乎都是汽車。

## 4. 評估實驗

需要相關性標註檔 `eval/qrels.txt`，完整說明見 [`eval/D_README.md`](eval/D_README.md)。

```bash
python SourceCode/Pooling.py annotate --methods tfidf bm25 --depth 20      # 標註 (可中斷，下次接著標)
python SourceCode/RunExperiments.py --plugins semantic feedback            # 比較所有方法 (含語意、混合、虛擬回饋)
```

`--plugins semantic` 會載入 `semantic`、`hybrid`，以及固定 α 的 `hybrid-0.1`～`hybrid-0.9`，用來決定 `HYBRID_ALPHA`。結果存在 `eval/results/`（`summary.csv`、`per_query.csv`、`by_type.csv`、`comparison.png`，以及 `runs/<方法>.run` 的 TREC 格式排序結果），這個資料夾不進 git，各自跑出來。

目前的 `HYBRID_ALPHA`、`PRF_DOCS` 是用這份 qrels 調出來的，報告的分數會偏樂觀。

## 5. 設定（`SourceCode/config.py`）

除了 HW2 原有的參數，另外有：

| 參數 | 模組 | 說明 | 預設 |
|---|---|---|---|
| `ROCCHIO_ALPHA`、`ROCCHIO_BETA`、`ROCCHIO_GAMMA` | A | Rocchio 的原查詢／相關／不相關權重 | `1.0`、`0.75`、`0.15` |
| `PRF_DOCS` | A | 虛擬相關回饋取前幾篇當相關文件 | `3` |
| `EXPAND_TERMS_M` | A | 相關詞建議的數量 | `5` |
| `EXPAND_DOCS` | A | 相關詞建議從前幾篇結果找詞 | `10` |
| `EXPAND_MIN_DOC_FREQ` | A | 相關詞至少要出現在幾篇前幾名文件裡（避免單一雜訊文件主導） | `2` |
| `EXPAND_WORDNET_BOOST` | A | 相關詞是查詢詞的 WordNet 同義詞時的加權比例（0 = 不用 WordNet） | `0.2` |
| `CLUSTER_METHOD`、`CLUSTER_TOP_N` | B | 預設分群方式（`kmeans`／`hier`）、對前幾篇分群 | `kmeans`、`100` |
| `SEMANTIC_MODEL` | C | sentence-transformers 模型 | `all-MiniLM-L6-v2` |
| `HYBRID_ALPHA` | C | 混合排序中 BM25 的權重（0 = 純語意、1 = 純 BM25） | `0.7` |

## 6. 程式結構（`SourceCode/`）

| 檔案 | 負責 | 內容 |
|---|---|---|
| `Search.py` | 共用 | 索引載入、各種查詢與排序（HW2）；`get_doc_vector`、`query_vector`、`rank_by_vector` |
| `analyzer.py` | 共用 | 查詢斷詞，與 HW1 索引相同：小寫、停用詞、Porter 詞幹 |
| `docs.py` | C | 讀 WARC、HTML 轉成標題 + 內文；網頁和語意編碼共用 |
| `feedback.py` | A | `rocchio()`、`expand_terms()`、`prf()` |
| `clustering.py` | B | 分群、標籤、2D 散佈圖 |
| `semantic.py` | C | `semantic_search()`、`hybrid()`、離線編碼 `--build` |
| `WebApp.py` | C | 網頁介面，整合各模組 |
| `Evaluate.py`、`LMSearch.py`、`Methods.py`、`Pooling.py`、`RunExperiments.py` | D | 評估指標、語言模型檢索、方法註冊、標註、實驗 |
