# app.py — 組織版AI試作 手順3：Streamlit 1画面（質問欄＋根拠ビューア）
#
# 目的（試作プラン手順3）：
#   質問に答えるとき、根拠となった事例と「どの版（スナップショット）のデータから
#   答えたか」を同じ画面で確かめられるようにする。これが構成メモの
#   「根拠ビューア」の最小版。
#
# 範囲：
#   - 検索はキーワード部分一致に加え、ベクトル検索（試行）を追加（2026-12-08）。
#     意味埋め込み（multilingual-e5-small、ローカル）とTF-IDFのスコア融合
#     0.7/0.3を既定とし、方式ごとの順位とスコアを併記して比べられる。
#     LLM生成は入れない。
#   - テーブル org_ai.cases は読み取りのみ。この画面からは書き換えない。
#
# 起動： ~/workspace/org-ai-foundation で
#   .venv/bin/python -m streamlit run app.py

from datetime import datetime, timedelta, timezone
from pathlib import Path

import streamlit as st
from pyiceberg.catalog import load_catalog

from hybrid_search import E5Embedder, doc_text, hybrid_rank

BASE_DIR = Path(__file__).resolve().parent
CATALOG_URI = f"sqlite:///{BASE_DIR / 'catalog.db'}"
WAREHOUSE_URI = f"file://{BASE_DIR / 'warehouse'}"
TABLE_NAME = "org_ai.cases"
JST = timezone(timedelta(hours=9))

# 自由入力キーワード検索の対象列（試作プランの指定通り）
FREE_SEARCH_FIELDS = ["title", "what", "roles", "boundary_memo", "provider"]

# 既知のスナップショットへの注記（意味のある版＝append の3つ）
SNAPSHOT_NOTES = {
    5866483989638923315: "初期投入（事例12件）",
    5070404664626456063: "修正テスト：A1の roles を「作る＋直す」→「作る」に変更",
    4652006620328470335: "A1 を元の値に戻した版",
}

PRESET_Q1_KEYWORD = "直す"  # Q1「『直す』役割の事例を挙げて」→ roles 列を検索


# ---------------------------------------------------------------- 接続・読み取り

def connect_table():
    """Iceberg テーブル org_ai.cases への接続（読み取り専用で使う）。"""
    catalog = load_catalog(
        "default",
        **{"type": "sql", "uri": CATALOG_URI, "warehouse": WAREHOUSE_URI},
    )
    return catalog.load_table(TABLE_NAME)


def list_snapshots(table):
    """スナップショット履歴を時系列で返す。

    各要素: {snapshot_id, timestamp_ms, datetime_jst, operation,
             is_meaningful（append の版かどうか）, label}
    PyIceberg 0.12 の overwrite は delete＋append の2スナップショットになるため、
    delete の版は「中間（overwrite内部処理）」として区別する。
    """
    appends = [
        s for s in table.metadata.snapshots
        if s.summary is not None and getattr(s.summary.operation, "name", "") == "APPEND"
    ]
    append_no = {s.snapshot_id: i + 1 for i, s in enumerate(appends)}
    current_id = table.metadata.current_snapshot_id

    result = []
    for s in table.metadata.snapshots:
        op = getattr(s.summary.operation, "name", "?") if s.summary else "?"
        dt = datetime.fromtimestamp(s.timestamp_ms / 1000, tz=JST)
        if s.snapshot_id in append_no:
            label = f"スナップショット{append_no[s.snapshot_id]}"
            note = SNAPSHOT_NOTES.get(s.snapshot_id, "")
            if note:
                label += f"（{note}）"
            if s.snapshot_id == current_id:
                label += "【現在の版】"
            meaningful = True
        else:
            label = "中間（overwrite内部の delete 版）"
            meaningful = False
        result.append(
            {
                "snapshot_id": s.snapshot_id,
                "timestamp_ms": s.timestamp_ms,
                "datetime_jst": dt.strftime("%Y-%m-%d %H:%M:%S"),
                "operation": op,
                "is_meaningful": meaningful,
                "label": label,
            }
        )
    return result


def load_rows(table, snapshot_id):
    """指定スナップショットの全行を dict のリストで返す（読み取りのみ）。"""
    return table.scan(snapshot_id=snapshot_id).to_arrow().to_pylist()


def search_cases(rows, keyword, fields):
    """キーワード部分一致検索。fields で指定した列のどれかに含まれればヒット。"""
    kw = (keyword or "").strip()
    if not kw:
        return list(rows)
    return [
        r for r in rows
        if any(kw in str(r.get(f) or "") for f in fields)
    ]


def answer_q1(rows):
    """Q1「『直す』役割の事例を挙げて」：roles 列に「直す」を含む事例。

    全文検索だと A6 の境目メモ（「直す・判断するまでは踏み込んでおらず」＝
    直すをやっていない、という否定文脈）まで拾ってしまうため、
    Q1 は役割の列だけを対象にする。
    """
    return search_cases(rows, PRESET_Q1_KEYWORD, ["roles"])


def answer_q2(rows):
    """Q2「境目はどこ？」：全事例を返し、境目メモ（boundary_memo）を根拠として並べる。"""
    return list(rows)


# ---------------------------------------------------------------- Streamlit 画面

@st.cache_resource(show_spinner=False)
def get_table():
    return connect_table()


@st.cache_data(show_spinner=False)
def get_rows(snapshot_id):
    return load_rows(get_table(), snapshot_id)


@st.cache_data(show_spinner=False)
def get_snapshots():
    return list_snapshots(get_table())


@st.cache_resource(show_spinner=False)
def get_embedder():
    return E5Embedder()


@st.cache_data(show_spinner=False)
def get_doc_vectors(snapshot_id):
    rows = get_rows(snapshot_id)
    rows = sorted(rows, key=lambda r: r["id"])
    return get_embedder().encode([doc_text(r) for r in rows], "passage: ")


VECTOR_PRESETS = {
    "Qa：壊れたら自動で直してくれる仕組み": "壊れたら自動で直してくれる仕組み",
    "Qb：夜中に呼び出されなくて済む運用": "夜中に呼び出されなくて済む運用",
    "Qc：請求書の処理を自動化する事務の事例": "請求書の処理を自動化する事務の事例",
}

VECTOR_METHODS = {
    "スコア融合（意味0.7／TF-IDF 0.3）": "fusion_rank",
    "意味埋め込み単独": "semantic_rank",
    "TF-IDF単独": "tfidf_rank",
}


def render_case(row, emphasize_boundary=False):
    st.markdown(f"**{row['id']}｜{row['provider']}｜{row['title']}**")
    st.markdown(f"- AIの役割：{row['roles']}")
    st.markdown(f"- 何を自動化したか：{row['what']}")
    if emphasize_boundary:
        st.markdown(f"- **境目メモ：{row['boundary_memo']}**")
    else:
        st.markdown(f"- 境目メモ：{row['boundary_memo']}")
    st.markdown(f"- 出典：[{row['source_url']}]({row['source_url']})")
    st.divider()


def main():
    st.set_page_config(page_title="組織版AI試作：根拠ビューア", layout="wide")
    st.title("組織版AI試作 — 質問と根拠ビューア")
    st.caption(
        f"Iceberg テーブル {TABLE_NAME}（読み取りのみ）。"
        "検索はキーワード部分一致とベクトル検索（試行：意味埋め込み＋TF-IDF融合、"
        "ローカルモデルで外部APIなし）。LLM生成は試作範囲外。"
        "回答には必ず「使ったスナップショットID」を付け、どの版のデータから"
        "答えたかを後から確かめられるようにしている。"
    )

    snapshots = get_snapshots()
    meaningful = [s for s in snapshots if s["is_meaningful"]]
    current_id = get_table().metadata.current_snapshot_id

    # --- スナップショット選択（意味のある版＝append のみを選択肢にする）
    st.subheader("1. スナップショット（版）を選ぶ")
    selected = st.selectbox(
        "この版のデータで答える",
        options=meaningful,
        index=len(meaningful) - 1,
        format_func=lambda s: (
            f"{s['label']} — ID: {s['snapshot_id']} — {s['datetime_jst']} JST"
        ),
    )
    snapshot_id = selected["snapshot_id"]
    rows = get_rows(snapshot_id)
    st.caption(
        f"選択中：{selected['label']}／スナップショットID {snapshot_id}"
        f"／{selected['datetime_jst']} JST／この版の件数：{len(rows)}件"
    )

    with st.expander("スナップショット履歴（全件：中間の delete 版を含む）"):
        st.table(
            [
                {
                    "スナップショットID": s["snapshot_id"],
                    "日時（JST）": s["datetime_jst"],
                    "操作": s["operation"],
                    "区分": "意味のある版" if s["is_meaningful"] else "中間（履歴）",
                    "ラベル": s["label"],
                }
                for s in snapshots
            ]
        )
        st.caption(
            "PyIceberg 0.12 の overwrite は内部で delete＋append になるため、"
            "履歴には中間の delete 版も残る。版の選択肢は append の版だけにしている。"
        )

    # --- 質問欄
    st.subheader("2. 質問する")
    if "mode" not in st.session_state:
        st.session_state.mode = "q1"
        st.session_state.free_keyword = ""

    col1, col2 = st.columns(2)
    with col1:
        if st.button("Q1：「直す」役割の事例を挙げて", width="stretch"):
            st.session_state.mode = "q1"
    with col2:
        if st.button("Q2：境目はどこ？", width="stretch"):
            st.session_state.mode = "q2"

    free_keyword = st.text_input(
        "自由入力（キーワード部分一致：タイトル／内容／役割／境目メモ／提供元）",
        value=st.session_state.free_keyword,
        key="free_keyword_input",
    )
    if st.button("このキーワードで検索"):
        st.session_state.mode = "free"
        st.session_state.free_keyword = free_keyword

    st.markdown("**ベクトル検索（試行）**：言い換えを拾う意味埋め込みと、文字の重なりを見るTF-IDFを比べられる")
    preset_cols = st.columns(3)
    for col, (label, qtext) in zip(preset_cols, VECTOR_PRESETS.items()):
        with col:
            if st.button(label, width="stretch"):
                st.session_state.mode = "vector"
                st.session_state.vector_query = qtext
    vector_query = st.text_input(
        "ベクトル検索の質問（自由入力）",
        value=st.session_state.get("vector_query", ""),
        key="vector_query_input",
    )
    vector_method = st.radio(
        "並び順の方式",
        options=list(VECTOR_METHODS.keys()),
        horizontal=True,
        key="vector_method_input",
    )
    if st.button("この質問でベクトル検索"):
        st.session_state.mode = "vector"
        st.session_state.vector_query = vector_query
        st.session_state.vector_method = vector_method

    # --- 回答欄（根拠＝ヒットした事例を並べる）
    st.subheader("3. 回答（根拠つき）")
    mode = st.session_state.mode
    if mode == "q1":
        st.markdown("**質問：Q1「『直す』役割の事例を挙げて」**（roles 列に「直す」を含む事例）")
        hits = answer_q1(rows)
        st.markdown(f"→ 該当は **{len(hits)}件** です。根拠は以下の事例です。")
        for r in hits:
            render_case(r)
    elif mode == "q2":
        st.markdown("**質問：Q2「境目はどこ？」**（全事例の境目メモが根拠）")
        hits = answer_q2(rows)
        st.markdown(
            f"→ 全 **{len(hits)}件** の境目メモを根拠として並べます。"
            "「従来システムでできた部分」と「AIでなければできなかった部分」の境目です。"
        )
        for r in hits:
            render_case(r, emphasize_boundary=True)
    elif mode == "vector":
        qtext = (st.session_state.get("vector_query") or "").strip()
        method_label = st.session_state.get(
            "vector_method", "スコア融合（意味0.7／TF-IDF 0.3）"
        )
        rank_key = VECTOR_METHODS[method_label]
        st.markdown(f"**ベクトル検索：「{qtext}」**（並び順：{method_label}）")
        if not qtext:
            st.markdown("→ 質問が空です。プリセットか自由入力で質問を入れてください。")
        else:
            sorted_rows = sorted(rows, key=lambda r: r["id"])
            ranked = hybrid_rank(
                sorted_rows,
                qtext,
                get_embedder(),
                doc_vectors=get_doc_vectors(snapshot_id),
            )
            ranked.sort(key=lambda x: x[rank_key])
            by_id = {r["id"]: r for r in rows}
            st.markdown(
                "→ 上位5件を根拠として並べます。各件に意味／TF-IDF／融合の"
                "順位とスコアを併記します（方式を変えると並びがどう変わるか比べられます）。"
            )
            st.table(
                [
                    {
                        "表示順": i + 1,
                        "id": x["id"],
                        "意味 順位": x["semantic_rank"],
                        "意味 スコア": x["semantic_score"],
                        "TF-IDF 順位": x["tfidf_rank"],
                        "TF-IDF スコア": x["tfidf_score"],
                        "融合 順位": x["fusion_rank"],
                        "融合 スコア": x["fusion_score"],
                    }
                    for i, x in enumerate(ranked[:5])
                ]
            )
            for i, x in enumerate(ranked[:5]):
                st.markdown(
                    f"**{i + 1}位｜意味{x['semantic_rank']}位／TF-IDF {x['tfidf_rank']}位／融合{x['fusion_rank']}位**"
                )
                render_case(by_id[x["id"]])
    else:
        kw = st.session_state.free_keyword
        st.markdown(f"**自由入力キーワード：「{kw}」**")
        hits = search_cases(rows, kw, FREE_SEARCH_FIELDS)
        st.markdown(f"→ ヒットは **{len(hits)}件** です。")
        for r in hits:
            render_case(r)

    # --- 使ったスナップショットの明示（この試作の本体）
    st.success(
        f"この回答に使ったスナップショットID：{snapshot_id}"
        f"（{selected['label']}／{selected['datetime_jst']} JST）"
    )

    # --- 全件一覧
    st.subheader(f"4. 全{len(rows)}件の一覧（選択中のスナップショット）")
    st.dataframe(
        [
            {
                "id": r["id"],
                "群": r["group_name"],
                "提供元": r["provider"],
                "タイトル": r["title"],
                "何を自動化したか": r["what"],
                "AIの役割": r["roles"],
                "境目メモ": r["boundary_memo"],
                "出典URL": r["source_url"],
            }
            for r in rows
        ],
        width="stretch",
        hide_index=True,
    )
    st.caption(f"現在のテーブル最新版のスナップショットID：{current_id}")


if __name__ == "__main__":
    main()
