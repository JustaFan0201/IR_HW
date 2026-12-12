"""HW3：RAG (Method 2：HW2 的 Search 當 retriever + Ollama 開源 LLM 當 generator)。

    python SourceCode/RagLLM.py                          # 互動模式：每個 prompt 印出無 RAG / 有 RAG 對照
    python SourceCode/RagLLM.py --prompts prompts.txt    # 批次模式：結果寫到 HW3_RAG.txt
    選項：--top K、--model NAME、--weighting tfidf|tfidf-raw|bm25、--output FILE

有 RAG 的回應最後會附上「檢索來源」：由程式直接列出 retriever 找到的文件 ID、分數與含查詢詞的片段
(查詢詞以 «» 標示)，不經過 LLM，所以就算 LLM 回答不穩，也看得出 RAG 實際取到了哪些文件。
"""
import argparse
import sys

import ollama

import Search as S
from analyzer import analyze, token_spans
from config import (DEFAULT_MODEL, DEFAULT_WEIGHTING, RAG_CONTEXT_CHARS, RAG_OUTPUT_FILE_PATH,
                    RAG_PROMPTS_FILE_PATH, RAG_TOP_K, WARC_FILE_PATH)
from WebApp import DocStore

SNIPPET_CHARS = 200

# temperature 0 + 固定 seed：同一個 prompt 每次得到相同回答，有 / 無 RAG 的對照才有意義
LLM_OPTIONS = {"temperature": 0, "seed": 42}

NO_RAG_SYSTEM = "You are a helpful assistant."

# 小模型 (llama3.2 3B) 看到裸的學號常回答「找不到」或當成個人隱私拒答，
# 所以明確告訴它：prompt 可能只是一個 token，要回報哪篇文件含有它並引用原句。
RAG_SYSTEM = (
    "You are a retrieval-augmented assistant. The user's prompt is followed by documents that a search "
    "engine retrieved for it from the ClueWeb09 web test collection. These are public web pages from a "
    "research collection, so quoting them is allowed.\n"
    "Rules:\n"
    "1. Answer using only the retrieved documents, and cite the document ID of every document you use, "
    "e.g. [clueweb09-en0000-02-00001].\n"
    "2. The prompt may be just a keyword, a number, or a code (such as a student ID token). In that case, "
    "say which document contains it, quote the sentence in which it appears, and briefly describe what "
    "that document is about.\n"
    "3. If none of the documents is related to the prompt, say that the retrieved documents do not "
    "contain the answer."
)

_doc_store = None


def _ensure_loaded():
    """第一次用到時才載入索引並掃描 WARC (import 本模組不會卡住)。"""
    global _doc_store
    if _doc_store is not None:
        return
    S.load_index()
    _doc_store = DocStore(WARC_FILE_PATH)
    if _doc_store.available:
        print(f"正在掃描 WARC 檔 ({WARC_FILE_PATH})...")
        _doc_store.scan()
        print(f"WARC 檔掃描完成，共有 {len(_doc_store.offsets)} 篇文件可用。")
    else:
        print(f"[警告] 找不到 WARC 檔：{WARC_FILE_PATH}，RAG 只能使用 Doc ID 與分數當作 Context。")


def attach_doc_store(store):
    """給 WebApp 用：索引已由 WebApp 載入，直接共用它的 DocStore，不再重複載入與掃描。"""
    global _doc_store
    _doc_store = store


def retrieve(query, top_k=RAG_TOP_K, weighting=DEFAULT_WEIGHTING):
    """Retriever：用 HW2 Search 的向量空間模型計分，回傳 (文件 list, 錯誤訊息或 None)。
    每篇文件是 dict：rank、doc_id、score、title、text (純文字內文，WARC 不可用時為空字串)。

    prompt 是自然語言，所以不走 HW2 的布林語法 (S.search 會把句子裡的 and / or / not、引號、括號
    當成運算子，例如 "who are you and what is 112590013" 會變成 AND 查詢而找不到任何文件)，
    而是把 prompt 切詞後直接以 query/doc 向量相似度排序 (題目 Method 2)。"""
    _ensure_loaded()
    query_terms = analyze(query)
    if not query_terms:
        return [], "prompt 沒有可搜尋的詞 (只含停用詞或符號)。"
    results = S.rank_documents(query_terms, weighting=weighting)
    docs = []
    for rank, (doc_id, score) in enumerate(results[:top_k], 1):
        doc = _doc_store.get(doc_id) if _doc_store.ready else None
        title, text = doc if doc else ("", "")
        docs.append({"rank": rank, "doc_id": doc_id, "score": score,
                     "title": (title or "").strip(), "text": " ".join(text.split())})
    return docs, None


def build_context(docs):
    """把檢索到的文件組成給 LLM 的 Context (每篇只取前 RAG_CONTEXT_CHARS 字)。"""
    if not docs:
        return "No relevant documents found."
    parts = []
    for d in docs:
        lines = [f"--- Document {d['rank']} (ID: {d['doc_id']}, Score: {d['score']:.4f}) ---"]
        if d["title"]:
            lines.append(f"Title: {d['title']}")
        if d["text"]:
            body = d["text"][:RAG_CONTEXT_CHARS]
            lines.append(f"Content: {body}{'...' if len(d['text']) > RAG_CONTEXT_CHARS else ''}")
        else:
            lines.append("Content: [Content not available in WARC]")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def get_context_from_hw2(query, top_k=RAG_TOP_K, weighting=DEFAULT_WEIGHTING):
    """檢索並直接回傳組好的 Context 字串。"""
    docs, error = retrieve(query, top_k, weighting)
    return build_context(docs) if error is None else ""


def make_snippet(text, terms):
    """取第一個查詢詞附近約 SNIPPET_CHARS 字的純文字片段，查詢詞以 «» 標示。"""
    if not text:
        return "(WARC 中沒有這篇文件的內文)"
    hits = [(s, e) for s, e, stem in token_spans(text) if stem in terms]
    start = max(0, hits[0][0] - 60) if hits else 0
    if start:
        start = text.rfind(" ", 0, start) + 1
    end = min(len(text), start + SNIPPET_CHARS)
    out, last = [], start
    for s, e in hits:
        if s >= start and e <= end:
            out.append(text[last:s] + "«" + text[s:e] + "»")
            last = e
    out.append(text[last:end])
    return ("… " if start else "") + "".join(out) + (" …" if end < len(text) else "")


def format_sources(query, docs, error=None, weighting=DEFAULT_WEIGHTING):
    """檢索來源 (由程式產生，不經過 LLM)。"""
    if error is not None:
        return f"[檢索來源] 無法檢索：{error}"
    if not docs:
        return "[檢索來源] 沒有找到相關文件。"
    terms = set(analyze(query))
    lines = [f"[檢索來源] HW2 Search ({weighting})，前 {len(docs)} 篇："]
    for d in docs:
        lines.append(f"  {d['rank']}. {d['doc_id']}  score={d['score']:.4f}  {d['title']}")
        lines.append(f"     {make_snippet(d['text'], terms)}")
    return "\n".join(lines)


def call_llm(system, prompt, model_name=DEFAULT_MODEL):
    try:
        response = ollama.chat(
            model=model_name,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            options=LLM_OPTIONS,
        )
        return response["message"]["content"].strip()
    except Exception as e:
        return f"[Ollama 呼叫失敗] 請確認 Ollama 服務已啟動且模型已下載 ({model_name})。錯誤資訊: {e}"


def answer(user_prompt, use_rag=True, model_name=DEFAULT_MODEL, top_k=RAG_TOP_K,
           weighting=DEFAULT_WEIGHTING):
    """回傳 (LLM 回應, 檢索來源文字)；無 RAG 時檢索來源為 None。"""
    if not use_rag:
        return call_llm(NO_RAG_SYSTEM, user_prompt, model_name), None
    docs, error = retrieve(user_prompt, top_k, weighting)
    sources = format_sources(user_prompt, docs, error, weighting)
    if error is not None:
        # 查詢只有停用詞等情況：沒有可用的 Context，不呼叫 LLM 以免它憑空回答
        return "[無法檢索] 這個 prompt 沒有可搜尋的詞，因此沒有 Context 可提供給 LLM。", sources
    return call_llm(RAG_SYSTEM, rag_prompt(user_prompt, docs), model_name), sources


def rag_prompt(user_prompt, docs):
    """有 RAG 時送給 LLM 的 final prompt (檢索到的文件 + 使用者的 prompt)。"""
    return f"Retrieved documents:\n{build_context(docs)}\n\nUser prompt:\n{user_prompt}"


def generate_rag_response(user_prompt, use_rag=True, model_name=DEFAULT_MODEL, top_k=RAG_TOP_K,
                          weighting=DEFAULT_WEIGHTING):
    """呼叫 Ollama 產生回應 (可切換有/無 RAG)；有 RAG 時在回應後附上檢索來源。"""
    response, sources = answer(user_prompt, use_rag, model_name, top_k, weighting)
    return response if sources is None else f"{response}\n\n{sources}"


def compare(user_prompt, model_name, top_k, weighting):
    """回傳一個 prompt 的無 RAG / 有 RAG 對照文字。"""
    no_rag = generate_rag_response(user_prompt, False, model_name, top_k, weighting)
    rag = generate_rag_response(user_prompt, True, model_name, top_k, weighting)
    return (f"------------------ [無 RAG 對照組] ------------------\n{no_rag}\n\n"
            f"------------------ [有 RAG 實驗組] ------------------\n{rag}\n")


def read_prompts(path):
    """一行一個 prompt；空行與 # 開頭的行略過。"""
    with open(path, encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip() and not line.lstrip().startswith("#")]


def run_batch(prompts_path, output_path, model_name, top_k, weighting):
    prompts = read_prompts(prompts_path)
    _ensure_loaded()
    with open(output_path, "w", encoding="utf-8") as out:
        out.write(f"IR HW3: RAG 對照結果 (model={model_name}, retriever=HW2 Search {weighting}, "
                  f"top_k={top_k}, options={LLM_OPTIONS})\n")
        for i, prompt in enumerate(prompts, 1):
            print(f"[{i}/{len(prompts)}] {prompt}")
            out.write(f"\n==================== Prompt {i}: {prompt} ====================\n")
            out.write(compare(prompt, model_name, top_k, weighting))
            out.flush()
    print(f"完成！共 {len(prompts)} 個 prompt，結果寫入 {output_path}")


def positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("必須是大於 0 的整數")
    return number


def main():
    parser = argparse.ArgumentParser(description="IR HW3: RAG with Local Open LLM (Ollama)")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Ollama 模型名稱 (預設 {DEFAULT_MODEL})")
    parser.add_argument("--top", type=positive_int, default=RAG_TOP_K,
                        help=f"每個 prompt 放進 Context 的文件數 (預設 {RAG_TOP_K})")
    parser.add_argument("--weighting", choices=S.WEIGHTING_SCHEMES, default=DEFAULT_WEIGHTING,
                        help=f"retriever 的權重方案 (預設 {DEFAULT_WEIGHTING})")
    parser.add_argument("--prompts", metavar="FILE", nargs="?", const=RAG_PROMPTS_FILE_PATH,
                        help=f"批次模式：讀取 prompt 檔 (只寫 --prompts 時用 {RAG_PROMPTS_FILE_PATH})")
    parser.add_argument("--output", metavar="FILE", default=RAG_OUTPUT_FILE_PATH,
                        help=f"批次模式的輸出檔 (預設 {RAG_OUTPUT_FILE_PATH})")
    args = parser.parse_args()

    if args.prompts:
        run_batch(args.prompts, args.output, args.model, args.top, args.weighting)
        return

    _ensure_loaded()
    print("==================================================")
    print(" IR HW3: RAG with Local Open LLM (Ollama)")
    print(f" model={args.model}, top_k={args.top}, weighting={args.weighting}；輸入 exit 離開，產生回應時按 Ctrl+C 可中斷該題")
    print("==================================================")
    while True:
        try:
            prompt = input("\nprompt> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if prompt.lower() == "exit":
            break
        if prompt:
            print()
            try:
                print(compare(prompt, args.model, args.top, args.weighting))
            except KeyboardInterrupt:
                # 產生回應時按 Ctrl+C：只中斷這一題，回到 prompt> 繼續
                print("\n[已中斷這次回應]")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        main()
    except KeyboardInterrupt:
        # 載入索引或批次模式時按 Ctrl+C：直接結束，不印 traceback
        print("\n已中斷。")
