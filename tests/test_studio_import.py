import csv
import io
import os
import unittest
from datetime import date, timedelta
from pathlib import Path
from zipfile import ZipFile

from studio_import import parse_overview_csv, parse_overview_date, parse_post_time, parse_studio_csv


class StudioImportDateTests(unittest.TestCase):
    def test_overview_year_boundaries_and_numeric_month_day(self):
        self.assertEqual(parse_overview_date("01-01")[0], "2026-01-01")
        self.assertEqual(parse_overview_date("Dec 31")[0], "2026-12-31")
        self.assertEqual(parse_overview_date("2026-12-31")[0], "2026-12-31")

    def test_post_time_adds_year_without_clock_or_timezone(self):
        self.assertEqual(parse_post_time("Nov 28"), "2026-11-28")
        self.assertEqual(parse_post_time("12-19"), "2026-12-19")
        self.assertNotIn(":", parse_post_time("Nov 28"))
        self.assertNotIn("+", parse_post_time("Nov 28"))

    def test_365_overview_days_are_contiguous_in_original_order_and_metrics_unchanged(self):
        first = date(2026, 1, 1)
        records = []
        expected = []
        for index in range(365):
            day = first + timedelta(days=index)
            metrics = (index, index + 10, index + 20, index + 30, index + 40)
            records.append((day.strftime("%b %d"), *metrics))
            expected.append(metrics)
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(("Date", "Video Views", "Profile Views", "Likes", "Comments", "Shares"))
        writer.writerows(records)

        rows, errors = parse_overview_csv(output.getvalue().encode())

        self.assertEqual(errors, [])
        self.assertEqual(len(rows), 365)
        self.assertEqual(rows[0]["date"], "2026-01-01")
        self.assertEqual(rows[-1]["date"], "2026-12-31")
        self.assertTrue(all(not row["date"].startswith("--") for row in rows))
        self.assertEqual([row["date"] for row in rows], [(first + timedelta(days=i)).isoformat() for i in range(365)])
        self.assertEqual([row["sort_order"] for row in rows], list(range(365)))
        self.assertEqual([(row["video_views"], row["profile_views"], row["likes"], row["comments"], row["shares"]) for row in rows], expected)

    def test_15_content_rows_keep_url_title_and_metrics(self):
        records = []
        for index in range(15):
            records.append(("December 21, 2025", f"video title {index}",
                            f"https://www.tiktok.com/@peannhatchu/video/{1000 + index}",
                            "Nov 28" if index == 0 else "Dec 19", index + 1, index + 2, index + 3, index + 4))
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(("Time", "Video title", "Video link", "Post time", "Total likes", "Total comments", "Total shares", "Total views"))
        writer.writerows(records)

        rows, errors, _ = parse_studio_csv(output.getvalue().encode())

        self.assertEqual(errors, [])
        self.assertEqual(len(rows), 15)
        self.assertEqual(rows[0]["collected_at"], "2026-11-28")
        self.assertEqual(rows[-1]["collected_at"], "2026-12-19")
        self.assertTrue(all(":" not in row["collected_at"] and "+" not in row["collected_at"] for row in rows))
        for row, original in zip(rows, records):
            self.assertEqual(row["video_url"], original[2])
            self.assertEqual(row["title"], original[1])
            self.assertEqual((row["likes"], row["comments"], row["shares"], row["views"]), original[4:8])

    @unittest.skipUnless(os.environ.get("PEAN_AI_TIKTOK_TEST_DATA_DIR"), "set PEAN_AI_TIKTOK_TEST_DATA_DIR to check the supplied ZIP files")
    def test_supplied_archives_preserve_values_and_normalize_dates(self):
        data_dir = Path(os.environ["PEAN_AI_TIKTOK_TEST_DATA_DIR"])
        with ZipFile(data_dir / "Content_peannhatchu.zip") as archive:
            content_bytes = archive.read("Content.csv")
        with ZipFile(data_dir / "Overview_2025-12-21_1797748460_peannhatchu.zip") as archive:
            overview_bytes = archive.read("Overview.csv")

        content_rows, content_errors, _ = parse_studio_csv(content_bytes)
        overview_rows, overview_errors = parse_overview_csv(overview_bytes)
        self.assertEqual(content_errors, [])
        self.assertEqual(overview_errors, [])
        self.assertEqual(len(content_rows), 15)
        self.assertEqual(len(overview_rows), 365)
        overview_dates = [row["date"] for row in overview_rows]
        self.assertEqual((min(overview_dates), max(overview_dates)), ("2026-01-01", "2026-12-31"))
        self.assertEqual(set(overview_dates), {(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(365)})
        self.assertTrue(all(not row["date"].startswith("--") for row in overview_rows))

        def read_original(archive_path, member):
            with ZipFile(archive_path) as archive:
                return list(csv.DictReader(io.TextIOWrapper(archive.open(member), encoding="utf-8-sig", newline="")))

        originals = read_original(data_dir / "Content_peannhatchu.zip", "Content.csv")
        for parsed, original in zip(content_rows, originals):
            self.assertEqual(parsed["video_url"], original["Video link"])
            self.assertEqual(parsed["title"], original["Video title"])
            self.assertEqual(parsed["collected_at"], parse_post_time(original["Post time"]))
            for target, source in (("views", "Total views"), ("likes", "Total likes"), ("comments", "Total comments"), ("shares", "Total shares")):
                self.assertEqual(parsed[target], int(original[source]))

        originals = read_original(data_dir / "Overview_2025-12-21_1797748460_peannhatchu.zip", "Overview.csv")
        for index, (parsed, original) in enumerate(zip(overview_rows, originals)):
            self.assertEqual(parsed["date"], parse_overview_date(original["Date"])[0])
            self.assertEqual(parsed["sort_order"], index)
            for target, source in (("video_views", "Video Views"), ("profile_views", "Profile Views"), ("likes", "Likes"), ("comments", "Comments"), ("shares", "Shares")):
                self.assertEqual(parsed[target], int(original[source]))


if __name__ == "__main__":
    unittest.main()
