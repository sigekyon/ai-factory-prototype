#!/usr/bin/env python3
"""AIファクトリー 3役構成の最小試作（2026-12-12）。

設計メモ「3役の構成」の実物化。役の分離を関数の入出力で強制する。

- 実行サブエージェント: 仕事をして自己申告（execution_report）を出す。
  ここでは既存の台帳行から申告を組み立てるだけ（実行そのものは既存工場の役目）。
- 突き合わせサブエージェント: 実行の自己申告を一切受け取らない。
  台帳（Iceberg実物）とビューア用エクスポート、シート写しの実物
  （Googleスプレッドシート「工場台帳ミラー」タブ）とZap実行履歴の実物を
  別経路で読み、食い違いだけを列挙する。直さない、判断しない。
  台帳本体にzap_run_id列はないため、台帳↔シート（キーとハッシュ等）と
  シートのzap_run_id↔Zap履歴、の2段で突き合わせる。
  Zap履歴のうち工場開始（台帳の最古recorded_at）より前の実行は
  工場以前の試し実行として区別し、欠け扱いにしない（情報として列挙のみ）。
- マスターエージェント: 両方の報告を見て判断する。
  食い違いがあれば自動修復せず人へ上げる（escalate）。
  マスターが全部決めると実行と確認が同じ線になるため。

限界（正直に）:
- 突き合わせ役は現時点では決定的なコードで、LLMサブエージェントではない。
  役の境界（申告を見ない／直さない／判断しない）を先に固定するための試作。
- シート/Zapの読み返しは読み取り専用CLI経由。読めなかった場合は
  食い違いとして報告し、マスターが人へ上げる（黙って素通りしない）。
- Zap履歴はlist_workflow_runsが返す範囲まで。保持期間を超えて消えた実行は
  「履歴にない」として上がるため、その場合は人の判断が要る。
- シート列の対応付けは見出し名ベース。列名が変わると読み返しが壊れる
  （壊れたことは食い違いとして検出される）。
"""
import copy
import json
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORG_AI = HERE.parent / "org-ai-foundation"
sys.path.insert(0, str(ORG_AI))

from factory_ledger import SqlCatalog, CATALOG_DB, WAREHOUSE, get_table, read_rows, chain_order, row_hash  # noqa: E402

JST = timezone(timedelta(hours=9))

SPREADSHEET_ID = "15QPIA5MTWspBKfWR8SWg-6AKb13rC5bnYS6VZrHsMJA"
SHEET_TAB = "工場台帳ミラー"
ZAP_WORKFLOW_ID = "01a23e5f-7a2d-7e70-ab06-d4c0484a45cc"


def read_sheet_rows():
    """シート写しの実物を読み取り専用で読む。見出し行をキーにした辞書の列を返す。"""
    out = subprocess.run(
        ["/opt/hatch/bin/hatch_gws_cli", "sheets", "spreadsheets", "values", "get",
         "--params", json.dumps({"spreadsheetId": SPREADSHEET_ID, "range": SHEET_TAB})],
        capture_output=True, text=True, timeout=60,
    )
    if out.returncode != 0:
        raise RuntimeError(f"sheet read failed: {out.stderr.strip()[:200]}")
    values = json.loads(out.stdout)["values"]
    header, body = values[0], values[1:]
    return [dict(zip(header, row + [""] * (len(header) - len(row)))) for row in body]


def read_zap_runs():
    """Zap実行履歴を読み取り専用で読む（新たに実行はしない）。"""
    out = subprocess.run(
        ["/opt/hatch/bin/zapier", "call-tool", "--name", "list_workflow_runs",
         "--arguments-json", json.dumps({"workflow": ZAP_WORKFLOW_ID})],
        capture_output=True, text=True, timeout=60,
    )
    if out.returncode != 0:
        raise RuntimeError(f"zap history read failed: {out.stderr.strip()[:200]}")
    payload = json.loads(out.stdout)
    inner = json.loads(payload["result"]["content"][0]["text"])
    return inner["data"]


def execution_report(ledger_rows):
    """実行側の自己申告。突き合わせ役には渡さない。"""
    return {
        "role": "execution",
        "claimed_rows": len(ledger_rows),
        "claimed_ok": True,
        "note": "全件実行・記録済み（自己申告）",
    }


def matching_report(ledger_rows, viewer, sheet_rows=None, zap_runs=None,
                    sheet_error=None, zap_error=None):
    """突き合わせ役。自己申告を受け取らず、記録同士だけを見る。

    sheet_rows / zap_runs が渡された場合は実物の読み返し結果も突き合わせる。
    読み返し自体が失敗した場合は sheet_error / zap_error を食い違いとして上げる。
    """
    discrepancies = []
    info = {}
    ordered, breaks, head = chain_order(ledger_rows)
    for i, r in enumerate(ordered):
        if row_hash(r["prev_hash"], r) != r["output_hash"]:
            breaks.append({"index": i, "task_id": r["task_id"], "reason": "output_hash mismatch"})
    if breaks:
        discrepancies.append({"kind": "chain_break", "detail": breaks})

    vrows = viewer["ledger"]["rows"]
    by_key = {(r["run_id"], r["task_id"]): r for r in ledger_rows}
    vkeys = {(r["run_id"], r["task_id"]) for r in vrows}
    for k in sorted(by_key.keys() - vkeys):
        discrepancies.append({"kind": "missing_in_viewer", "detail": list(k)})
    for k in sorted(vkeys - by_key.keys()):
        discrepancies.append({"kind": "extra_in_viewer", "detail": list(k)})
    for vr in vrows:
        real = by_key.get((vr["run_id"], vr["task_id"]))
        if real and real["output_hash"] != vr["output_hash"]:
            discrepancies.append({"kind": "hash_mismatch", "detail": [vr["run_id"], vr["task_id"]]})
        if not vr.get("in_sheet"):
            discrepancies.append({"kind": "not_in_sheet", "detail": [vr["run_id"], vr["task_id"]]})
        if vr.get("zap_run_id") in (None, "", "backfill") and vr["run_id"] >= "2026-12-11-demo3":
            discrepancies.append({"kind": "no_zap_run_id", "detail": [vr["run_id"], vr["task_id"]]})
    if viewer.get("sheet", {}).get("match") is not True:
        discrepancies.append({"kind": "sheet_match_flag_off", "detail": "要・実物読み返し"})

    # --- シート写しの実物との突き合わせ（台帳↔シート） ---
    if sheet_error is not None:
        discrepancies.append({"kind": "sheet_read_failed", "detail": sheet_error})
    recorded_zap_ids = {}
    if sheet_rows is not None:
        info["sheet_rows"] = len(sheet_rows)
        skeys = {(r["run_id"], r["task_id"]) for r in sheet_rows}
        for k in sorted(by_key.keys() - skeys):
            discrepancies.append({"kind": "missing_in_sheet", "detail": list(k)})
        for k in sorted(skeys - by_key.keys()):
            discrepancies.append({"kind": "extra_in_sheet", "detail": list(k)})
        for sr in sheet_rows:
            real = by_key.get((sr["run_id"], sr["task_id"]))
            if real:
                for field in ("worker_type", "data_snapshot_id", "status",
                              "output_hash", "prev_hash", "recorded_at"):
                    if (real.get(field) or "") != (sr.get(field) or ""):
                        discrepancies.append({
                            "kind": "sheet_field_mismatch",
                            "detail": [sr["run_id"], sr["task_id"], field],
                        })
            zap_id = sr.get("zap_run_id") or ""
            if zap_id not in ("", "backfill"):
                recorded_zap_ids[zap_id] = [sr["run_id"], sr["task_id"]]

    # --- Zap履歴の実物との突き合わせ（シートのzap_run_id↔履歴） ---
    if zap_error is not None:
        discrepancies.append({"kind": "zap_read_failed", "detail": zap_error})
    if zap_runs is not None:
        info["zap_history_runs"] = len(zap_runs)
        history = {r["id"]: r for r in zap_runs}
        for zap_id, key in sorted(recorded_zap_ids.items()):
            run = history.get(zap_id)
            if run is None:
                discrepancies.append({"kind": "zap_run_missing_in_history",
                                      "detail": key + [zap_id]})
            elif run.get("status") != "finished":
                discrepancies.append({"kind": "zap_run_not_finished",
                                      "detail": key + [zap_id, run.get("status")]})
        # 逆向き: 履歴にあるのに台帳（シート）へ未記録の実行。
        # 工場開始（台帳の最古recorded_at）より前は工場以前の試し実行として
        # 欠け扱いにせず、情報として区別して列挙する。
        factory_start = min(
            (datetime.fromisoformat(r["recorded_at"]) for r in ledger_rows),
            default=None,
        )
        pre_factory, unrecorded = [], []
        for run in zap_runs:
            if run["id"] in recorded_zap_ids:
                continue
            created = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
            entry = {"id": run["id"], "created_at": run["created_at"],
                     "status": run.get("status")}
            if factory_start is not None and created < factory_start:
                pre_factory.append(entry)
            else:
                unrecorded.append(entry)
        info["zap_pre_factory_runs"] = pre_factory
        for entry in unrecorded:
            discrepancies.append({"kind": "zap_run_unrecorded", "detail": entry})

    return {
        "role": "matching",
        "ledger_rows": len(ledger_rows),
        "viewer_rows": len(vrows),
        "chain_ok": not breaks,
        "head_hash": head,
        "discrepancies": discrepancies,
        **info,
    }


def master_judgment(exec_rep, match_rep):
    """マスター役。両報告を見て判断する。食い違いは直さず人へ上げる。"""
    if not match_rep["discrepancies"]:
        return {
            "role": "master",
            "decision": "ok",
            "reason": "突き合わせで食い違いなし。実行の自己申告と記録が一致",
            "escalate_to_human": False,
        }
    return {
        "role": "master",
        "decision": "escalate",
        "reason": (
            f"食い違い{len(match_rep['discrepancies'])}件。"
            "どっちが正しいかはマスターでは決めず、人へ上げる（自動修復しない）"
        ),
        "escalate_to_human": True,
        "discrepancies": match_rep["discrepancies"],
        "execution_claimed_ok": exec_rep["claimed_ok"],
    }


def load_real():
    catalog = SqlCatalog("default", uri=f"sqlite:///{CATALOG_DB}", warehouse=f"file://{WAREHOUSE}")
    rows = read_rows(get_table(catalog))
    viewer = json.loads((HERE / "viewer-data.json").read_text(encoding="utf-8"))
    return rows, viewer


def main():
    rows, viewer = load_real()

    # シート写しとZap履歴の実物を読み返す（読み取りのみ）。
    # 読めなければエラーとして突き合わせ役へ渡し、黙って素通りしない。
    sheet_rows = zap_runs = None
    sheet_error = zap_error = None
    try:
        sheet_rows = read_sheet_rows()
    except Exception as e:  # noqa: BLE001
        sheet_error = str(e)
    try:
        zap_runs = read_zap_runs()
    except Exception as e:  # noqa: BLE001
        zap_error = str(e)

    # 実データでの3役
    real = {
        "execution": execution_report(rows),
        "matching": matching_report(rows, viewer, sheet_rows, zap_runs,
                                    sheet_error, zap_error),
    }
    real["master"] = master_judgment(real["execution"], real["matching"])

    # わざと欠けを作るテスト: ビューア写しから1行落とし、1行のハッシュを壊す。
    # 実データは触らない（コピー上のみ）。実行側は「全部OK」と申告したまま。
    broken_viewer = copy.deepcopy(viewer)
    dropped = broken_viewer["ledger"]["rows"].pop()
    broken_viewer["ledger"]["rows"][0]["output_hash"] = "0" * 64
    test = {
        "injected": [
            f"ビューア写しから1行削除: {dropped['run_id']}/{dropped['task_id']}",
            "ビューア写し1行のoutput_hashを改変",
        ],
        "execution": execution_report(rows),
        "matching": matching_report(rows, broken_viewer),
    }
    test["master"] = master_judgment(test["execution"], test["matching"])

    # わざと欠けを作るテスト2: シート写しのコピーから1行落とし、
    # 記録済みzap_run_idを履歴にないIDへ書き換える。実物は触らない。
    test2 = None
    if sheet_rows is not None and zap_runs is not None:
        broken_sheet = copy.deepcopy(sheet_rows)
        dropped_sheet = broken_sheet.pop()
        for sr in broken_sheet:
            if sr.get("zap_run_id") not in ("", "backfill", None):
                sr["zap_run_id"] = "00000000-0000-0000-0000-000000000000"
                break
        test2 = {
            "injected": [
                f"シート写しから1行削除: {dropped_sheet['run_id']}/{dropped_sheet['task_id']}",
                "シート写しのzap_run_idを履歴にないIDへ改変",
            ],
            "execution": execution_report(rows),
            "matching": matching_report(rows, viewer, broken_sheet, zap_runs),
        }
        test2["master"] = master_judgment(test2["execution"], test2["matching"])

    result = {
        "checked_at": datetime.now(JST).isoformat(),
        "real_data": real,
        "injected_discrepancy_test": test,
        "injected_sheet_zap_test": test2,
        "test_passed": (
            real["master"]["decision"] == "ok"
            and test["master"]["decision"] == "escalate"
            and len(test["matching"]["discrepancies"]) >= 2
            and test2 is not None
            and test2["master"]["decision"] == "escalate"
            and len(test2["matching"]["discrepancies"]) >= 2
        ),
    }
    (HERE / "three_roles_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["test_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
