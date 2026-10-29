import hashlib
import json
from pathlib import Path
import unittest

from marketlab.exchange_days import parse_shfe

ROOT = Path(__file__).resolve().parents[1]


def contract_row(**changes):
    row = {"PRODUCTID": "cu_f", "DELIVERYMONTH": "1811",
           "OPENPRICE": "50000", "HIGHESTPRICE": "50100", "LOWESTPRICE": "49900",
           "CLOSEPRICE": "50050", "SETTLEMENTPRICE": "50000",
           "PRESETTLEMENTPRICE": "49900", "VOLUME": "10", "OPENINTEREST": "20"}
    row.update(changes)
    return row


def raw_rows(*rows):
    return json.dumps({"o_curinstrument": rows}, ensure_ascii=False).encode()


class ShfeAggregateRegressionTests(unittest.TestCase):
    def test_all_delivery_month_total_labels_are_excluded_without_reading_empty_interest(self):
        for label in ("", "小计", "总计", "合计", " 合计 "):
            with self.subTest(label=label):
                aggregate = contract_row(DELIVERYMONTH=label, OPENINTEREST="")
                rows = parse_shfe(raw_rows(aggregate, contract_row()))
                self.assertEqual([row["contract"] for row in rows], ["cu1811"])
                self.assertEqual(rows[0]["openinterest"], 20)
                self.assertEqual(rows[0]["volume"], 10)

    def test_all_product_total_labels_are_excluded(self):
        for label in ("小计", "总计", "合计", " 合计 "):
            with self.subTest(label=label):
                rows = parse_shfe(raw_rows(contract_row(PRODUCTID=label, OPENINTEREST=""),
                                           contract_row()))
                self.assertEqual([row["contract"] for row in rows], ["cu1811"])

    def test_empty_interest_on_a_real_contract_still_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "OPENINTEREST is empty"):
            parse_shfe(raw_rows(contract_row(OPENINTEREST="")))

    def test_pinned_fields_remain_required_even_on_an_aggregate(self):
        row = contract_row(DELIVERYMONTH="合计")
        del row["OPENINTEREST"]
        with self.assertRaisesRegex(ValueError, "missing fields: OPENINTEREST"):
            parse_shfe(raw_rows(row))

    def test_untraded_contract_is_preserved_with_missing_trade_prices(self):
        row = contract_row(OPENPRICE="", HIGHESTPRICE="", LOWESTPRICE="", CLOSEPRICE="", VOLUME="0")
        result = parse_shfe(raw_rows(row))[0]
        self.assertEqual(result["contract"], "cu1811")
        self.assertFalse(result["traded"])
        self.assertIsNone(result["openprice"])
        self.assertEqual(result["settlementprice"], 50000)
        self.assertEqual(result["openinterest"], 20)

    def test_archived_october_24_has_no_pseudo_contract_or_duplicate(self):
        index = json.loads((ROOT / "data/calendar_evidence/evidence.json").read_text())
        evidence = index["failure_2018_10_24"]
        raw = (ROOT / evidence["raw_file"]).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), evidence["sha256"])
        rows = parse_shfe(raw)
        contracts = [row["contract"] for row in rows]
        self.assertEqual(len(contracts), len(set(contracts)))
        self.assertTrue(contracts)
        for contract in contracts:
            self.assertRegex(contract, r"^[a-z0-9]{2,3}[0-9]{4}$")

    def test_existing_2018_snapshots_have_identical_parsed_rows(self):
        directories = sorted((ROOT / "data/exchange/shfe-history-2018").glob("*/manifest.json"))
        self.assertEqual(len(directories), 242)
        for manifest_path in directories:
            with self.subTest(day=manifest_path.parent.name):
                manifest = json.loads(manifest_path.read_bytes())
                self.assertEqual(len(manifest["sources"]), 1)
                source = manifest["sources"][0]
                raw = (manifest_path.parent / source["file"]).read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), source["sha256"])
                bars_raw = (manifest_path.parent / "bars.json").read_bytes()
                self.assertEqual(hashlib.sha256(bars_raw).hexdigest(), manifest["bars_sha256"])
                rows = parse_shfe(raw)
                for row in rows:
                    row["date"] = manifest["first_date"]
                self.assertEqual(sorted(rows, key=lambda row: row["contract"]), json.loads(bars_raw))


if __name__ == "__main__":
    unittest.main()
