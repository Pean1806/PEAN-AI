"""Pure TikTok Studio CSV parsing helpers, independent of Streamlit/database I/O."""

from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime
from urllib.parse import urlparse

IMPORT_YEAR = 2026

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

OVERVIEW_COLUMN_ALIASES = {
    "date": "date",
    "video_views": "video views",
    "profile_views": "profile views",
    "likes": "likes",
    "comments": "comments",
    "shares": "shares",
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


def _parse_yearless_date(value: str) -> date:
    text = value.strip()
    for fmt in ("%m-%d", "%B %d", "%b %d"):
        try:
            parsed = datetime.strptime(f"{text} {IMPORT_YEAR}", f"{fmt} %Y")
            return date(IMPORT_YEAR, parsed.month, parsed.day)
        except ValueError:
            pass
    raise ValueError(f"Ngày không hợp lệ cho năm {IMPORT_YEAR}: {text!r}")


def parse_post_time(value: str) -> str:
    text = value.strip()
    if not text:
        raise ValueError("thiếu Post time/collected_at")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed.isoformat(sep=" ")
    except ValueError:
        for fmt in (
            "%Y/%m/%d %H:%M:%S", "%Y/%m/%d", "%d/%m/%Y %H:%M:%S",
            "%d/%m/%Y", "%m/%d/%Y %H:%M:%S", "%m/%d/%Y",
            "%B %d, %Y", "%b %d, %Y",
        ):
            try:
                return datetime.strptime(text, fmt).isoformat(sep=" ")
            except ValueError:
                pass
    # The source may omit year, clock time, and timezone. Attach only the
    # confirmed import year; do not synthesize a clock time or timezone.
    return _parse_yearless_date(text).isoformat()


def parse_nonnegative_integer(value: str, column: str) -> int | None:
    text = value.strip()
    if not text:
        return None
    normalized = text.replace(" ", "")
    if normalized.isdigit():
        return int(normalized)
    if re.fullmatch(r"\d{1,3}(,\d{3})+", normalized):
        return int(normalized.replace(",", ""))
    raise ValueError(f"{column} phải là số nguyên không âm, nhận được {text!r}")


def parse_studio_csv(csv_bytes: bytes) -> tuple[list[dict], list[str], str]:
    """Parse TikTok Studio Content.csv and the original normalized format."""
    try:
        reader = csv.DictReader(io.StringIO(csv_bytes.decode("utf-8-sig")))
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

        valid_rows, errors = [], []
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
                raw_title = row.get(selected["title"]) or "" if "title" in selected else ""
                title = raw_title if raw_title.strip() else None
                valid_rows.append({"video_url": video_url, "collected_at": collected_at, "title": title, **metrics})
            except ValueError as exc:
                errors.append(f"Dòng {line_number}: {exc}")
        source = "TikTok Studio Content.csv" if "video link" in normalized_headers else "CSV chuẩn hóa cũ"
        return valid_rows, errors, source
    except (UnicodeDecodeError, csv.Error) as exc:
        return [], [f"Không đọc được CSV: {exc}"], ""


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
    return _parse_yearless_date(label).isoformat(), label


def parse_overview_csv(csv_bytes: bytes) -> tuple[list[dict], list[str]]:
    try:
        reader = csv.DictReader(io.StringIO(csv_bytes.decode("utf-8-sig")))
        headers = {normalize_column_name(h): h for h in (reader.fieldnames or [])}
        selected = {target: headers.get(normalize_column_name(source_name))
                    for target, source_name in OVERVIEW_COLUMN_ALIASES.items()}
        missing = [target for target in OVERVIEW_COLUMN_ALIASES if selected[target] is None]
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
