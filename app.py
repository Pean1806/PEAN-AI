from __future__ import annotations

import json
import csv
import io
import os
import re
import sqlite3
import pandas as pd
import altair as alt
from content_analysis import METRIC_LABELS, analyze_content
from video_content import analyze_video_content, extract_video_frames, synthesize_content_strategy, transcribe_video_audio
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


def read_database_diagnostics() -> dict:
    """Count database rows through a read-only connection; never initialize/write here."""
    resolved_path = DB_PATH.resolve()
    result = {"path": str(resolved_path), "videos": 0, "snapshots": 0, "daily_days": 0, "missing_tables": []}
    if not resolved_path.is_file():
        result["error"] = "Database file không tồn tại."
        return result
    uri = f"file:{quote(str(resolved_path))}?mode=ro"
    db = sqlite3.connect(uri, uri=True)
    try:
        table_names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, key in (("videos", "videos"), ("snapshots", "snapshots"), ("daily_channel_stats", "daily_days")):
            if table not in table_names:
                result["missing_tables"].append(table)
                continue
            result[key] = db.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    finally:
        db.close()
    return result


def detect_runtime_environment() -> str:
    """Infer the hosting environment from the URL used to open this app."""
    try:
        host = (urlparse(st.context.url).hostname or "").casefold()
    except Exception:
        host = ""
    if host == "streamlit.app" or host.endswith(".streamlit.app") or host.endswith(".streamlit.io"):
        return "Streamlit Cloud"
    if host in {"localhost", "127.0.0.1", "::1"}:
        return "Local"
    return "Không xác định" if host else "Không xác định (không đọc được URL phiên)"


def get_openai_api_key() -> tuple[str, str]:
    """Read the key from Streamlit secrets first, then the process environment."""
    try:
        secret_key = st.secrets["OPENAI_API_KEY"]
    except Exception:
        secret_key = ""
    if isinstance(secret_key, str) and secret_key.strip():
        return secret_key.strip(), "st.secrets"
    environment_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if environment_key:
        return environment_key, "environment"
    return "", "missing"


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

tab_overview, tab_public, tab_studio, tab_analysis, tab_report = st.tabs(["Tổng quan", "Video công khai", "TikTok Studio", "Phân tích nội dung", "Báo cáo"])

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
content_analysis = analyze_content(videos=videos, snapshots=snapshots, limit=15)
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
    st.subheader("Chẩn đoán database")
    diagnostics = read_database_diagnostics()
    st.write(f"**Môi trường đang chạy:** {detect_runtime_environment()}")
    st.code(diagnostics["path"], language=None)
    d1, d2, d3 = st.columns(3)
    d1.metric("Dòng videos", f"{diagnostics['videos']:,}")
    d2.metric("Dòng snapshots", f"{diagnostics['snapshots']:,}")
    d3.metric("Ngày daily_channel_stats", f"{diagnostics['daily_days']:,}")
    if diagnostics.get("error"):
        st.warning(diagnostics["error"])
    if diagnostics["missing_tables"]:
        st.caption("Bảng chưa tồn tại: " + ", ".join(diagnostics["missing_tables"]))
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

with tab_analysis:
    st.subheader("Phân tích nội dung")
    st.caption("Phân tích snapshot mới nhất đã nhập cho mỗi video. Xếp loại dựa trên trung vị lượt xem của chính các video có dữ liệu; tỷ lệ tương tác chỉ tính khi có views, likes, comments và shares.")
    if not content_analysis["records"]:
        st.warning("Chưa có snapshot video trong SQLite. Hãy nhập Content.csv để tạo bảng xếp hạng và phân tích. Overview.csv là dữ liệu tổng kênh, không thay thế số liệu từng video.")
    else:
        st.write(f"**Video có snapshot:** {content_analysis['video_count']} · **Video đủ dữ liệu tính tỷ lệ tương tác:** {content_analysis['engagement_count']}")
        median_cols = st.columns(4)
        for col, metric in zip(median_cols, ("views", "likes", "comments", "shares")):
            value = content_analysis["medians"].get(metric)
            col.metric(f"Trung vị · {METRIC_LABELS[metric].lower()}", f"{value:,.1f}" if value is not None else "Chưa có dữ liệu")
        if content_analysis["engagement_median"] is not None:
            st.caption(f"Trung vị tỷ lệ tương tác của {content_analysis['engagement_count']} video đủ dữ liệu: {content_analysis['engagement_median']:.2%}.")

        st.markdown("#### So sánh hiệu suất 15 video")
        st.caption(f"Hiển thị {len(content_analysis['comparison'])} video có lượt xem, tối đa 15. Hạng của từng chỉ số được tính riêng trên video có chỉ số đó.")
        comparison_rows = [{
            "Video": row["title"], "URL": row["url"], "Post time / snapshot": row["collected_at"],
            "Nguồn": row["source"], "Lượt xem": row["views"], "Hạng xem": row["rank_views"],
            "Lượt thích": row["likes"], "Hạng thích": row["rank_likes"],
            "Bình luận": row["comments"], "Hạng bình luận": row["rank_comments"],
            "Chia sẻ": row["shares"], "Hạng chia sẻ": row["rank_shares"],
            "Tương tác / lượt xem": f"{row['engagement_rate']:.2%}" if row["engagement_rate"] is not None else "Chưa đủ dữ liệu",
            "Hiệu suất theo trung vị lượt xem": row["performance"],
        } for row in content_analysis["comparison"]]
        if comparison_rows:
            st.dataframe(comparison_rows, use_container_width=True, hide_index=True)
        else:
            st.info("Chưa có lượt xem hợp lệ để tạo bảng top 15; các chỉ số khác vẫn có thể xếp hạng bên dưới.")

        st.markdown("#### Xếp hạng theo từng chỉ số")
        rank_cols = st.columns(2)
        for index, metric in enumerate(("views", "likes", "comments", "shares")):
            with rank_cols[index % 2]:
                st.markdown(f"**{METRIC_LABELS[metric]}**")
                ranked_rows = content_analysis["ranked"][metric]
                if ranked_rows:
                    st.dataframe([{"Hạng": row[f"rank_{metric}"], "Video": row["title"], "URL": row["url"],
                                   METRIC_LABELS[metric]: row[metric], "Ngày": row["collected_at"]}
                                  for row in ranked_rows], use_container_width=True, hide_index=True)
                else:
                    st.caption("Chưa có dữ liệu.")

        st.markdown("#### Nhiều lượt xem nhưng tương tác thấp")
        st.caption("Định nghĩa: lượt xem cao hơn trung vị lượt xem và tỷ lệ tương tác thấp hơn trung vị tỷ lệ tương tác; chỉ áp dụng khi có ít nhất hai giá trị so sánh.")
        if content_analysis["high_reach_low_engagement"]:
            st.dataframe([{"Video": row["title"], "URL": row["url"], "Lượt xem": row["views"],
                           "Tương tác / lượt xem": f"{row['engagement_rate']:.2%}", "Ngày": row["collected_at"]}
                          for row in content_analysis["high_reach_low_engagement"]], use_container_width=True, hide_index=True)
        elif content_analysis["engagement_count"] < 2 or len(content_analysis["ranked"]["views"]) < 2:
            st.info("Chưa đủ dữ liệu để so sánh lượt xem và tỷ lệ tương tác theo trung vị.")
        else:
            st.caption("Không có video nào thỏa đồng thời hai điều kiện theo các snapshot hiện có.")

        st.markdown("#### Nhận xét và gợi ý bước tiếp theo")
        for recommendation in content_analysis["recommendations"]:
            st.write(f"- {recommendation}")

    st.divider()
    st.markdown("### Phân tích sâu nội dung video")
    st.caption("MP4 và transcript chỉ được gửi đến OpenAI khi có API key, bạn xác nhận đồng ý và bấm nút phân tích. Kết quả chỉ giữ trong phiên Streamlit, không ghi SQLite.")
    saved_video_urls = [video["url"] for video in videos]
    title_by_url = {video["url"]: (video["title"] or "Chưa có tiêu đề") for video in videos}
    selected_video_url = st.selectbox(
        "Chọn video đã nhập vào SQLite (tùy chọn)",
        [""] + saved_video_urls,
        format_func=lambda value: "Chọn video..." if not value else f"{title_by_url.get(value, 'Video')} · {value}",
        key="deep_analysis_saved_video",
    )
    manual_video_url = st.text_input("Hoặc nhập URL TikTok/video", placeholder="https://www.tiktok.com/@.../video/...")
    video_url = manual_video_url.strip() or selected_video_url
    uploaded_mp4 = st.file_uploader("Tải video MP4 (tùy chọn)", type=["mp4"], key="deep_analysis_mp4")
    transcript_input = st.text_area("Transcript/lời thoại (có thể nhập thay MP4)", height=140, key="deep_analysis_transcript")
    video_title_input = st.text_input("Tên video để hiển thị", value=title_by_url.get(video_url, ""), key="deep_analysis_title")
    openai_key, api_key_source = get_openai_api_key()
    if not openai_key:
        st.info("Chưa cấu hình OPENAI_API_KEY. Streamlit Cloud: thêm key trong App settings → Secrets. Chạy local: đặt biến môi trường OPENAI_API_KEY hoặc dùng .streamlit/secrets.toml (file này bị Git ignore).")
        with st.expander("Xem mẫu cấu hình an toàn"):
            st.write("Trong Secrets, tạo mục OPENAI_API_KEY và đặt giá trị key tại đó. Không dán key vào app.py, README hoặc commit Git.")
    else:
        st.caption(f"API key đã được nạp từ {api_key_source}; giá trị không hiển thị.")
    consent_external = st.checkbox("Tôi đồng ý gửi transcript và/hoặc khung hình MP4 tới OpenAI API; API có thể tính phí.", key="deep_analysis_api_consent")
    if video_url and not uploaded_mp4 and not transcript_input.strip():
        st.info("Chỉ có URL thì PEAN AI chưa xem được nội dung. Hãy tải MP4 hoặc nhập transcript; URL sẽ chỉ dùng làm liên kết tham chiếu.")
    if st.button("Phân tích video", key="run_deep_video_analysis"):
        if video_url and not valid_tiktok_video_url(video_url):
            st.error("URL video cần có dạng https://www.tiktok.com/@.../video/123...")
        elif not uploaded_mp4 and not transcript_input.strip():
            st.warning("Chưa có nội dung để phân tích. URL một mình không được xem là video.")
        elif not openai_key.strip():
            st.warning("Cấu hình OPENAI_API_KEY trong st.secrets hoặc biến môi trường để chạy phân tích. App không gửi request khi thiếu key.")
        elif not consent_external:
            st.warning("Cần xác nhận trước khi gửi nội dung đến OpenAI API.")
        else:
            mp4_bytes = uploaded_mp4.getvalue() if uploaded_mp4 else b""
            frames = []
            transcript = transcript_input.strip()
            transcript_source = "Transcript do người dùng nhập" if transcript else "Chưa có transcript"
            try:
                with st.spinner("Đang phân tích nội dung..."):
                    if mp4_bytes:
                        try:
                            frames = extract_video_frames(mp4_bytes)
                        except Exception as frame_error:
                            if not transcript:
                                raise
                            st.warning(f"Không đọc được khung hình MP4; tiếp tục phân tích transcript: {frame_error}")
                        if not transcript:
                            try:
                                transcript = transcribe_video_audio(mp4_bytes, openai_key.strip())
                                transcript_source = "Phiên âm tự động từ MP4 qua OpenAI gpt-transcribe"
                            except Exception as transcription_error:
                                if not frames:
                                    raise
                                st.warning(f"Không phiên âm được âm thanh; tiếp tục phân tích khung hình, lời thoại sẽ ghi thiếu: {transcription_error}")
                    result = analyze_video_content(openai_key.strip(), transcript, frames)
                metrics_record = next((row for row in content_analysis["records"] if row["url"] == video_url), None)
                title = video_title_input.strip() or title_by_url.get(video_url, "") or (uploaded_mp4.name if uploaded_mp4 else "Video chưa đặt tên")
                analysis_key = video_url or f"file:{uploaded_mp4.name if uploaded_mp4 else title}"
                st.session_state.setdefault("pean_deep_video_results", {})[analysis_key] = {
                    "url": video_url,
                    "title": title,
                    "analysis": result,
                    "metrics": ({key: metrics_record.get(key) for key in ("views", "likes", "comments", "shares", "engagement_rate", "collected_at", "source")} if metrics_record else None),
                    "transcript_source": transcript_source,
                    "visual_frames": len(frames),
                    "analyzed_at": datetime.now(timezone.utc).isoformat(),
                }
                st.session_state.pop("pean_deep_content_strategy", None)
                st.success("Phân tích xong. Kết quả đang nằm trong phiên hiện tại, không ghi vào SQLite.")
            except Exception as exc:
                st.error(f"Không phân tích được nội dung: {exc}")

    deep_results = st.session_state.get("pean_deep_video_results", {})
    if deep_results:
        st.markdown(f"#### Video đã phân tích trong phiên này: {len(deep_results)}")
        for item in deep_results.values():
            with st.expander(f"{item['title']} · {item['url'] or 'không có URL'}"):
                analysis = item["analysis"]
                st.caption(f"Nguồn lời thoại: {item['transcript_source']} · Khung hình gửi: {item['visual_frames']} · Thời điểm: {item['analyzed_at']}")
                metrics = item["metrics"]
                if metrics:
                    st.write("**Số liệu SQLite:** " + " · ".join(f"{METRIC_LABELS[key]}: {metrics[key]:,}" if metrics.get(key) is not None else f"{METRIC_LABELS[key]}: Chưa có dữ liệu" for key in ("views", "likes", "comments", "shares")))
                    if metrics.get("engagement_rate") is not None:
                        st.write(f"**Tương tác / lượt xem:** {metrics['engagement_rate']:.2%} · **Nguồn:** {metrics['source']} · **Snapshot:** {metrics['collected_at']}")
                else:
                    st.caption("Không tìm thấy URL khớp với snapshot video trong SQLite; chưa có số liệu hiệu suất để ghép.")
                hook = analysis.get("hook_3_seconds", {})
                st.markdown("**Hook 3 giây đầu**")
                st.write(f"Lời thoại: {hook.get('spoken', 'Chưa đủ dữ liệu')} · Hình ảnh: {hook.get('visual', 'Chưa đủ dữ liệu')}")
                st.caption(f"Bằng chứng: {hook.get('evidence', 'Chưa có')} · Độ tin cậy: {hook.get('confidence', 'Chưa đủ dữ liệu')}")
                for key, label in (("topic", "Chủ đề"), ("message", "Thông điệp"), ("emotion", "Cảm xúc"), ("cta", "CTA")):
                    st.markdown(f"**{label}**")
                    st.json(analysis.get(key, {"status": "Chưa đủ dữ liệu"}))
                st.markdown("**Cấu trúc kể chuyện**")
                st.json(analysis.get("story_structure", []))
                limitations = analysis.get("limitations", [])
                if limitations:
                    st.markdown("**Giới hạn**")
                    for limitation in limitations:
                        st.write(f"- {limitation}")

        if len(deep_results) >= 2:
            if st.button("Tìm điểm chung và tạo 5 ý tưởng dựa trên video đã phân tích", key="synthesize_deep_content"):
                if not openai_key.strip():
                    st.warning("Nhập OpenAI API key để tổng hợp.")
                elif not consent_external:
                    st.warning("Cần xác nhận trước khi gửi kết quả phân tích để tổng hợp.")
                else:
                    with st.spinner("Đang tổng hợp điểm chung và ý tưởng..."):
                        try:
                            strategy = synthesize_content_strategy(openai_key.strip(), list(deep_results.values())[:15])
                            st.session_state["pean_deep_content_strategy"] = strategy
                        except Exception as exc:
                            st.error(f"Không tổng hợp được: {exc}")
            strategy = st.session_state.get("pean_deep_content_strategy")
            if strategy:
                st.markdown("#### Điểm chung có bằng chứng")
                for pattern in strategy.get("common_patterns", []):
                    st.write(f"- **{pattern.get('pattern', 'Chưa đủ dữ liệu')}** · {', '.join(pattern.get('video_evidence', []))}")
                st.markdown("#### 5 ý tưởng video tiếp theo")
                for index, idea in enumerate(strategy.get("next_video_ideas", [])[:5], start=1):
                    st.markdown(f"**{index}. {idea.get('idea', 'Ý tưởng chưa có mô tả')}**")
                    st.write(f"Hook: {idea.get('hook', 'Chưa đủ dữ liệu')}")
                    st.write("Dàn ý: " + " → ".join(idea.get("outline", [])))
                    st.caption(f"Bằng chứng: {idea.get('evidence', 'Chưa nêu')} · Giả thuyết cần kiểm tra: {idea.get('test_hypothesis', 'Chưa nêu')}")
                for limitation in strategy.get("limitations", []):
                    st.caption(f"Giới hạn: {limitation}")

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
