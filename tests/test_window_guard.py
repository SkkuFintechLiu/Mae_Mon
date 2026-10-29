"""Tests for window guards: incomplete replies that never touch the row cap.

The real defect these cover: Tencent answered a 2022-2025 request with 640 bars starting
2023-05-17. A cap-only check that looks at "did we get 640 rows" sees nothing wrong with
that when the reply is shorter, and the row count alone never reveals a missing start.
"""
from __future__ import annotations

import unittest
from datetime import date, timedelta

from marketlab.window_guard import (EmptyWindow, TruncatedWindow, UnresolvedEmptyWindow,
                                    cross_check_segments, require_rows, require_window_covered,
                                    require_within_cap, session_difference)


def bars(first: str, sessions: int) -> list[dict]:
    """Bars on consecutive weekdays from first; the engine treats each row as a session."""
    out, day = [], date.fromisoformat(first)
    while len(out) < sessions:
        if day.weekday() < 5:
            out.append({"date": day.isoformat()})
        day += timedelta(days=1)
    return out


class EmptyWindowTests(unittest.TestCase):
    def test_empty_before_listing_is_explained(self):
        with self.assertRaises(EmptyWindow) as caught:
            require_rows([], window=("2010-01-01", "2010-12-31"), provider="Tencent",
                         listing_date="2012-05-28")
        self.assertIn("before the 2012-05-28 listing", str(caught.exception))

    def test_empty_after_listing_is_unresolved_not_explained_away(self):
        with self.assertRaises(UnresolvedEmptyWindow) as caught:
            require_rows([], window=("2020-01-01", "2020-12-31"), provider="Tencent",
                         listing_date="2012-05-28")
        self.assertIn("suspension", str(caught.exception))

    def test_unresolved_empty_is_not_reported_as_a_plain_empty_window(self):
        self.assertFalse(issubclass(UnresolvedEmptyWindow, EmptyWindow))


class CoverageTests(unittest.TestCase):
    def test_reply_that_stops_early_is_truncated_even_below_any_cap(self):
        rows = bars("2022-01-03", 40)
        with self.assertRaises(TruncatedWindow) as caught:
            require_window_covered(rows, window=("2022-01-01", "2022-12-31"), provider="Tencent")
        self.assertIn("stopped at", str(caught.exception))

    def test_reply_that_starts_late_is_truncated(self):
        rows = bars("2023-05-17", 30)
        with self.assertRaises(TruncatedWindow) as caught:
            require_window_covered(rows, window=("2022-01-01", rows[-1]["date"]), provider="Tencent")
        self.assertIn("began at 2023-05-17", str(caught.exception))

    def test_requested_start_before_listing_is_not_truncation(self):
        rows = bars("2012-05-28", 60)
        require_window_covered(rows, window=("2010-01-01", "2012-07-31"), provider="Tencent",
                               listing_date="2012-05-28")

    def test_complete_window_passes(self):
        rows = bars("2022-01-03", 60)
        require_window_covered(rows, window=(rows[0]["date"], rows[-1]["date"]), provider="Tencent")

    def test_cap_check_still_applies_when_reply_is_full(self):
        require_within_cap(639, cap=640, window=("2020-01-01", "2020-12-31"), provider="Tencent")
        with self.assertRaises(TruncatedWindow):
            require_within_cap(640, cap=640, window=("2020-01-01", "2020-12-31"), provider="Tencent")


class SegmentCrossCheckTests(unittest.TestCase):
    def test_whole_reply_missing_sessions_the_segments_have(self):
        segments = [bars("2022-01-03", 60)]
        whole = segments[0][-20:]
        result = cross_check_segments(whole, segments, window=("2022-01-01", "2023-06-30"),
                                      provider="Tencent")
        self.assertFalse(result["agree"])
        self.assertIn("2022-01-03", result["only_in_segments"])
        self.assertEqual(result["only_in_whole"], [])

    def test_agreeing_requests_report_agreement(self):
        rows = bars("2022-01-03", 60)
        result = cross_check_segments(rows, [rows[:30], rows[30:]], window=("2022-01-01", "2022-03-31"),
                                      provider="Tencent")
        self.assertTrue(result["agree"])

    def test_duplicate_sessions_are_refused(self):
        rows = bars("2022-01-03", 3)
        with self.assertRaises(ValueError) as caught:
            cross_check_segments(rows + rows, [rows], window=("2022-01-03", "2022-01-31"),
                                 provider="Tencent")
        self.assertIn("more than once in one request", str(caught.exception))

    def test_duplicate_sessions_inside_a_segment_are_refused(self):
        rows = bars("2022-01-03", 2)
        with self.assertRaises(ValueError) as caught:
            cross_check_segments(rows, [rows, rows + rows[:1]],
                                 window=("2022-01-03", "2022-01-31"), provider="Tencent")
        self.assertIn("within a segment", str(caught.exception))


class SessionDifferenceTests(unittest.TestCase):
    def test_weekday_fallback_reports_missing_without_claiming_a_holiday_vs_gap_verdict(self):
        rows = bars("2022-01-03", 5)
        result = session_difference(rows, window=("2022-01-03", rows[-1]["date"]))
        self.assertEqual(result["expected_source"], "weekdays")
        self.assertEqual(result["missing_count"], 0)

    def test_exchange_calendar_is_used_when_supplied(self):
        rows = [{"date": "2022-01-04"}, {"date": "2022-01-05"}]
        calendar = ["2022-01-04", "2022-01-05", "2022-01-06"]
        result = session_difference(rows, window=("2022-01-04", "2022-01-06"), calendar=calendar)
        self.assertEqual(result["expected_source"], "exchange_calendar")
        self.assertEqual(result["missing_sessions"], ["2022-01-06"])

    def test_gap_becomes_visible_once_a_calendar_exists(self):
        rows = [{"date": "2022-01-04"}, {"date": "2022-01-06"}]
        calendar = ["2022-01-04", "2022-01-05", "2022-01-06"]
        result = session_difference(rows, window=("2022-01-04", "2022-01-06"), calendar=calendar)
        self.assertEqual(result["missing_sessions"], ["2022-01-05"])


if __name__ == "__main__":
    unittest.main()
