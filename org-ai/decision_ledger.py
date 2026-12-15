# decision_ledger.py — DAMO生成判定ログをIcebergテーブル org_ai.generation_decisions で版管理する
# 追記のみ・ハッシュチェーン・スナップショット履歴。削除操作は持たせない。
# 生成しない判断も残す（比較学習のため、2026-12-14 DAMO v1.0反映）。
import hashlib, json, os, sys
import pyarrow as pa
from pyiceberg.catalog.sql import SqlCatalog
from pyiceberg.schema import Schema
from pyiceberg.types import BooleanType, IntegerType, NestedField, StringType

BASE = os.path.dirname(os.path.abspath(__file__))
SCHEMA = Schema(
    NestedField(1, "decision_id", StringType(), required=True),
    NestedField(2, "task_id", StringType(), required=True),
    NestedField(3, "decision", StringType(), required=True),
    NestedField(4, "generation_mode", StringType(), required=False),
    NestedField(5, "independent_tasks", IntegerType(), required=False),
    NestedField(6, "score", IntegerType(), required=False),
    NestedField(7, "spawn_count", IntegerType(), required=False),
    NestedField(8, "reason", StringType(), required=False),
    NestedField(9, "payload_json", StringType(), required=True),
    NestedField(10, "row_hash", StringType(), required=True),
    NestedField(11, "prev_hash", StringType(), required=True),
    NestedField(12, "recorded_at", StringType(), required=True),
)
ARROW = pa.schema([
    pa.field("decision_id", pa.string(), nullable=False),
    pa.field("task_id", pa.string(), nullable=False),
    pa.field("decision", pa.string(), nullable=False),
    pa.field("generation_mode", pa.string()),
    pa.field("independent_tasks", pa.int32()),
    pa.field("score", pa.int32()),
    pa.field("spawn_count", pa.int32()),
    pa.field("reason", pa.string()),
    pa.field("payload_json", pa.string(), nullable=False),
    pa.field("row_hash", pa.string(), nullable=False),
    pa.field("prev_hash", pa.string(), nullable=False),
    pa.field("recorded_at", pa.string(), nullable=False),
])

def catalog():
    return SqlCatalog("default", uri=f"sqlite:///{os.path.join(BASE,'catalog.db')}",
                      warehouse=f"file://{os.path.join(BASE,'warehouse')}")

def table(cat):
    try:
        return cat.load_table("org_ai.generation_decisions")
    except Exception:
        return cat.create_table("org_ai.generation_decisions", schema=SCHEMA)

def rows(tbl):
    return tbl.scan().to_arrow().to_pylist()

def append(records):
    cat = catalog(); tbl = table(cat)
    existing = rows(tbl)
    prevs = {r["prev_hash"] for r in existing}
    heads = [r["row_hash"] for r in existing if r["row_hash"] not in prevs]
    prev = heads[0] if heads else "GENESIS"
    seen = {r["decision_id"] for r in existing}
    out = []
    for r in records:
        if r["decision_id"] in seen:
            continue
        payload = json.dumps(r, ensure_ascii=False, sort_keys=True)
        h = hashlib.sha256((prev + payload).encode()).hexdigest()
        out.append(dict(decision_id=r["decision_id"], task_id=r["task_id"], decision=r["decision"],
                        generation_mode=r.get("generation_mode"), independent_tasks=r.get("independent_tasks"),
                        score=r.get("score"), spawn_count=r.get("spawn_count"), reason=r.get("reason"),
                        payload_json=payload, row_hash=h, prev_hash=prev, recorded_at=r.get("ts","")))
        prev = h
    if out:
        tbl.append(pa.Table.from_pylist(out, schema=ARROW))
    return len(out), prev

def verify():
    tbl = table(catalog()); rs = rows(tbl)
    by_prev = {r["prev_hash"]: r for r in rs}
    ordered = []
    cur = "GENESIS"
    while cur in by_prev:
        r = by_prev[cur]; ordered.append(r); cur = r["row_hash"]
    rs = ordered
    prev = "GENESIS"; ok = len(rs) == len(by_prev)
    for r in rs:
        h = hashlib.sha256((prev + r["payload_json"]).encode()).hexdigest()
        if h != r["row_hash"] or r["prev_hash"] != prev:
            ok = False; break
        prev = h
    snaps = tbl.snapshots()
    return dict(rows=len(rs), chain_ok=ok, head_hash=prev[:16], snapshots=len(snaps),
                decisions=[(r["task_id"], r["decision"]) for r in rs])

if __name__ == "__main__":
    if sys.argv[1] == "migrate":
        recs = [json.loads(l) for l in open(sys.argv[2], encoding="utf-8") if l.strip()]
        n, head = append(recs); print(f"appended={n} head={head[:16]}")
    print(json.dumps(verify(), ensure_ascii=False))
