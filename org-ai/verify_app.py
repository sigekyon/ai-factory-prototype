# verify_app.py — app.py の検索ロジック検証（読み取りのみ）
# 実行： ~/workspace/org-ai-foundation で .venv/bin/python verify_app.py
import app

SNAP1 = 5866483989638923315
SNAP2 = 5070404664626456063
SNAP3 = 4652006620328470335

table = app.connect_table()
snaps = app.list_snapshots(table)
meaningful_ids = [s["snapshot_id"] for s in snaps if s["is_meaningful"]]
history_ids = [s["snapshot_id"] for s in snaps if not s["is_meaningful"]]
print("意味のある版（append）:", meaningful_ids)
print("中間版（delete・履歴）:", history_ids)
assert meaningful_ids == [SNAP1, SNAP2, SNAP3], meaningful_ids

for snap, expected in (
    (SNAP1, ["A1", "A2", "A3", "A4", "A5"]),
    (SNAP2, ["A2", "A3", "A4", "A5"]),
    (SNAP3, ["A1", "A2", "A3", "A4", "A5"]),
):
    rows = app.load_rows(table, snap)
    got = [r["id"] for r in app.answer_q1(rows)]
    print(f"Q1 @ snapshot {snap}: {got} (expected {expected})")
    assert got == expected, (snap, got)

rows1 = app.load_rows(table, SNAP1)
q2 = app.answer_q2(rows1)
print(f"Q2 @ snapshot {SNAP1}: {len(q2)}件, 境目メモ欠け:",
      [r["id"] for r in q2 if not r["boundary_memo"]])
assert len(q2) == 12 and all(r["boundary_memo"] for r in q2)

free = [r["id"] for r in app.search_cases(rows1, "Datadog", app.FREE_SEARCH_FIELDS)]
print("自由検索 'Datadog':", free)
assert free == ["A2"]

free_naosu = [r["id"] for r in app.search_cases(rows1, "直す", app.FREE_SEARCH_FIELDS)]
print("自由検索 '直す'（全列）@ snapshot1:", free_naosu,
      "← A6は境目メモの否定文脈（『直す・判断するまでは踏み込んでおらず』）で拾われる")

assert table.metadata.current_snapshot_id == SNAP3
assert len(table.metadata.snapshots) == 5
print("テーブル不変チェック: current =", table.metadata.current_snapshot_id,
      "/ snapshots =", len(table.metadata.snapshots))
print("ALL OK")
