import contextlib
import csv
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from lbt_observer_app import server


class CatalogTests(unittest.TestCase):
    def test_complete_json_is_authoritative_for_its_date(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stem = "lbt_targets_2026_11_26"
            (root / f"{stem}.json").write_text(json.dumps({
                "complete_snapshot": True,
                "targets_by_instrument": {"PEPSI": [{"target_name": "Current"}]},
            }))
            (root / f"{stem}_SHARK-VIS.csv").write_text("target_name\nStale\n")
            (root / "lbt_targets_2026_11_25_LUCI.csv").write_text("target_name\nLegacy\n")
            with patch.object(server, "INPUT_DIR", root):
                targets = server.read_targets_from_scraper_files()
            self.assertEqual({target["targetName"] for target in targets}, {"Current", "Legacy"})

    def test_latest_download_wins_even_when_revisiting_an_earlier_night(self):
        def target(night, fetched_at, score):
            return {
                "source": f"json:lbt_targets_2026_11_{night}.json",
                "snapshotFetchedAt": fetched_at,
                "instrument": "PEPSI", "programName": "Example",
                "targetName": "Test", "priority": score, "prioritySource": "osurc",
            }

        old = target(27, "2026-11-24T00:00:00+00:00", 50)
        new = target(26, "2026-11-25T00:00:00+00:00", 400)
        self.assertEqual(server.merge_targets([new, old])[0]["priority"], 400)

    def test_refresh_uses_fresh_priority_and_preserves_observer_state(self):
        def target(name, target_id, priority, source, **fields):
            return dict(id=target_id, instrument="PEPSI", programName="Example",
                        targetName=name, priority=priority, prioritySource=source, **fields)

        old = {
            "targets": [
                target("Imported", "old-1", 50, "osurc", status="todo", notes="Next night"),
                target("Override", "old-2", 1, "manual", status="observed", observedAt="2026-11-26"),
                target("Readme", "old-3", 7, "readme:Example"),
                target("Removed", "old-4", 5, "osurc", status="todo", notes="Observer history"),
                target("Plain", "old-5", 5, "osurc", status="todo"),
            ],
            "sequence": ["old-1"],
            "meta": {"sequenceStartUtc": "2026-11-27T03:00:00Z"},
            "readmeNotes": {"readme": "Run notes"},
        }
        fresh = {
            "targets": [
                target("Imported", "new-1", 400, "osurc"),
                target("Override", "new-2", 3, "readme:Example"),
                target("Readme", "new-3", 2, "readme:Example"),
            ],
        }
        updated = server.carry_observer_state(fresh, old)
        entries = {row["targetName"]: row for row in updated["targets"]}
        self.assertEqual(entries["Imported"]["priority"], 400)
        self.assertEqual(entries["Imported"]["notes"], "Next night")
        self.assertEqual(entries["Imported"]["status"], "todo")
        self.assertEqual(entries["Override"]["priority"], 1)
        self.assertEqual(entries["Override"]["prioritySource"], "manual")
        self.assertEqual(entries["Override"]["observedAt"], "2026-11-26")
        self.assertEqual(entries["Readme"]["priority"], 2)
        self.assertEqual(entries["Removed"]["notes"], "Observer history")
        self.assertNotIn("Plain", entries)
        self.assertEqual(updated["sequence"], ["new-1"])
        self.assertEqual(updated["meta"]["sequenceStartUtc"], old["meta"]["sequenceStartUtc"])
        self.assertEqual(updated["readmeNotes"], old["readmeNotes"])


class ScraperTests(unittest.TestCase):
    def setUp(self):
        try:
            from lbt_observer_app import lbt_selenium_extractor
        except ModuleNotFoundError as exc:
            if exc.name != "selenium":
                raise
            self.skipTest("Install the optional scraper dependencies to run scraper tests")
        self.scraper = lbt_selenium_extractor

    def test_scrape_selects_exact_osurc_date_values(self):
        for month, day, expected in ((12, 5, " 5"), (5, 26, "26")):
            with self.subTest(month=month, day=day), \
                    patch.object(self.scraper.webdriver, "Chrome"), \
                    patch.object(self.scraper, "WebDriverWait"), \
                    patch.object(self.scraper, "Select") as select_type:
                extractor = self.scraper.LBTTargetsExtractor()
                dropdowns = {name: Mock()
                             for name in ("year", "month", "day", "instrument")}
                extractor.driver.find_element.side_effect = lambda by, value: (
                    dropdowns[value] if by == self.scraper.By.NAME else extractor.driver
                )
                select_type.side_effect = lambda element: element
                extractor.extract_targets(2026, month, day)
                for name, value in (("year", "2026"), ("month", str(month)), ("day", expected),
                                    ("instrument", "All Instruments")):
                    dropdowns[name].select_by_value.assert_called_once_with(value)
                extractor.driver.click.assert_called_once()

    def test_failed_or_empty_scrape_does_not_publish(self):
        for failed in (False, True):
            with self.subTest(navigation_failed=failed), \
                    patch.object(self.scraper, "LBTTargetsExtractor") as extractor_type, \
                    patch.object(self.scraper, "save_snapshot") as publish, \
                    patch.object(sys, "argv", ["scraper", "2026-11-26"]), \
                    contextlib.redirect_stderr(io.StringIO()) as errors:
                extractor = extractor_type.return_value
                if failed:
                    extractor.extract_targets.side_effect = RuntimeError("OSURC unavailable")
                else:
                    extractor.extract_targets.return_value = {}
                self.assertEqual(self.scraper.main(), 1)
                self.assertIn("OSURC refresh failed", errors.getvalue())
                publish.assert_not_called()
                extractor.close.assert_called_once()

    def test_staging_failure_leaves_previous_exports(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            existing = root / "lbt_targets_2026_11_26.json"
            existing.write_text("previous")
            with patch.object(self.scraper, "download_readme_files", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    self.scraper.save_snapshot({"PEPSI": [{"priority": 300}]}, "2026-11-26", root)
            self.assertEqual(existing.read_text(), "previous")
            self.assertEqual(list(root.iterdir()), [existing])

    def test_publish_rolls_back_an_earlier_file_when_final_replace_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage = root / "stage"
            stage.mkdir()
            existing = root / "catalog.csv"
            existing.write_text("previous")
            staged_csv = stage / "catalog.csv"
            staged_csv.write_text("new")
            missing_json = stage / "missing.json"
            with self.assertRaises(FileNotFoundError):
                self.scraper.publish_exports([
                    (staged_csv, existing), (missing_json, root / "catalog.json"),
                ], stage)
            self.assertEqual(existing.read_text(), "previous")
            self.assertFalse((root / "catalog.json").exists())

    def test_successful_export_keeps_coordinates_and_visibility_link(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = {
                "target_name": "Test", "priority": 300, "ra": "02:03:04",
                "dec": "-05:06:07", "visibility_link": "https://example.test/?numHALim=1",
            }
            self.scraper.save_snapshot({"PEPSI": [target]}, "2026-11-26", root)
            snapshot = root / "lbt_targets_2026_11_26.json"
            self.assertTrue(json.loads(snapshot.read_text())["complete_snapshot"])
            with (root / "lbt_targets_2026_11_26_PEPSI.csv").open() as handle:
                row = next(csv.DictReader(handle))
            for key in ("ra", "dec", "visibility_link"):
                self.assertEqual(row[key], target[key])
