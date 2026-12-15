#!/usr/bin/env python3
"""AIファクトリー監視チェック（ローカル記録の突き合わせ）。

やること:
1. Iceberg台帳（org_ai.factory_ledger）のハッシュチェーン検証
   （factory_ledger.py の chain_order / row_hash を再利用）
2. ビューア用エクスポート（viewer-data.json）の台帳行と
   Iceberg実物の突き合わせ（行数・ハッシュ・欠け・余分）
3. シート写しの一致フラグと、各行の in_sheet / zap_run_id の確認

限界: スプレッドシートとZap履歴の「今この瞬間」の実物はここでは読まない。
そちらは定期便のエージェントが読み返して突き合わせる前提。
結果は monitor_result.json に書き、異常があれば終了コード1。
"""
import json
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORG_AI = HERE.parent / "org-ai-foundation"
sys.path.insert(0, str(ORG_AI))

from factory_ledger import SqlCatalog, CATALOG_DB, WAREHOUSE, get_table, read_rows, chain_order, row_hash  # noqa: E402

JST = timezone(timedelta(hours=9))


def main():
    problems = []

    catalog = SqlCatalog(
        "default",
        uri=f"sqlite:///{CATALOG_DB}",
        warehouse=f"file://{WAREHOUSE}",
    )
    table = get_table(catalog)
    rows = read_rows(table)
    ordered, breaks, head = chain_order(rows)
    for i, r in enumerate(ordered):
        if row_hash(r["prev_hash"], r) != r["output_hash"]:
            breaks.append({"index": i, "task_id": r["task_id"], "reason": "output_hash mismatch"})
    if breaks:
        problems.append(f"台帳チェーン異常: {breaks}")

    viewer = json.loads((HERE / "viewer-data.json").read_text(encoding="utf-8"))
    vrows = viewer["ledger"]["rows"]
    by_key = {(r["run_id"], r["task_id"]): r for r in rows}
    vkeys = {(r["run_id"], r["task_id"]) for r in vrows}
    missing_in_viewer = [k for k in by_key if k not in vkeys]
    extra_in_viewer = [k for k in vkeys if k not in by_key]
    if missing_in_viewer:
        problems.append(f"ビューア未反映の台帳行: {missing_in_viewer}（ビューア更新が必要）")
    if extra_in_viewer:
        problems.append(f"台帳にないビューア行: {extra_in_viewer}")
    for vr in vrows:
        real = by_key.get((vr["run_id"], vr["task_id"]))
        if real and real["output_hash"] != vr["output_hash"]:
            problems.append(f"ハッシュ不一致 {vr['run_id']}/{vr['task_id']}")
        if not vr.get("in_sheet"):
            problems.append(f"シート写しにない行: {vr['run_id']}/{vr['task_id']}")
        if vr.get("zap_run_id") in (None, "", "backfill") and vr["run_id"] >= "2026-12-11-demo3":
            problems.append(f"Zap実行IDなし: {vr['run_id']}/{vr['task_id']}")

    sheet = viewer.get("sheet", {})
    if sheet.get("match") is not True:
        problems.append("シート写しの一致フラグが立っていない（要・実物読み返し）")

    result = {
        "checked_at": datetime.now(JST).isoformat(),
        "ledger_rows": len(rows),
        "chain_ok": len(breaks) == 0,
        "head_hash": head,
        "viewer_generated_at": viewer.get("generated_at"),
        "viewer_rows": len(vrows),
        "sheet_match_flag": sheet.get("match"),
        "problems": problems,
        "ok": len(problems) == 0,
    }
    (HERE / "monitor_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
