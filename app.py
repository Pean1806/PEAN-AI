from __future__ import annotations

import json
import sqlite3
from statistics import median
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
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
    st.markdown("CSV cần các cột `video_url`, `collected_at` và tối thiểu một trong: `views`, `likes`, `comments`, `shares`, `followers`. Ngày có thể ở dạng YYYY-MM-DD. Trường bị thiếu được để trống.")
    uploaded = st.file_uploader("Chọn CSV đã xuất từ TikTok Studio", type=["csv"])
    if uploaded is not None:
        import csv
        import io
        try:
            records = list(csv.DictReader(io.StringIO(uploaded.getvalue().decode("utf-8-sig"))))
            if records and {"video_url", "collected_at"}.issubset(records[0].keys()):
                st.dataframe(records[:20], use_container_width=True, hide_index=True)
                if st.button("Lưu snapshot vào SQLite"):
                    saved = 0
                    with connect() as db:
                        for row in records:
                            video_url = (row.get("video_url") or "").strip()
                            if not video_url:
                                continue
                            db.execute("INSERT OR IGNORE INTO videos(url, source, first_seen_at, last_seen_at) VALUES(?,?,?,?)", (video_url, "TikTok Studio CSV", row.get("collected_at", ""), row.get("collected_at", "")))
                            db.execute("""INSERT INTO snapshots(video_url,collected_at,source,views,likes,comments,shares,followers)
                                VALUES(?,?,?,?,?,?,?,?)""", (video_url, row.get("collected_at", "").strip(), "TikTok Studio CSV", *[int(row[k]) if (row.get(k) or "").strip().isdigit() else None for k in ("views", "likes", "comments", "shares", "followers")]))
                            saved += 1
                    st.success(f"Đã lưu {saved} dòng snapshot. Giá trị không có hoặc không hợp lệ được lưu là NULL.")
            else:
                st.error("Thiếu cột bắt buộc video_url hoặc collected_at.")
        except (UnicodeDecodeError, csv.Error) as exc:
            st.error(f"Không đọc được CSV: {exc}")
    else:
        st.caption("Chưa nhập dữ liệu TikTok Studio. Các chỉ số hiện được đánh dấu là chưa có dữ liệu.")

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
