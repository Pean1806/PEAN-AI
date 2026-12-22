from __future__ import annotations

import json
import csv
import io
import re
import sqlite3
import pandas as pd
import altair as alt
from statistics import median
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

import streamlit as st

ROOT = Path(__file__).parent
DB_PATH = ROOT / "data" / "pean_ai.sqlite3"
DB_PATH.parent.mkdir(exist_ok=True)


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def init_db() -> None:
    with connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS videos (
            id INTEGER PRIMARY KEY,
            url TEXT NOT NULL UNIQUE,
            video_id TEXT,
            title TEXT,
            author_name TEXT,
            author_url TEXT,
            thumbnail_url TEXT,
            source TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            raw_json TEXT
        );
        CREATE TABLE IF NOT EXISTS snapshots (
            id INTEGER PRIMARY KEY,
            video_url TEXT NOT NULL,
            collected_at TEXT NOT NULL,
            source TEXT NOT NULL,
            views INTEGER,
            likes INTEGER,
            comments INTEGER,
            shares INTEGER,
            followers INTEGER,
            FOREIGN KEY(video_url) REFERENCES videos(url) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_snapshots_date ON snapshots(collected_at);
        CREATE TABLE IF NOT EXISTS public_observations (
            id INTEGER PRIMARY KEY,
            video_url TEXT NOT NULL,
            collected_at TEXT NOT NULL,
            source TEXT NOT NULL,
            raw_json TEXT NOT NULL,
            FOREIGN KEY(video_url) REFERENCES videos(url) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_public_observations_url_date
            ON public_observations(video_url, collected_at);
        CREATE TABLE IF NOT EXISTS daily_channel_stats (
            date TEXT PRIMARY KEY,
            date_label TEXT NOT NULL,
            video_views INTEGER,
            profile_views INTEGER,
            likes INTEGER,
            comments INTEGER,
            shares INTEGER,
            source TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            sort_order INTEGER NOT NULL
        );
        """)


def fetch_oembed(url: str) -> dict:
    endpoint = "https://www.tiktok.com/oembed?url=" + quote(url, safe="")
    req = Request(endpoint, headers={"User-Agent": "PEAN-AI/0.1 (public oEmbed metadata)"})
    with urlopen(req, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def save_public(url: str, data: dict) -> None:
    now = datetime.now(timezone.utc).isoformat()
    video_id = data.get("embed_product_id")
    with connect() as db:
        db.execute("""INSERT INTO videos(url, video_id, title, author_name, author_url,
            thumbnail_url, source, first_seen_at, last_seen_at, raw_json)
            VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(url) DO UPDATE SET
            video_id=excluded.video_id, title=excluded.title, author_name=excluded.author_name,
            author_url=excluded.author_url, thumbnail_url=excluded.thumbnail_url,
            source=excluded.source, last_seen_at=excluded.last_seen_at, raw_json=excluded.raw_json""",
                   (url, video_id, data.get("title"), data.get("author_name"),
                    data.get("author_url"), data.get("thumbnail_url"), "TikTok oEmbed",
                    now, now, json.dumps(data, ensure_ascii=False)))
        db.execute("""INSERT INTO public_observations(video_url, collected_at, source, raw_json)
            VALUES(?,?,?,?)""", (url, now, "TikTok oEmbed", json.dumps(data, ensure_ascii=False)))


def read_videos() -> list[sqlite3.Row]:
    with connect() as db:
        return db.execute("SELECT * FROM videos ORDER BY first_seen_at DESC").fetchall()


def read_snapshots() -> list[sqlite3.Row]:
    with connect() as db:
        return db.execute("SELECT * FROM snapshots ORDER BY collected_at").fetchall()


def read_daily_channel_stats() -> list[sqlite3.Row]:
    with connect() as db:
        return db.execute("SELECT * FROM daily_channel_stats ORDER BY sort_order, date").fetchall()


STUDIO_COLUMN_ALIASES = {
    "video_url": {"video_url", "video link"},
    "collected_at": {"collected_at", "post time"},
    "views": {"views", "total views"},
    "likes": {"likes", "total likes"},
    "comments": {"comments", "total comments"},
    "shares": {"shares", "total shares"},
    "followers": {"followers"},
    "title": {"title", "video title"},
}


def normalize_column_name(value: str | None) -> str:
    return " ".join((value or "").strip().casefold().replace("_", " ").split())


def valid_tiktok_video_url(value: str) -> bool:
    try:
        parsed = urlparse(value)
        hostname = (parsed.hostname or "").casefold()
        return (
            parsed.scheme == "https"
            and hostname in {"tiktok.com", "www.tiktok.com"}
            and "/video/" in parsed.path
            and parsed.path.rstrip("/").split("/video/")[-1].isdigit()
        )
    except ValueError:
        return False


def parse_post_time(value: str) -> str:
    text = value.strip()
    if not text:
        raise ValueError("thiếu Post time/collected_at")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed.isoformat(sep=" ")
    except ValueError:
        for fmt in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y", "%m/%d/%Y %H:%M:%S", "%m/%d/%Y", "%B %d, %Y", "%b %d, %Y"):
            try:
                return datetime.strptime(text, fmt).isoformat(sep=" ")
            except ValueError:
                pass
        # TikTok Studio sometimes omits the year. Keep its exact month/day text
        # instead of inventing a year or substituting the export-time column.
        for fmt in ("%B %d", "%b %d"):
            try:
                datetime.strptime(text, fmt)
                return text
            except ValueError:
                pass
    raise ValueError(f"Post time không hợp lệ: {text!r}")


def parse_nonnegative_integer(value: str, column: str) -> int | None:
    text = value.strip()
    if not text:
        return None
    normalized = text.replace(" ", "")
    if normalized.isdigit():
        return int(normalized)
    if re.fullmatch(r"\d{1,3}(,\d{3})+", normalized):
        return int(normalized.replace(",", ""))
    else:
        raise ValueError(f"{column} phải là số nguyên không âm, nhận được {text!r}")


def parse_studio_csv(csv_bytes: bytes) -> tuple[list[dict], list[str], str]:
    """Parse both TikTok Studio Content.csv and the original normalized CSV format."""
    try:
        text = csv_bytes.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        headers = reader.fieldnames or []
        normalized_headers = {normalize_column_name(header): header for header in headers}
        selected = {}
        for target, aliases in STUDIO_COLUMN_ALIASES.items():
            for alias in aliases:
                source_header = normalized_headers.get(normalize_column_name(alias))
                if source_header is not None:
                    selected[target] = source_header
                    break
        missing = [name for name in ("video_url", "collected_at") if name not in selected]
        if missing:
            return [], ["Thiếu cột bắt buộc: " + ", ".join(missing) + ". Chấp nhận Video link/Post time hoặc video_url/collected_at."], ""

        valid_rows = []
        errors = []
        for line_number, row in enumerate(reader, start=2):
            if not row or all(value is None or not str(value).strip() for value in row.values()):
                continue
            try:
                video_url = (row.get(selected["video_url"]) or "").strip()
                if not valid_tiktok_video_url(video_url):
                    raise ValueError(f"Video link không phải URL video TikTok hợp lệ: {video_url!r}")
                collected_at = parse_post_time(row.get(selected["collected_at"]) or "")
                metrics = {
                    metric: parse_nonnegative_integer(row.get(header) or "", header)
                    for metric, header in selected.items()
                    if metric in {"views", "likes", "comments", "shares", "followers"}
                }
                title = (row.get(selected["title"]) or "").strip() or None if "title" in selected else None
                valid_rows.append({"video_url": video_url, "collected_at": collected_at, "title": title, **metrics})
            except ValueError as exc:
                errors.append(f"Dòng {line_number}: {exc}")
        return valid_rows, errors, "TikTok Studio Content.csv" if "video link" in normalized_headers else "CSV chuẩn hóa cũ"
    except (UnicodeDecodeError, csv.Error) as exc:
        return [], [f"Không đọc được CSV: {exc}"], ""


def save_studio_rows(rows: list[dict], source: str) -> int:
    saved = 0
    with connect() as db:
        for row in rows:
            db.execute("""INSERT INTO videos(url, title, source, first_seen_at, last_seen_at)
                VALUES(?,?,?,?,?) ON CONFLICT(url) DO UPDATE SET
                title=COALESCE(excluded.title, videos.title), last_seen_at=excluded.last_seen_at""",
                       (row["video_url"], row["title"], source, row["collected_at"], row["collected_at"]))
            db.execute("""INSERT INTO snapshots(video_url,collected_at,source,views,likes,comments,shares,followers)
                VALUES(?,?,?,?,?,?,?,?)""", (row["video_url"], row["collected_at"], source,
                row.get("views"), row.get("likes"), row.get("comments"), row.get("shares"), row.get("followers")))
            saved += 1
    return saved


OVERVIEW_COLUMN_ALIASES = {
    "date": "date",
    "video_views": "video views",
    "profile_views": "profile views",
    "likes": "likes",
    "comments": "comments",
    "shares": "shares",
}


def parse_overview_date(value: str) -> tuple[str, str]:
    label = value.strip()
    if not label:
        raise ValueError("thiếu Date")
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%B %d, %Y", "%b %d, %Y"):
        try:
            parsed = datetime.strptime(label, fmt)
            return parsed.strftime("%Y-%m-%d"), label
        except ValueError:
            pass
    for fmt in ("%B %d", "%b %d"):
        try:
            parsed = datetime.strptime(label, fmt)
            return parsed.strftime("--%m-%d"), label
        except ValueError:
            pass
    raise ValueError(f"Date không hợp lệ: {label!r}")


def parse_overview_csv(csv_bytes: bytes) -> tuple[list[dict], list[str]]:
    try:
        reader = csv.DictReader(io.StringIO(csv_bytes.decode("utf-8-sig")))
        headers = {normalize_column_name(h): h for h in (reader.fieldnames or [])}
        selected = {target: headers.get(normalize_column_name(source_name))
                    for target, source_name in OVERVIEW_COLUMN_ALIASES.items()}
        missing = [target for target, source_name in OVERVIEW_COLUMN_ALIASES.items()
                   if selected[target] is None]
        if missing:
            return [], ["Thiếu cột bắt buộc: " + ", ".join(missing) + "."]

        rows, errors, seen_dates = [], [], set()
        for line_number, record in enumerate(reader, start=2):
            if not record or all(value is None or not str(value).strip() for value in record.values()):
                continue
            try:
                date_key, date_label = parse_overview_date(record.get(selected["date"]) or "")
                if date_key in seen_dates:
                    raise ValueError(f"ngày {date_label!r} bị lặp trong file")
                metrics = {
                    metric: parse_nonnegative_integer(record.get(selected[metric]) or "", selected[metric])
                    for metric in ("video_views", "profile_views", "likes", "comments", "shares")
                }
                seen_dates.add(date_key)
                rows.append({"date": date_key, "date_label": date_label, "sort_order": len(rows), **metrics})
            except ValueError as exc:
                errors.append(f"Dòng {line_number}: {exc}")
        return rows, errors
    except (UnicodeDecodeError, csv.Error) as exc:
        return [], [f"Không đọc được CSV: {exc}"]


def save_overview_rows(rows: list[dict], source: str = "TikTok Studio Overview.csv") -> int:
    now = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        for row in rows:
            db.execute("""INSERT INTO daily_channel_stats
                (date,date_label,video_views,profile_views,likes,comments,shares,source,updated_at,sort_order)
                VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(date) DO UPDATE SET
                    date_label=excluded.date_label,
                    video_views=COALESCE(excluded.video_views,daily_channel_stats.video_views),
                    profile_views=COALESCE(excluded.profile_views,daily_channel_stats.profile_views),
                    likes=COALESCE(excluded.likes,daily_channel_stats.likes),
                    comments=COALESCE(excluded.comments,daily_channel_stats.comments),
                    shares=COALESCE(excluded.shares,daily_channel_stats.shares),
                    source=excluded.source,
                    updated_at=excluded.updated_at,
                    sort_order=excluded.sort_order""",
                (row["date"], row["date_label"], row.get("video_views"), row.get("profile_views"),
                 row.get("likes"), row.get("comments"), row.get("shares"), source, now, row["sort_order"]))
    return len(rows)


st.set_page_config(page_title="PEAN AI · TikTok Analytics", page_icon="🌱", layout="wide")
init_db()
st.title("🌱 PEAN AI")
st.caption("Trợ lý phân tích kênh TikTok @peannhatchu · Mục tiêu dài hạn: 500.000 followers")
st.info("Dữ liệu thật được lấy từ nguồn đã ghi rõ. Ô trống nghĩa là chưa có dữ liệu; ứng dụng không tự tạo số liệu và không đăng, sửa hay xóa nội dung TikTok.")

tab_overview, tab_public, tab_studio, tab_report = st.tabs(["Tổng quan", "Video công khai", "TikTok Studio", "Báo cáo"])

st.link_button("Mở hồ sơ TikTok @peannhatchu", "https://www.tiktok.com/@peannhatchu")

with tab_public:
    st.subheader("Thu thập thông tin video công khai")
    st.write("Nhập URL video công khai để gọi endpoint oEmbed chính thức. oEmbed không phải Analytics và không cung cấp danh sách video của hồ sơ. Caption và ngày đăng chỉ xuất hiện nếu nguồn trả về; PEAN AI không tự điền dữ liệu thiếu.")
    st.caption("Lịch sử mỗi lần gọi oEmbed được lưu riêng; bảng video bên dưới hiển thị bản ghi mới nhất.")
    url = st.text_input("URL video TikTok", placeholder="https://www.tiktok.com/@peannhatchu/video/...")
    if st.button("Lấy thông tin công khai", type="primary"):
        if not url.startswith("https://www.tiktok.com/") or "/video/" not in url:
            st.error("Hãy nhập URL video TikTok công khai hợp lệ.")
        else:
            try:
                result = fetch_oembed(url)
                save_public(url, result)
                st.success("Đã lưu dữ liệu oEmbed. Chỉ các trường TikTok thực sự trả về mới được ghi nhận.")
                st.json({k: result.get(k) for k in ("title", "author_name", "author_url", "thumbnail_url", "embed_product_id")})
            except Exception as exc:
                st.error(f"Không lấy được dữ liệu: {exc}. Chưa lưu bản ghi mới.")
    videos = read_videos()
    if videos:
        st.dataframe([{"Tiêu đề": v["title"] or "Chưa có dữ liệu", "Tác giả": v["author_name"] or "Chưa có dữ liệu", "URL": v["url"], "Nguồn": v["source"], "Cập nhật": v["last_seen_at"]} for v in videos], use_container_width=True, hide_index=True)
    else:
        st.caption("Chưa có video nào được thêm.")

with tab_studio:
    st.subheader("Nhập báo cáo TikTok Studio")
    st.write("Sau khi tự đăng nhập TikTok Studio và xuất báo cáo CSV, tải tệp lên tại đây. Không cung cấp thông tin đăng nhập cho PEAN AI.")
    st.markdown("Hỗ trợ `Content.csv` (`Video link`, `Post time`, `Total views`, `Total likes`, `Total comments`, `Total shares`, `Video title`) và CSV cũ (`video_url`, `collected_at`, `views`, `likes`, `comments`, `shares`, `followers`). Tên cột không phân biệt hoa thường. Cột `Time` của Content.csv bị bỏ qua; chỉ `Post time` được dùng làm ngày video. Follower không bắt buộc; dữ liệu chỉ số bị trống được lưu là NULL.")
    uploaded = st.file_uploader("Chọn CSV đã xuất từ TikTok Studio", type=["csv"])
    if uploaded is not None:
        valid_rows, import_errors, import_source = parse_studio_csv(uploaded.getvalue())
        if valid_rows:
            st.caption(f"Định dạng nhận diện: {import_source}. Dòng hợp lệ: {len(valid_rows)}; dòng lỗi: {len(import_errors)}.")
            st.dataframe(valid_rows[:20], use_container_width=True, hide_index=True)
        if import_errors:
            st.error("Có lỗi cần xử lý:")
            for error in import_errors:
                st.write(f"- {error}")
        if valid_rows and st.button(f"Lưu {len(valid_rows)} video hợp lệ vào SQLite"):
            saved = save_studio_rows(valid_rows, import_source)
            st.success(f"Đã nhập thành công {saved} video. Dữ liệu cũ được giữ nguyên; mỗi lần nhập tạo snapshot mới.")
            if import_errors:
                st.warning(f"Bỏ qua {len(import_errors)} dòng lỗi; các dòng hợp lệ đã được lưu.")
    else:
        st.caption("Chưa nhập dữ liệu TikTok Studio. Các chỉ số hiện được đánh dấu là chưa có dữ liệu.")

    st.divider()
    st.subheader("Nhập Overview.csv · số liệu toàn kênh theo ngày")
    st.caption("Dữ liệu này được lưu riêng trong daily_channel_stats, không nhập vào snapshots của từng video. Ngày xuất hiện trong file không có năm sẽ được giữ nguyên dưới dạng tháng-ngày, không tự suy ra năm.")
    overview_file = st.file_uploader("Chọn Overview.csv", type=["csv"], key="overview_csv_upload")
    if overview_file is not None:
        daily_rows, daily_errors = parse_overview_csv(overview_file.getvalue())
        st.caption(f"Ngày hợp lệ: {len(daily_rows)}; dòng lỗi: {len(daily_errors)}.")
        if daily_rows:
            st.dataframe(daily_rows[:20], use_container_width=True, hide_index=True)
        for error in daily_errors:
            st.error(error)
        if daily_rows and st.button(f"Lưu/cập nhật {len(daily_rows)} ngày", key="save_overview_csv"):
            saved_days = save_overview_rows(daily_rows)
            st.success(f"Đã nhập/cập nhật {saved_days} ngày. Ngày đã có sẽ được cập nhật, không tạo hàng trùng; ngày khác trong SQLite được giữ nguyên.")

videos = read_videos()
snapshots = read_snapshots()
with tab_overview:
    st.subheader("Tình hình kênh")
    latest_followers = next((s["followers"] for s in reversed(snapshots) if s["followers"] is not None), None)
    m1, m2, m3 = st.columns(3)
    m1.metric("Follower hiện ghi nhận", f"{latest_followers:,}" if latest_followers is not None else "Chưa có dữ liệu", help="Chỉ hiển thị khi có snapshot từ TikTok Studio.")
    m2.metric("Mục tiêu", "500.000")
    m3.metric("Video đã ghi nhận", str(len(videos)))
    if latest_followers is not None:
        st.progress(min(latest_followers / 500000, 1.0), text=f"{latest_followers:,} / 500.000 follower")
    else:
        st.warning("Chưa có dữ liệu follower từ TikTok Studio; tiến độ mục tiêu chưa thể tính.")
    st.subheader("Video và dữ liệu hiệu suất")
    if snapshots:
        st.dataframe([dict(s) for s in snapshots], use_container_width=True, hide_index=True)
    else:
        st.caption("Chưa có snapshot hiệu suất. Dữ liệu oEmbed không được xem là số liệu hiệu suất.")
    st.subheader("Xu hướng tổng kênh theo ngày · TikTok Studio Overview.csv")
    daily_stats = read_daily_channel_stats()
    if daily_stats:
        latest_daily_update = max(daily_stats, key=lambda row: row["updated_at"])
        st.caption(f"Nguồn: {latest_daily_update['source']} · Cập nhật gần nhất: {latest_daily_update['updated_at']}. Dữ liệu tổng kênh tách riêng khỏi hiệu suất từng video.")
        chart_rows = [{"Ngày": row["date_label"], "Lượt xem video": row["video_views"],
                       "Lượt thích": row["likes"], "Bình luận": row["comments"],
                       "Chia sẻ": row["shares"], "Lượt xem hồ sơ": row["profile_views"]}
                      for row in daily_stats]
        metrics = ["Lượt xem video", "Lượt thích", "Bình luận", "Chia sẻ", "Lượt xem hồ sơ"]
        date_order = [row["Ngày"] for row in chart_rows]
        for start in range(0, len(metrics), 2):
            cols = st.columns(2)
            for col, metric in zip(cols, metrics[start:start + 2]):
                col.markdown(f"**{metric}**")
                metric_frame = pd.DataFrame(chart_rows)[["Ngày", metric]]
                chart = alt.Chart(metric_frame).mark_line().encode(
                    x=alt.X("Ngày:N", sort=date_order, title="Ngày (năm không có trong file)"),
                    y=alt.Y(f"{metric}:Q", title=metric),
                    tooltip=["Ngày", alt.Tooltip(f"{metric}:Q", format=",")],
                )
                col.altair_chart(chart, use_container_width=True)
    else:
        st.caption("Chưa có dữ liệu tổng kênh. Hãy nhập Overview.csv trong tab TikTok Studio.")

with tab_report:
    st.subheader("Báo cáo phân tích")
    st.write(f"**Video trong cơ sở dữ liệu:** {len(videos)}  \n**Snapshot TikTok Studio:** {len(snapshots)}  \n**Follower mới nhất:** {f'{latest_followers:,}' if latest_followers is not None else 'Chưa có dữ liệu'}  \n**Tăng trưởng follower:** Chưa tính được nếu chưa có ít nhất hai snapshot follower theo thời gian.")
    follow = [s for s in snapshots if s["followers"] is not None]
    if len(follow) >= 2:
        delta = follow[-1]["followers"] - follow[0]["followers"]
        st.write(f"**Thay đổi trong khoảng dữ liệu đã nhập:** {delta:+,} follower (từ {follow[0]['collected_at']} đến {follow[-1]['collected_at']}).")
    elif follow:
        st.write("Có một snapshot follower; cần thêm snapshot ở thời điểm khác để tính tăng trưởng.")
    st.subheader("So sánh hiệu suất video")
    latest_by_video = {}
    for snapshot in snapshots:
        latest_by_video[snapshot["video_url"]] = snapshot
    comparable = [s for s in latest_by_video.values() if s["views"] is not None]
    if len(comparable) >= 2:
        median_views = median(s["views"] for s in comparable)
        view_rows = []
        for snapshot in comparable:
            video = next((v for v in videos if v["url"] == snapshot["video_url"]), None)
            label = "Trên mức giữa" if snapshot["views"] > median_views else "Dưới mức giữa" if snapshot["views"] < median_views else "Quanh mức giữa"
            engagement = None
            if snapshot["views"] > 0 and all(snapshot[k] is not None for k in ("likes", "comments", "shares")):
                engagement = (snapshot["likes"] + snapshot["comments"] + snapshot["shares"]) / snapshot["views"]
            view_rows.append({"Video": (video["title"] if video and video["title"] else "Chưa có tiêu đề"), "URL": snapshot["video_url"], "Lượt xem": snapshot["views"], "Snapshot": snapshot["collected_at"], "Tương tác / lượt xem": f"{engagement:.1%}" if engagement is not None else "Chưa đủ dữ liệu", "So với trung vị mẫu": label})
        st.dataframe(view_rows, use_container_width=True, hide_index=True)
        st.caption(f"Đây là so sánh tương đối giữa {len(comparable)} video có lượt xem; trung vị mẫu là {median_views:,}. Video lấy snapshot ở thời điểm khác nhau có thể chưa so sánh công bằng. Nhãn không phải kết luận chất lượng tuyệt đối.")
    else:
        st.caption("Cần snapshot TikTok Studio của ít nhất hai video có lượt xem để đánh dấu video trên/dưới mức giữa. Chưa đủ dữ liệu để đánh giá mạnh/yếu.")
    st.caption("Báo cáo chỉ tổng hợp dữ liệu đã nhập/lấy được. Không suy diễn trường thiếu thành 0.")
