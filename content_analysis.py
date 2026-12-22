"""Evidence-based video performance analysis for PEAN AI."""

from __future__ import annotations

from statistics import median

METRICS = ("views", "likes", "comments", "shares")
METRIC_LABELS = {
    "views": "Lượt xem",
    "likes": "Lượt thích",
    "comments": "Bình luận",
    "shares": "Chia sẻ",
}


def analyze_content(videos, snapshots, limit: int = 15) -> dict:
    """Rank each video's newest imported snapshot; missing metrics remain missing."""
    video_by_url = {video["url"]: video for video in videos}
    newest_by_url = {}
    for snapshot in snapshots:
        url = snapshot["video_url"]
        if url not in newest_by_url or snapshot["id"] > newest_by_url[url]["id"]:
            newest_by_url[url] = snapshot

    records = []
    for url, snapshot in newest_by_url.items():
        video = video_by_url.get(url)
        row = {
            "url": url,
            "title": (video["title"] if video and video["title"] else "Chưa có tiêu đề"),
            "collected_at": snapshot["collected_at"],
            "source": snapshot["source"],
            **{metric: snapshot[metric] for metric in METRICS},
        }
        views = row["views"]
        if views is not None and views > 0 and all(row[key] is not None for key in ("likes", "comments", "shares")):
            row["engagement_rate"] = (row["likes"] + row["comments"] + row["shares"]) / views
        else:
            row["engagement_rate"] = None
        records.append(row)

    medians = {
        metric: median(row[metric] for row in records if row[metric] is not None)
        for metric in METRICS
        if any(row[metric] is not None for row in records)
    }
    for metric in METRICS:
        values = [row[metric] for row in records if row[metric] is not None]
        for row in records:
            value = row[metric]
            row[f"rank_{metric}"] = 1 + sum(other > value for other in values) if value is not None else None
    er_values = [row["engagement_rate"] for row in records if row["engagement_rate"] is not None]
    er_median = median(er_values) if er_values else None

    if len([row for row in records if row["views"] is not None]) < 2:
        for row in records:
            row["performance"] = "Chưa đủ dữ liệu"
    else:
        views_median = medians["views"]
        for row in records:
            value = row["views"]
            row["performance"] = (
                "Chưa đủ dữ liệu" if value is None else
                "Tốt" if value > views_median else
                "Thấp" if value < views_median else
                "Trung bình"
            )

    comparable = [row for row in records if row["views"] is not None and row["engagement_rate"] is not None]
    high_reach_low_engagement = []
    if len([row for row in records if row["views"] is not None]) >= 2 and len(er_values) >= 2:
        high_reach_low_engagement = [
            row for row in comparable
            if row["views"] > medians["views"] and row["engagement_rate"] < er_median
        ]

    ranked = {
        metric: sorted((row for row in records if row[metric] is not None),
                       key=lambda row: (-row[metric], row["url"]))[:limit]
        for metric in METRICS
    }
    comparison = ranked["views"]

    recommendations = []
    if not records:
        recommendations.append("Chưa có snapshot hiệu suất video trong SQLite; chưa thể xếp hạng hoặc đề xuất hướng nội dung dựa trên dữ liệu.")
    else:
        if comparison:
            top = comparison[0]
            recommendations.append(
                f"Xem lại video đang đứng đầu lượt xem ({top['title']}, {top['views']:,} lượt xem) để cân nhắc một video tiếp nối/biến thể. Số liệu cho thấy mức tiếp cận, chưa xác định nguyên nhân thành công."
            )
        if high_reach_low_engagement:
            titles = ", ".join(row["title"] for row in high_reach_low_engagement[:3])
            recommendations.append(
                f"Rà soát cách mở đầu và lời kêu gọi tương tác của video có lượt xem trên trung vị nhưng tỷ lệ tương tác dưới trung vị: {titles}. Đây là điểm cần xem xét, không phải kết luận về nguyên nhân."
            )
        elif len(er_values) < 2:
            recommendations.append("Chưa đủ video có lượt xem, lượt thích, bình luận và chia sẻ để so sánh tỷ lệ tương tác; cần snapshot đầy đủ hơn trước khi đề xuất tối ưu tương tác.")
        if not recommendations:
            recommendations.append("Chưa có tín hiệu vượt trung vị đủ rõ để đề xuất thay đổi cụ thể; tiếp tục thu thập snapshot đồng nhất để so sánh.")

    return {
        "records": records,
        "medians": medians,
        "engagement_median": er_median,
        "ranked": ranked,
        "comparison": comparison,
        "high_reach_low_engagement": high_reach_low_engagement,
        "recommendations": recommendations,
        "video_count": len(records),
        "engagement_count": len(er_values),
    }
