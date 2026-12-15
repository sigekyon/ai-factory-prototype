# search_alias_experiment.py — 「検索用別名欄（search_alias）」の試行（2026-12-10）
#
# 背景: 修正と索引の実験で「索引対象の欄への修正は順位に効く」ことが分かった。
# 含意として、boundary_memo への追記ではなく専用欄 search_alias を新設して
# 索引対象テキストに含める方が、後から辿れて意味も混ざらない、という案が出た。
# 本試行はその案を実測する。
#   条件0: 現行（title + what + roles + boundary_memo）
#   条件1: 条件0 + search_alias（A1・B5 に現場の言い回しを別名として追加）
# 別名は評価クエリの文言そのものを含めない（答えを埋め込む形にしない）。
# 評価は方式比較評価の10問＋別名にも評価10問にも無い言い回しの保留2問。
# Icebergテーブルは読み取りのみ（cases_snapshot.json の行をメモリ上で複製）。

import copy
import json
from pathlib import Path

from hybrid_search import E5Embedder, _build_tfidf, _cosine, _minmax, _rank_map

BASE = Path(__file__).resolve().parent

ALIASES = {
    # A1: 融合で「言葉で自動化の流れを作る」が4位に落ちた事例
    "A1": "自然言語でワークフローを組む 会話で自動化を組み立てる",
    # B5: 融合で「お客さんからの注文を早く処理する」が5位のままだった事例
    "B5": "受注や商談の情報を自動で更新する 営業記録の自動更新",
}

HELD_OUT = [
    {"q": "話しかけるだけで連携の仕組みを組み立てる", "exp": ["A6", "A1"]},
    {"q": "商談のメモをCRMに反映する", "exp": ["B5"]},
]


def doc_text(row, with_alias):
    text = f"{row['title']} {row['what']} {row['roles']} {row['boundary_memo']}"
    if with_alias:
        text += " " + row.get("search_alias", "")
    return text


def rank(rows, query, embedder, with_alias):
    docs = [doc_text(r, with_alias) for r in rows]
    ids = [r["id"] for r in rows]
    doc_vecs = embedder.encode(docs, "passage: ")
    q_vec = embedder.encode([query], "query: ")[0]
    sem = {i: _cosine(q_vec, v) for i, v in zip(ids, doc_vecs)}
    tf_docs, vectorize = _build_tfidf(docs)
    q_tf = vectorize(query)
    tf = {i: _cosine(q_tf, v) for i, v in zip(ids, tf_docs)}
    sem_n, tf_n = _minmax(sem), _minmax(tf)
    fusion = {i: 0.7 * sem_n[i] + 0.3 * tf_n[i] for i in ids}
    order = sorted(fusion, key=lambda d: (-fusion[d], d))
    return order


def evaluate(rows, queries, embedder, with_alias):
    out = {}
    top3_hits = 0
    rank_sum = 0
    firsts = 0
    for q in queries:
        order = rank(rows, q["q"], embedder, with_alias)
        exp_ranks = {e: order.index(e) + 1 for e in q["exp"]}
        out[q["q"]] = {"top3": order[:3], "exp_ranks": exp_ranks}
        top3_hits += sum(1 for r in exp_ranks.values() if r <= 3)
        rank_sum += min(exp_ranks.values())
        if min(exp_ranks.values()) == 1:
            firsts += 1
    total_exp = sum(len(q["exp"]) for q in queries)
    return out, {"top3_hits": f"{top3_hits}/{total_exp}", "firsts": f"{firsts}/{len(queries)}", "rank_sum": rank_sum}


def main():
    data = json.loads((BASE / "cases_snapshot.json").read_text(encoding="utf-8"))
    rows0 = data["rows"]
    ev = json.loads((BASE / "方式比較評価-2026-12-10.json").read_text(encoding="utf-8"))
    queries = ev["queries"]

    rows1 = copy.deepcopy(rows0)
    for r in rows1:
        if r["id"] in ALIASES:
            r["search_alias"] = ALIASES[r["id"]]

    embedder = E5Embedder()
    base_eval, base_sum = evaluate(rows0, queries, embedder, False)
    alias_eval, alias_sum = evaluate(rows1, queries, embedder, True)
    base_held, base_held_sum = evaluate(rows0, HELD_OUT, embedder, False)
    alias_held, alias_held_sum = evaluate(rows1, HELD_OUT, embedder, True)

    result = {
        "aliases": ALIASES,
        "eval10_baseline": {"summary": base_sum, "detail": base_eval},
        "eval10_alias": {"summary": alias_sum, "detail": alias_eval},
        "heldout_baseline": {"summary": base_held_sum, "detail": base_held},
        "heldout_alias": {"summary": alias_held_sum, "detail": alias_held},
    }
    (BASE / "search_alias-実験結果-2026-12-10.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print("eval10 baseline:", base_sum)
    print("eval10 alias   :", alias_sum)
    print("heldout baseline:", base_held_sum, base_held)
    print("heldout alias   :", alias_held_sum, alias_held)
    for q in queries:
        qq = q["q"]
        if base_eval[qq]["top3"] != alias_eval[qq]["top3"]:
            print("top3 changed:", qq, base_eval[qq]["top3"], "->", alias_eval[qq]["top3"])


if __name__ == "__main__":
    main()
