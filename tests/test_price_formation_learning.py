"""Synthetic fixtures ONLY: assertions exercise arithmetic/guards, not real market conclusions."""
import csv
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from marketlab import price_formation_learning as learning


class PriceFormationLearningTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.repo = Path(self.temporary.name).resolve()
        self.data = self.repo / "synthetic_data"
        self.consent_path = self.repo / learning.CONSENT
        self.consent_path.parent.mkdir(parents=True)
        self.consent = {"schema_version": 1, "status": "granted", "provider": "baostock",
            "symbols": ["sh.510300", "sh.510500"], "data_start": "2012-01-01", "data_end": "2025-12-31",
            "local_raw_storage": True, "derived_historical_use": True, "redistribution": False,
            "external_model_processing": False, "permitted_purposes": ["local_historical_research", "derived_historical_use"],
            "retention_until": "2099-01-01", "license_or_permission_reference": "SYNTHETIC TEST ONLY; not real rights or market evidence"}
        self.save_consent()
        self.fields = ["date", "symbol", "group", "market", "tradestatus", "open", "high", "low", "close", "volume"]
        self.rows = {}
        self.digests = {}
        for code in learning.SYMBOLS:
            self.rows[code] = [{"date": (date(2019, 1, 1) + timedelta(days=i)).isoformat(),
                "symbol": code, "group": "etf", "market": "SH", "tradestatus": "1",
                "open": str(100 + i + .25), "high": str(101 + i + .25), "low": str(99 + i),
                "close": str(100 + i), "volume": str(1000 + 10 * i)} for i in range(60)]
            self.save_prices(code)
        self.patcher = patch.object(learning, "EXPECTED_SHA256", self.digests)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def save_consent(self):
        self.consent_path.write_text(json.dumps(self.consent), encoding="utf-8")

    def price_path(self, code):
        return self.data / "daily/raw" / (code + ".csv")

    def save_prices(self, code, fields=None):
        path = self.price_path(code)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields or self.fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(self.rows[code])
        self.digests[code] = hashlib.sha256(path.read_bytes()).hexdigest()

    def build(self, task):
        return learning.build_record(self.repo, self.data, learning.TASKS[task])

    def test_fixed_tasks_records_deterministic_json_without_persistence(self):
        self.assertEqual(len(learning.TASKS), 4)
        before = {p: p.read_bytes() for p in self.repo.rglob("*") if p.is_file()}
        for task in range(4):
            record = self.build(task)
            self.assertEqual(record, self.build(task))
            json.dumps(record, allow_nan=False)
            self.assertTrue({"source", "claim", "status"} <= record.keys())
            self.assertEqual(record["status"], "DESCRIPTIVE_OBSERVATION")
            self.assertEqual(record["window"], ["2019-01-01", "2021-12-31"])
            self.assertEqual(record["new_market_backtests"], 0)
            self.assertEqual(record["network_calls"], 0)
            self.assertEqual(record["a6_review"], "REVIEW_PENDING")
            self.assertTrue(record["alternatives"] and record["falsification"] and record["unverified_causality"])
            self.assertEqual(record["results"]["sh.510300"]["coverage"]["valid_rows"], 60)
            self.assertEqual(record["source"]["artifacts"][-1]["sha256"], self.digests["510500"])
        after = {p: p.read_bytes() for p in self.repo.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_a_gap_and_d_open_delay_are_distinct_no_fill_or_performance(self):
        a = self.build(0)["results"]["sh.510300"]["observations"][0]
        self.assertAlmostEqual(a["opening_gap_fraction"], 101.25 / 100 - 1)
        d = self.build(3)
        result = d["results"]["sh.510300"]
        self.assertEqual(result["observation_count"], 58)
        first = result["observations"][0]
        self.assertEqual(first["open_difference_cny"], 1)
        self.assertAlmostEqual(first["open_difference_fraction"], 102.25 / 101.25 - 1)
        self.assertEqual(first["anchor_date"], "2019-01-01")
        self.assertIn("no simulation performed", result["statistics"]["execution_constraints"])
        self.assertFalse({"trades", "fills", "performance", "orders"} & d.keys())

    def test_b_requires_twenty_strictly_past_returns_not_current_or_future(self):
        original = self.build(1)["results"]["sh.510300"]
        self.assertEqual(original["observation_count"], 39)
        first = original["observations"][0]
        self.assertEqual(first["date"], "2019-01-22")
        self.assertEqual(first["past_window_end"], "2019-01-21")
        self.assertEqual(first["state"], "below_1pct")
        for row in self.rows["510300"][21:]:
            for field in ("open", "high", "low", "close"):
                row[field] = str(float(row[field]) * 2)
        self.save_prices("510300")
        changed = self.build(1)["results"]["sh.510300"]["observations"][0]
        self.assertEqual(first["past_daily_volatility"], changed["past_daily_volatility"])
        self.assertEqual(first["state"], changed["state"])
        self.assertNotEqual(first["range_over_previous_close"], changed["range_over_previous_close"])

    def test_c_undefined_correlation_is_null_not_invented(self):
        c = self.build(2)["results"]["sh.510300"]
        self.assertEqual(c["observation_count"], 59)
        self.assertIsNone(c["statistics"]["volume_vs_absolute_cny_change_pearson"])
        self.assertLess(c["statistics"]["volume_vs_absolute_fraction_change_pearson"], 0)

    def test_global_denial_and_expiry_precede_any_price_read(self):
        for update in ({"status": "pending"}, {"retention_until": "2000-01-01"},
                       {"permitted_purposes": ["local_historical_research"]}):
            with self.subTest(update=update):
                original = dict(self.consent)
                self.consent.update(update)
                self.save_consent()
                with patch.object(Path, "read_bytes", side_effect=AssertionError("must not read price/source bytes")):
                    with self.assertRaises(ValueError):
                        self.build(0)
                self.consent = original

    def test_scope_denial_does_not_read_that_symbol_and_other_continues(self):
        self.consent["symbols"] = ["sh.510500"]
        self.save_consent()
        read_bytes = Path.read_bytes
        seen = []

        def guarded(path):
            self.assertNotEqual(path, self.price_path("510300"))
            seen.append(path)
            return read_bytes(path)

        with patch.object(Path, "read_bytes", guarded):
            record = self.build(0)
        self.assertEqual(set(record["results"]), {"sh.510500"})
        self.assertIn(self.price_path("510500"), seen)
        self.assertEqual(record["gaps"][0]["symbol"], "sh.510300")

    def test_missing_volume_only_blocks_c_not_a_b_d(self):
        self.save_prices("510300", fields=[f for f in self.fields if f != "volume"])
        record = self.build(2)
        coverage = record["results"]["sh.510300"]["coverage"]
        self.assertEqual(coverage["missing_fields"], ["volume"])
        self.assertEqual(coverage["invalid_rows"], 60)
        self.assertEqual(record["results"]["sh.510500"]["observation_count"], 59)
        for task in (0, 1, 3):
            self.assertGreater(self.build(task)["results"]["sh.510300"]["observation_count"], 0)

    def test_invalid_and_duplicate_rows_do_not_bridge_adjacency(self):
        self.rows["510300"][3]["open"] = "nan"
        self.rows["510300"][6]["date"] = self.rows["510300"][5]["date"]
        self.rows["510300"][10]["tradestatus"] = "0"
        self.save_prices("510300")
        record = self.build(0)["results"]["sh.510300"]
        self.assertEqual(record["coverage"]["invalid_rows"], 4)
        observations = record["observations"]
        forbidden = {self.rows["510300"][i]["date"] for i in (3, 4, 5, 7, 10, 11)}
        self.assertTrue(all(row["date"] not in forbidden for row in observations))
        d = self.build(3)["results"]["sh.510300"]
        self.assertEqual(d["observation_count"], 49)

    def test_bad_ohlc_rejected_for_range(self):
        self.rows["510300"][30]["low"] = "1000"
        self.save_prices("510300")
        result = self.build(1)["results"]["sh.510300"]
        self.assertEqual(result["coverage"]["invalid_reasons"], {"invalid_numeric_or_ohlc": 1})
        self.assertNotIn("2019-01-31", [r["date"] for r in result["observations"]])

    def test_excluded_windows_never_numeric_parsed_or_used_for_selection(self):
        baseline = [self.build(i)["results"] for i in range(4)]
        for code in learning.SYMBOLS:
            for day in ("2018-12-31", "2022-08-26", "2023-01-01", "2024-01-01", "2025-12-31"):
                self.rows[code].append({key: (day if key == "date" else "DO_NOT_PARSE") for key in self.fields})
            self.save_prices(code)
        for i in range(4):
            results = self.build(i)["results"]
            for code in learning.SYMBOLS:
                key = "sh." + code
                self.assertEqual(results[key]["statistics"], baseline[i][key]["statistics"])
                self.assertEqual(results[key]["observations"], baseline[i][key]["observations"])
                self.assertEqual(results[key]["coverage"]["outside_window_rows_not_analyzed"], 5)

    def test_hash_change_missing_file_and_symlink_are_local_gaps(self):
        path = self.price_path("510300")
        path.write_text("corrupted,untrusted\n", encoding="utf-8")
        record = self.build(0)
        self.assertIn("SHA256 changed", record["gaps"][0]["reason"])
        self.assertTrue(record["market_data_read"])
        failed = [s for s in record["source"]["artifacts"] if s.get("integrity") == "FAILED"]
        self.assertEqual(failed[0]["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(set(record["results"]), {"sh.510500"})
        # Controlled temporary fixture path; unlink only this known fixture file.
        self.assertEqual(path.parent, self.data / "daily/raw")
        path.unlink()
        self.assertIn("missing", self.build(0)["gaps"][0]["reason"])
        path.symlink_to(self.price_path("510500"))
        self.assertIn("symlinked", self.build(0)["gaps"][0]["reason"])

    def test_no_followup_when_evidence_lacks_open_or_all_context(self):
        for code in learning.SYMBOLS:
            self.save_prices(code, fields=[f for f in self.fields if f != "open"])
        record = self.build(2)
        self.assertGreater(record["observed_facts"]["paired_observations"], 0)
        self.assertEqual(record["recommendations"], [])
        for code in learning.SYMBOLS:
            self.rows[code] = []
            self.save_prices(code)
        record = self.build(0)
        self.assertEqual(record["status"], "INCONCLUSIVE")
        self.assertEqual(record["observed_facts"]["paired_observations"], 0)
        self.assertEqual(record["recommendations"], [])
        self.assertEqual(len(record["gaps"]), 2)

    def test_single_bounded_followup_then_stop_and_unknown_question_rejected(self):
        for task in range(3):
            followups = self.build(task)["recommendations"]
            self.assertEqual(len(followups), 1)
            self.assertEqual(followups[0]["question"], learning.TASKS[3])
            self.assertEqual(followups[0]["max_tasks"], 1)
            self.assertTrue(followups[0]["stop_after"])
        self.assertEqual(self.build(3)["recommendations"], [])
        with self.assertRaisesRegex(ValueError, "TASKS"):
            learning.build_record(self.repo, self.data, "invent unlimited hypotheses")


if __name__ == "__main__":
    unittest.main()
