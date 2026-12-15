# vector_search_semantic_check.py — 試作：ベクトル検索の埋め込みを
# 暫定TF-IDFからローカルの意味埋め込みモデル（multilingual-e5-small, ONNX int8）に
# 差し替えて、言い換え（「直してくれる」↔「復旧」）を拾えるか確かめる。
#
# 配管は vector_search_check.py と同一：
#   スナップショットごとに iceberg_scan(snapshot_from_id) で12件を読み、
#   その版の行だけで索引（DuckDB一時テーブル）を作り直し、
#   list_cosine_similarity で検索、結果行に snapshot_id と roles を付ける。
# 差し替えは埋め込み生成だけ。Icebergテーブル・カタログは書き換えない（読み取りのみ）。
#
# モデル： Xenova/multilingual-e5-small（intfloat/multilingual-e5-small のONNX量子化版）
#   取得元 https://huggingface.co/Xenova/multilingual-e5-small
#   onnx/model_quantized.onnx（118,308,185 bytes, int8）, 384次元, XLM-R系トークナイザ
#   e5系の作法どおり、文書には "passage: "、クエリには "query: " を前置する。
#   外部APIは使わない（モデルはローカルファイル、推論はonnxruntime CPU）。
#
# 実行： ~/workspace/org-ai-foundation で .venv/bin/python vector_search_semantic_check.py

import json
import time
from pathlib import Path

import duckdb
import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

BASE_DIR = Path(__file__).resolve().parent
TABLE_DIR = (
    BASE_DIR
    / "warehouse/org_ai/cases/metadata/00003-943d46d6-a201-450d-bedd-f2e822d8747c.metadata.json"
)
MODEL_DIR = BASE_DIR / "models/multilingual-e5-small"
MODEL_PATH = MODEL_DIR / "onnx/model_quantized.onnx"
TOKENIZER_PATH = MODEL_DIR / "tokenizer.json"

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
MAX_LEN = 512


class E5Embedder:
    def __init__(self):
        t0 = time.perf_counter()
        self.tokenizer = Tokenizer.from_file(str(TOKENIZER_PATH))
        self.tokenizer.enable_padding(pad_id=0, pad_token="<pad>")
        self.tokenizer.enable_truncation(max_length=MAX_LEN)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        self.session = ort.InferenceSession(
            str(MODEL_PATH), sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self.input_names = {i.name for i in self.session.get_inputs()}
        self.load_seconds = time.perf_counter() - t0

    def encode(self, texts, prefix):
        encs = self.tokenizer.encode_batch([prefix + t for t in texts])
        input_ids = np.array([e.ids for e in encs], dtype=np.int64)
        attention_mask = np.array([e.attention_mask for e in encs], dtype=np.int64)
        feeds = {"input_ids": input_ids, "attention_mask": attention_mask}
        if "token_type_ids" in self.input_names:
            feeds["token_type_ids"] = np.zeros_like(input_ids)
        hidden = self.session.run(None, feeds)[0]  # (batch, seq, 384)
        mask = attention_mask[:, :, None].astype(np.float32)
        pooled = (hidden * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1e-9, None)
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        pooled = pooled / np.clip(norms, 1e-9, None)
        return [v.astype(np.float32).tolist() for v in pooled]


def main():
    embedder = E5Embedder()
    print(f"model loaded in {embedder.load_seconds:.2f}s")

    con = duckdb.connect()
    con.execute("INSTALL iceberg; LOAD iceberg;")
    con.execute("INSTALL avro; LOAD avro;")

    out = {
        "check": "semantic vector search inside DuckDB (multilingual-e5-small ONNX int8), index rebuilt per Iceberg snapshot, evidence rows carry snapshot_id",
        "duckdb_version": duckdb.__version__,
        "embedding": {
            "model": "Xenova/multilingual-e5-small (intfloat/multilingual-e5-small ONNX quantized)",
            "source": "https://huggingface.co/Xenova/multilingual-e5-small",
            "model_file": "models/multilingual-e5-small/onnx/model_quantized.onnx",
            "model_bytes": MODEL_PATH.stat().st_size,
            "dimensions": 384,
            "runtime": f"onnxruntime {ort.__version__} CPU, local files only, no external API",
            "prefixes": {"passage": "passage: ", "query": "query: "},
            "model_load_seconds": round(embedder.load_seconds, 3),
        },
        "snapshots": {},
    }

    total_embed_seconds = 0.0
    total_search_seconds = 0.0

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

        t0 = time.perf_counter()
        vectors = embedder.encode(docs, "passage: ")
        embed_seconds = time.perf_counter() - t0
        total_embed_seconds += embed_seconds

        con.execute("DROP TABLE IF EXISTS vec_index")
        con.execute(
            "CREATE TEMP TABLE vec_index (snapshot_id BIGINT, id VARCHAR, title VARCHAR, roles VARCHAR, embedding FLOAT[])"
        )
        for r, vec in zip(rows, vectors):
            con.execute(
                "INSERT INTO vec_index VALUES (?, ?, ?, ?, ?)",
                [snap_id, r[0], r[1], r[3], vec],
            )

        snap_out = {
            "label": label,
            "row_count": len(rows),
            "dimensions": len(vectors[0]),
            "doc_embed_seconds": round(embed_seconds, 3),
            "queries": {},
        }
        for qid, qtext in QUERIES.items():
            t0 = time.perf_counter()
            qvec = embedder.encode([qtext], "query: ")[0]
            hits = con.execute(
                """
                SELECT id, title, roles, list_cosine_similarity(embedding, ?::FLOAT[]) AS score
                FROM vec_index
                ORDER BY score DESC
                """,
                [qvec],
            ).fetchall()
            search_seconds = time.perf_counter() - t0
            total_search_seconds += search_seconds
            snap_out["queries"][qid] = {
                "query": qtext,
                "search_seconds": round(search_seconds, 3),
                "hits": [
                    {
                        "rank": i + 1,
                        "id": h[0],
                        "title": h[1],
                        "roles": h[2],
                        "score": round(float(h[3]), 4),
                        "snapshot_id": snap_id,
                    }
                    for i, h in enumerate(hits)
                ],
            }
            print(f"[{label}] {qid}「{qtext}」 embed+search={search_seconds:.3f}s")
            for i, h in enumerate(hits):
                mark = " <-- A2" if h[0] == "A2" else ""
                print(f"    {i+1:2d}. {h[0]} score={float(h[3]):.4f} roles={h[2]}  {h[1]}{mark}")
        out["snapshots"][str(snap_id)] = snap_out

    def rank_score(snap_id, qid, doc_id):
        for h in out["snapshots"][str(snap_id)]["queries"][qid]["hits"]:
            if h["id"] == doc_id:
                return h["rank"], h["score"]
        return None, None

    # 判定1：QaでA2（TF-IDFではスコア0.0000・最下位）が拾えるか
    out["a2_in_Qa"] = {
        f"snapshot{i+1}": rank_score(sid, "Qa_直す", "A2")
        for i, sid in enumerate(SNAPSHOTS)
    }
    # 判定2：QaでA1の順位・スコアが版2で動き、版3で戻るか
    out["correction_effect_Qa_A1"] = {
        f"snapshot{i+1}_rank_score": rank_score(sid, "Qa_直す", "A1")
        for i, sid in enumerate(SNAPSHOTS)
    }
    out["timing"] = {
        "model_load_seconds": round(embedder.load_seconds, 3),
        "doc_embed_seconds_total_3snapshots_x12": round(total_embed_seconds, 3),
        "query_embed_plus_search_seconds_total_9queries": round(total_search_seconds, 3),
    }
    print(f"A2 in Qa: {out['a2_in_Qa']}")
    print(f"A1 in Qa: {out['correction_effect_Qa_A1']}")
    print(f"timing: {out['timing']}")

    # TF-IDF版との順位比較（既存結果があれば取り込む）
    tfidf_path = BASE_DIR / "vector_search_check_result.json"
    if tfidf_path.exists():
        tfidf = json.loads(tfidf_path.read_text(encoding="utf-8"))
        comparison = {}
        for sid in SNAPSHOTS:
            comparison[str(sid)] = {}
            for qid in QUERIES:
                tf_hits = tfidf["snapshots"][str(sid)]["queries"][qid]["hits"]
                sem_hits = out["snapshots"][str(sid)]["queries"][qid]["hits"]
                comparison[str(sid)][qid] = {
                    "tfidf_top3": [
                        {"rank": i + 1, "id": h["id"], "score": h["score"]}
                        for i, h in enumerate(tf_hits[:TOP_K])
                    ],
                    "semantic_top3": [
                        {"rank": h["rank"], "id": h["id"], "score": h["score"]}
                        for h in sem_hits[:TOP_K]
                    ],
                }
            # QaのA2順位（TF-IDFは全件記録あり）
            tf_qa = tfidf["snapshots"][str(sid)]["queries"]["Qa_直す"]["hits"]
            tf_a2 = next(
                ({"rank": i + 1, "score": h["score"]} for i, h in enumerate(tf_qa) if h["id"] == "A2"),
                None,
            )
            sem_a2 = rank_score(sid, "Qa_直す", "A2")
            comparison[str(sid)]["Qa_直す"]["A2"] = {
                "tfidf": tf_a2,
                "semantic": {"rank": sem_a2[0], "score": sem_a2[1]},
            }
        out["tfidf_comparison"] = comparison

    out_path = BASE_DIR / "vector_search_semantic_result.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"-> {out_path}")


if __name__ == "__main__":
    main()
