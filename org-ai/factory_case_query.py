# factory_case_query.py — AIファクトリーの作業員が組織版AIの事例データを版指定で読むための道具
#
# 目的：作業員の回答が「どの版（スナップショット）のデータに基づくか」を機械的に残す。
# 読み取りのみ。テーブル・カタログは書き換えない。
#
# 使い方：
#   .venv/bin/python factory_case_query.py --snapshot 5866483989638923315 --role 直す
#   .venv/bin/python factory_case_query.py --snapshot latest --role 直す
# 出力：JSON（snapshot_id と、該当事例の一覧）

import argparse
import json
from pathlib import Path

import duckdb

BASE_DIR = Path(__file__).resolve().parent
TABLE_DIR = (
    BASE_DIR
    / "warehouse/org_ai/cases/metadata/00003-943d46d6-a201-450d-bedd-f2e822d8747c.metadata.json"
)


def resolve_latest_snapshot(con):
    rows = con.execute(
        "SELECT snapshot_id FROM iceberg_snapshots(?) ORDER BY timestamp_ms DESC LIMIT 1",
        [str(TABLE_DIR)],
    ).fetchall()
    if not rows:
        raise SystemExit("スナップショットが見つかりません")
    return rows[0][0]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", required=True, help="スナップショットID、または latest")
    parser.add_argument("--role", default=None, help="roles列に含まれる語（例：直す）")
    args = parser.parse_args()

    con = duckdb.connect()
    con.execute("INSTALL iceberg; LOAD iceberg;")
    con.execute("INSTALL avro; LOAD avro;")

    if args.snapshot == "latest":
        snapshot_id = resolve_latest_snapshot(con)
    else:
        snapshot_id = int(args.snapshot)

    sql = """
        SELECT id, provider, title, roles, source_url
        FROM iceberg_scan(?, snapshot_from_id => ?)
    """
    params = [str(TABLE_DIR), snapshot_id]
    if args.role:
        sql += " WHERE roles LIKE ?"
        params.append(f"%{args.role}%")
    sql += " ORDER BY id"

    rows = con.execute(sql, params).fetchall()
    cases = [
        {"id": r[0], "provider": r[1], "title": r[2], "roles": r[3], "source_url": r[4]}
        for r in rows
    ]
    print(json.dumps({"snapshot_id": str(snapshot_id), "cases": cases}, ensure_ascii=False))


if __name__ == "__main__":
    main()
