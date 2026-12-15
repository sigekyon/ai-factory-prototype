# hybrid_search.py — 根拠ビューア用のベクトル検索（意味埋め込み＋TF-IDF融合）
#
# vector_search_semantic_check.py / vector_search_hybrid_check.py と同一手順：
#   文書テキスト = title + what + roles + boundary_memo
#   意味埋め込み = multilingual-e5-small（ONNX int8、ローカル、外部APIなし）
#   TF-IDF = 文字2-3gram
#   スコア融合 = 方式ごとにmin-max正規化し、意味0.7／TF-IDF 0.3
# Icebergテーブルは読み取りのみ。索引は呼び出し側がスナップショットごとに作る。

import math
import time
from collections import Counter
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
MODEL_DIR = BASE_DIR / "models/multilingual-e5-small"
MODEL_PATH = MODEL_DIR / "onnx/model_quantized.onnx"
TOKENIZER_PATH = MODEL_DIR / "tokenizer.json"
MAX_LEN = 512

SEMANTIC_WEIGHT = 0.7
TFIDF_WEIGHT = 0.3


def doc_text(row):
    return f"{row['title']} {row['what']} {row['roles']} {row['boundary_memo']}"


class E5Embedder:
    """multilingual-e5-small（ONNX int8）のローカル埋め込み生成。"""

    def __init__(self):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self._np = np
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
        np = self._np
        encs = self.tokenizer.encode_batch([prefix + t for t in texts])
        input_ids = np.array([e.ids for e in encs], dtype=np.int64)
        attention_mask = np.array([e.attention_mask for e in encs], dtype=np.int64)
        feeds = {"input_ids": input_ids, "attention_mask": attention_mask}
        if "token_type_ids" in self.input_names:
            feeds["token_type_ids"] = np.zeros_like(input_ids)
        hidden = self.session.run(None, feeds)[0]
        mask = attention_mask[:, :, None].astype(np.float32)
        pooled = (hidden * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1e-9, None)
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        pooled = pooled / np.clip(norms, 1e-9, None)
        return [v.astype(np.float32).tolist() for v in pooled]


def _ngrams(text, ns=(2, 3)):
    text = "".join(text.split())
    grams = []
    for n in ns:
        grams.extend(text[i : i + n] for i in range(len(text) - n + 1))
    return grams


def _build_tfidf(docs):
    doc_grams = [Counter(_ngrams(d)) for d in docs]
    vocab = sorted({g for c in doc_grams for g in c})
    index = {g: i for i, g in enumerate(vocab)}
    n_docs = len(docs)
    df = Counter()
    for c in doc_grams:
        for g in c:
            df[g] += 1
    idf = [math.log((n_docs + 1) / (df[g] + 1)) + 1.0 for g in vocab]

    def vectorize(text):
        counts = Counter(_ngrams(text))
        vec = [0.0] * len(vocab)
        for g, cnt in counts.items():
            if g in index:
                vec[index[g]] = cnt * idf[index[g]]
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    return [vectorize(d) for d in docs], vectorize


def _cosine(a, b):
    return sum(x * y for x, y in zip(a, b))


def _rank_map(scores):
    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    return {doc_id: i + 1 for i, (doc_id, _) in enumerate(ordered)}


def _minmax(scores):
    lo, hi = min(scores.values()), max(scores.values())
    rng = (hi - lo) or 1.0
    return {d: (v - lo) / rng for d, v in scores.items()}


def hybrid_rank(rows, query, embedder, doc_vectors=None):
    """rows（選択中スナップショットの全行）を query で順位付けする。

    返り値: [{id, semantic_score, semantic_rank, tfidf_score, tfidf_rank,
              fusion_score, fusion_rank}] を fusion 順で返す。
    doc_vectors を渡すと文書埋め込みの再計算を省く（スナップショット単位のキャッシュ用）。
    """
    docs = [doc_text(r) for r in rows]
    doc_ids = [r["id"] for r in rows]

    if doc_vectors is None:
        doc_vectors = embedder.encode(docs, "passage: ")
    qvec = embedder.encode([query], "query: ")[0]
    semantic_scores = {d: _cosine(qvec, v) for d, v in zip(doc_ids, doc_vectors)}

    tfidf_vectors, vectorize = _build_tfidf(docs)
    tq = vectorize(query)
    tfidf_scores = {d: _cosine(tq, v) for d, v in zip(doc_ids, tfidf_vectors)}

    semantic_ranks = _rank_map(semantic_scores)
    tfidf_ranks = _rank_map(tfidf_scores)

    sem_norm = _minmax(semantic_scores)
    tf_norm = _minmax(tfidf_scores)
    fusion_scores = {
        d: SEMANTIC_WEIGHT * sem_norm[d] + TFIDF_WEIGHT * tf_norm[d] for d in doc_ids
    }
    fusion_ranks = _rank_map(fusion_scores)

    result = [
        {
            "id": d,
            "semantic_score": round(semantic_scores[d], 4),
            "semantic_rank": semantic_ranks[d],
            "tfidf_score": round(tfidf_scores[d], 4),
            "tfidf_rank": tfidf_ranks[d],
            "fusion_score": round(fusion_scores[d], 4),
            "fusion_rank": fusion_ranks[d],
        }
        for d in doc_ids
    ]
    result.sort(key=lambda x: x["fusion_rank"])
    return result
