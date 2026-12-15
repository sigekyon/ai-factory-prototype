# vector_search_hybrid_check.py — TF-IDFと意味埋め込みの順位融合（RRF）が
# 単独方式の弱点を補えるか確認する。読み取りのみ（Icebergテーブル未変更）。
# TF-IDFスコアは vector_search_check.py と同一手順で再計算し全12件分を得る。
# 意味埋め込みスコアは vector_search_semantic_result.json（2026-12-07実測）を使う。
# 実行: .venv/bin/python vector_search_hybrid_check.py

import json
import math
from collections import Counter
from pathlib import Path

import duckdb

BASE_DIR = Path(__file__).resolve().parent
TABLE_DIR = (
    BASE_DIR
    / "warehouse/org_ai/cases/metadata/00003-943d46d6-a201-450d-bedd-f2e822d8747c.metadata.json"
)

SNAPSHOTS = {
    5866483989638923315: "初期投入（A1 roles = 作る＋直す）",
    5070404664626456063: "修正テスト（A1 roles = 作る）",
    4652006620328470335: "復元・最新（A1 roles = 作る＋直す）",
}

QUERIES = {
    "Qa_直す": "壊れたら自動で直してくれる仕組み",
    "Qb_夜中": "夜中に呼び出されなくて済む運用",
    "Qc_事務": "請求書の処理を自動化する事務の事例",
}

RRF_K = 60


def ngrams(text, ns=(2, 3)):
    text = "".join(text.split())
    grams = []
    for n in ns:
        grams.extend(text[i : i + n] for i in range(len(text) - n + 1))
    return grams


def build_tfidf(docs):
    doc_grams = [Counter(ngrams(d)) for d in docs]
    vocab = sorted({g for c in doc_grams for g in c})
    index = {g: i for i, g in enumerate(vocab)}
    n_docs = len(docs)
    df = Counter()
    for c in doc_grams:
        for g in c:
            df[g] += 1
    idf = [math.log((n_docs + 1) / (df[g] + 1)) + 1.0 for g in vocab]

    def vectorize(text):
        counts = Counter(ngrams(text))
        vec = [0.0] * len(vocab)
        for g, cnt in counts.items():
            if g in index:
                vec[index[g]] = cnt * idf[index[g]]
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    return vocab, idf, [vectorize(d) for d in docs], vectorize


def cosine(a, b):
    return sum(x * y for x, y in zip(a, b))


def rank_map(scores):
    """scores: {id: score} -> {id: rank(1始まり)} 同点はid順で安定化"""
    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    return {doc_id: i + 1 for i, (doc_id, _) in enumerate(ordered)}, ordered


def main():
    semantic = json.loads(
        (BASE_DIR / "vector_search_semantic_result.json").read_text(encoding="utf-8")
    )

    con = duckdb.connect()
    con.execute("INSTALL iceberg; LOAD iceberg;")
    con.execute("INSTALL avro; LOAD avro;")

    out = {
        "check": "hybrid rank fusion (RRF k=60) of TF-IDF and multilingual-e5-small semantic scores",
        "tfidf": "recomputed with the same procedure as vector_search_check.py, all 12 docs",
        "semantic_source": "vector_search_semantic_result.json (2026-12-07)",
        "snapshots": {},
    }

    for snap_id, label in SNAPSHOTS.items():
        rows = con.execute(
            """
            SELECT id, title, what, roles, boundary_memo
            FROM iceberg_scan(?, snapshot_from_id => ?)
            ORDER BY id
            """,
            [str(TABLE_DIR), snap_id],
        ).fetchall()
        titles = {r[0]: r[1] for r in rows}
        docs = [f"{r[1]} {r[2]} {r[3]} {r[4]}" for r in rows]
        _vocab, _idf, vectors, vectorize = build_tfidf(docs)
        doc_ids = [r[0] for r in rows]

        snap_out = {"label": label, "queries": {}}
        sem_snap = semantic["snapshots"][str(snap_id)]
        for qid, qtext in QUERIES.items():
            qvec = vectorize(qtext)
            tfidf_scores = {d: cosine(qvec, v) for d, v in zip(doc_ids, vectors)}
            sem_scores = {
                h["id"]: h["score"] for h in sem_snap["queries"][qid]["hits"]
            }
            tfidf_ranks, _ = rank_map(tfidf_scores)
            sem_ranks, _ = rank_map(sem_scores)

            rrf = {
                d: 1.0 / (RRF_K + tfidf_ranks[d]) + 1.0 / (RRF_K + sem_ranks[d])
                for d in doc_ids
            }
            rrf_ranks, rrf_ordered = rank_map(rrf)

            def minmax(scores):
                lo, hi = min(scores.values()), max(scores.values())
                rng = (hi - lo) or 1.0
                return {d: (v - lo) / rng for d, v in scores.items()}

            tfidf_norm = minmax(tfidf_scores)
            sem_norm = minmax(sem_scores)
            # スコア融合: 意味埋め込み主・TF-IDF従（0.7/0.3）。重み比較はメモ参照
            score_fusion = {
                d: 0.3 * tfidf_norm[d] + 0.7 * sem_norm[d] for d in doc_ids
            }
            sf_ranks, sf_ordered = rank_map(score_fusion)

            def top(ranks, scores, k=3):
                ordered = sorted(ranks.items(), key=lambda kv: kv[1])[:k]
                return [
                    {
                        "rank": r,
                        "id": d,
                        "title": titles[d],
                        "score": round(scores[d], 4),
                    }
                    for d, r in ordered
                ]

            snap_out["queries"][qid] = {
                "query": qtext,
                "tfidf_top3": top(tfidf_ranks, tfidf_scores),
                "semantic_top3": top(sem_ranks, sem_scores),
                "rrf_top5": [
                    {
                        "rank": rrf_ranks[d],
                        "id": d,
                        "title": titles[d],
                        "rrf": round(s, 5),
                        "tfidf_rank": tfidf_ranks[d],
                        "semantic_rank": sem_ranks[d],
                    }
                    for d, s in rrf_ordered[:5]
                ],
                "score_fusion_top5": [
                    {
                        "rank": sf_ranks[d],
                        "id": d,
                        "title": titles[d],
                        "fusion": round(s, 4),
                        "tfidf_rank": tfidf_ranks[d],
                        "semantic_rank": sem_ranks[d],
                    }
                    for d, s in sf_ordered[:5]
                ],
                "watch": {
                    doc: {
                        "tfidf_rank": tfidf_ranks[doc],
                        "semantic_rank": sem_ranks[doc],
                        "rrf_rank": rrf_ranks[doc],
                        "score_fusion_rank": sf_ranks[doc],
                    }
                    for doc in ("A2", "A1", "A3", "B2", "B6")
                },
            }
        out["snapshots"][str(snap_id)] = snap_out

    result_path = BASE_DIR / "vector_search_hybrid_result.json"
    result_path.write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"wrote {result_path}")
    for snap_id, snap in out["snapshots"].items():
        print(f"\n== {snap['label']} ==")
        for qid, q in snap["queries"].items():
            print(f"{qid}「{q['query']}」")
            print("  TF-IDF   :", [(h["id"], h["score"]) for h in q["tfidf_top3"]])
            print("  semantic :", [(h["id"], h["score"]) for h in q["semantic_top3"]])
            print(
                "  RRF      :",
                [(h["id"], h["tfidf_rank"], h["semantic_rank"]) for h in q["rrf_top5"]],
            )
            print(
                "  scoreF   :",
                [
                    (h["id"], h["tfidf_rank"], h["semantic_rank"])
                    for h in q["score_fusion_top5"]
                ],
            )


if __name__ == "__main__":
    main()
