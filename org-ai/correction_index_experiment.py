# correction_index_experiment.py — 「人の修正が検索順位に効くか」の実測（2026-12-10）
#
# 背景: 根拠ビューアの索引対象テキストは title + what + roles + boundary_memo の4欄
# （hybrid_search.doc_text）。修正がこの4欄の外に置かれると、検索順位には効かないはず。
# 3条件で同じ評価クエリ10問を回し、順位の変化を比べる。
#   条件0: 現状（修正なし）
#   条件1: 修正を索引対象外の新欄 correction_note に置く（現行 doc_text は読まない）
#   条件2: 同じ修正文を索引対象の boundary_memo 末尾に追記する
# 修正シナリオ: A1（Zapier）について、利用者が「言葉で自動化の流れを作る」
# 「自然言語でワークフローを組む」と表現する、という現場の言い回しを人が追記した想定。
# Icebergテーブルは読み取りのみ（cases_snapshot.json の行をメモリ上で複製して使う）。

import copy
import json
from pathlib import Path

from hybrid_search import E5Embedder, hybrid_rank

BASE = Path(__file__).resolve().parent
CORRECTION = (
    "利用者の言い回しでは「言葉で自動化の流れを作る」「自然言語でワークフローを組む」"
    "と表現されることが多い。"
)


def ranks(rows, queries, embedder):
    out = {}
    for q in queries:
        res = hybrid_rank(rows, q["q"], embedder)
        order = [r["id"] for r in res]
        out[q["q"]] = {
            "top3": order[:3],
            "exp_ranks": {e: order.index(e) + 1 for e in q["exp"]},
            "a1_rank": order.index("A1") + 1,
        }
    return out


def main():
    data = json.loads((BASE / "cases_snapshot.json").read_text(encoding="utf-8"))
    rows0 = data["rows"]
    ev = json.loads((BASE / "方式比較評価-2026-12-10.json").read_text(encoding="utf-8"))
    queries = ev["queries"]

    rows1 = copy.deepcopy(rows0)
    for r in rows1:
        if r["id"] == "A1":
            r["correction_note"] = CORRECTION

    rows2 = copy.deepcopy(rows0)
    for r in rows2:
        if r["id"] == "A1":
            r["boundary_memo"] = r["boundary_memo"] + CORRECTION

    embedder = E5Embedder()
    result = {
        "correction": CORRECTION,
        "condition0_baseline": ranks(rows0, queries, embedder),
        "condition1_nonindexed_field": ranks(rows1, queries, embedder),
        "condition2_indexed_memo": ranks(rows2, queries, embedder),
    }
    (BASE / "修正と索引-実験結果-2026-12-10.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    for q in queries:
        qq = q["q"]
        print(
            qq,
            "| A1 rank:",
            result["condition0_baseline"][qq]["a1_rank"],
            "->",
            result["condition1_nonindexed_field"][qq]["a1_rank"],
            "->",
            result["condition2_indexed_memo"][qq]["a1_rank"],
            "| top3(条件2):",
            result["condition2_indexed_memo"][qq]["top3"],
        )


if __name__ == "__main__":
    main()
