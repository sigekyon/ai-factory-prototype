# factory_ledger.py — AIファクトリーの台帳をIcebergテーブル org_ai.factory_ledger で版管理する
#
# 目的：工場の実行記録と作業員の出力そのものを、削除・書き換えできない形で残す。
# - 追記のみ：この道具には削除・期限切れ（expire）の操作を持たせない
# - ハッシュチェーン：各行に「前の行のハッシュ」を含める。途中の行を書き換えると
#   チェーンが切れて検出できる
# - スナップショット履歴：実行1回＝追記1回＝新しいスナップショット1つ。
#   「いつ何が記録されたか」を版で追える
# 限界：カタログ自体を握る者がテーブルごと消すことは防げない。その場合は
# チェーンの検証（verify）で欠けとして検出する側に倒す。
#
# 使い方：
#   .venv/bin/python factory_ledger.py append <payload.json>
#     payload.json は記録行のJSON配列。各行: run_id, task_id, worker_type,
#     data_snapshot_id, status, attempts, feedback, output_text, recorded_at
#   .venv/bin/python factory_ledger.py verify
#     ハッシュチェーンを再計算し、切れていないか確かめる
#   .venv/bin/python factory_ledger.py show
#     台帳のスナップショット履歴と全行を表示する

import hashlib
import json
import os
import sys

import pyarrow as pa
from pyiceberg.catalog.sql import SqlCatalog
from pyiceberg.schema import Schema
from pyiceberg.types import IntegerType, NestedField, StringType

BASE = os.path.dirname(os.path.abspath(__file__))
WAREHOUSE = os.path.join(BASE, "warehouse")
CATALOG_DB = os.path.join(BASE, "catalog.db")

SCHEMA = Schema(
    NestedField(1, "run_id", StringType(), required=True),
    NestedField(2, "task_id", StringType(), required=True),
    NestedField(3, "worker_type", StringType(), required=True),
    NestedField(4, "data_snapshot_id", StringType(), required=False),
    NestedField(5, "status", StringType(), required=True),
    NestedField(6, "attempts", IntegerType(), required=False),
    NestedField(7, "feedback", StringType(), required=False),
    NestedField(8, "output_text", StringType(), required=False),
    NestedField(9, "output_hash", StringType(), required=True),
    NestedField(10, "prev_hash", StringType(), required=True),
    NestedField(11, "recorded_at", StringType(), required=True),
)

ARROW_SCHEMA = pa.schema([
    pa.field("run_id", pa.string(), nullable=False),
    pa.field("task_id", pa.string(), nullable=False),
    pa.field("worker_type", pa.string(), nullable=False),
    pa.field("data_snapshot_id", pa.string(), nullable=True),
    pa.field("status", pa.string(), nullable=False),
    pa.field("attempts", pa.int32(), nullable=True),
    pa.field("feedback", pa.string(), nullable=True),
    pa.field("output_text", pa.string(), nullable=True),
    pa.field("output_hash", pa.string(), nullable=False),
    pa.field("prev_hash", pa.string(), nullable=False),
    pa.field("recorded_at", pa.string(), nullable=False),
])

GENESIS = "GENESIS"


def row_hash(prev_hash, row):
    material = "|".join([
        prev_hash,
        row["run_id"],
        row["task_id"],
        row.get("output_text") or "",
        row["recorded_at"],
    ])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def get_table(catalog):
    try:
        return catalog.load_table("org_ai.factory_ledger")
    except Exception:
        return catalog.create_table(
            "org_ai.factory_ledger",
            schema=SCHEMA,
            properties={"format-version": "2"},
        )


def read_rows(table):
    return table.scan().to_arrow().to_pylist()


def chain_order(rows):
    """prev_hashのリンクをたどってチェーン順に並べ直す。

    テーブルの読み取り順は追記順とは限らない（データファイルの並びに依存する）ため、
    順序はリンクで決める。GENESISからたどれない行・分岐は breaks として返す。
    """
    by_prev = {}
    breaks = []
    for r in rows:
        if r["prev_hash"] in by_prev:
            breaks.append({"task_id": r["task_id"], "reason": "fork: same prev_hash"})
        by_prev[r["prev_hash"]] = r
    ordered = []
    prev = GENESIS
    while prev in by_prev:
        r = by_prev.pop(prev)
        ordered.append(r)
        prev = r["output_hash"]
    for r in by_prev.values():
        breaks.append({"task_id": r["task_id"], "reason": "unreachable from GENESIS"})
    return ordered, breaks, prev


def main():
    catalog = SqlCatalog(
        "default",
        uri=f"sqlite:///{CATALOG_DB}",
        warehouse=f"file://{WAREHOUSE}",
    )
    try:
        catalog.create_namespace("org_ai")
    except Exception:
        pass
    table = get_table(catalog)

    cmd = sys.argv[1] if len(sys.argv) > 1 else "show"
    if cmd == "append":
        payload_path = sys.argv[2]
        with open(payload_path, encoding="utf-8") as f:
            rows = json.load(f)
        existing = read_rows(table)
        _, _, prev = chain_order(existing)
        for r in rows:
            r["prev_hash"] = prev
            r["output_hash"] = row_hash(prev, r)
            prev = r["output_hash"]
        arrow = pa.Table.from_pylist(rows, schema=ARROW_SCHEMA)
        table.append(arrow)
        snap = table.current_snapshot()
        print(json.dumps({
            "appended_rows": len(rows),
            "ledger_snapshot_id": str(snap.snapshot_id) if snap else None,
            "head_hash": prev,
            "rows": [{"task_id": r["task_id"], "output_hash": r["output_hash"], "prev_hash": r["prev_hash"]} for r in rows],
        }, ensure_ascii=False))
    elif cmd == "verify":
        rows = read_rows(table)
        ordered, breaks, head = chain_order(rows)
        for i, r in enumerate(ordered):
            expected = row_hash(r["prev_hash"], r)
            if expected != r["output_hash"]:
                breaks.append({"index": i, "task_id": r["task_id"], "reason": "output_hash mismatch"})
        print(json.dumps({
            "rows": len(rows),
            "chain_ok": len(breaks) == 0,
            "breaks": breaks,
            "head_hash": head,
        }, ensure_ascii=False))
    elif cmd == "show":
        print("snapshots:")
        for s in table.inspect.snapshots().to_pylist():
            print(" ", s["snapshot_id"], s["parent_id"], s["operation"])
        print("rows:")
        for r in read_rows(table):
            print(" ", json.dumps(r, ensure_ascii=False))
    else:
        raise SystemExit(f"unknown command: {cmd}")


if __name__ == "__main__":
    main()
