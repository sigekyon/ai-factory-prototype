# verify_hybrid_viewer.py — ビューア組み込み用 hybrid_search の検証
# ハイブリッド確認-2026-12-07.md の数値（スナップショット1）と一致するかを見る。
# 実行: .venv/bin/python verify_hybrid_viewer.py

from pathlib import Path

from pyiceberg.catalog import load_catalog

from hybrid_search import E5Embedder, hybrid_rank

BASE_DIR = Path(__file__).resolve().parent
SNAPSHOT1 = 5866483989638923315

QUERIES = {
    "Qa": "壊れたら自動で直してくれる仕組み",
    "Qb": "夜中に呼び出されなくて済む運用",
    "Qc": "請求書の処理を自動化する事務の事例",
}


def main():
    catalog = load_catalog(
        "default",
        **{
            "type": "sql",
            "uri": f"sqlite:///{BASE_DIR / 'catalog.db'}",
            "warehouse": f"file://{BASE_DIR / 'warehouse'}",
        },
    )
    table = catalog.load_table("org_ai.cases")
    rows = table.scan(snapshot_id=SNAPSHOT1).to_arrow().to_pylist()
    rows.sort(key=lambda r: r["id"])
    print(f"rows={len(rows)} snapshot={SNAPSHOT1}")

    embedder = E5Embedder()
    print(f"model loaded in {embedder.load_seconds:.2f}s")

    checks = []
    for qid, qtext in QUERIES.items():
        ranked = hybrid_rank(rows, qtext, embedder)
        by_id = {r["id"]: r for r in ranked}
        top3 = [(r["id"], r["fusion_score"]) for r in ranked[:3]]
        print(f"{qid}「{qtext}」 fusion top3={top3}")
        print(
            f"   A2: semantic_rank={by_id['A2']['semantic_rank']} "
            f"tfidf_rank={by_id['A2']['tfidf_rank']} fusion_rank={by_id['A2']['fusion_rank']}"
        )
        if qid == "Qa":
            checks.append(("Qa semantic A2 rank==3", by_id["A2"]["semantic_rank"] == 3))
            checks.append(("Qa fusion A2 rank==4", by_id["A2"]["fusion_rank"] == 4))
        if qid == "Qb":
            checks.append(
                ("Qb fusion top2==A3,A2", [r["id"] for r in ranked[:2]] == ["A3", "A2"])
            )
            checks.append(("Qb semantic B6 rank==1", by_id["B6"]["semantic_rank"] == 1))
        if qid == "Qc":
            checks.append(("Qc fusion B2 rank==1", by_id["B2"]["fusion_rank"] == 1))

    print()
    ok = True
    for name, passed in checks:
        print(f"{'PASS' if passed else 'FAIL'}: {name}")
        ok = ok and passed
    print("ALL PASS" if ok else "SOME FAILED")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
