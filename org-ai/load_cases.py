"""Load the 12 cases from ~/workspace/ai-use-cases/AI活用事例集.md into an
Iceberg table `cases` (format-version 2, SQLite catalog, local warehouse).

Rows are transcribed from the case file (2026-12-02, 161 lines): id, group,
provider, title, what was automated, AI roles (作る/回す/直す/判断する),
boundary memo, and the first source URL listed for the case.
Run: .venv/bin/python load_cases.py
"""
import os
import pyarrow as pa
from pyiceberg.catalog.sql import SqlCatalog

BASE = os.path.dirname(os.path.abspath(__file__))
WAREHOUSE = os.path.join(BASE, "warehouse")
CATALOG_DB = os.path.join(BASE, "catalog.db")

CASES = [
    ("A1", "A", "Zapier", "Agent-Built Zaps（Next Gen Zaps）パブリックベータ",
     "業務自動化フロー（Zap）そのものの作成・公開・保守。利用者のAIエージェントがコードベースのZapを組み立ててZapier上に公開し、チャット後も動き続ける。",
     "作る＋直す",
     "Zapの「回す」部分は従来のZapierでもできた。AI側に寄ったのは「作る」と「直す」。",
     "https://zapier.com/blog/agent-built-zaps/"),
    ("A2", "A", "Datadog", "Bits AIの自律運用化とAI Control Plane",
     "障害対応の全工程。Bits AIがアラート検知→原因調査→復旧まで自律実行する。",
     "判断する＋直す",
     "検知と通知は従来の監視システムの仕事。境目は「復旧まで手を動かすか」と「エージェント自体を監視する基盤を別に持つか」。",
     "https://www.globenewswire.com/news-release/2026/11/30/3412317/0/en/datadog-makes-operations-fully-autonomous-with-new-bits-ai-capabilities-and-ai-control-plane.html"),
    ("A3", "A", "Kubernetes（CNCF）", "Kubernetesの自己修復（セルフヒーリング）",
     "コンテナ基盤の障害回復。落ちたコンテナの再起動、Podの代替作成、ノード障害時の再配置などを「望ましい状態」との差分として常時実行する。",
     "直す",
     "AI以前の自動化の完成形の一つ。「望ましい状態を宣言し、差分を自動で埋める」という型は、後のAIエージェントの自己修復の原型。状態が宣言できる仕事はAIでなくても自動化できる。",
     "https://kubernetes.io/docs/concepts/architecture/self-healing/"),
    ("A4", "A", "UiPath", "Healing Agent",
     "RPAの実行時障害からの回復。UI変更やポップアップ、読み込み遅延で止まりかけた自動化を、その場で画面を解析して回復させる。",
     "直す",
     "「回す」のは従来RPA。画面変更という想定外への対処が従来RPAの弱点で、そこをAIが埋めた事例。",
     "https://docs.uipath.com/agents/automation-cloud/latest/user-guide-ha/what-is-healing-agent"),
    ("A5", "A", "GitHub（Microsoft）", "Copilot Agent Merge",
     "プルリクエストの詰まり解消。CI失敗とマージコンフリクトを監視し、発生したらクラウド環境で自分で修正を試みる。",
     "直す",
     "CIの実行やマージ自体は従来の仕組み。境目は「失敗した後の直し方を考える」部分。",
     "https://origotech.dev/articles/github-agent-merge-copilot-fix-pull-requests/"),
    ("A6", "A", "Microsoft", "Power AutomateのCopilot（自然言語でフローを作る）",
     "自動化フロー（クラウドフロー）の作成工程。自然言語で書くとCopilotがトリガーとアクションの構成を生成し、パラメータまで埋めた下書きを作る。",
     "作る",
     "A1と同型の「作るだけAI」版。直す・判断するまでは踏み込んでおらず、境目は作成支援にとどまる。",
     "https://learn.microsoft.com/en-us/power-automate/create-cloud-flow-using-copilot"),
    ("B1", "B", "パナソニック コネクト", "ConnectAI（社内AIアシスタント）",
     "議事録作成、コード生成、ログ分析、提案書・設計書・仕様書の作成支援など個人業務の下書きと整理。2025年度の削減効果は78.8万時間。",
     "作る",
     "文書の下書き生成は内容が毎回違うため従来システムでは作れなかった側。ただし役割は下書きまでで、自律実行には踏み込んでいない。",
     "https://www.issoh.co.jp/column/details/16262/"),
    ("B2", "B", "日本電設資材 × TOKIUM", "経理AIエージェント",
     "月間約2,000通の請求書処理と経費精算。明細をデータ化し仕入データと明細レベルで照合し、一次承認と差し戻しを代行。年間約1,000時間の工数削減を見込む。",
     "判断する＋回す",
     "明細のデータ化までは従来システムでもできた。境目は「照合して一次承認・差し戻しまで判断する」部分。",
     "https://prtimes.jp/main/html/rd/p/000000462.000009888.html"),
    ("B3", "B", "LINEヤフー", "人事総務領域の生成AI活用",
     "人事総務領域で10件のAI活用ツール。面接日程調整の自動化、人事関連スケジュールの一元管理、採用戦略検討のためのデータ整理支援など。月間約1,600時間以上の工数削減を見込む。",
     "回す＋作る",
     "日程調整の往復そのものは従来の調整ツールでも一部できた。AI側の意味は、アサイン判断や自由記述の分類など「決まった形に収まらない調整」を吸収する部分。",
     "https://www.mapion.co.jp/news/release/000001622.000129774-all/"),
    ("B4", "B", "株式会社SHIFT × RevComm MiiTel", "商談の議事録自動化",
     "営業部門の商談記録。Web会議と対面商談を録音・文字起こしして議事録を自動生成し、商談内容を可視化・分析。議事録作成工数は約90％削減。",
     "作る＋判断する",
     "文字起こし自体は従来技術でもできたが、「要点を議事録の形に整える」「話し方を分析して型にする」は内容依存の処理でAI側。",
     "https://go.miitel.jp/hubfs/case/pdf/pdf-shift.pdf"),
    ("B5", "B", "株式会社FUJI × Salesforce Agentforce", "商談情報の自動更新ほか",
     "営業・サービス現場の記録と問い合わせ対応。顧客メールや商談記録から商談情報を自動更新するエージェント、FAQ対応エージェントなど計8体のAIエージェントを自社内製で開発。",
     "回す",
     "CRMへの転記自体は従来の連携でもできた。境目は「メールや商談記録という非定型の文章を読んで、更新すべき項目を判断する」部分。",
     "https://www.salesforce.com/jp/blog/jp-small-business-ai-agent-facts"),
    ("B6", "B", "JPW Industries × Salesforce Agentforce", "受注処理とサポート",
     "受注処理とカスタマーサポート。手作業で16〜24時間かかっていた受注処理を1時間未満に短縮。問い合わせ対応量を15％増やしながら平均解決時間を約40％短縮。",
     "回す＋判断する",
     "受注の転記・登録は従来システムの本領。境目は「問い合わせ文面を読んで処理を振り分ける・応答する」部分と、夜間無人で回し続ける範囲の広さ。",
     "https://www.salesforce.com/jp/blog/jp-small-business-ai-agent-facts"),
]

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
    table = catalog.create_table(
        "org_ai.cases",
        schema=SCHEMA,
        properties={"format-version": "2"},
    )
    arrow = pa.Table.from_pylist(
        [dict(zip(["id", "group_name", "provider", "title", "what", "roles",
                   "boundary_memo", "source_url"], c)) for c in CASES],
        schema=SCHEMA,
    )
    table.append(arrow)
    print("rows appended:", len(CASES))
    print("snapshots:")
    for s in table.inspect.snapshots().to_pylist():
        print(" ", s["snapshot_id"], s["parent_id"], s["operation"],
              s["manifest_list"], s["summary"])
    print("current snapshot id:", table.current_snapshot().snapshot_id)


if __name__ == "__main__":
    main()
