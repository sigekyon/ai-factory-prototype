#!/usr/bin/env python3
"""工場台帳（Iceberg）の写しをGoogleスプレッドシートに書き、読み返して突き合わせる。

シートは「外側の記録」：台帳の正本はIcebergのまま、シート側の行とハッシュが
一致するかで欠け・改変を検出する。

使い方:
  factory_sheet_mirror.py append --run-id <id> --ledger-snapshot-id <id> --zap-run-id <id>
  factory_sheet_mirror.py check   # 台帳全行とシート全行を突き合わせる
"""
import argparse
import json
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import factory_ledger as fl  # noqa: E402
from pyiceberg.catalog.sql import SqlCatalog  # noqa: E402

SPREADSHEET_ID = "15QPIA5MTWspBKfWR8SWg-6AKb13rC5bnYS6VZrHsMJA"
SHEET = "工場台帳ミラー"
GWS = "/opt/hatch/bin/hatch_gws_cli"
COLUMNS = ["run_id", "task_id", "worker_type", "data_snapshot_id", "status",
           "output_hash", "prev_hash", "ledger_snapshot_id", "zap_run_id", "recorded_at"]


def gws(*args):
    out = subprocess.run([GWS, "sheets", *args], capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        raise RuntimeError(f"gws failed: {out.stderr[:500]}")
    return json.loads(out.stdout)


def sheet_rows():
    res = gws("spreadsheets", "values", "get",
              "--params", json.dumps({"spreadsheetId": SPREADSHEET_ID, "range": f"{SHEET}!A1:J1000"}))
    values = res.get("values", [])
    if not values:
        return []
    header = values[0]
    return [dict(zip(header, row + [""] * (len(header) - len(row)))) for row in values[1:] if row]


def ledger_rows():
    catalog = SqlCatalog("default", uri=f"sqlite:///{BASE}/catalog.db", warehouse=f"file://{BASE}/warehouse")
    table = catalog.load_table("org_ai.factory_ledger")
    ordered, _, _ = fl.chain_order(fl.read_rows(table))
    return ordered


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    ap = sub.add_parser("append")
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--ledger-snapshot-id", required=True)
    ap.add_argument("--zap-run-id", default="")
    ap.add_argument("--zap-map", default="", help='task_id→zap_run_id のJSON（作業員ごとにZapを動かした場合）')
    sub.add_parser("check")
    args = parser.parse_args()

    if args.cmd == "append":
        rows = [r for r in ledger_rows() if r["run_id"] == args.run_id]
        if not rows:
            print(json.dumps({"ok": False, "error": f"no ledger rows for {args.run_id}"}, ensure_ascii=False))
            return
        zap_map = json.loads(args.zap_map) if args.zap_map else {}
        values = [[r["run_id"], r["task_id"], r["worker_type"], r["data_snapshot_id"] or "",
                   r["status"], r["output_hash"], r["prev_hash"],
                   args.ledger_snapshot_id, zap_map.get(r["task_id"], args.zap_run_id), r["recorded_at"]] for r in rows]
        gws("spreadsheets", "values", "append",
            "--params", json.dumps({"spreadsheetId": SPREADSHEET_ID, "range": f"{SHEET}!A1",
                                    "valueInputOption": "RAW"}),
            "--json", json.dumps({"values": values}, ensure_ascii=False))
        # 読み返して突き合わせる（自己申告で終わらせない）
        mirrored = [s for s in sheet_rows() if s["run_id"] == args.run_id]
        ledger_hashes = sorted(r["output_hash"] for r in rows)
        sheet_hashes = sorted(s["output_hash"] for s in mirrored)
        ok = ledger_hashes == sheet_hashes
        print(json.dumps({"ok": ok, "rows_written": len(values),
                          "verified": ok,
                          "ledger_hashes": ledger_hashes, "sheet_hashes": sheet_hashes},
                         ensure_ascii=False))
    elif args.cmd == "check":
        ledger = ledger_rows()
        sheet = sheet_rows()
        ledger_hashes = {r["output_hash"] for r in ledger}
        sheet_hashes = {s["output_hash"] for s in sheet if s.get("output_hash")}
        print(json.dumps({
            "ledger_rows": len(ledger), "sheet_rows": len(sheet),
            "missing_in_sheet": sorted(ledger_hashes - sheet_hashes),
            "extra_in_sheet": sorted(sheet_hashes - ledger_hashes),
            "match": ledger_hashes == sheet_hashes,
        }, ensure_ascii=False))


if __name__ == "__main__":
    main()
