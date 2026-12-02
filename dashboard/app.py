from datetime import UTC, date, datetime

import altair as alt
import pandas as pd
import streamlit as st
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from mlbb_lab.collectors.hero_stats import RANKS, SOURCE, WINDOWS
from mlbb_lab.db.engine import make_engine
from mlbb_lab.modules.m1_shrinkage import K_VALUES
from mlbb_lab.modules.m2_patch_impact import METRICS, POST, PRE, estimate, load_slice
from mlbb_lab.modules.m6_suggester import load_profiles, suggest_heroes
from mlbb_lab.settings import Settings

st.set_page_config(page_title="MLBB Meta Lab", page_icon="⚔️", layout="wide")

RANK_LABELS = {
    "all": "All Ranks",
    "epic": "Epic",
    "legend": "Legend",
    "mythic": "Mythic",
    "honor": "Mythical Honor",
    "glory": "Mythical Glory",
}


@st.cache_resource
def database():
    return make_engine(Settings())


@st.cache_data(ttl=120, show_spinner=False)
def read(sql: str, **params) -> pd.DataFrame:
    with database().begin() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        return pd.read_sql_query(text(sql), conn, params=params)


def selected_snapshot(table: str = "meta") -> dict | None:
    queries = {
        "meta": "SELECT DISTINCT snapshot_date FROM core.hero_stats_daily WHERE source = :source",
        "m1": "SELECT DISTINCT snapshot_date FROM analytics.hero_wr_shrunk WHERE source = :source",
    }
    dates = read(queries[table] + " ORDER BY snapshot_date DESC", source=SOURCE)
    if dates.empty:
        st.info("Chưa có dữ liệu. Chạy `mlbb daily` để nạp snapshot và kết quả M1.")
        return None
    day_column, rank_column, window_column = st.columns([1, 1, 1])
    day = day_column.selectbox(
        "Ngày snapshot (ICT)", dates.snapshot_date, format_func=date.isoformat
    )
    rank = rank_column.selectbox("Rank", RANKS, index=5, format_func=RANK_LABELS.__getitem__)
    window = window_column.selectbox("Cửa sổ", WINDOWS, index=1, format_func=lambda n: f"{n} ngày")
    return {"day": day, "rank": rank, "window": window, "source": SOURCE}


def filter_heroes(frame: pd.DataFrame) -> pd.DataFrame:
    role_column, lane_column, search_column = st.columns([1, 1, 2])
    roles = sorted({role for values in frame.roles for role in values})
    lanes = sorted({lane for values in frame.lanes for lane in values})
    selected_roles = role_column.multiselect("Role", roles)
    selected_lanes = lane_column.multiselect("Lane", lanes)
    search = search_column.text_input("Tìm hero", placeholder="Tên hero").strip().casefold()
    if selected_roles:
        frame = frame[frame.roles.map(lambda values: bool(set(values) & set(selected_roles)))]
    if selected_lanes:
        frame = frame[frame.lanes.map(lambda values: bool(set(values) & set(selected_lanes)))]
    if search:
        frame = frame[frame.name.str.casefold().str.contains(search, regex=False)]
    return frame


def show_table(frame: pd.DataFrame, labels: dict, formats: dict) -> None:
    columns = {column: st.column_config.Column(label) for column, label in labels.items()}
    columns.update(
        {
            column: st.column_config.NumberColumn(labels[column], format=fmt)
            for column, fmt in formats.items()
        }
    )
    st.dataframe(frame[list(labels)], column_config=columns, hide_index=True, width="stretch")


def meta_overview() -> None:
    st.title("Meta Overview")
    scope = selected_snapshot()
    if not scope:
        return
    data = read(
        """
        SELECT h.slug, h.name, h.roles, h.lanes, s.win_rate, s.pick_rate, s.ban_rate
        FROM core.hero_stats_daily s JOIN core.heroes h USING (hero_id)
        WHERE s.snapshot_date = :day AND s.rank_tier = :rank
          AND s.window_days = :window AND s.source = :source
        ORDER BY s.win_rate DESC, h.name
    """,
        **scope,
    )
    if data.empty:
        st.info("Snapshot này chưa có dữ liệu cho rank và cửa sổ đã chọn.")
        return
    frame = filter_heroes(data)
    if frame.empty:
        st.info("Không có hero khớp bộ lọc.")
        return

    best_win = frame.loc[frame.win_rate.idxmax()]
    most_banned = frame.loc[frame.ban_rate.idxmax()]
    heroes, win, ban = st.columns(3)
    heroes.metric("Số hero", len(frame))
    win.metric(
        "Win rate cao nhất", f"{best_win.win_rate:.2f}%", best_win["name"], delta_color="off"
    )
    ban.metric(
        "Ban rate cao nhất", f"{most_banned.ban_rate:.2f}%", most_banned["name"], delta_color="off"
    )

    show_table(
        frame,
        {
            "name": "Hero",
            "roles": "Role",
            "lanes": "Lane",
            "win_rate": "Win rate (%)",
            "pick_rate": "Pick rate (%)",
            "ban_rate": "Ban rate (%)",
        },
        {metric: "%.2f" for metric in ("win_rate", "pick_rate", "ban_rate")},
    )

    st.subheader("Xu hướng win rate")
    hero_options = dict(zip(frame.slug, frame.name, strict=True))
    hero = st.selectbox("Hero", hero_options, format_func=hero_options.__getitem__)
    history = read(
        """
        SELECT s.snapshot_date, s.win_rate FROM core.hero_stats_daily s
        JOIN core.heroes h USING (hero_id)
        WHERE s.snapshot_date BETWEEN CAST(:day AS date) - 29 AND :day
          AND s.rank_tier = :rank AND s.window_days = :window AND s.source = :source
          AND h.slug = :hero
        ORDER BY s.snapshot_date
    """,
        **scope,
        hero=hero,
    )
    if len(history) < 2:
        st.caption("Cần ít nhất hai ngày snapshot để hiển thị xu hướng.")
    else:
        st.altair_chart(
            alt.Chart(history)
            .mark_line(point=True)
            .encode(
                x=alt.X("snapshot_date:T", title="Ngày"),
                y=alt.Y("win_rate:Q", title="Win rate (%)", scale=alt.Scale(zero=False)),
                tooltip=[
                    alt.Tooltip("snapshot_date:T", format="%d/%m/%Y"),
                    alt.Tooltip("win_rate:Q", format=".2f"),
                ],
            )
        )


def hidden_op() -> None:
    st.title("Hidden OP")
    scope = selected_snapshot("m1")
    if not scope:
        return
    k = st.radio(
        "K giả định",
        K_VALUES,
        index=1,
        horizontal=True,
        format_func=lambda value: f"{value:,}".replace(",", "."),
    )
    data = read(
        """
        SELECT h.name, h.roles, h.lanes, m.raw_wr, m.shrunk_wr, m.prior_mean,
               m.ci_low, m.ci_high, s.ban_rate, m.n_eff,
               m.shrunk_wr - m.prior_mean AS op_score
        FROM analytics.hero_wr_shrunk m
        JOIN core.heroes h USING (hero_id)
        JOIN core.hero_stats_daily s USING (snapshot_date, hero_id, rank_tier, window_days, source)
        WHERE m.snapshot_date = :day AND m.rank_tier = :rank
          AND m.window_days = :window AND m.source = :source AND m.k_assumption = :k
        ORDER BY op_score DESC, h.name
    """,
        **scope,
        k=k,
    )
    if data.empty:
        st.info("Chưa có kết quả M1 cho bộ lọc này.")
        return
    frame = filter_heroes(data)
    if frame.empty:
        st.info("Không có hero khớp bộ lọc.")
        return

    ban_median = float(data.ban_rate.median())
    st.caption(
        "Điểm OP là win rate sau hiệu chỉnh trừ prior theo role. "
        f"Đường dọc là ban rate trung vị ({ban_median:.2f}%) của snapshot. "
        "Điểm vàng có điểm OP dương và ban rate dưới trung vị."
    )
    points = (
        alt.Chart(frame)
        .mark_circle(size=100, opacity=0.78)
        .encode(
            x=alt.X("ban_rate:Q", title="Ban rate (%)"),
            y=alt.Y("op_score:Q", title="Điểm OP (điểm phần trăm)"),
            color=alt.condition(
                (alt.datum.op_score > 0) & (alt.datum.ban_rate < ban_median),
                alt.value("#F5BD68"),
                alt.value("#7A9EE8"),
            ),
            tooltip=[
                alt.Tooltip("name:N", title="Hero"),
                alt.Tooltip("ban_rate:Q", title="Ban rate (%)", format=".2f"),
                alt.Tooltip("shrunk_wr:Q", title="Win rate đã hiệu chỉnh (%)", format=".2f"),
                alt.Tooltip("op_score:Q", title="Điểm OP", format="+.2f"),
            ],
        )
    )
    zero = alt.Chart(pd.DataFrame({"zero": [0]})).mark_rule(color="#ADB7CE").encode(y="zero:Q")
    median = (
        alt.Chart(pd.DataFrame({"median": [ban_median]}))
        .mark_rule(color="#ADB7CE", strokeDash=[5, 4])
        .encode(x="median:Q")
    )
    st.altair_chart((zero + median + points).properties(height=360))
    show_table(
        frame,
        {
            "name": "Hero",
            "raw_wr": "Win rate gốc (%)",
            "shrunk_wr": "Win rate hiệu chỉnh (%)",
            "op_score": "Điểm OP (đpt)",
            "ci_low": "CI 95% dưới (%)",
            "ci_high": "CI 95% trên (%)",
            "ban_rate": "Ban rate (%)",
            "n_eff": "Cỡ mẫu hiệu dụng",
        },
        {
            "raw_wr": "%.2f",
            "shrunk_wr": "%.2f",
            "op_score": "%+.2f",
            "ci_low": "%.2f",
            "ci_high": "%.2f",
            "ban_rate": "%.2f",
            "n_eff": "%.0f",
        },
    )

    st.subheader("Kiểm định dự báo sau 7 ngày")
    evaluation = read(
        """
        SELECT m.k_assumption, count(*) AS pairs,
               avg(power(m.raw_wr - future.win_rate, 2)) AS raw_mse,
               avg(power(m.shrunk_wr - future.win_rate, 2)) AS adjusted_mse,
               count(*) FILTER (WHERE base.pick_rate <= 0.5) AS low_pick_pairs,
               avg(power(m.raw_wr - future.win_rate, 2))
                   FILTER (WHERE base.pick_rate <= 0.5) AS low_pick_raw,
               avg(power(m.shrunk_wr - future.win_rate, 2))
                   FILTER (WHERE base.pick_rate <= 0.5) AS low_pick_adjusted
        FROM analytics.hero_wr_shrunk m
        JOIN core.hero_stats_daily base USING (snapshot_date, hero_id, rank_tier, window_days, source)
        JOIN core.hero_stats_daily future ON future.snapshot_date = m.snapshot_date + 7
          AND (future.hero_id, future.rank_tier, future.window_days, future.source)
              = (m.hero_id, m.rank_tier, m.window_days, m.source)
        WHERE m.snapshot_date = :day AND m.rank_tier = :rank
          AND m.window_days = :window AND m.source = :source
        GROUP BY m.k_assumption ORDER BY m.k_assumption
    """,
        **scope,
    )
    if evaluation.empty:
        st.caption("Cần snapshot đúng 7 ngày sau ngày đang xem để tính sai số MSE.")
    else:
        show_table(
            evaluation,
            {
                "k_assumption": "K",
                "pairs": "Số cặp",
                "raw_mse": "MSE gốc",
                "adjusted_mse": "MSE hiệu chỉnh",
                "low_pick_pairs": "Số cặp pick ≤ 0,5%",
                "low_pick_raw": "MSE gốc · pick thấp",
                "low_pick_adjusted": "MSE hiệu chỉnh · pick thấp",
            },
            {
                column: "%.3f"
                for column in ("raw_mse", "adjusted_mse", "low_pick_raw", "low_pick_adjusted")
            },
        )


def hero_finder() -> None:
    st.title("Hero Finder")
    scope = selected_snapshot("m1")
    if not scope:
        return
    profiles = load_profiles(database(), scope["day"], scope["rank"], scope["window"])
    if not profiles:
        st.info("Chạy `mlbb transform heroes` để nạp hồ sơ hero.")
        return

    names = {hero.slug: hero.name for hero in profiles}
    favorites = st.multiselect(
        "Hero yêu thích", names, max_selections=5, format_func=names.__getitem__
    )
    lanes = sorted({lane for hero in profiles for lane in hero.lanes})
    if not lanes:
        st.info("Danh mục chưa có dữ liệu lane.")
        return
    lane_column, difficulty_column, specialty_column = st.columns(3)
    lane = lane_column.selectbox("Lane", lanes)
    labels = {"any": "Bất kỳ", "easy": "Dễ", "hard": "Khó"}
    difficulty = difficulty_column.selectbox("Độ khó", labels, format_func=labels.__getitem__)
    specialties = sorted({tag for hero in profiles for tag in hero.specialties})
    specialty = specialty_column.selectbox(
        "Lối chơi", [None, *specialties], format_func=lambda v: v or "Bất kỳ"
    )
    if not favorites:
        st.info("Chọn từ một đến năm hero để xem gợi ý.")
        return
    results = suggest_heroes(profiles, favorites, lane, difficulty, specialty)
    if not results:
        st.info("Không có hero phù hợp trong lane này.")
        return
    for rank, result in enumerate(results, 1):
        with st.container(border=True):
            st.markdown(f"**{rank}. {result.hero.name}**")
            if result.shared:
                st.write("Đặc điểm chung · " + ", ".join(result.shared))
            if result.hero.win_rate is not None and result.hero.ban_rate is not None:
                st.caption(
                    f"Win rate hiệu chỉnh {result.hero.win_rate:.2f}% · "
                    f"Ban rate {result.hero.ban_rate:.2f}%"
                )


def operations() -> None:
    st.title("Ops")
    latest = read(
        """
        SELECT (SELECT max(snapshot_date) FROM core.hero_stats_daily
                WHERE source = :source) AS snapshot_date,
               (SELECT max(finished_at) FROM raw.ingestion_runs
                WHERE job = :source AND status = 'success') AS fetched_at
    """,
        source=SOURCE,
    ).iloc[0]
    if pd.notna(latest.snapshot_date) and pd.notna(latest.fetched_at):
        hours = (datetime.now(UTC) - latest.fetched_at).total_seconds() / 3600
        st.metric(
            "Snapshot gần nhất",
            str(latest.snapshot_date),
            f"Thu thập thành công {hours:.1f} giờ trước",
            delta_color="off",
        )
        if hours > 36:
            st.warning("Chưa có dữ liệu mới trong hơn 36 giờ.")
    else:
        st.info("Chưa có snapshot.")
    st.subheader("Lượt thu thập")
    runs = read("""
        SELECT job, status, started_at AT TIME ZONE 'Asia/Ho_Chi_Minh' AS started_ict,
               rows_fetched, rows_written
        FROM raw.ingestion_runs ORDER BY run_id DESC LIMIT 30
    """)
    show_table(
        runs,
        {
            "job": "Nguồn",
            "status": "Trạng thái",
            "started_ict": "Bắt đầu (ICT)",
            "rows_fetched": "Phản hồi",
            "rows_written": "Payload mới",
        },
        {},
    )
    st.subheader("Cảnh báo chất lượng")
    warnings = read("""
        SELECT snapshot_date, unnest(warnings) AS warning
        FROM core.hero_stats_quality WHERE suspect ORDER BY snapshot_date DESC LIMIT 50
    """)
    if warnings.empty:
        st.caption("Chưa ghi nhận cảnh báo.")
    else:
        show_table(warnings, {"snapshot_date": "Ngày", "warning": "Cảnh báo"}, {})
    st.subheader("Patch Original Server")
    patches = read("""
        SELECT p.version, p.release_date, count(c.change_id) AS changes
        FROM core.patches p LEFT JOIN core.patch_changes c USING (patch_id)
        WHERE p.server = 'original' GROUP BY p.patch_id ORDER BY p.release_date DESC LIMIT 10
    """)
    show_table(
        patches,
        {
            "version": "Phiên bản",
            "release_date": "Ngày phát hành",
            "changes": "Điều chỉnh hero đã nạp",
        },
        {},
    )

    if not patches.empty:
        version = st.selectbox("Xem điều chỉnh của patch", patches.version)
        changes = read(
            """
            SELECT h.name, c.change_type, c.raw_text
            FROM core.patch_changes c JOIN core.heroes h USING (hero_id)
            JOIN core.patches p USING (patch_id)
            WHERE p.version = :version AND p.server = 'original'
            ORDER BY h.name, c.change_type, c.change_id
        """,
            version=version,
        )
        if changes.empty:
            st.caption("Chưa có điều chỉnh hero đã nạp cho patch này.")
        for row in changes.itertuples(index=False):
            with st.expander(f"{row.name} · {row.change_type}"):
                st.text(row.raw_text)


def patch_impact() -> None:
    st.title("Patch Impact")
    changes = read("""
        SELECT p.patch_id, p.version, p.release_date, h.hero_id, h.name,
               array_agg(DISTINCT c.change_type ORDER BY c.change_type) AS kinds,
               count(*) AS n_changes
        FROM core.patch_changes c JOIN core.patches p USING (patch_id)
        JOIN core.heroes h USING (hero_id)
        WHERE p.server = 'original'
        GROUP BY p.patch_id, h.hero_id ORDER BY p.release_date DESC, p.version, h.name
    """)
    if changes.empty:
        st.info("Chưa có patch notes. Chạy `mlbb collect patches` và `mlbb transform patches`.")
        return
    patches = changes.drop_duplicates("patch_id").set_index("patch_id")
    columns = st.columns(3)
    patch_id = columns[0].selectbox(
        "Patch",
        list(patches.index),
        format_func=lambda key: (
            f"{patches.loc[key, 'version']} · {patches.loc[key, 'release_date']}"
        ),
    )
    heroes = changes[changes.patch_id == patch_id].set_index("hero_id")
    hero_id = columns[1].selectbox(
        "Hero", list(heroes.index), format_func=lambda key: heroes.loc[key, "name"]
    )
    rank = columns[2].selectbox("Rank", RANKS, index=5, format_func=RANK_LABELS.__getitem__)
    metric_col, window_col = st.columns(2)
    labels = {"win_rate": "Win rate", "pick_rate": "Pick rate", "ban_rate": "Ban rate"}
    metric = metric_col.selectbox("Chỉ số", METRICS, format_func=labels.__getitem__)
    window = window_col.radio(
        "Cửa sổ dữ liệu", WINDOWS, horizontal=True, format_func=lambda value: f"{value} ngày"
    )
    st.caption(f"Nhãn patch notes · {', '.join(heroes.loc[hero_id, 'kinds'])}")
    if heroes.loc[hero_id, "n_changes"] > 1:
        st.caption("Hero có nhiều mục điều chỉnh. M2 ước lượng tác động chung ở cấp hero.")
    if window > 1:
        st.warning("Cửa sổ 7 ngày có thể trộn trận trước và sau patch. Ưu tiên cửa sổ 1 ngày.")
    with database().begin() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        target, controls, overlap = load_slice(
            conn, int(patch_id), int(hero_id), rank, window, metric
        )
    pre = sum(day in target for day in PRE)
    post = sum(day in target for day in POST)
    left, right = st.columns(2)
    left.metric("Ngày trước patch", f"{pre}/{len(PRE)}")
    right.metric("Ngày sau patch", f"{post}/{len(POST)}")
    if overlap:
        st.warning("Cửa sổ có patch Original Server khác · " + ", ".join(overlap))
        return
    if pre < len(PRE) or post < len(POST):
        st.info("Thiếu snapshot để ước lượng. M2 dùng ngày −7 đến −1 và +2 đến +14.")
        return

    results = estimate(target, controls)
    for result in results:
        st.subheader("Interrupted time series" if result.method == "its" else "DiD và event study")
        st.metric("Tác động ước lượng", f"{result.effect:+.2f} đpt")
        st.caption(f"Khoảng tin cậy 95% · {result.ci_low:+.2f} đến {result.ci_high:+.2f} đpt")
        frame = pd.DataFrame(result.chart)
        day = alt.X("day:Q", title="Ngày so với patch", axis=alt.Axis(tickMinStep=1))
        reference = alt.Chart(pd.DataFrame({"day": [0]})).mark_rule(strokeDash=[4, 4]).encode(x=day)
        if result.method == "its":
            st.caption(
                f"Thay đổi độ dốc · {result.slope:+.3f} đpt/ngày. Mức tại ngày 0 là ngoại suy."
            )
            chart = (
                alt.Chart(frame.assign(period=frame.day.gt(0)))
                .transform_fold(["observed", "fitted", "counterfactual"], as_=["series", "rate"])
                .mark_line(point=True)
                .encode(
                    x=day,
                    y=alt.Y("rate:Q", title=labels[metric] + " (%)", scale=alt.Scale(zero=False)),
                    color=alt.Color(
                        "series:N",
                        title="Chuỗi",
                        scale=alt.Scale(
                            domain=["observed", "fitted", "counterfactual"],
                            range=["#F5BD68", "#7A9EE8", "#9FA8BA"],
                        ),
                    ),
                    detail="period:N",
                    tooltip=["day:Q", "series:N", "rate:Q"],
                )
            )
        else:
            st.caption(
                f"{result.n_controls} hero đối chứng cùng role. "
                "Mốc so sánh −1. Vùng mờ là dải placebo từ nhóm đối chứng."
            )
            base = alt.Chart(frame.assign(period=frame.day.gt(0))).encode(x=day, detail="period:N")
            band = base.mark_area(opacity=0.25).encode(y="placebo_low:Q", y2="placebo_high:Q")
            chart = band + base.mark_line(point=True).encode(
                y=alt.Y("event:Q", title="Chênh lệch so với ngày −1 (đpt)"),
                tooltip=["day:Q", alt.Tooltip("event:Q", format="+.2f")],
            )
        st.altair_chart((reference + chart).properties(height=300))
    if len(results) == 1:
        st.info(
            "DiD cần ít nhất ba hero cùng role có đủ snapshot và không có điều chỉnh đã ghi nhận."
        )
    st.caption(
        "Thay đổi item, mùa giải, hero mới và sự kiện cùng thời điểm có thể ảnh hưởng kết quả."
    )


with st.sidebar:
    st.header("MLBB Meta Lab")
    st.caption(
        "[Rone Arena](https://arena.rone.dev/docs) · [MLBBDex](https://mlbbdex.com/en/api-doc) "
        "· [Mobile Legends Wiki](https://mobilelegends.fandom.com/)"
    )

page = st.navigation(
    [
        st.Page(meta_overview, title="Meta Overview", default=True),
        st.Page(hidden_op, title="Hidden OP", url_path="hidden-op"),
        st.Page(patch_impact, title="Patch Impact", url_path="patch-impact"),
        st.Page(hero_finder, title="Hero Finder", url_path="hero-finder"),
        st.Page(operations, title="Ops", url_path="ops"),
    ]
)
try:
    page.run()
except (SQLAlchemyError, ValueError):
    st.error("Không đọc được warehouse. Kiểm tra DATABASE_URL và chạy Alembic upgrade head.")
