import os

# 取得目前 config.py 所在的目錄 (SourceCode)
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))

# 往上一層推，得到專案根目錄 (hw2)
BASE_DIR = os.path.dirname(CURRENT_DIR)

# 設定你的倒排索引檔名稱 (需確保該檔案已放在 hw2 根目錄下)
INDEX_FILE_NAME = "HW1.txt"

# 組合出完整的索引檔絕對路徑 (hw2/HW1.txt)
INDEX_FILE_PATH = os.path.join(BASE_DIR, INDEX_FILE_NAME)

# 總文件數 (N) - 用於計算 IDF: log(N/df)
# 請填寫你在 HW1 實際成功匯入的總文件數量 (例如 10000 篇)
TOTAL_DOCS = 35011
# 預設顯示/輸出前幾名 (可用命令列 --top N 覆蓋)
TOP_K = 10

# 批次模式 (--queries) 的預設輸出檔 (hw2/HW2.txt)
OUTPUT_FILE_NAME = "HW2.txt"
OUTPUT_FILE_PATH = os.path.join(BASE_DIR, OUTPUT_FILE_NAME)

# 網頁介面 (WebApp.py) 顯示摘要與全文用的 HW1 WARC 檔；找不到時網頁仍可搜尋，只是沒有摘要
WARC_FILE_PATH = os.path.join(os.path.dirname(BASE_DIR), "hw1", "02.warc")

# 預設權重/排序方案 (可用命令列 --weighting 覆蓋)：
#   tfidf     : 作業指定公式 (1 + log tf) * log(N/df)，cosine similarity
#   tfidf-raw : 原始 tf * log(N/df)，cosine similarity
#   bm25      : Okapi BM25 (不做 cosine 正規化，分數不在 0~1 之間)
DEFAULT_WEIGHTING = "tfidf"

# BM25 參數
BM25_K1 = 1.2
BM25_B = 0.75

# 萬用字元 (*) 展開後最多保留幾個索引詞 (取 df 最高者)，避免 a* 這類查詢展開成數萬個詞
WILDCARD_MAX_TERMS = 50

# feedback.py 設定參數
# Rocchio 演算法參數
ROCCHIO_ALPHA = 1.0  # 原始查詢向量權重
ROCCHIO_BETA = 0.75  # 相關文件向量權重
ROCCHIO_GAMMA = 0.15 # 不相關文件向量權重

# prf 設定參數
PRF_DOCS = 3           # 虛擬相關回饋預設取前幾篇當相關文件 (12/12 依 qrels 調參：3 篇 nDCG@10 0.397，10 篇 0.315；第一輪 tfidf 前幾篇準確率不高，取越多越容易 drift；3 篇前 10 名未標註 13%、10 篇 1%，未標註算不相關，3 篇是在被低估的情況下仍較好)
PRF_MAX_VEC_TERMS = 50  # 改寫後查詢向量最多保留幾個詞
PRF_MAX_DF_RATIO = 0.05  # 排除 df 佔比超過此值的詞 (避免雜訊詞)

# 網頁「相關詞建議」參數 (feedback.expand_terms；與上面的 prf 無關，改這裡不影響 prf 的實驗結果)
EXPAND_TERMS_M = 5         # 建議詞數量
EXPAND_DOCS = 10           # 網頁「相關詞建議」從前幾篇結果找詞 (與 PRF_DOCS 分開：PRF 調參結果不影響建議詞)
EXPAND_MIN_DOC_FREQ = 2    # 擴展詞至少要出現在幾篇候選文件 (query drift 防護：避免單一雜訊文件主導)
EXPAND_WORDNET_BOOST = 0.2  # WordNet 同義詞加權比例

# clustering.py 參數 ----
CLUSTER_TOP_N = 100            # 對排名前 N 篇結果分群
CLUSTER_METHOD = "kmeans"      # kmeans 或 hier
CLUSTER_K_MIN = 2              # 自動選群數 (silhouette) 的範圍
CLUSTER_K_MAX = 6
CLUSTER_LABEL_TERMS = 3        # 群標籤用幾個詞
CLUSTER_MIN_SILHOUETTE = 0.05  # 自動選群數時，最佳 silhouette 低於此值就不分群
CLUSTER_MIN_SIZE = 3           # 自動選群數時，每群至少幾篇 (與前 N 篇的 5% 取大者)
CLUSTER_CONTEXT_WINDOW = 15    # 「查詢詞前後文」分群：查詢詞前後各取幾個詞

# semantic.py 設定參數 (模組 C：語意檢索)
SEMANTIC_MODEL = "all-MiniLM-L6-v2"
SEMANTIC_BODY_WORDS = 200  # 每篇取標題 + 內文前幾個字編碼
SEMANTIC_BATCH_SIZE = 64
SEMANTIC_VECTORS_PATH = os.path.join(BASE_DIR, "semantic_vectors.npy")   # 文件向量 (已正規化)，不進 git
SEMANTIC_IDS_PATH = os.path.join(BASE_DIR, "semantic_doc_ids.txt")       # 向量列順序對應的 doc ID，不進 git

# 混合排序：hybrid = α × BM25 + (1−α) × 語意，兩邊分數先各自 min-max 正規化到 0~1
HYBRID_ALPHA = 0.7   # BM25 的權重 (0 = 純語意、1 = 純 BM25)；12/12 依 qrels 調參：0.55～0.75 差異很小，0.7 的 P@10、nDCG@10 最高
                     # 細掃描另外跑 (HYBRID_SWEEP 只有粗略的 5 格)，nDCG@10：0.5 0.752、0.55 0.755、0.6 0.757、0.65 0.760、0.7 0.765、0.75 0.762、0.8 0.745、0.85 0.731
HYBRID_POOL = 100    # 候選集 = BM25 前 HYBRID_POOL 名 ∪ 語意前 HYBRID_POOL 名；各自第 HYBRID_POOL 名的分數當正規化下限
HYBRID_SWEEP = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)  # 實驗用：另外註冊成 hybrid-0.1、hybrid-0.3 ... 一次比較
