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

    def test_refresh_remaps_repeats_plans_and_log_with_manual_visit(self):
        original = server.scraper_row_to_target({"target_name": "A", "duration": 0.4}, "PEPSI", "old")
        original.update(visitSource="manual", visitHours=0.61)
        fresh = server.scraper_row_to_target({"target_name": "A", "duration": 0.5}, "PEPSI", "new")
        switch = {"type": "overhead", "label": "Change", "minutes": 15}
        queue = [original["id"], switch, original["id"]]
        old = {
            "targets": [original], "sequence": queue,
            "plans": [{"name": "Test", "sequence": queue}],
            "observingLog": [{"targetId": original["id"], "exposures": 2}],
            "meta": {"cutoffMode": "astroDawn"},
        }
        result = server.carry_observer_state({"targets": [fresh]}, old)
        self.assertEqual(result["sequence"], [fresh["id"], switch, fresh["id"]])
        self.assertEqual(result["plans"][0]["sequence"], result["sequence"])
        self.assertEqual(result["targets"][0]["visitHours"], 0.61)
        self.assertEqual(result["targets"][0]["catalogVisitHours"], 0.5)
        self.assertEqual(result["observingLog"][0]["targetId"], fresh["id"])
        self.assertEqual(result["meta"]["cutoffMode"], "astroDawn")

    def test_legacy_override_and_latest_snapshot_membership(self):
        rows = [server.scraper_row_to_target(
            {"target_name": name, "duration": 0.4}, "MODS", f"json:lbt_targets_2026_12_{day}.json"
        ) for name, day in [("A", "01"), ("B", "02")]]
        state = {"targets": [dict(row) for row in rows]}
        for target in state["targets"]:
            target.pop("catalogVisitHours")
        state["targets"][0]["visitHours"] = 0.75
        with patch.object(server, "read_targets_from_scraper_files", return_value=rows):
            server.annotate_legacy_visits(state)
        a, b = state["targets"]
        self.assertEqual(a["visitSource"], "legacy")
        self.assertTrue(a["absentFromSnapshot"])
        self.assertNotIn("visitSource", b)
        self.assertFalse(b["absentFromSnapshot"])
        self.assertEqual(state["catalogSnapshot"]["source"], rows[1]["source"])


    def test_program_ranks_and_conflicts(self):
        text = """
High Priority:
    SN1: First object
        Execution time: 1 hr
Medium Priority:
    SN2: Second
Low Priority:
    SN3: Third
Hour Angle Restrictions:
--- Priority #2 ----
    N123, N234  -- 1 hour
--- Priority #3 ----
    N234, M82
Calibrations:
"""
        notes = {}
        ranks = server.extract_readme_target_priorities(text, notes)
        self.assertEqual(ranks, {"sn1": 1, "sn2": 2, "sn3": 3, "n123": 2, "m82": 3})
        self.assertEqual(notes["n234"], "Multiple ranks: P2, P3")

    def test_table_formats(self):
        examples = [
            ("Target,Priority\nHD 12,P2", "hd12", 2),
            ("Target name\tRA\tDec\tPriority\nA\t04:30:00 +16:00:01\t1", "a", 1),
            ("Priority Target RA Dec\nP0 X1 01:00:00 00:00:00", "x1", 0),
            ("Name GDR4_Source RA DEC Priority\nBH 1234567890123456789 0 0 High",
             "gaiadr41234567890123456789", 1),
            ("1. ZTF123 Priority: MEDIUM", "ztf123", 2),
            ("A1:\n    observing file: A1/A1_HK.xml\n    priority: high", "a1hk", 1),
        ]
        for text, key, rank in examples:
            with self.subTest(key=key):
                self.assertEqual(server.extract_readme_target_priorities(text)[key], rank)

    def test_readme_beats_score_preserves_manual_and_uses_exact_id(self):
        first = {"id": "x", "instrument": "PEPSI", "filename": "Other.readme",
                 "targetPriorities": {"hd12": 4}, "text": "HD12"}
        second = {"id": "y", "instrument": "PEPSI", "filename": "Demo.readme",
                  "targetPriorities": {"hd12": 1}}
        base = dict(instrument="PEPSI", programName="Demo", targetName="HD12",
                    priority=300, prioritySource="osurc", readmeLink="/Demo.readme")
        targets = [dict(base), dict(base, priority=7, prioritySource="manual"),
                   dict(base, targetName="HD123")]
        server.attach_readmes(targets, [first, second])
        self.assertEqual([t["priority"] for t in targets], [1, 7, 300])
        self.assertEqual(targets[0]["osurcScore"], 300)
        self.assertEqual(targets[0]["readmeId"], "y")

    def test_locked_preview_then_retry(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            directory = Path(folder)
            state_file = directory / "state.json"
            state_file.write_text('{"targets": [], "revision": 1}')
            stack.enter_context(patch.multiple(server, STATE_FILE=state_file,
                                               DATA_DIR=directory, RUN_NAME="default"))
            backend = server.PlannerServer.__new__(server.PlannerServer)
            with server.lock_named_run():
                backend.acquire_run(stack, True)
                self.assertTrue(backend.current_state()["readOnly"])
                with self.assertRaises(SystemExit), server.lock_named_run():
                    pass
                state_file.write_text('{"targets": [], "revision": 2}')
            latest = backend.current_state()
            self.assertFalse(latest["readOnly"])
            self.assertEqual(latest["revision"], 2)
            with self.assertRaises(SystemExit), server.lock_named_run():
                pass



class ScraperTests(unittest.TestCase):
    def setUp(self):
        try:
            from lbt_observer_app import lbt_selenium_extractor
        except ModuleNotFoundError as exc:
            if exc.name != "selenium":
                raise
            self.skipTest("Install the optional scraper dependencies to run scraper tests")
        self.scraper = lbt_selenium_extractor

    def test_progress_counts_parsed_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            progress = Path(directory) / "progress.json"
            with patch.dict("os.environ", {"LBT_PROGRESS_PATH": str(progress)}):
                extractor = self.scraper.LBTTargetsExtractor.__new__(self.scraper.LBTTargetsExtractor)
                extractor._parse_target_row = Mock(return_value={"instrument": "MODS"})
                table = Mock()
                table.find_elements.return_value = ["header", "A", "B"]
                extractor._extract_all_targets(table)
                self.assertEqual(json.loads(progress.read_text()), {
                    "stage": "Reading target rows", "completed": 2, "total": 2
                })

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
