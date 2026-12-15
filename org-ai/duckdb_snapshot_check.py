# duckdb_snapshot_check.py — 試作手順5：DuckDBでIcebergの旧版（スナップショット）を読む確認
#
# 目的（設計案-未決4点 2026-12-06 の前提確認）：
#   ベクトル検索を「エンジン内（DuckDB）」に置く決め方の前提として、
#   DuckDBがIcebergテーブル org_ai.cases をスナップショット指定で読め、
#   旧版と最新版で答えが変わること（条件1：確認できる）をDuckDB経由でも再現できるか確かめる。
#
# 範囲：読み取りのみ。テーブル・カタログは書き換えない。
# 実行： ~/workspace/org-ai-foundation で .venv/bin/python duckdb_snapshot_check.py

import json
from pathlib import Path

import duckdb

BASE_DIR = Path(__file__).resolve().parent
# DuckDBのiceberg_scanはメタデータファイルを直接指す（version-hintなしの推測読みを避ける）
TABLE_DIR = (
    BASE_DIR
    / "warehouse/org_ai/cases/metadata/00003-943d46d6-a201-450d-bedd-f2e822d8747c.metadata.json"
)

SNAPSHOT_1 = 5866483989638923315  # 初期投入（A1 roles = 作る＋直す）
SNAPSHOT_2 = 5070404664626456063  # 修正テスト（A1 roles = 作る）
SNAPSHOT_3 = 4652006620328470335  # 復元（最新版）

EXPECTED = {
    SNAPSHOT_1: ["A1", "A2", "A3", "A4", "A5"],
    SNAPSHOT_2: ["A2", "A3", "A4", "A5"],
    SNAPSHOT_3: ["A1", "A2", "A3", "A4", "A5"],
}


def q1_via_duckdb(con, snapshot_id):
    """Q1「『直す』役割の事例を挙げて」をDuckDBのIcebergスキャンで実行する。"""
    rows = con.execute(
        """
        SELECT id, roles
        FROM iceberg_scan(?, snapshot_from_id => ?)
        WHERE roles LIKE '%直す%'
        ORDER BY id
        """,
        [str(TABLE_DIR), snapshot_id],
    ).fetchall()
    return rows


def main():
    con = duckdb.connect()
    con.execute("INSTALL iceberg; LOAD iceberg;")
    con.execute("INSTALL avro; LOAD avro;")

    results = {}
    ok = True
    for snap, expected in EXPECTED.items():
        rows = q1_via_duckdb(con, snap)
        ids = [r[0] for r in rows]
        match = ids == expected
        ok = ok and match
        results[str(snap)] = {"q1_ids": ids, "expected": expected, "match": match}
        print(f"snapshot {snap}: Q1 -> {ids} (expected {expected}) match={match}")
        for r in rows:
            print(f"    {r[0]}: roles={r[1]}")

    total = con.execute(
        "SELECT count(*) FROM iceberg_scan(?)", [str(TABLE_DIR)]
    ).fetchone()[0]
    print(f"latest snapshot row count: {total} (expected 12)")
    ok = ok and total == 12

    out = {
        "check": "DuckDB iceberg_scan snapshot time-travel (Q1 roles contains 直す)",
        "duckdb_version": duckdb.__version__,
        "results": results,
        "latest_row_count": total,
        "all_match": ok,
    }
    out_path = BASE_DIR / "duckdb_snapshot_check_result.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"all_match={ok} -> {out_path}")


if __name__ == "__main__":
    main()
