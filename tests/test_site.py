"""All products and prices here are mock data."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from etl import build, run, site
from etl.sources import CHAINS, COPIED, Copied
from tests.test_etl import FakeSource, MILK, TUNA, item, prices

NOW = datetime(2027, 1, 1, 8, 0)


class Site(unittest.TestCase):
    def setUp(self):
        small = mock.patch.object(build, "MIN_ITEMS", 1)
        small.start()
        self.addCleanup(small.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.live, self.out = Path(tmp.name, "live"), Path(tmp.name, "new")
        run.run("ramilevy", ["001"], self.live, source=FakeSource(prices(item(MILK), item(TUNA))))

    def get(self, url):
        return (self.live / url.removeprefix("https://site/v1/")).read_bytes()

    def restore(self, get=None):
        return site.restore("https://site/v1", self.out, get or self.get, wait=0)

    def test_restored_copy_is_the_same_and_remembers(self):
        self.assertEqual(self.restore(), 2)
        for f in ("manifest.json", "index.json", "catalog.sqlite.gz", "stores/ramilevy-001.sqlite.gz"):
            self.assertEqual((self.out / f).read_bytes(), (self.live / f).read_bytes())
        # Half of the products gone: held, because the earlier count came back too.
        again = run.run("ramilevy", ["001"], self.out, source=FakeSource(prices(item(MILK))))
        self.assertEqual(again["ramilevy-001"]["status"], "held")

    def test_damaged_or_missing_file_stops_the_update(self):
        with self.assertRaises(RuntimeError):
            self.restore(lambda u: b"<html>" if "stores" in u else self.get(u))
        (self.live / "stores/ramilevy-001.sqlite.gz").unlink()
        with self.assertRaises(FileNotFoundError):
            self.restore()
        self.assertFalse((self.out / "manifest.json").exists())

    def test_index_lists_only_branches_with_a_file(self):
        run.run("ramilevy", ["001"], self.live, source=FakeSource(None))
        m = build.load_manifest(self.live)
        m["stores"]["ramilevy-002"] = {"status": "missing", "note": "no price file published"}
        index = build.index(m)
        self.assertEqual(list(index["stores"]), ["ramilevy-001"])
        self.assertEqual(index["format"], build.FORMAT)
        self.assertTrue(m["catalog"]["sha256"].startswith(index["catalog"]))

    def test_branch_file_says_its_own_time(self):
        db = build.open_db(self.live / "stores/ramilevy-001.sqlite.gz")
        self.assertEqual(db.execute("SELECT * FROM meta").fetchall(), [("2027-01-01T03:00:00", 0)])

    def manifest(self, **status):
        ok = {"status": "ok", "note": None, "file_time": "2027-01-01T03:00:00"}
        return {"stores": {f"{c}-{n:03}": {**ok, **status.get(f"{c}_{n}", {})}
                           for c in CHAINS for n in range(1, 11)}}

    def test_all_well(self):
        page, problems = site.report(self.manifest(), NOW)
        self.assertEqual(problems, "")
        self.assertIn("| רמי לוי | 10 | 10 | 0 |", page)

    def test_one_old_branch_is_listed_and_two_need_attention(self):
        old = {"file_time": "2026-12-30T03:00:00"}
        page, problems = site.report(self.manifest(ramilevy_3=old), NOW)
        self.assertIn("ramilevy-003", page)
        self.assertEqual(problems, "")
        self.assertIn("רמי לוי", site.report(self.manifest(ramilevy_3=old, ramilevy_4=old), NOW)[1])

    def test_a_nightly_copy_may_be_older(self):
        def old(chain, time):
            return site.report(self.manifest(**{f"{chain}_{n}": {"file_time": time} for n in range(1, 11)}), NOW)
        page, problems = old("victory", "2026-12-30T05:00:00")
        self.assertEqual(problems, "")
        self.assertIn("| ויקטורי * | 10 | 10 | 0 |", page)
        self.assertIn("מ-36", old("ramilevy", "2026-12-30T05:00:00")[1])
        self.assertIn("מ-60", old("victory", "2026-12-28T05:00:00")[1])
        self.assertEqual({c for c, (_, make) in CHAINS.items() if isinstance(make(), Copied)}, set(COPIED))

    def test_branches_that_never_had_prices_are_listed_and_are_not_a_problem(self):
        none = {"status": "missing", "note": "no price file published", "file_time": None}
        page, problems = site.report(self.manifest(**{f"politzer_{n}": none for n in range(1, 10)}), NOW)
        self.assertEqual(problems, "")
        self.assertIn("| פוליצר | 10 | 1 | 9 |", page)
        self.assertIn("politzer-003: אין קובץ", page)
        self.assertIn("פוליצר", site.report(self.manifest(**{f"politzer_{n}": none for n in range(1, 11)}), NOW)[1])

    def test_held_branch_needs_attention(self):
        held = {"status": "held", "note": "items fell from 10 to 5"}
        self.assertIn("osherad-002", site.report(self.manifest(osherad_2=held), NOW)[1])

    def test_chain_without_any_branch_needs_attention(self):
        m = self.manifest()
        m["stores"] = {k: v for k, v in m["stores"].items() if "shufersal" not in k}
        self.assertIn("שופרסל", site.report(m, NOW)[1])


class Update(unittest.TestCase):
    def test_only_a_failing_chain_is_tried_again_and_later(self):
        calls, waits, real = [], [], run.update
        run.update = lambda chain, *a: calls.append(chain) or chain == "a" or (chain == "b" and calls.count("b") == 2)
        try:
            left = run.update_all(["a", "b", "c"], None, None, set(), {}, sleep=waits.append)
        finally:
            run.update = real
        self.assertEqual(calls, ["a", "b", "c", "b", "c", "c", "c"])
        self.assertEqual((left, waits), (["c"], [0, 60, 300, 600]))

    def test_a_failing_chain_is_reported_and_keeps_its_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, real = Path(tmp), run.run
            real("ramilevy", ["001"], out, source=FakeSource(prices(item(MILK))))
            before = json.loads((out / "manifest.json").read_text("utf-8"))

            def broken(*a, **k):
                raise OSError("chain website is down")
            run.run = broken
            try:
                self.assertFalse(run.update("ramilevy", None, out, set(), {}))
            finally:
                run.run = real
            self.assertEqual(json.loads((out / "manifest.json").read_text("utf-8")), before)
