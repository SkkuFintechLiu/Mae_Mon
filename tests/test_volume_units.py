import json
import tempfile
import unittest
from pathlib import Path

from marketlab import volume_compare, volume_units


def snapshot(root: Path, name: str, bars: list[dict], unit: str, lots_of: int | None) -> Path:
    directory = root / name
    directory.mkdir()
    body = json.dumps(bars).encode()
    import hashlib
    (directory / "bars.json").write_bytes(body)
    (directory / "manifest.json").write_text(json.dumps(
        {"bars_sha256": hashlib.sha256(body).hexdigest(),
         "units": {"volume_declared": {"unit": unit, "lots_of": lots_of}}}), encoding="utf-8")
    return directory


BARS = [{"date": "2020-01-02", "volume": 3}, {"date": "2020-01-03", "volume": 5}]


class VolumeUnitTests(unittest.TestCase):
    def test_lots_convert_to_shares_without_touching_the_original(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = snapshot(Path(temp), "lots", BARS, "lots", 100)
            original = (directory / "bars.json").read_bytes()
            result = volume_units.normalise(directory)
            self.assertEqual((directory / "bars.json").read_bytes(), original)
            self.assertEqual(result["rows"], 2)
            derived = json.loads((directory / volume_units.DERIVED).read_text(encoding="utf-8"))
            self.assertEqual([row["volume_shares"] for row in derived], [300, 500])
            self.assertEqual(result["original_unit"], "lots")
            self.assertTrue(volume_units.verify(directory)["matches"])

    def test_undeclared_unit_is_refused_not_guessed(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = snapshot(Path(temp), "unknown", BARS, "shares", None)
            manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
            del manifest["units"]
            (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaises(ValueError):
                volume_units.normalise(directory)

    def test_edited_bars_are_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = snapshot(Path(temp), "edited", BARS, "shares", None)
            (directory / "bars.json").write_text("[]", encoding="utf-8")
            with self.assertRaises(ValueError):
                volume_units.normalise(directory)

    def test_verify_reports_a_tampered_derived_file(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = snapshot(Path(temp), "tampered", BARS, "shares", None)
            volume_units.normalise(directory)
            (directory / volume_units.DERIVED).write_text("[]", encoding="utf-8")
            self.assertFalse(volume_units.verify(directory)["matches"])

    def test_identical_and_differing_share_volumes_are_distinguished(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = snapshot(root, "a", BARS, "lots", 100)
            same = snapshot(root, "b", [{"date": "2020-01-02", "volume": 300},
                                        {"date": "2020-01-03", "volume": 500}], "shares", None)
            differ = snapshot(root, "c", [{"date": "2020-01-02", "volume": 300},
                                          {"date": "2020-01-03", "volume": 499}], "shares", None)
            for directory in (first, same, differ):
                volume_units.normalise(directory)
            exact = volume_compare.compare_volume(first, same)
            self.assertTrue(exact["share_volume_identical"])
            self.assertEqual(exact["common_sessions"], 2)
            close = volume_compare.compare_volume(first, differ)
            self.assertFalse(close["share_volume_identical"])
            self.assertEqual(close["identical_sessions"], 1)
            self.assertGreater(close["max_relative_difference"], 0)

    def test_no_shared_session_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = snapshot(root, "a", BARS, "shares", None)
            other = snapshot(root, "b", [{"date": "2021-01-04", "volume": 1}], "shares", None)
            for directory in (first, other):
                volume_units.normalise(directory)
            with self.assertRaises(ValueError):
                volume_compare.compare_volume(first, other)


if __name__ == "__main__":
    unittest.main()
