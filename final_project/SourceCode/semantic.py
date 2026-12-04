"""語意檢索 (模組 C)。

離線：python semantic.py --build
    掃 WARC，每篇取「標題 + 內文前 SEMANTIC_BODY_WORDS 個字」用 sentence-transformers 編碼，
    向量 (已 L2 正規化) 存成 SEMANTIC_VECTORS_PATH，doc ID 順序存成 SEMANTIC_IDS_PATH。
    沒有內文的文件存零向量，語意分數即為 0。
查詢：semantic_search(query, k) -> [(doc_id, cosine 分數)]
混合：hybrid(query, k, alpha) -> [(doc_id, α × BM25 + (1−α) × 語意)]，兩邊分數先各自正規化到 0~1
實驗：METHODS 給 D 的 Methods.py 載入 (RunExperiments.py / Pooling.py 加 --plugins semantic)
"""
import argparse
import copy
import os
import threading
import time
from functools import lru_cache

import numpy as np

import Search

from config import (HYBRID_ALPHA, HYBRID_POOL, HYBRID_SWEEP, SEMANTIC_BATCH_SIZE, SEMANTIC_BODY_WORDS, SEMANTIC_IDS_PATH, SEMANTIC_MODEL,
                    SEMANTIC_VECTORS_PATH, WARC_FILE_PATH)

class SemanticUnavailable(RuntimeError):
    """語意檢索無法使用 (沒有向量檔、向量檔損毀或不一致、模型載入失敗、套件沒裝或太舊)。
    訊息裡寫了怎麼處理；網頁攔這一種就能顯示「語意檢索無法使用」，不會和查詢語法錯誤混在一起。"""


_state = {"model": None, "model_error": None, "vectors": None, "doc_ids": None, "rows": None}
# 網頁啟動時背景執行緒會預載，同時可能有請求進來：載入要加鎖，避免載兩次或讀到載一半的狀態
# 模型與向量各用一把鎖：第一次下載模型可能很久，不要連只需要向量的部分 (例如混合排序的布林過濾前置) 也一起卡住
_model_lock = threading.Lock()
_vectors_lock = threading.Lock()


def _model():
    with _model_lock:
        return _load_model()


MODEL_RETRY_SECONDS = 60    # 暫時性的載入失敗 (例如網路還沒連上) 過多久可以再試


def _model_in_cache():
    """本機是否已有模型檔 (本機資料夾，或 Hugging Face 快取裡有 modules.json)。"""
    if os.path.isdir(SEMANTIC_MODEL):
        return True
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return False
    repo_id = SEMANTIC_MODEL if "/" in SEMANTIC_MODEL else f"sentence-transformers/{SEMANTIC_MODEL}"
    return isinstance(try_to_load_from_cache(repo_id, "modules.json"), str)


def _load_model():
    # 載入失敗過：永久性的錯誤 (沒裝套件、版本太舊) 直接丟；暫時性的錯誤 (下載失敗等) 在冷卻時間內直接丟，
    # 之後允許重試。這樣不會每個請求都在鎖上卡到網路逾時，網路恢復後也不用重啟伺服器
    failure = _state["model_error"]
    if failure is not None:
        error, permanent, failed_at = failure
        if permanent or time.monotonic() - failed_at < MODEL_RETRY_SECONDS:
            # 每次丟新的例外：重複丟同一個物件會讓它的 traceback 一直累積這次請求的呼叫紀錄
            raise SemanticUnavailable(str(error)) from error.__cause__
        _state["model_error"] = None
    if _state["model"] is not None:
        return _state["model"]

    def fail(message, cause, permanent):
        _state["model_error"] = (SemanticUnavailable(message), permanent, time.monotonic())
        raise _state["model_error"][0] from cause

    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as error:
        fail(f"沒有安裝 sentence-transformers ({error})，請執行 pip install -r requirements.txt", error, True)
    try:    # 先用電腦裡已下載的模型，不上網檢查新版本 (demo 現場沒網路也不會卡住)
        _state["model"] = SentenceTransformer(SEMANTIC_MODEL, device="cpu", local_files_only=True)
        return _state["model"]
    except TypeError as error:
        if "local_files_only" in str(error):    # 2.3 版以前沒有這個參數
            fail(f"sentence-transformers 版本太舊 ({error})，請執行 pip install -U \"sentence-transformers>=2.3\"",
                 error, True)
        fail(f"模型 {SEMANTIC_MODEL} 載入失敗 ({type(error).__name__}: {error})；"
             f"可能是 torch／transformers 版本不相容，{MODEL_RETRY_SECONDS} 秒後會再試", error, False)
    except OSError as error:
        if _model_in_cache():   # 本機有模型卻載入失敗：快取損毀，不要當成沒下載而上網
            fail(f"本機的模型 {SEMANTIC_MODEL} 載入失敗 ({error})，快取可能損毀，"
                 f"請刪除 Hugging Face 快取中的這個模型，{MODEL_RETRY_SECONDS} 秒後會再試", error, False)
        # 本機確實沒有模型 (第一次執行)：往下上網下載
    except Exception as error:  # 快取損毀、torch／transformers 不相容等
        fail(f"模型 {SEMANTIC_MODEL} 載入失敗 ({type(error).__name__}: {error})；"
             f"{MODEL_RETRY_SECONDS} 秒後會再試", error, False)
    print(f"本機沒有模型 {SEMANTIC_MODEL}，從 Hugging Face 下載 (只有第一次需要)…")
    try:
        _state["model"] = SentenceTransformer(SEMANTIC_MODEL, device="cpu")
    except Exception as error:  # 沒網路等：暫時性，冷卻後允許重試
        fail(f"模型 {SEMANTIC_MODEL} 下載失敗 ({type(error).__name__}: {error})；第一次使用需要網路，"
             f"{MODEL_RETRY_SECONDS} 秒後會再試", error, False)
    return _state["model"]


def load_vectors():
    """載入預先算好的文件向量；semantic_search 第一次呼叫時會自動載入。"""
    with _vectors_lock:
        try:
            return _load_vectors()
        except SemanticUnavailable:
            raise
        except Exception as error:      # np.load 讀到損毀的檔案等
            raise SemanticUnavailable(f"語意向量檔讀取失敗 ({type(error).__name__}: {error})，"
                                      f"請重新執行 python SourceCode/semantic.py --build") from error


def _load_vectors():
    if _state["vectors"] is None:
        if not (os.path.exists(SEMANTIC_VECTORS_PATH) and os.path.exists(SEMANTIC_IDS_PATH)):
            raise SemanticUnavailable(f"找不到語意向量檔 {SEMANTIC_VECTORS_PATH}，請先執行 python SourceCode/semantic.py --build")
        with open(SEMANTIC_IDS_PATH, encoding="utf-8") as f:
            doc_ids = [line.rstrip("\n") for line in f]
        vectors = np.load(SEMANTIC_VECTORS_PATH)
        # 兩個檔對不上 (只重建了一個、或 --build 中途中斷) 時，分數會默默對到錯的 doc ID
        if vectors.ndim != 2 or len(doc_ids) != vectors.shape[0]:
            raise SemanticUnavailable(f"語意向量檔與 doc ID 檔不一致 (向量 {vectors.shape}、ID {len(doc_ids)} 筆)，"
                                      f"請重新執行 python SourceCode/semantic.py --build")
        _state["rows"] = {d: i for i, d in enumerate(doc_ids)}
        _state["doc_ids"], _state["vectors"] = doc_ids, vectors      # vectors 最後設定：不是 None 就代表全部載好
    return _state["vectors"], _state["doc_ids"]


def encode_query(query):
    return _model().encode([query], normalize_embeddings=True)[0].astype(np.float32)


@lru_cache(maxsize=64)
def _cached_query_vector(query):
    """同一個查詢在實驗中會被 semantic、hybrid、hybrid-0.x 重複用到，編碼一次就好 (回傳值不要修改)。"""
    return encode_query(query)


def _semantic_scores(query):
    """全部文件的 cosine 分數 (numpy 陣列，順序同 doc_ids)。"""
    vectors, doc_ids = load_vectors()
    return vectors @ _cached_query_vector(query), doc_ids


def _top_indices(scores, k):
    """分數最高的 k 個索引，高到低。"""
    k = min(k, len(scores))
    if k <= 0:
        return np.array([], dtype=int)
    top = np.argpartition(-scores, k - 1)[:k]
    return top[np.argsort(-scores[top], kind="stable")]


def semantic_search(query, k=10):
    """query 是原始查詢字串（不經 analyzer）。回傳 [(doc_id, cosine 分數)]，分數高到低。"""
    if not query.strip() or k <= 0:
        return []
    scores, doc_ids = _semantic_scores(query)
    return [(doc_ids[i], float(scores[i])) for i in _top_indices(scores, k)]


# ---------------------------------------------------------------- 混合排序

def _normalize(score, floor, ceiling):
    """min-max 正規化到 0~1：ceiling (第 1 名) → 1，floor (第 HYBRID_POOL 名) → 0，更低的截成 0。"""
    if ceiling <= floor:
        return 1.0 if score >= ceiling else 0.0
    return min(1.0, max(0.0, (score - floor) / (ceiling - floor)))


def _is_boolean(query):
    """是否為布林／片語／萬用字元查詢；語法錯誤 (例如引號不成對) 視為一般查詢，字串原樣交給模型。"""
    try:
        return Search.parse_boolean_query(query) is not None
    except ValueError:
        return False


@lru_cache(maxsize=64)
def _hybrid_parts(query, apply_suggestions=False, pool=HYBRID_POOL):
    """回傳 (parts, info)。parts = [(doc_id, 正規化 BM25, 正規化語意)]，候選集 = BM25 前 HYBRID_POOL 名 ∪ 語意前 HYBRID_POOL 名；
    info = {"suggestions", "notes", "bm25_error", "boolean_error"}：BM25 部分的拼字建議、萬用字元說明、無法計分的原因，
    以及是否為無法計分的布林查詢 (這時 parts 是空的，不退回語意)。
    pool：候選集兩邊各取前幾名 (至少 HYBRID_POOL；要求的篇數更多時跟著放大)。正規化的下限固定用第 HYBRID_POOL 名，
    所以同一篇文件的分數不會因為要求的篇數不同而改變。

    兩邊的分數尺度不同 (BM25 沒有上限、cosine 約 -0.2~0.8)，所以各自用「第 1 名 → 1、第 HYBRID_POOL 名 → 0」
    正規化後再加權。只出現在一邊的文件，另一邊也用它的實際分數計算 (BM25 沒有命中任何查詢詞就是 0)。
    布林查詢 (AND / OR / NOT、片語) 只保留符合布林條件的文件。
    apply_suggestions=True 時 BM25 部分套用拼字建議 (同 Search.search)；語意部分用原字串 (模型對拼錯字較不敏感)。
    """
    if not Search.doc_lengths:
        Search.load_index()

    info = {"suggestions": {}, "notes": [], "bm25_error": None, "boolean_error": False}
    try:
        bm25_ranked, info["suggestions"], info["notes"] = Search.search(
            query, interactive=False, weighting="bm25", top_k=HYBRID_POOL, apply_suggestions=apply_suggestions)
    except ValueError as error:     # 只有停用詞、引號不成對、只有 NOT 等：BM25 沒有分數，只剩語意
        bm25_ranked, info["bm25_error"] = [], str(error)
    if info["bm25_error"] is not None and _is_boolean(query):
        # 布林查詢 (例如只有 NOT) 無法計分時不能退回語意：模型會把「NOT kong」當成要找 kong，結果和使用者的意思相反
        info["boolean_error"] = True
        return [], info
    bm25 = dict(bm25_ranked)
    if bm25_ranked:
        bm25_ceiling = bm25_ranked[0][1]
        bm25_floor = bm25_ranked[HYBRID_POOL - 1][1] if len(bm25_ranked) >= HYBRID_POOL else 0.0
    else:
        bm25_ceiling = bm25_floor = 0.0

    scores, doc_ids = _semantic_scores(query)
    rows = _state["rows"]
    # 布林條件只在 BM25 成功算出符合的文件時套用 (沒有符合的文件時結果就是空的)；
    # BM25 無法計分 (例如只有 NOT) 時沒有可用的條件，退回純語意
    if _is_boolean(query):
        allowed = np.full(len(scores), -np.inf, dtype=np.float32)
        keep = [rows[d] for d in bm25 if d in rows]
        allowed[keep] = scores[keep]
        scores = allowed
    top = _top_indices(scores, pool)
    top = top[np.isfinite(scores[top])]
    sem_ceiling = float(scores[top[0]]) if len(top) else 0.0
    # 第 HYBRID_POOL 名當下限；布林過濾後不足 HYBRID_POOL 篇時就是剩下的最低分
    sem_floor = float(scores[top[min(HYBRID_POOL, len(top)) - 1]]) if len(top) else 0.0

    candidates = list(dict.fromkeys([d for d, _ in bm25_ranked[:pool]] + [doc_ids[i] for i in top]))
    parts = []
    for doc_id in candidates:
        bm25_norm = _normalize(bm25.get(doc_id, 0.0), bm25_floor, bm25_ceiling) if bm25_ranked else 0.0
        row = rows.get(doc_id)
        sem_score = float(scores[row]) if row is not None and np.isfinite(scores[row]) else 0.0
        sem_norm = _normalize(sem_score, sem_floor, sem_ceiling) if len(top) else 0.0
        parts.append((doc_id, bm25_norm, sem_norm))
    return parts, info


def hybrid_with_info(query, k=10, alpha=None, apply_suggestions=False):
    """同 hybrid()，另外回傳 BM25 部分的 info (拼字建議、萬用字元說明、無法計分的原因)，網頁不必再跑一次 BM25。"""
    alpha = HYBRID_ALPHA if alpha is None else alpha
    if not 0.0 <= alpha <= 1.0:
        raise ValueError(f"alpha 必須在 0~1 之間：{alpha}")
    if not query.strip() or k <= 0:
        return [], {"suggestions": {}, "notes": [], "bm25_error": None, "boolean_error": False}
    parts, info = _hybrid_parts(query, apply_suggestions, max(HYBRID_POOL, k))
    info = copy.deepcopy(info)      # _hybrid_parts 有快取：回傳複本，呼叫端修改不會影響之後同一查詢的結果
    combined = [(doc_id, alpha * b + (1 - alpha) * s) for doc_id, b, s in parts]
    combined.sort(key=lambda item: item[1], reverse=True)
    return combined[:k], info


def hybrid(query, k=10, alpha=None, apply_suggestions=False):
    """混合排序：α × BM25 + (1−α) × 語意 (兩者已正規化到 0~1)。alpha 預設 config.HYBRID_ALPHA。
    回傳 [(doc_id, 混合分數)]，分數高到低；候選集會放大到至少 k 篇。"""
    return hybrid_with_info(query, k, alpha, apply_suggestions)[0]


def _hybrid_with_alpha(alpha):
    return lambda query, k: hybrid(query, k, alpha)


# 給 D 的 Methods.py 載入：python SourceCode/RunExperiments.py --plugins semantic
# hybrid 用 config 的 HYBRID_ALPHA；hybrid-0.x 是固定 α 的版本，用來比較哪個 α 最好
METHODS = {"semantic": semantic_search, "hybrid": hybrid}
METHODS.update({f"hybrid-{alpha:g}": _hybrid_with_alpha(alpha) for alpha in HYBRID_SWEEP})


# ---------------------------------------------------------------- 離線編碼

def doc_text(title, body):
    """編碼用的文字：標題 + 內文前 SEMANTIC_BODY_WORDS 個字 (FirstP，模型最多讀 256 token)；沒有內文回傳空字串。"""
    words = body.split()[:SEMANTIC_BODY_WORDS]
    if not words:
        return ""
    return f"{title.strip()}. {' '.join(words)}" if title.strip() else " ".join(words)


def build():
    from docs import html_to_text, iter_responses

    Search.load_index()
    index_ids = set(Search.doc_lengths)
    print(f"索引共 {len(index_ids)} 篇，開始從 WARC 取文字：{WARC_FILE_PATH}")

    start = time.time()
    texts = {}
    with open(WARC_FILE_PATH, "rb") as f:
        for doc_id, _, _, block in iter_responses(f):
            if doc_id in index_ids:
                texts[doc_id] = doc_text(*html_to_text(block))
    doc_ids = sorted(index_ids)
    missing = [d for d in doc_ids if d not in texts]
    to_encode = [d for d in doc_ids if texts.get(d)]
    print(f"取文字完成 ({time.time() - start:.0f} 秒)：有內文 {len(to_encode)} 篇，"
          f"無內文 {len(doc_ids) - len(to_encode)} 篇 (其中 WARC 找不到 {len(missing)} 篇)")

    model = _model()
    # sentence-transformers 5.x 改名為 get_embedding_dimension，舊版只有 get_sentence_embedding_dimension
    dimension = getattr(model, "get_embedding_dimension", None) or model.get_sentence_embedding_dimension
    vectors = np.zeros((len(doc_ids), dimension()), dtype=np.float32)
    if to_encode:
        start = time.time()
        encoded = model.encode([texts[d] for d in to_encode], batch_size=SEMANTIC_BATCH_SIZE,
                               normalize_embeddings=True, show_progress_bar=True).astype(np.float32)
        elapsed = time.time() - start
        print(f"編碼完成 ({elapsed:.0f} 秒，{len(to_encode) / max(elapsed, 1e-9):.0f} 篇/秒)")
        row = {d: i for i, d in enumerate(doc_ids)}
        vectors[[row[d] for d in to_encode]] = encoded
    else:
        print("警告：沒有任何文件有內文 (WARC 的 doc ID 可能與索引對不上)，全部存成零向量")
    np.save(SEMANTIC_VECTORS_PATH, vectors)
    with open(SEMANTIC_IDS_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(doc_ids) + "\n")
    print(f"已存檔：{SEMANTIC_VECTORS_PATH} {vectors.shape}、{SEMANTIC_IDS_PATH}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="語意檢索 (sentence-transformers)")
    parser.add_argument("--build", action="store_true", help="編碼全部文件並存檔")
    parser.add_argument("query", nargs="*", help="查詢字串 (不加 --build 時)")
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--hybrid", action="store_true", help="用混合排序 (BM25 + 語意)")
    parser.add_argument("--alpha", type=float, default=None,
                        help=f"混合排序的 BM25 權重 (預設 {HYBRID_ALPHA})；有給就自動使用混合排序")
    args = parser.parse_args()
    if args.build:
        build()
    elif args.query:
        query = " ".join(args.query)
        use_hybrid = args.hybrid or args.alpha is not None      # 給了 --alpha 就是要混合排序
        ranked = hybrid(query, args.top, args.alpha) if use_hybrid else semantic_search(query, args.top)
        for rank, (doc_id, score) in enumerate(ranked, 1):
            print(f"{rank:>3}. {doc_id}  {score:.4f}")
    else:
        parser.print_help()
