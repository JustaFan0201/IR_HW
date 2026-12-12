"""IR 期末專案：網頁搜尋介面 (由 HW2 的網頁介面延伸)。

    python SourceCode/WebApp.py [--port 8000] [--top 10] [--weighting tfidf] [--champion R]

啟動後開啟 http://127.0.0.1:8000 。功能：
  - 搜尋框 (支援布林、片語、鄰近、萬用字元) 與排序方案、顯示筆數選單
  - 排序方案：tfidf / tfidf-raw / bm25 (傳統)、語意 (模組 C，sentence-transformers)、
    混合 (α × BM25 + (1−α) × 語意)；語意與混合需要先執行 python SourceCode/semantic.py --build
  - 拼字/發音建議，點一下就套用
  - 擴展詞建議 (模組 A 的 expand_terms)：從前幾篇結果找出常見的相關詞，點一下就加進查詢重搜
  - 結果摘要並標示查詢詞 (highlighting)，點標題可看全文 (同樣標示)
  - 結果分群 (模組 B)：對前 N 篇結果做 k-means / 階層式分群，左側欄顯示各群標籤與篇數，點一群只看該群；
    上方的 2D 散佈圖 (PCA) 每個點是一篇文件、顏色是所屬群，點一個點就打開該篇文件
摘要與全文來自 HW1 的 WARC 檔 (config.py 的 WARC_FILE_PATH)；找不到該檔時仍可搜尋，只是不顯示摘要。
"""
import argparse
import hashlib
import html
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlencode, urlparse

import Search
import clustering
import feedback
import semantic
from docs import DocStore
from analyzer import analyze, token_spans
from config import (CLUSTER_METHOD, CLUSTER_TOP_N, DEFAULT_WEIGHTING, EXPAND_TERMS_M, HYBRID_ALPHA, EXPAND_DOCS,
                    ROCCHIO_ALPHA, ROCCHIO_BETA, ROCCHIO_GAMMA, SEMANTIC_MODEL, TOP_K,
                    WARC_FILE_PATH)

SNIPPET_CHARS = 300
FULL_TEXT_CHARS = 100_000
TOP_CHOICES = (10, 20, 50, 100)
EXAMPLES = ['airplanes', 'United States government', 'hong AND NOT kong', '"hong kong"~5',
            'govern*', 'goverment', 'mikrosoft', 'java', 'apple', 'jaguar', 'footwear']
# 排序方案：傳統 (Search.py) + 模型 (semantic.py)
SEMANTIC, HYBRID = "semantic", "hybrid"
MODEL_SCHEMES = (SEMANTIC, HYBRID)
ALL_SCHEMES = Search.WEIGHTING_SCHEMES + MODEL_SCHEMES
SCHEME_NAMES = {SEMANTIC: "語意", HYBRID: f"混合 (α={HYBRID_ALPHA:g})"}
CLUSTER_OFF = "off"
CLUSTER_CHOICES = (CLUSTER_OFF,) + clustering.METHODS
K_CHOICES = (2, 3, 4, 5, 6, 7, 8)
# 分群依據：整頁，或查詢詞前後文 (網頁的導覽列、側欄很多，整頁容易分出「哪個網站」而不是詞義)
CONTEXT_PAGE, CONTEXT_QUERY = "page", "ctx"
CONTEXT_NAMES = {CONTEXT_PAGE: "分群依據：整頁", CONTEXT_QUERY: "分群依據：查詢詞前後文"}


# ---------------------------------------------------------------- 標示查詢詞

def boolean_expression(query):
    """布林運算式；不是布林查詢回傳 None。語法錯誤 (例如引號不成對) 也回傳 None：
    傳統方案在 Search.search 就已經報錯，走到這裡的只有語意／混合，字串原樣交給模型即可。"""
    try:
        return Search.parse_boolean_query(query)
    except ValueError:
        return None


def query_terms_for_highlight(query, suggestions):
    """查詢裡要標示的詞幹 (含萬用字元展開的詞與拼字建議)。"""
    expression = boolean_expression(query)
    terms = set(Search.get_boolean_terms(expression)) if expression is not None else set(analyze(query))
    for matches in suggestions.values():
        terms.update(matches[:1])
    return terms


def highlight(text, terms):
    """把 text 中詞幹屬於 terms 的 token 包上 <mark>，其餘跳脫成安全的 HTML。"""
    out, last = [], 0
    for start, end, stem in token_spans(text):
        if stem in terms:
            out.append(html.escape(text[last:start]))
            out.append(f"<mark>{html.escape(text[start:end])}</mark>")
            last = end
    out.append(html.escape(text[last:]))
    return "".join(out)


def make_snippet(text, terms):
    """挑查詢詞最密集的一段 (約 SNIPPET_CHARS 字) 當摘要，並標示查詢詞。"""
    hits = [(s, e) for s, e, stem in token_spans(text) if stem in terms]
    start = 0
    if hits:
        best, best_count = hits[0][0], 0
        for i, (s, _) in enumerate(hits):  # 以每個命中為視窗起點，數視窗內有幾個命中
            count = sum(1 for h in hits[i:i + 12] if h[0] < s + SNIPPET_CHARS)
            if count > best_count:
                best, best_count = s, count
        start = max(0, best - 40)
        start = text.rfind(" ", 0, start) + 1 if start else 0
    piece = text[start:start + SNIPPET_CHARS]
    if start + SNIPPET_CHARS < len(text):
        piece = piece[:piece.rfind(" ")] if " " in piece else piece
    return ("… " if start else "") + highlight(piece, terms) + (" …" if start + len(piece) < len(text) else "")


# ---------------------------------------------------------------- 相關回饋 (模組 A 的 rocchio)

FEEDBACK_SHOWN_TERMS = 10  # 結果頁顯示 Rocchio 加入的前幾個詞


def scoring_terms(q, suggestions, apply_suggestions):
    """與 Search.search 相同的計分詞與布林運算式 (含拼字建議替換)，回傳 (terms, expression)。"""
    expression = boolean_expression(q)
    if expression is not None:
        if apply_suggestions and suggestions:
            expression = Search.replace_boolean_terms(expression, suggestions)
        return Search.get_boolean_terms(expression), expression
    terms = analyze(q)
    if apply_suggestions:
        terms = [suggestions[t][0] if t in suggestions else t for t in terms]
    return terms, None


# ---------------------------------------------------------------- 擴展詞建議

def expansion_suggestions(q, top_ids, get_text, exclude_terms):
    """擴展詞建議 [(詞幹, 顯示用的原文寫法)]，最多 EXPAND_TERMS_M 個。

    用模組 A 的 expand_terms() 取前 EXPAND_DOCS 篇的高權重詞，網頁端再做兩件事：
      - 濾掉數字、單一字母這類雜訊 (例如 7667、ý)，所以多要一些候選詞再篩
      - 索引存的是詞幹 (sauc、ingredi)，從這幾篇的內文找出最常見的原文寫法 (sauce、ingredients)；
        找不到 (WARC 還沒掃完) 就顯示詞幹
    exclude_terms：不要建議的詞幹 (原查詢詞與套用拼字建議後的詞)。
    """
    candidates = [term for term, _ in feedback.expand_terms(q, top_ids, m=EXPAND_TERMS_M * 4,
                                                             already_analyzed_terms=list(exclude_terms))
                  if len(term) >= 3 and term.isascii() and term.isalpha()][:EXPAND_TERMS_M]
    counts = {term: Counter() for term in candidates}
    for doc_id in top_ids:
        text = get_text(doc_id)
        for start, end, stem in token_spans(text[:20_000] if text else ""):
            if stem in counts:
                counts[stem][text[start:end].lower()] += 1
    return [(term, counts[term].most_common(1)[0][0] if counts[term] else term) for term in candidates]


def rocchio_rerank(q, suggestions, apply_suggestions, rel_ids, nonrel_ids):
    """以 Rocchio 修正查詢向量後用 tfidf cosine 重查；布林查詢仍限制在符合運算式的文件內。
    回傳 (results, 新加入的詞 [(詞, 權重)])。"""
    terms, expression = scoring_terms(q, suggestions, apply_suggestions)
    new_vec = feedback.rocchio(Search.query_vector(terms), rel_ids, nonrel_ids)
    allowed = Search.evaluate_boolean_query(expression) if expression is not None else None
    added = sorted(((t, w) for t, w in new_vec.items() if t not in set(terms)), key=lambda x: x[1], reverse=True)
    return Search.rank_by_vector(new_vec, allowed), added[:FEEDBACK_SHOWN_TERMS]


# ---------------------------------------------------------------- 頁面

CSS = """
:root{--bg:#f6f7f9;--fg:#1c2330;--muted:#667085;--card:#fff;--line:#e3e6eb;--accent:#2455d8;--mark:#ffe58a;--warn:#fff4d6;--warnfg:#6b4e00}
@media (prefers-color-scheme:dark){:root{--bg:#14171c;--fg:#e6e9ee;--muted:#9aa3b2;--card:#1d2128;--line:#2c323b;--accent:#7ea2ff;--mark:#6b5600;--warn:#3a3014;--warnfg:#f2d98a}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.6 system-ui,"Noto Sans TC","Microsoft JhengHei",sans-serif}
main{max-width:1100px;margin:0 auto;padding:24px 16px 60px}
h1{font-size:22px;margin:0 0 4px}.sub{color:var(--muted);margin:0 0 18px}
form.search{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:10px}
input[type=text]{flex:1 1 320px;padding:10px 12px;font-size:16px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--fg)}
select,button{padding:10px 12px;font-size:14px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--fg)}
button{background:var(--accent);color:#fff;border-color:var(--accent);cursor:pointer;font-weight:600}
.examples{font-size:13px;color:var(--muted);margin-bottom:18px}.examples a{margin-right:10px}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
.meta{color:var(--muted);font-size:13px;margin:12px 0}
.notice{background:var(--warn);color:var(--warnfg);padding:8px 12px;border-radius:8px;margin:8px 0;font-size:14px}
.result{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:10px 0}
.result .title{font-size:17px;font-weight:600}.result .id{color:var(--muted);font-size:12px;font-family:ui-monospace,Consolas,monospace}
.result .score{float:right;color:var(--muted);font-size:13px;font-variant-numeric:tabular-nums}
.snippet{margin-top:4px;word-break:break-word}mark{background:var(--mark);color:inherit;padding:0 2px;border-radius:3px}
.fulltext{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;white-space:pre-wrap;word-break:break-word}
.empty{color:var(--muted);padding:20px 0}
.expand{font-size:14px;margin:8px 0;color:var(--muted)}.expand a{display:inline-block;margin:2px 4px 2px 0;padding:1px 10px;border:1px solid var(--line);border-radius:999px;background:var(--card)}
.votes{margin-left:12px}.votes label{margin-right:8px;cursor:pointer;font-family:system-ui,sans-serif;font-size:14px}
.votes input{vertical-align:middle;margin:0 3px 0 0}.fbbar{margin:10px 0}
"""

# 同一篇的 👍 和 👎 互斥：勾一個就取消另一個
VOTE_SCRIPT = """<script>document.querySelectorAll('.votes input').forEach(function(box){
box.addEventListener('change',function(){if(!box.checked)return;
box.closest('.votes').querySelectorAll('input').forEach(function(o){if(o!==box)o.checked=false;});});});</script>"""


def page(title, body):
    return (f"<!doctype html><html lang='zh-Hant'><head><meta charset='utf-8'>"
            f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}</title><style>{CSS}{clustering.CLUSTER_CSS}</style></head><body><main>{body}</main></body></html>")


class App:
    def __init__(self, top, weighting, champion, store):
        self.top, self.weighting, self.champion, self.store = top, weighting, champion, store

    # ------------------------------------------------ 網址
    def view_url(self, q, weighting, top, cm, k, cl=None, apply=False, cx=CONTEXT_PAGE,
                 rel_ids=(), nonrel_ids=(), cs=None):
        """搜尋結果網址，保留分群、拼字建議與相關回饋狀態。
        cl (群編號) 只在同一次分群裡有意義，所以一律連同該次分群的簽章 cs 一起帶；cs 對不上就忽略 cl。"""
        parts = [f"q={requests_quote(q)}", f"weighting={weighting}", f"top={top}", f"cm={cm}", f"cx={cx}"]
        if k:
            parts.append(f"k={k}")
        if cl is not None:
            parts.append(f"cl={cl}")
            if cs:
                parts.append(f"cs={cs}")
        if apply:
            parts.append("apply=1")
        parts.extend(f"rel={requests_quote(doc_id)}" for doc_id in rel_ids)
        parts.extend(f"nonrel={requests_quote(doc_id)}" for doc_id in nonrel_ids)
        return "/?" + "&".join(parts)

    def search_form(self, q, weighting, top, cm, k, cx=CONTEXT_PAGE):
        weight_options = "".join(
            f"<option value='{w}'{' selected' if w == weighting else ''}>{SCHEME_NAMES.get(w, w)}</option>"
            for w in ALL_SCHEMES)
        top_options = "".join(
            f"<option value='{n}'{' selected' if n == top else ''}>前 {n} 名</option>"
            for n in sorted(set(TOP_CHOICES) | {top}))
        cluster_options = "".join(
            f"<option value='{c}'{' selected' if c == cm else ''}>"
            f"{'不分群' if c == CLUSTER_OFF else '分群：' + clustering.METHOD_NAMES[c]}</option>"
            for c in CLUSTER_CHOICES)
        context_options = "".join(
            f"<option value='{c}'{' selected' if c == cx else ''}>{name}</option>" for c, name in CONTEXT_NAMES.items())
        k_options = "<option value=''>群數：自動</option>" + "".join(
            f"<option value='{n}'{' selected' if n == k else ''}>{n} 群</option>" for n in K_CHOICES)
        examples = " ".join(
            f"<a href='/?q={html.escape(requests_quote(e))}&weighting={weighting}&top={top}&cm={cm}&cx={cx}"
            f"{f'&k={k}' if k else ''}'>{html.escape(e)}</a>"
            for e in EXAMPLES)
        return (f"<h1>IR 期末專案搜尋</h1><p class='sub'>傳統 (TF-IDF、BM25)、語意 ({SEMANTIC_MODEL}) 與混合排序，索引來自 HW1，共 {Search.TOTAL_DOCS:,} 篇</p>"
                f"<form class='search' action='/' method='get'>"
                f"<input type='text' name='q' value='{html.escape(q, quote=True)}' placeholder='例如：hong AND NOT kong' autofocus>"
                f"<select name='weighting'>{weight_options}</select><select name='top'>{top_options}</select>"
                f"<select name='cm'>{cluster_options}</select><select name='cx'>{context_options}</select>"
                f"<select name='k'>{k_options}</select>"
                f"<button type='submit'>搜尋</button></form><div class='examples'>範例：{examples}</div>")

    def home(self, params):
        q = params.get("q", [""])[0].strip()
        weighting = params.get("weighting", [self.weighting])[0]
        if weighting not in ALL_SCHEMES:
            weighting = self.weighting
        try:
            top = max(1, min(500, int(params.get("top", [self.top])[0])))
        except ValueError:
            top = self.top
        cm = params.get("cm", [CLUSTER_METHOD])[0]
        if cm not in CLUSTER_CHOICES:
            cm = CLUSTER_METHOD
        try:
            k = int(params.get("k", [""])[0] or 0)
        except ValueError:
            k = 0
        k = k if k in K_CHOICES else None
        cx = params.get("cx", [CONTEXT_PAGE])[0]
        if cx not in CONTEXT_NAMES:
            cx = CONTEXT_PAGE
        try:
            cl = int(params["cl"][0]) if "cl" in params else None
        except ValueError:
            cl = None
        cs = params.get("cs", [None])[0]
        apply_suggestions = params.get("apply", ["0"])[0] == "1"
        rel_ids, nonrel_ids = params.get("rel", []), params.get("nonrel", [])
        both = set(rel_ids) & set(nonrel_ids)  # 同時勾 👍 和 👎 視為沒標
        # 不在索引裡的 ID 丟掉：rocchio 會跳過它們，但仍會算進 β/γ 的分母，篇數顯示也會不對
        rel_ids = list(dict.fromkeys(d for d in rel_ids if d not in both and d in Search.doc_lengths))
        nonrel_ids = list(dict.fromkeys(d for d in nonrel_ids if d not in both and d in Search.doc_lengths))

        body = [self.search_form(q, weighting, top, cm, k, cx)]
        if q:
            body.append(self.results(q, weighting, top, apply_suggestions, cm, k, cl, cx,
                                     rel_ids, nonrel_ids, cs))
        return page("IR 期末專案搜尋" if not q else f"{q} - IR 期末專案搜尋", "".join(body))

    # ------------------------------------------------ 結果頁
    def results(self, q, weighting, top, apply_suggestions, cm=CLUSTER_OFF, k=None, cl=None, cx=CONTEXT_PAGE,
                rel_ids=(), nonrel_ids=(), cs=None):
        started = time.perf_counter()
        # (3) 要分群時，champion list 模式也要保證至少有 CLUSTER_TOP_N 篇精確計分的結果 (不足時 Search 會退回精確計分)
        search_top = top if cm == CLUSTER_OFF else max(top, CLUSTER_TOP_N)
        use_feedback = bool(rel_ids or nonrel_ids)
        model_notice = ""
        try:
            if use_feedback:        # 回饋一律用 tfidf cosine + Rocchio 重排 (不論選了哪個排序方案)
                try:
                    _, suggestions, notes = Search.search(q, interactive=False, apply_suggestions=apply_suggestions)
                except ValueError:
                    # 語意／混合接受的查詢 (引號不成對、只有停用詞) 傳統搜尋可能不接受：
                    # 結果已經顯示、使用者也勾了回饋，不要變成錯誤頁，直接用勾選的文件做 Rocchio
                    if weighting not in MODEL_SCHEMES:
                        raise
                    suggestions, notes = {}, []
                results, added = rocchio_rerank(q, suggestions, apply_suggestions, rel_ids, nonrel_ids)
            elif weighting in MODEL_SCHEMES:
                # 語意：查詢字串原樣交給模型，沒有拼字建議與萬用字元展開
                # 混合：BM25 部分照常斷詞，拼字建議與萬用字元說明也照常顯示 (套用建議只影響 BM25 部分)
                if weighting == HYBRID:
                    results, info = semantic.hybrid_with_info(q, search_top, apply_suggestions=apply_suggestions)
                    suggestions, notes = info["suggestions"], info["notes"]
                    if info["boolean_error"]:       # 布林查詢無法計分：和傳統方案一樣視為查詢錯誤
                        return f"<div class='notice'>查詢錯誤：{html.escape(info['bm25_error'])}</div>"
                    if info["bm25_error"]:
                        model_notice = (f"<div class='notice'>這個查詢無法用 BM25 計分 ({html.escape(info['bm25_error'])})，"
                                        f"這次只用語意排序。</div>")
                else:
                    results, suggestions, notes = semantic.semantic_search(q, search_top), {}, []
                if weighting == SEMANTIC and boolean_expression(q) is not None:
                    model_notice = ("<div class='notice'>語意檢索不支援布林、片語與萬用字元語法，查詢字串會原樣交給模型；"
                                    "要用這些語法請選「混合」或傳統方案。</div>")
            else:
                results, suggestions, notes = Search.search(
                    q, interactive=False, weighting=weighting, use_champion=self.champion is not None,
                    top_k=search_top, apply_suggestions=apply_suggestions)
        except ValueError as error:
            return f"<div class='notice'>查詢錯誤：{html.escape(str(error))}</div>"
        except semantic.SemanticUnavailable as error:   # 向量檔、模型或套件的問題 (訊息裡有處理方式)
            return f"<div class='notice'>語意檢索無法使用：{html.escape(str(error))}<br>其他排序方案仍可使用。</div>"
        elapsed = (time.perf_counter() - started) * 1000

        parts = [model_notice]
        if use_feedback:
            added_text = "、".join(html.escape(t) for t, _ in added) or "(無)"
            clear = self.view_url(q, weighting, top, cm, k, None, apply_suggestions, cx)  # 清掉回饋後結果清單不同，不帶 cl
            parts.append(f"<div class='notice'>相關回饋 (Rocchio α={ROCCHIO_ALPHA}, β={ROCCHIO_BETA}, γ={ROCCHIO_GAMMA})："
                         f"👍 {len(rel_ids)} 篇、👎 {len(nonrel_ids)} 篇，以 tfidf cosine 重新排序。"
                         f"加入權重最高的詞：{added_text} — <a href='{html.escape(clear)}'>清除回饋</a></div>")
        for note in notes:
            parts.append(f"<div class='notice'>萬用字元：{html.escape(note)}</div>")
        if suggestions:
            lines = "；".join(html.escape(Search.format_suggestions(t, m)) for t, m in suggestions.items())
            if apply_suggestions:
                parts.append(f"<div class='notice'>已套用拼字建議：{lines}</div>")
            else:
                link = self.view_url(q, weighting, top, cm, k, apply=True, cx=cx,
                                     rel_ids=rel_ids, nonrel_ids=nonrel_ids)
                parts.append(f"<div class='notice'>拼字建議：{lines} — <a href='{html.escape(link)}'>改用第一個建議搜尋</a></div>")

        terms = query_terms_for_highlight(q, suggestions)
        # 分群：只對排名前 CLUSTER_TOP_N 篇做 (顯示筆數不影響分群範圍)
        analysis, surface, selected, no_structure_notice, signature = None, {}, None, "", None
        if cm != CLUSTER_OFF and results:
            if clustering.is_ready():
                context_kwargs = {}
                if cx == CONTEXT_QUERY and weighting in MODEL_SCHEMES and not use_feedback:
                    # 語意找到的文件常常不含查詢詞 (footwear → boots)，前後文分群會把它們全部丟掉
                    parts.append("<div class='notice'>語意／混合排序的結果不一定含有查詢詞，前後文分群會漏掉這些文件，"
                                 "這次改用整頁分群。</div>")
                elif cx == CONTEXT_QUERY:           # 只取查詢詞前後文分群：需要文件內文 (WARC 摘要資料)
                    if self.store.ready:
                        # 前後文要用實際拿去計分的詞 (含是否套用拼字建議)；terms 含未套用的建議，只用來標示
                        scored = scoring_terms(q, suggestions, apply_suggestions)[0]
                        # store 已就緒時，WARC 裡沒有的文件是「永遠不存在」，給空字串當沒有命中 (None 代表還取不到內文，不快取)
                        context_kwargs = dict(query_terms=frozenset(scored),
                                              get_text=lambda d: (self.store.get(d) or (None, ""))[1])
                    else:
                        parts.append("<div class='notice'>前後文分群需要文件內文 (WARC 還在掃描)，這次先用整頁分群。</div>")
                analysis = clustering.analyze([doc_id for doc_id, _ in results[:CLUSTER_TOP_N]], cm, k, **context_kwargs)
                if analysis["no_structure"]:        # 分不出明顯的群：不畫側欄與散佈圖，只在結果上方提示
                    no_structure_notice = clustering.render_no_structure(analysis)
                    analysis = None
                else:
                    surface = clustering.surface_forms(
                        analysis, lambda d: (self.store.get(d) or (None, None))[1] if self.store.ready else None)
                    signature = cluster_signature(analysis)
                    # (1) cl 只在產生它的那次分群裡有意義：簽章對不上 (結果清單或分群方式變了) 就忽略
                    if cl is not None and cs == signature and 0 <= cl < len(analysis["clusters"]):
                        selected = cl
            else:
                parts.append("<div class='notice'>分群功能準備中 (正在建立文件向量)，稍後重新整理即可。</div>")

        if use_feedback:                    # rocchio_rerank 一律用精確的 tfidf cosine，權重方案與 champion list 都沒用到
            mode = "tfidf cosine + Rocchio 回饋"
        elif weighting == SEMANTIC:
            mode = f"語意 ({SEMANTIC_MODEL}，cosine)"
        elif weighting == HYBRID:
            mode = f"混合：{HYBRID_ALPHA:g} × BM25 + {1 - HYBRID_ALPHA:g} × 語意 (各自正規化到 0~1)"
        else:
            mode = weighting + ("，champion list 近似計分" if self.champion is not None else "")
        if selected is not None:
            shown = analysis["clusters"][selected]["doc_ids"]
            shown_text = f"群 {selected} 的 {len(shown)} 篇"
        else:
            shown = [doc_id for doc_id, _ in results[:top]]
            shown_text = f"顯示前 {min(top, len(results))} 名"
        found = f"取分數最高的 {len(results):,} 篇" if weighting in MODEL_SCHEMES and not use_feedback \
            else f"命中 {len(results):,} 篇"   # 語意對每篇都有分數，沒有「命中」的概念
        parts.append(f"<div class='meta'>{found}，{shown_text} · "
                     f"{mode} · {elapsed:.0f} ms</div>")
        # 擴展詞建議：回饋模式已經由 Rocchio 自動加詞；布林查詢加一個詞會改變運算式的意思，都不顯示
        # 語意／混合排序的查詢字串會原樣交給模型：WARC 還沒掃完時建議詞只能顯示詞幹 (sauc)，加進去會變成非英文，先不顯示
        model_query = weighting in MODEL_SCHEMES and not use_feedback
        if results and not use_feedback and boolean_expression(q) is None and (self.store.ready or not model_query):
            get_text = (lambda d: (self.store.get(d) or (None, ""))[1]) if self.store.ready else (lambda d: "")
            # 選了某一群時，建議詞取自該群 (與畫面上的文件一致)
            source_ids = shown[:EXPAND_DOCS] if selected is not None else [doc_id for doc_id, _ in results[:EXPAND_DOCS]]
            source_text = (f"群 {selected} 的前 {len(source_ids)} 篇" if selected is not None
                           else f"前 {len(source_ids)} 篇")
            exclude = set(analyze(q)) | set(scoring_terms(q, suggestions, apply_suggestions)[0])
            words = expansion_suggestions(q, source_ids, get_text, exclude)
            if words:
                # 帶著 apply：已套用的拼字建議在加詞後仍然有效
                links = "".join(
                    f"<a href='{html.escape(self.view_url(f'{q} {word}', weighting, top, cm, k, apply=apply_suggestions, cx=cx))}' "
                    f"title='加入「{html.escape(word, quote=True)}」重新搜尋'>+ {html.escape(word)}</a>"
                    for _, word in words)
                parts.append(f"<div class='expand'>相關詞建議 (取自{source_text})：{links}</div>")
        parts.append(no_structure_notice)
        if not results:
            parts.append("<div class='empty'>找不到符合的搜尋結果。</div>")
            return "".join(parts)

        scores = dict(results[:max(top, CLUSTER_TOP_N)])
        rank_of = {doc_id: rank for rank, (doc_id, _) in enumerate(results[:max(top, CLUSTER_TOP_N)], 1)}

        def doc_link(doc_id):
            back = self.view_url(q, weighting, top, cm, k, selected, apply_suggestions, cx,
                                 rel_ids, nonrel_ids, signature)
            link = f"/doc?id={requests_quote(doc_id)}&q={requests_quote(q)}"
            if apply_suggestions:
                link += "&apply=1"
            return f"{link}&ret={requests_quote(back)}"

        rel_set, nonrel_set = set(rel_ids), set(nonrel_ids)
        displayed = set(shown)
        kept = [(name, doc_id) for name, ids in (("rel", rel_ids), ("nonrel", nonrel_ids))
                for doc_id in ids if doc_id not in displayed]
        hidden_values = [("q", q), ("weighting", weighting), ("top", top), ("cm", cm), ("cx", cx)]
        if k is not None:
            hidden_values.append(("k", k))
        if selected is not None:
            hidden_values.append(("cl", selected))
            hidden_values.append(("cs", signature))
        if apply_suggestions:
            hidden_values.append(("apply", "1"))
        hidden = "".join(
            f"<input type='hidden' name='{name}' value='{html.escape(str(value), quote=True)}'>"
            for name, value in hidden_values)
        hidden += "".join(
            f"<input type='hidden' name='{name}' value='{html.escape(doc_id, quote=True)}'>"
            for name, doc_id in kept)
        kept_note = f" · 另有 {len(kept)} 篇已標記的文件不在這頁，標記會保留" if kept else ""
        submit = ("<div class='fbbar'><button type='submit'>依回饋重新搜尋</button> "
                  f"<span class='meta'>勾選 👍 相關／👎 不相關的結果{kept_note}</span></div>")
        form_start = f"<form class='feedback' action='/' method='get'>{hidden}{submit}"

        cards = []
        for doc_id in shown:
            rank, score = rank_of[doc_id], scores[doc_id]
            doc = self.store.get(doc_id) if self.store.ready else None
            title = doc[0] if doc and doc[0] else doc_id
            snippet = make_snippet(doc[1], terms) if doc else ""
            style, chip, css = "", "", ""
            info = clustering.doc_cluster_info(analysis, doc_id, surface) if analysis else None
            if info:
                cluster_id, color, label = info
                style, css = f" style='border-left-color:{color}'", " clustered"
                chip = f"<span class='chip'>群 {cluster_id}：{html.escape(label)}</span>"
            value = html.escape(doc_id, quote=True)
            votes = (f"<span class='votes'>"
                     f"<label title='相關'><input type='checkbox' name='rel' value='{value}'"
                     f"{' checked' if doc_id in rel_set else ''}>👍</label>"
                     f"<label title='不相關'><input type='checkbox' name='nonrel' value='{value}'"
                     f"{' checked' if doc_id in nonrel_set else ''}>👎</label></span>")
            cards.append(
                f"<div class='result{css}'{style}><span class='score'>{score:.6f}</span>"
                f"<div class='title'>{rank}. <a href='{html.escape(doc_link(doc_id))}'>{highlight(title[:120], terms)}</a></div>"
                f"<div class='id'>{html.escape(doc_id)}{chip}{votes}</div>"
                + (f"<div class='snippet'>{snippet}</div>" if snippet else "") + "</div>")
        if not self.store.ready:
            cards.append("<div class='meta'>(" + ("摘要尚未準備好：正在掃描 WARC 檔，稍後重新整理即可。" if self.store.available
                                                else "找不到 WARC 檔，因此不顯示摘要。") + ")</div>")
        form_end = f"{submit}</form>{VOTE_SCRIPT}"

        if analysis is None or not analysis["clusters"]:
            return "".join(parts) + form_start + "".join(cards) + form_end
        sidebar = clustering.render_sidebar(
            analysis,
            lambda cluster_id: self.view_url(q, weighting, top, cm, k, cluster_id, apply_suggestions, cx,
                                             rel_ids, nonrel_ids, signature),
            selected, surface)
        titles = {d: (self.store.get(d) or ("", ""))[0] for d in analysis["assignment"]} if self.store.ready else {}
        plot = clustering.render_scatter(analysis, doc_link, selected, titles, rank_of, surface)
        return "".join(parts) + f"<div class='layout'>{sidebar}<section>{plot}{form_start}{''.join(cards)}{form_end}</section></div>"

    def document(self, params):
        doc_id = params.get("id", [""])[0]
        q = params.get("q", [""])[0]
        doc = self.store.get(doc_id) if self.store.ready else None
        ret = params.get("ret", [""])[0]
        # 優先回到結果原有狀態；只接受站內的 /?... 網址。
        back = ret if ret.startswith("/?") else "/?" + urlencode(
            [(key, value) for key, values in params.items() if key not in {"id", "ret"} for value in values],
            quote_via=quote)
        if doc is None:
            return page("找不到文件", f"<p><a href='{html.escape(back)}'>← 回搜尋結果</a></p><div class='empty'>找不到文件 {html.escape(doc_id)} 的內容。</div>")
        suggestions = {}
        if params.get("apply", ["0"])[0] == "1" and q:
            try:
                _, suggestions, _ = Search.search(q, interactive=False, apply_suggestions=False)
            except ValueError:
                pass
        terms = query_terms_for_highlight(q, suggestions) if q else set()
        text = doc[1][:FULL_TEXT_CHARS]
        cut = "<div class='meta'>(內容過長，只顯示前 100,000 字)</div>" if len(doc[1]) > FULL_TEXT_CHARS else ""
        return page(doc[0] or doc_id,
                    f"<p><a href='{html.escape(back)}'>← 回搜尋結果</a></p><h1>{html.escape(doc[0] or doc_id)}</h1>"
                    f"<div class='id sub'>{html.escape(doc_id)}</div>{cut}<div class='fulltext'>{highlight(text, terms)}</div>")


def cluster_signature(analysis):
    """一次分群結果的簽章 (文件 -> 群編號的對應)：群編號只在同一次分群裡有意義，網址帶著它，
    之後結果清單或分群方式變了就對不上，這時忽略網址上的群編號。"""
    items = sorted(analysis["assignment"].items())
    return hashlib.md5(repr(items).encode("utf-8")).hexdigest()[:10]


def requests_quote(value):
    return quote(value, safe="")


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlparse(self.path)
            params = parse_qs(url.query)
            try:
                if url.path == "/":
                    content = app.home(params)
                elif url.path == "/doc":
                    content = app.document(params)
                else:
                    self.send_error(404)
                    return
                status = 200
            except Exception as error:  # 不讓單一請求的錯誤把伺服器弄掛
                content, status = page("錯誤", f"<div class='notice'>內部錯誤：{html.escape(repr(error))}</div>"), 500
            data = content.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt, *args):
            pass

    return Handler


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="IR 期末專案：網頁搜尋介面")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--top", type=Search.positive_int, default=TOP_K, help="預設顯示前 N 名")
    parser.add_argument("--weighting", choices=ALL_SCHEMES, default=DEFAULT_WEIGHTING)
    parser.add_argument("--champion", type=Search.positive_int, metavar="R",
                        help="啟用 champion list 近似檢索 (只對與 --weighting 相同的方案生效)")
    args = parser.parse_args()
    if args.champion is not None and args.weighting in MODEL_SCHEMES:
        parser.error("--champion 只適用於 tfidf／tfidf-raw／bm25，不能搭配 --weighting semantic／hybrid")

    Search.load_index()
    if args.champion is not None:
        count = Search.build_champion_lists(args.champion, args.weighting)
        print(f"champion list 建立完成：{count} 個詞 (每個保留貢獻最大的 {args.champion} 篇)")

    if not hasattr(Search, "get_doc_vector"):   # 還沒有 get_doc_vector 時，先在背景建好分群用的文件矩陣
        def build_cluster_matrix():
            started = time.perf_counter()
            clustering.build_doc_matrix()
            print(f"分群用的文件向量建立完成 ({time.perf_counter() - started:.1f} 秒)")
        threading.Thread(target=build_cluster_matrix, daemon=True).start()

    def preload_semantic():      # 先載入模型與文件向量，第一次選「語意／混合」時才不用等十幾秒
        try:
            started = time.perf_counter()
            semantic.load_vectors()
            semantic.encode_query("warm up")
            print(f"語意模型與文件向量載入完成 ({time.perf_counter() - started:.1f} 秒)")
        except Exception as error:      # 預載只負責提示，任何錯誤都不該讓執行緒帶著 traceback 結束
            print(f"[提醒] 語意檢索無法使用 ({error})，網頁的「語意／混合」會顯示錯誤，其他方案不受影響。")
    threading.Thread(target=preload_semantic, daemon=True).start()

    store = DocStore(WARC_FILE_PATH)
    if store.available:
        threading.Thread(target=lambda: (store.scan(), print(f"WARC 掃描完成：{len(store.offsets)} 篇文件可顯示摘要")),
                         daemon=True).start()
    else:
        print(f"[提醒] 找不到 WARC 檔 {WARC_FILE_PATH}，網頁仍可搜尋，但不會顯示摘要與全文。")

    server = ThreadingHTTPServer((args.host, args.port), make_handler(App(args.top, args.weighting, args.champion, store)))
    print(f"網頁介面已啟動：http://{args.host}:{args.port}  (Ctrl+C 結束)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass