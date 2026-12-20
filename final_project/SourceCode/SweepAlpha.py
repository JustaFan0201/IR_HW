"""掃描混合排序的 α (BM25 權重)：0 = 純語意、1 = 純 BM25。

    python SourceCode/SweepAlpha.py                                   # α = 0.1 ~ 0.9，每 0.1 一格
    python SourceCode/SweepAlpha.py --alphas 0.5 0.6 0.7 0.8 0.9
    python SourceCode/SweepAlpha.py --plugins semantic feedback

做法：先把 config.HYBRID_SWEEP 換成要掃的 α，再載入 semantic.py，它會依 HYBRID_SWEEP
註冊 hybrid-<α>。另外把 semantic (α=0) 與 bm25 (α=1) 當作兩端。
輸出 eval/results/alpha_sweep.csv：alpha, method, type, P@10, MAP, nDCG@10, Unjudged@10
(type = all 是整體，其餘是 ambiguous / synonym / general)。

注意：
  - 用最新的 qrels (含補標)。沒標註過的文件算不相關，Unjudged@10 高的 α 分數會被低估；
    pool 只有 hybrid、hybrid-0.1、hybrid-0.3 時，其他 α 請先
    `Pooling.py export --methods hybrid-0.5 hybrid-0.9 ...` 補標。
  - α 是用同一份 qrels 掃的，報告時說明這點。
"""
import argparse
import csv
import os
import sys

import config

EVAL_DIR = os.path.join(config.BASE_DIR, "eval")


def main():
    parser = argparse.ArgumentParser(description="混合排序 α 掃描")
    parser.add_argument("--alphas", type=float, nargs="+", default=[round(0.1 * i, 1) for i in range(1, 10)])
    parser.add_argument("--plugins", nargs="*", default=["semantic"])
    parser.add_argument("--qrels", default=os.path.join(EVAL_DIR, "qrels.txt"))
    parser.add_argument("--queries", default=os.path.join(EVAL_DIR, "eval_queries.txt"))
    parser.add_argument("--out", default=os.path.join(EVAL_DIR, "results", "alpha_sweep.csv"))
    args = parser.parse_args()

    # 一定要在載入 semantic 之前改，它註冊 hybrid-<α> 時才會用新的清單
    config.HYBRID_SWEEP = tuple(args.alphas)

    import Methods
    import Search as S
    from Evaluate import evaluate, load_qrels, load_queries

    queries = load_queries(args.queries)
    qrels = load_qrels(args.qrels)
    types = {qid: t for qid, _, t in queries}
    judged = [qid for qid, _, _ in queries if any(r >= 1 for r in qrels.get(qid, {}).values())]
    qrels = {qid: qrels[qid] for qid in judged}
    print(f"{len(queries)} 個查詢，其中 {len(judged)} 個有相關文件標註")

    S.load_index()
    Methods.load_plugins(args.plugins)

    by_alpha = {}
    for name in Methods.METHODS:
        if name.startswith("hybrid-"):
            try:
                by_alpha[round(float(name.split("-", 1)[1]), 6)] = name
            except ValueError:
                pass
    points, missing = [], []
    if "semantic" in Methods.METHODS:
        points.append((0.0, "semantic"))
    for a in sorted(args.alphas):
        name = by_alpha.get(round(a, 6))
        (points.append((a, name)) if name else missing.append(a))
    points.append((1.0, "bm25"))
    if missing:
        sys.exit(f"[錯誤] 找不到 α = {missing} 的混合方法 (已註冊：{sorted(by_alpha.values())})。\n"
                 "請確認 semantic.py 是依 config.HYBRID_SWEEP 註冊 hybrid-<α>，名稱格式 hybrid-0.1。")

    depth = 100
    runs = {name: {qid: Methods.METHODS[name](q, depth) for qid, q, _ in queries} for _, name in points}
    type_names = sorted({types[q] for q in judged})
    rows, shown = [], []
    for a, name in points:
        groups = [("all", qrels)] + [(t, {q: j for q, j in qrels.items() if types.get(q) == t}) for t in type_names]
        for t, sub in groups:
            m = evaluate(runs[name], sub, 10)
            rows.append([f"{a:g}", name, t, f"{m['P@10']:.4f}", f"{m['MAP']:.4f}",
                         f"{m['nDCG@10']:.4f}", f"{m['Unjudged@10']:.4f}"])
            if t == "all":
                shown.append(rows[-1])
    print("\n整體 (α = BM25 權重)：")
    print("| α | 方法 | P@10 | MAP | nDCG@10 | Unjudged@10 |\n|---|---|---|---|---|---|")
    for r in shown:
        print(f"| {r[0]} | {r[1]} | {r[3]} | {r[4]} | {r[5]} | {r[6]} |")
    risky = [r[1] for r in shown if float(r[6]) > 0.2]
    if risky:
        print(f"\n[注意] {', '.join(risky)} 的前 10 名有超過 20% 沒標註過，分數可能被低估，請先補標。")
    best = max(shown, key=lambda r: float(r[5]))
    print(f"\nnDCG@10 最高：α = {best[0]} ({best[1]}) {best[5]}")
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["alpha", "method", "type", "P@10", "MAP", "nDCG@10", "Unjudged@10"])
        w.writerows(rows)
    print(f"已存：{args.out}")


if __name__ == "__main__":
    main()
