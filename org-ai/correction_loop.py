"""Trial-plan step 4 (修正ループ): prove a human correction changes the
answer and that the pre-correction version stays readable.

Test, exactly as the plan prescribes (試作プラン.md 合否テスト「修正テスト」):
  1. Change one case's roles (A1: "作る＋直す" -> "作る", i.e. drop 直す).
  2. Re-run Q1 ("直す"役割の事例を挙げて) on the latest snapshot -> A1 must drop out.
  3. Re-run Q1 pinned to snapshot 1 -> A1 must still be there (old version reproduced).
  4. Restore A1 to its original value ("作る＋直す") as a new snapshot, so the
     table ends exactly as it started; snapshots 1/2/3 remain as the audit trail.

The seed data itself (~/workspace/ai-use-cases/AI活用事例集.md) is never touched;
only the trial Iceberg table changes, and every version stays readable.
Run: .venv/bin/python correction_loop.py
"""
import json
import os

import pyarrow as pa
from pyiceberg.catalog.sql import SqlCatalog

BASE = os.path.dirname(os.path.abspath(__file__))
WAREHOUSE = os.path.join(BASE, "warehouse")
CATALOG_DB = os.path.join(BASE, "catalog.db")

SCHEMA = pa.schema([
    ("id", pa.string()),
    ("group_name", pa.string()),
    ("provider", pa.string()),
    ("title", pa.string()),
    ("what", pa.string()),
    ("roles", pa.string()),
    ("boundary_memo", pa.string()),
    ("source_url", pa.string()),
])
COLS = ["id", "group_name", "provider", "title", "what", "roles",
        "boundary_memo", "source_url"]


def q1(rows):
    """Q1: cases whose AI roles include 直す."""
    return sorted(r["id"] for r in rows if "直す" in r["roles"])


def main():
    catalog = SqlCatalog(
        "default",
        uri=f"sqlite:///{CATALOG_DB}",
        warehouse=f"file://{WAREHOUSE}",
    )
    table = catalog.load_table("org_ai.cases")
    snap1 = table.current_snapshot().snapshot_id
    assert snap1 == 5866483989638923315, f"unexpected start snapshot {snap1}"

    rows = table.scan().to_arrow().to_pylist()
    assert len(rows) == 12
    original_a1 = next(r for r in rows if r["id"] == "A1")
    assert original_a1["roles"] == "作る＋直す"
    q1_before = q1(rows)
    print("Q1 before (latest, snap1):", q1_before)
    assert q1_before == ["A1", "A2", "A3", "A4", "A5"]

    # --- Step 1: test correction (snapshot 2) ---
    edited = [dict(r, roles="作る") if r["id"] == "A1" else r for r in rows]
    table.overwrite(pa.Table.from_pylist(edited, schema=SCHEMA))
    snap2 = table.current_snapshot().snapshot_id
    print("snapshot 2 (test correction):", snap2)
    assert snap2 != snap1

    q1_latest_after_edit = q1(table.scan().to_arrow().to_pylist())
    q1_snap1_after_edit = q1(table.scan(snapshot_id=snap1).to_arrow().to_pylist())
    print("Q1 latest after edit:", q1_latest_after_edit)
    print("Q1 pinned to snap1 after edit:", q1_snap1_after_edit)
    assert q1_latest_after_edit == ["A2", "A3", "A4", "A5"], "answer did not change"
    assert q1_snap1_after_edit == ["A1", "A2", "A3", "A4", "A5"], "old version not reproduced"

    # --- Step 2: restore original value (snapshot 3) ---
    restored = [dict(r, roles="作る＋直す") if r["id"] == "A1" else r for r in edited]
    table.overwrite(pa.Table.from_pylist(restored, schema=SCHEMA))
    snap3 = table.current_snapshot().snapshot_id
    print("snapshot 3 (restored):", snap3)
    assert snap3 not in (snap1, snap2)

    q1_latest_restored = q1(table.scan().to_arrow().to_pylist())
    q1_snap2 = q1(table.scan(snapshot_id=snap2).to_arrow().to_pylist())
    q1_snap1_final = q1(table.scan(snapshot_id=snap1).to_arrow().to_pylist())
    print("Q1 latest after restore:", q1_latest_restored)
    print("Q1 pinned to snap2:", q1_snap2)
    print("Q1 pinned to snap1:", q1_snap1_final)
    assert q1_latest_restored == ["A1", "A2", "A3", "A4", "A5"]
    assert q1_snap2 == ["A2", "A3", "A4", "A5"]
    assert q1_snap1_final == ["A1", "A2", "A3", "A4", "A5"]
    # Table content identical to the start (all 12 rows, original values).
    assert table.scan().to_arrow().to_pylist() == rows

    snaps = table.inspect.snapshots().to_pylist()
    print("all snapshots:", [(s["snapshot_id"], s["operation"]) for s in snaps])
    result = {
        "snapshot_1_original": snap1,
        "snapshot_2_test_correction": snap2,
        "snapshot_3_restored": snap3,
        "q1_before": q1_before,
        "q1_after_edit_latest": q1_latest_after_edit,
        "q1_after_edit_pinned_snap1": q1_snap1_after_edit,
        "q1_after_restore_latest": q1_latest_restored,
        "q1_pinned_snap2": q1_snap2,
        "test_edit": "A1 roles 作る＋直す -> 作る (snapshot 2 only; restored in snapshot 3)",
        "table_restored_to_original": True,
    }
    with open(os.path.join(BASE, "correction_loop_result.json"), "w") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print("PASS: correction loop verified, table restored to original content.")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
