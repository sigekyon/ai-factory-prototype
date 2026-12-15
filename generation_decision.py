"""DAMO Generation Decision Engine v1.0 (2026-12-14, 本人の承認で運用反映)

Single Agent First。必須条件の足切り + メリット採点。
生成しない判断も判定ログに残す（比較学習のため）。
工場の受付ゲートの前段に置く想定。生成した場合は型レジストリ・検証ゲート・3役へ。
"""
import json, os, datetime

LOG = os.path.join(os.path.dirname(__file__), "generation_decisions.jsonl")
MAX_CONCURRENT = 2  # DAMO初期値（工場の上限4より厳しい）

def decide(task_id, independent_tasks, bounded, parallel_benefit, specialist_needed,
           budget_ok, can_verify, scores, active_subagents=0, reason=""):
    """scores: dict(parallel, specialist, volume, integration) 各0-2"""
    gates = {
        "G-01_independent_or_specialist": independent_tasks >= 2 or specialist_needed,
        "G-02_bounded": bounded,
        "G-03_benefit": parallel_benefit or specialist_needed,
        "G-04_budget": budget_ok,
        "G-05_verifiable": can_verify,
        "G-06_concurrency": active_subagents < MAX_CONCURRENT,
    }
    total = sum(scores.values())
    if not all(gates.values()):
        decision, mode = "no_spawn", None
        failed = [k for k, v in gates.items() if not v]
        reason = reason or f"必須条件を満たさない: {', '.join(failed)}"
    elif total >= 6:
        decision = "spawn"
        mode = "parallel" if parallel_benefit and independent_tasks >= 2 else "specialist"
        reason = reason or f"採点{total}/8、生成メリットあり"
    else:
        decision, mode = "no_spawn", None
        reason = reason or f"採点{total}/8、親Agentで十分"
    rec = {
        "decision_id": f"decision_{datetime.datetime.now():%Y%m%d%H%M%S}_{task_id}",
        "task_id": task_id, "decision": decision, "generation_mode": mode,
        "independent_tasks": independent_tasks, "parallel_benefit": parallel_benefit,
        "specialist_required": specialist_needed, "integration_feasible": can_verify,
        "budget_reserved": budget_ok, "score": total, "gates": gates,
        "spawn_count": min(independent_tasks, MAX_CONCURRENT) if decision == "spawn" else 0,
        "reason": reason,
        "ts": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).isoformat(),
    }
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    # Iceberg台帳 org_ai.generation_decisions へ追記（正本）。失敗したら例外で知らせる
    import subprocess, tempfile
    org = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "org-ai-foundation")
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as tf:
        tf.write(json.dumps(rec, ensure_ascii=False) + "\n"); tmp = tf.name
    subprocess.run([os.path.join(org, ".venv/bin/python"), os.path.join(org, "decision_ledger.py"),
                    "migrate", tmp], check=True, capture_output=True, text=True)
    return rec

if __name__ == "__main__":
    cases = [
        # 競合5社調査: 独立・並列・統合容易 -> spawn
        dict(task_id="competitor-research", independent_tasks=5, bounded=True,
             parallel_benefit=True, specialist_needed=False, budget_ok=True, can_verify=True,
             scores=dict(parallel=2, specialist=0, volume=2, integration=2)),
        # 要件定義→設計→実装→テスト: 順序依存 -> no_spawn
        dict(task_id="sequential-dev", independent_tasks=1, bounded=True,
             parallel_benefit=False, specialist_needed=False, budget_ok=True, can_verify=True,
             scores=dict(parallel=0, specialist=0, volume=2, integration=1)),
        # セキュリティレビュー単独: 専門性委譲 -> spawn (G-01矛盾はspecialistで通す形に確定)
        dict(task_id="security-review", independent_tasks=1, bounded=True,
             parallel_benefit=False, specialist_needed=True, budget_ok=True, can_verify=True,
             scores=dict(parallel=0, specialist=2, volume=2, integration=2)),
        # 小さい要約1件: 採点不足 -> no_spawn
        dict(task_id="small-summary", independent_tasks=2, bounded=True,
             parallel_benefit=True, specialist_needed=False, budget_ok=True, can_verify=True,
             scores=dict(parallel=1, specialist=0, volume=0, integration=2)),
    ]
    for c in cases:
        r = decide(**c)
        print(r["task_id"], "->", r["decision"], r["generation_mode"], f"score={r['score']}", "|", r["reason"])
