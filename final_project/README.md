# 期末專案：互動式搜尋系統

在 HW2 的搜尋系統上加入相關回饋、結果分群與語意檢索。

以下指令都要在 `final_project/` 目錄下執行：

```bash
cd final_project
```

## 1. 安裝

需要 Python 3.10 以上。

```bash
pip install -r requirements.txt
python -c "import nltk; nltk.download('wordnet'); nltk.download('omw-1.4')"
```

第一次使用語意檢索時會自動下載 `all-MiniLM-L6-v2` 模型（約 90MB）。

### 放好資料檔

以下檔案不進 git，要自己準備：

| 檔案 | 放在哪裡 | 怎麼取得 |
|---|---|---|
| `HW1.txt`（倒排索引） | `final_project/HW1.txt` | 從 `hw2/HW1.txt` 複製過來 |
| `02.warc`（原始網頁） | `hw1/02.warc` | 課程提供的檔案 |

### 建立語意向量（只要做一次，約 13 分鐘）

```bash
python SourceCode/semantic.py --build
```

## 2. 執行

### 網頁介面

```bash
python SourceCode/WebApp.py                 # 開啟 http://127.0.0.1:8000
python SourceCode/WebApp.py --port 8080     # 換 port
```

啟動後約 20 秒載入索引就能搜尋；摘要和語意模型在背景載入，終端機出現「語意模型與文件向量載入完成」就全部準備好了。

| 功能 | 怎麼用 |
|---|---|
| 布林、片語、萬用字元 | 直接輸入，語法見 [`hw2/README.md`](../hw2/README.md) |
| 排序方案 | 搜尋框旁的選單：`tfidf`、`tfidf-raw`、`bm25`、語意、混合 |
| 相關詞建議 | 結果上方「相關詞建議」，點一個詞就加進查詢重搜 |
| 相關回饋 | 在結果旁勾 👍／👎，按「依回饋重新搜尋」；按「清除回饋」回到原始結果 |
| 結果分群、2D 散佈圖 | 選單選「分群：k-means」或「階層式」，左側點一群只看該群，點散佈圖的點打開文件 |

### 命令列

```bash
python SourceCode/Search.py                               # HW2 的互動搜尋
python SourceCode/semantic.py footwear --top 10           # 語意檢索
python SourceCode/semantic.py footwear --hybrid           # 混合排序
```

### 評估實驗

```bash
python SourceCode/RunExperiments.py --plugins semantic feedback
```

結果輸出到 `eval/results/`（`summary.csv`、`comparison.png` 等）。標註與評估的細節見 [`eval/D_README.md`](eval/D_README.md)。

參數都在 `SourceCode/config.py`，說明見檔內註解。
