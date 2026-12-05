"""HW3 網頁介面：沿用 HW2 的搜尋頁，再加上 RAG 問答頁 (只用 Python 標準函式庫 + RagLLM 的 ollama)。

    python SourceCode/WebApp.py [--port 8000] [--top 10] [--weighting tfidf] [--champion R]

啟動後開啟 http://127.0.0.1:8000 。功能：
  - 搜尋 (/)：HW2 的搜尋框 (支援布林、片語、鄰近、萬用字元)、權重方案與顯示筆數選單、
    拼字/發音建議、結果摘要標示查詢詞，點標題可看全文
  - RAG 問答 (/rag)：輸入 prompt，並排顯示「無 RAG」與「有 RAG」的 LLM 回應，
    下方列出檢索來源與送給 LLM 的完整提示詞 (system prompt + final prompt)
摘要與全文來自 HW1 的 WARC 檔 (config.py 的 WARC_FILE_PATH)；找不到該檔時仍可搜尋，只是不顯示摘要。
"""
import argparse
import html
import json
import os
import re
import threading
import time
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import Search
from analyzer import analyze, token_spans
from config import (BASE_DIR, DEFAULT_MODEL, DEFAULT_WEIGHTING, RAG_CONTEXT_CHARS, RAG_TOP_K, TOP_K,
                    WARC_FILE_PATH)

SNIPPET_CHARS = 300
FULL_TEXT_CHARS = 100_000
TOP_CHOICES = (10, 20, 50, 100)
EXAMPLES = ['airplanes', 'United States government', 'hong AND NOT kong', '"hong kong"~5',
            'govern*', 'goverment', 'mikrosoft']
RAG_TOP_CHOICES = (1, 3, 5)
RAG_EXAMPLES = ['112590007', '112590030', '112590013', '112590019',
                'What is the VA/DC/MD Aviation Meetup?',
                'Who could become Supporting Organizations for the Trade Show at WIREC 2008?']


# ---------------------------------------------------------------- 文件內容 (WARC)

class _TextExtractor(HTMLParser):
    """把 HTML 轉成純文字；script / style / noscript 不算內文，與 HW1 的處理一致。
    meta 不放進 SKIP：<meta> 沒有結束標籤，放進去會讓 _skip 一直 >0，之後的文字全被丟掉。"""
    SKIP = {"script", "style", "noscript"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.title, self._skip, self._in_title = [], "", 0, False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._skip:
            return
        data = data.strip()
        if not data:
            return
        if self._in_title and not self.title:
            self.title = data
        self.parts.append(data)


def html_to_text(block):
    """去掉 HTTP 標頭後轉文字，回傳 (標題, 內文)。"""
    _, sep, body = block.partition(b"\r\n\r\n")
    if not sep:
        _, sep, body = block.partition(b"\n\n")
        if not sep:
            body = block
    parser = _TextExtractor()
    try:
        parser.feed(body.decode("utf-8", "replace"))
    except Exception:
        pass
    return parser.title, " ".join(parser.parts)


class DocStore:
    """掃一次 WARC 記下每篇文件的位置 (只 seek 不讀內容)，之後依 docID 取出文字。"""

    def __init__(self, path):
        self.path = path
        self.offsets = {}  # docID -> (內容起點, 長度)
        self.ready = False
        self.available = os.path.exists(path)
        self._cache = {}
        self._lock = threading.Lock()

    def scan(self):
        if not self.available:
            return
        with open(self.path, "rb") as f:
            while True:
                line = f.readline()
                if not line:
                    break
                if not line.startswith(b"WARC/"):
                    continue
                header = {}
                while True:
                    h = f.readline()
                    if h in (b"\r\n", b"\n", b""):
                        break
                    key, _, value = h.partition(b":")
                    header[key.strip().decode("ascii", "ignore")] = value.strip().decode("utf-8", "ignore")
                length = int(header.get("Content-Length", 0))
                if header.get("WARC-Type") == "response":
                    doc_id = header.get("WARC-TREC-ID") or header.get("WARC-Record-ID")
                    self.offsets[doc_id] = (f.tell(), length)
                f.seek(length, os.SEEK_CUR)
        self.ready = True

    def get(self, doc_id):
        """回傳 (標題, 內文)；取不到回傳 None。"""
        with self._lock:
            if doc_id in self._cache:
                return self._cache[doc_id]
        location = self.offsets.get(doc_id)
        if location is None:
            return None
        with open(self.path, "rb") as f:
            f.seek(location[0])
            block = f.read(location[1])
        result = html_to_text(block)
        with self._lock:
            if len(self._cache) > 200:
                self._cache.clear()
            self._cache[doc_id] = result
        return result


# ---------------------------------------------------------------- 標示查詢詞

def query_terms_for_highlight(query, suggestions):
    """查詢裡要標示的詞幹 (含萬用字元展開的詞與拼字建議)。
    查詢不是合法的布林語法時 (例如 RAG 頁傳來的自然語言 prompt)，改用一般切詞結果。"""
    try:
        expression = Search.parse_boolean_query(query)
    except ValueError:
        expression = None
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


# ---------------------------------------------------------------- 頁面

CSS = """
:root{--bg:#f6f7f9;--fg:#1c2330;--muted:#667085;--card:#fff;--line:#e3e6eb;--accent:#2455d8;--mark:#ffe58a;--warn:#fff4d6;--warnfg:#6b4e00}
@media (prefers-color-scheme:dark){:root{--bg:#14171c;--fg:#e6e9ee;--muted:#9aa3b2;--card:#1d2128;--line:#2c323b;--accent:#7ea2ff;--mark:#6b5600;--warn:#3a3014;--warnfg:#f2d98a}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.6 system-ui,"Noto Sans TC","Microsoft JhengHei",sans-serif}
main{max-width:820px;margin:0 auto;padding:24px 16px 60px}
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
nav{display:flex;gap:4px;margin-bottom:14px;border-bottom:1px solid var(--line)}
nav a{padding:6px 14px;border-radius:8px 8px 0 0;color:var(--muted)}nav a.on{color:var(--fg);font-weight:600;border-bottom:2px solid var(--accent)}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:12px 0}@media (max-width:720px){.cols{grid-template-columns:1fr}}
.panel{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;min-width:0}
.panel h2{font-size:15px;margin:0 0 8px;display:flex;justify-content:space-between;gap:8px}.panel h2 span{color:var(--muted);font-weight:400;font-size:13px}
.answer{white-space:pre-wrap;word-break:break-word}.answer.wait{color:var(--muted)}
h3{font-size:16px;margin:22px 0 6px}
details{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px;margin:10px 0}
summary{cursor:pointer;font-weight:600}
pre.prompt{white-space:pre-wrap;word-break:break-word;font:13px/1.5 ui-monospace,Consolas,monospace;margin:8px 0;padding:10px;background:var(--bg);border-radius:8px}
"""


def nav(active):
    tabs = (("/", "搜尋"), ("/rag", "RAG 問答"))
    return "<nav>" + "".join(
        f"<a href='{href}'{' class=on' if href == active else ''}>{label}</a>" for href, label in tabs) + "</nav>"


def page(title, body):
    return (f"<!doctype html><html lang='zh-Hant'><head><meta charset='utf-8'>"
            f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}</title><style>{CSS}</style></head><body><main>{body}</main></body></html>")


class App:
    def __init__(self, top, weighting, champion, store):
        self.top, self.weighting, self.champion, self.store = top, weighting, champion, store
        self._rag = None  # RagLLM 模組，第一次用到 RAG 頁才載入

    def search_form(self, q, weighting, top):
        weight_options = "".join(
            f"<option value='{w}'{' selected' if w == weighting else ''}>{w}</option>"
            for w in Search.WEIGHTING_SCHEMES)
        top_options = "".join(
            f"<option value='{n}'{' selected' if n == top else ''}>前 {n} 名</option>"
            for n in sorted(set(TOP_CHOICES) | {top}))
        examples = " ".join(
            f"<a href='/?q={html.escape(requests_quote(e))}&weighting={weighting}&top={top}'>{html.escape(e)}</a>"
            for e in EXAMPLES)
        return (f"{nav('/')}<h1>IR HW3 搜尋</h1><p class='sub'>向量空間模型 (TF-IDF + cosine)，索引來自 HW1，共 {Search.TOTAL_DOCS:,} 篇</p>"
                f"<form class='search' action='/' method='get'>"
                f"<input type='text' name='q' value='{html.escape(q, quote=True)}' placeholder='例如：hong AND NOT kong' autofocus>"
                f"<select name='weighting'>{weight_options}</select><select name='top'>{top_options}</select>"
                f"<button type='submit'>搜尋</button></form><div class='examples'>範例：{examples}</div>")

    def home(self, params):
        q = params.get("q", [""])[0].strip()
        weighting = params.get("weighting", [self.weighting])[0]
        if weighting not in Search.WEIGHTING_SCHEMES:
            weighting = self.weighting
        try:
            top = max(1, min(500, int(params.get("top", [self.top])[0])))
        except ValueError:
            top = self.top
        apply_suggestions = params.get("apply", ["0"])[0] == "1"

        body = [self.search_form(q, weighting, top)]
        if q:
            body.append(self.results(q, weighting, top, apply_suggestions))
        return page("IR HW3 搜尋" if not q else f"{q} - IR HW3 搜尋", "".join(body))

    def results(self, q, weighting, top, apply_suggestions):
        started = time.perf_counter()
        try:
            results, suggestions, notes = Search.search(
                q, interactive=False, weighting=weighting, use_champion=self.champion is not None,
                top_k=top, apply_suggestions=apply_suggestions)
        except ValueError as error:
            return f"<div class='notice'>查詢錯誤：{html.escape(str(error))}</div>"
        elapsed = (time.perf_counter() - started) * 1000

        parts = []
        for note in notes:
            parts.append(f"<div class='notice'>萬用字元：{html.escape(note)}</div>")
        if suggestions:
            lines = "；".join(html.escape(Search.format_suggestions(t, m)) for t, m in suggestions.items())
            if apply_suggestions:
                parts.append(f"<div class='notice'>已套用拼字建議：{lines}</div>")
            else:
                link = f"/?q={requests_quote(q)}&weighting={weighting}&top={top}&apply=1"
                parts.append(f"<div class='notice'>拼字建議：{lines} — <a href='{html.escape(link)}'>改用第一個建議搜尋</a></div>")

        mode = "，champion list 近似計分" if self.champion is not None else ""
        parts.append(f"<div class='meta'>命中 {len(results):,} 篇，顯示前 {min(top, len(results))} 名 · "
                     f"{weighting}{mode} · {elapsed:.0f} ms</div>")
        if not results:
            parts.append("<div class='empty'>找不到符合的搜尋結果。</div>")
            return "".join(parts)

        terms = query_terms_for_highlight(q, suggestions)
        for rank, (doc_id, score) in enumerate(results[:top], 1):
            doc = self.store.get(doc_id) if self.store.ready else None
            title = (doc[0] if doc and doc[0] else doc_id)
            snippet = make_snippet(doc[1], terms) if doc else ""
            link = f"/doc?id={requests_quote(doc_id)}&q={requests_quote(q)}" + ("&apply=1" if apply_suggestions else "")
            parts.append(
                f"<div class='result'><span class='score'>{score:.6f}</span>"
                f"<div class='title'>{rank}. <a href='{html.escape(link)}'>{highlight(title[:120], terms)}</a></div>"
                f"<div class='id'>{html.escape(doc_id)}</div>"
                + (f"<div class='snippet'>{snippet}</div>" if snippet else "") + "</div>")
        if not self.store.ready:
            parts.append("<div class='meta'>(" + ("摘要尚未準備好：正在掃描 WARC 檔，稍後重新整理即可。" if self.store.available
                                                    else "找不到 WARC 檔，因此不顯示摘要。") + ")</div>")
        return "".join(parts)

    def document(self, params):
        doc_id = params.get("id", [""])[0]
        q = params.get("q", [""])[0]
        doc = self.store.get(doc_id) if self.store.ready else None
        back = f"/?q={requests_quote(q)}"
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

    # ------------------------------------------------------------ RAG 問答

    def rag_module(self):
        """第一次用到才 import RagLLM (需要 ollama 套件)，並讓它共用已載入的索引與 DocStore。"""
        if self._rag is None:
            import RagLLM
            RagLLM.attach_doc_store(self.store)
            self._rag = RagLLM
        return self._rag

    def rag_params(self, params):
        q = params.get("q", [""])[0].strip()
        weighting = params.get("weighting", [self.weighting])[0]
        if weighting not in Search.WEIGHTING_SCHEMES:
            weighting = self.weighting
        try:
            top = max(1, min(10, int(params.get("top", [RAG_TOP_K])[0])))
        except ValueError:
            top = RAG_TOP_K
        return q, weighting, top

    def rag(self, params):
        q, weighting, top = self.rag_params(params)
        weight_options = "".join(
            f"<option value='{w}'{' selected' if w == weighting else ''}>{w}</option>"
            for w in Search.WEIGHTING_SCHEMES)
        top_options = "".join(
            f"<option value='{n}'{' selected' if n == top else ''}>取前 {n} 篇</option>"
            for n in sorted(set(RAG_TOP_CHOICES) | {top}))
        examples = " ".join(
            f"<a href='/rag?q={html.escape(requests_quote(e))}&weighting={weighting}&top={top}'>{html.escape(e)}</a>"
            for e in RAG_EXAMPLES)
        body = [nav("/rag"),
                "<h1>IR HW3 RAG 問答</h1><p class='sub'>Retriever：HW2 Search (HW1 倒排索引) · "
                f"Generator：Ollama {html.escape(DEFAULT_MODEL)} · 同時顯示有 / 無 RAG 的回應</p>"
                "<form class='search' action='/rag' method='get'>"
                f"<input type='text' name='q' value='{html.escape(q, quote=True)}' placeholder='例如：112590013' autofocus>"
                f"<select name='weighting'>{weight_options}</select><select name='top'>{top_options}</select>"
                f"<button type='submit'>詢問</button></form><div class='examples'>範例：{examples}</div>"]
        if not q:
            return page("IR HW3 RAG 問答", "".join(body))

        try:
            rag = self.rag_module()
        except ImportError as error:
            body.append(f"<div class='notice'>無法使用 RAG：{html.escape(str(error))} (請先 pip install -r requirements.txt)</div>")
            return page(f"{q} - IR HW3 RAG 問答", "".join(body))

        started = time.perf_counter()
        docs, error = rag.retrieve(q, top, weighting)
        elapsed = (time.perf_counter() - started) * 1000

        body.append("<div class='cols'>"
                    "<div class='panel'><h2>無 RAG 對照組 <span id='t-norag'></span></h2>"
                    "<div class='answer wait' id='a-norag'>產生中…</div></div>"
                    "<div class='panel'><h2>有 RAG 實驗組 <span id='t-rag'></span></h2>"
                    "<div class='answer wait' id='a-rag'>"
                    + ("產生中…" if error is None else "這個 prompt 沒有可搜尋的詞，因此沒有 Context 可提供給 LLM。")
                    + "</div></div></div>")

        body.append("<h3>檢索來源</h3>")
        if error is not None:
            body.append(f"<div class='notice'>無法檢索：{html.escape(error)}</div>")
        elif not docs:
            body.append("<div class='empty'>沒有找到相關文件。</div>")
        else:
            body.append(f"<div class='meta'>HW2 Search ({weighting})，前 {len(docs)} 篇 · {elapsed:.0f} ms"
                        f" · 每篇取前 {RAG_CONTEXT_CHARS} 字放進 Context</div>")
            terms = set(analyze(q))
            for d in docs:
                link = f"/doc?id={requests_quote(d['doc_id'])}&q={requests_quote(q)}"
                title = d["title"] or d["doc_id"]
                snippet = make_snippet(d["text"], terms) if d["text"] else ""
                body.append(
                    f"<div class='result'><span class='score'>{d['score']:.6f}</span>"
                    f"<div class='title'>{d['rank']}. <a href='{html.escape(link)}'>{highlight(title[:120], terms)}</a></div>"
                    f"<div class='id'>{html.escape(d['doc_id'])}</div>"
                    + (f"<div class='snippet'>{snippet}</div>" if snippet else "") + "</div>")
            if not self.store.ready:
                body.append("<div class='meta'>(WARC 尚未掃描完成或找不到，Context 只有文件 ID 與分數)</div>")

        body.append("<h3>送給 LLM 的提示詞</h3>")
        if error is None:
            body.append("<details open><summary>有 RAG：system prompt</summary>"
                        f"<pre class='prompt'>{html.escape(rag.RAG_SYSTEM)}</pre></details>"
                        "<details><summary>有 RAG：final prompt (檢索到的文件 + 使用者 prompt)</summary>"
                        f"<pre class='prompt'>{html.escape(rag.rag_prompt(q, docs))}</pre></details>")
        body.append("<details><summary>無 RAG：system prompt + 使用者 prompt</summary>"
                    f"<pre class='prompt'>{html.escape(rag.NO_RAG_SYSTEM)}\n\n{html.escape(q)}</pre></details>")

        query = json.dumps(f"q={requests_quote(q)}&weighting={weighting}&top={top}").replace("<", "\\u003c")
        modes = json.dumps(["norag", "rag"] if error is None else ["norag"])
        body.append(f"""<script>
(function () {{
  const query = {query};
  for (const mode of {modes}) {{
    const answer = document.getElementById('a-' + mode), timer = document.getElementById('t-' + mode);
    const started = Date.now();
    const tick = setInterval(() => {{ answer.textContent = '產生中… ' + Math.round((Date.now() - started) / 1000) + ' 秒'; }}, 1000);
    fetch('/api/answer?mode=' + mode + '&' + query)
      .then(r => r.json())
      .then(d => {{ answer.textContent = d.answer; timer.textContent = d.seconds.toFixed(1) + ' 秒'; }})
      .catch(e => {{ answer.textContent = '錯誤：' + e; }})
      .finally(() => {{ clearInterval(tick); answer.classList.remove('wait'); }});
  }}
}})();
</script>""")
        return page(f"{q} - IR HW3 RAG 問答", "".join(body))

    def api_answer(self, params):
        """回傳一組 LLM 回應 (JSON)：mode=rag 有 RAG、mode=norag 無 RAG。"""
        q, weighting, top = self.rag_params(params)
        use_rag = params.get("mode", ["rag"])[0] == "rag"
        if not q:
            return {"answer": "沒有輸入 prompt。", "seconds": 0.0}
        started = time.perf_counter()
        response, _ = self.rag_module().answer(q, use_rag, top_k=top, weighting=weighting)
        return {"answer": response, "seconds": time.perf_counter() - started}


def requests_quote(value):
    from urllib.parse import quote
    return quote(value, safe="")


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlparse(self.path)
            params = parse_qs(url.query)
            try:
                content_type = "text/html; charset=utf-8"
                if url.path == "/":
                    content = app.home(params)
                elif url.path == "/doc":
                    content = app.document(params)
                elif url.path == "/rag":
                    content = app.rag(params)
                elif url.path == "/api/answer":
                    content = json.dumps(app.api_answer(params), ensure_ascii=False)
                    content_type = "application/json; charset=utf-8"
                else:
                    self.send_error(404)
                    return
                status = 200
            except Exception as error:  # 不讓單一請求的錯誤把伺服器弄掛
                if url.path == "/api/answer":
                    content = json.dumps({"answer": f"內部錯誤：{error!r}", "seconds": 0.0}, ensure_ascii=False)
                else:
                    content = page("錯誤", f"<div class='notice'>內部錯誤：{html.escape(repr(error))}</div>")
                status = 500
            data = content.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt, *args):
            pass

    return Handler


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="IR HW3: 網頁搜尋介面 (沿用 HW2)")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--top", type=Search.positive_int, default=TOP_K, help="預設顯示前 N 名")
    parser.add_argument("--weighting", choices=Search.WEIGHTING_SCHEMES, default=DEFAULT_WEIGHTING)
    parser.add_argument("--champion", type=Search.positive_int, metavar="R",
                        help="啟用 champion list 近似檢索 (只對與 --weighting 相同的方案生效)")
    args = parser.parse_args()

    Search.load_index()
    if args.champion is not None:
        count = Search.build_champion_lists(args.champion, args.weighting)
        print(f"champion list 建立完成：{count} 個詞 (每個保留貢獻最大的 {args.champion} 篇)")

    store = DocStore(WARC_FILE_PATH)
    if store.available:
        threading.Thread(target=lambda: (store.scan(), print(f"WARC 掃描完成：{len(store.offsets)} 篇文件可顯示摘要")),
                         daemon=True).start()
    else:
        print(f"[提醒] 找不到 WARC 檔 {WARC_FILE_PATH}，網頁仍可搜尋，但不會顯示摘要與全文。")

    server = ThreadingHTTPServer((args.host, args.port), make_handler(App(args.top, args.weighting, args.champion, store)))
    print(f"網頁介面已啟動：http://{args.host}:{args.port}  (RAG 問答：/rag，Ctrl+C 結束)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
