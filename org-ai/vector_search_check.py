# vector_search_check.py — 試作：ベクトル検索をDuckDB内に足し、根拠（引いた行＋版）が見えるか確認
#
# 目的（設計案-未決4点 2026-12-06）：
#   「ベクトル検索をエンジン内（DuckDB）に置き、索引はIcebergデータから
#   スナップショットごとに再生成し、検索結果には引いた行とスナップショットIDを
#   セットで出す」が実物で回るか確かめる。
#   あわせて、人が1件直す（スナップショット2でA1のrolesが「作る＋直す」→「作る」）と
#   検索の根拠も変わり、旧版に固定すれば元の根拠が再現できるかを見る。
#
# 埋め込みについて（正直な前提）：
#   今回は暫定として、文字n-gram（2〜3文字）のTF-IDFベクトルをローカルで計算する。
#   外部APIは使わず、モデル取得もしない。意味の近さは「文字の重なり」止まりで、
#   同義語の言い換えには弱い。実モデルの埋め込みに差し替えても、
#   「スナップショットごとに索引を作り直す／結果に版を付ける」配管はそのまま使える。
#
# 範囲：読み取りのみ。Icebergテーブル・カタログは書き換えない（索引は一時テーブル）。
# 実行： ~/workspace/org-ai-foundation で .venv/bin/python vector_search_check.py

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

TOP_K = 3


def ngrams(text, ns=(2, 3)):
    text = "".join(text.split())
    grams = []
    for n in ns:
        grams.extend(text[i : i + n] for i in range(len(text) - n + 1))
    return grams


def build_tfidf(docs):
    """docs: list[str] -> (vocab list, idf list, vectors list[list[float]] L2正規化済み)"""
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


def main():
    con = duckdb.connect()
    con.execute("INSTALL iceberg; LOAD iceberg;")
    con.execute("INSTALL avro; LOAD avro;")

    out = {
        "check": "vector search inside DuckDB, index rebuilt per Iceberg snapshot, evidence rows carry snapshot_id",
        "duckdb_version": duckdb.__version__,
        "embedding": "interim: character n-gram (2-3) TF-IDF, computed locally; no external API, no model download",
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
        docs = [f"{r[1]} {r[2]} {r[3]} {r[4]}" for r in rows]
        vocab, _idf, vectors, vectorize = build_tfidf(docs)

        con.execute("DROP TABLE IF EXISTS vec_index")
        con.execute(
            "CREATE TEMP TABLE vec_index (snapshot_id BIGINT, id VARCHAR, title VARCHAR, roles VARCHAR, embedding FLOAT[])"
        )
        for r, vec in zip(rows, vectors):
            con.execute(
                "INSERT INTO vec_index VALUES (?, ?, ?, ?, ?)",
                [snap_id, r[0], r[1], r[3], vec],
            )

        snap_out = {"label": label, "row_count": len(rows), "vocab_size": len(vocab), "queries": {}}
        for qid, qtext in QUERIES.items():
            qvec = vectorize(qtext)
            # Qaは修正の効き方を見るため全件の順位も残す
            limit = len(rows) if qid == "Qa_直す" else TOP_K
            hits = con.execute(
                """
                SELECT id, title, roles, list_cosine_similarity(embedding, ?::FLOAT[]) AS score
                FROM vec_index
                ORDER BY score DESC
                LIMIT ?
                """,
                [qvec, limit],
            ).fetchall()
            snap_out["queries"][qid] = {
                "query": qtext,
                "hits": [
                    {"id": h[0], "title": h[1], "roles": h[2], "score": round(float(h[3]), 4), "snapshot_id": snap_id}
                    for h in hits
                ],
            }
            print(f"[{label}] {qid}「{qtext}」")
            for h in hits:
                print(f"    {h[0]} score={float(h[3]):.4f} roles={h[2]}  {h[1]}")
        out["snapshots"][str(snap_id)] = snap_out

    # 判定：QaでA1の順位・スコアが版2で下がり、版3で戻るか（修正が検索の根拠に効くか）
    def a1_rank(snap_id):
        hits = out["snapshots"][str(snap_id)]["queries"]["Qa_直す"]["hits"]
        for i, h in enumerate(hits):
            if h["id"] == "A1":
                return i + 1, h["score"]
        return None, None

    r1 = a1_rank(5866483989638923315)
    r2 = a1_rank(5070404664626456063)
    r3 = a1_rank(4652006620328470335)
    out["correction_effect_Qa_A1"] = {
        "snapshot1_rank_score": r1,
        "snapshot2_rank_score": r2,
        "snapshot3_rank_score": r3,
    }
    print(f"A1 in Qa: snap1 rank/score={r1}, snap2={r2}, snap3={r3}")

    out_path = BASE_DIR / "vector_search_check_result.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"-> {out_path}")


if __name__ == "__main__":
    main()
