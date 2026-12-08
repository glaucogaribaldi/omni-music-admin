import json
import unittest
from datetime import date
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from demo import example
from draft import read_draft, write_draft
from mandates import project


class DraftTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "demo.zavdraft"
        self.catalog = example("public.json")

    def test_roundtrip_shared_recording(self):
        write_draft(self.path, self.catalog)
        result = read_draft(self.path)
        self.assertEqual(self.catalog, result)
        self.assertEqual([(t["position"], r["upc"]) for r in result["releases"]
                          for t in r["tracks"] if t["recording"] == "R1"],
                         [(1, "000000000017"), (7, "000000000024")])

    def test_official_extension_reserved(self):
        with self.assertRaises(ValueError):
            write_draft(self.path.with_suffix(".zav"), self.catalog)

    def test_private_field_rejected_before_write(self):
        self.catalog["works"][0]["splits"] = [50, 50]
        with self.assertRaises(ValueError):
            write_draft(self.path, self.catalog)
        self.assertFalse(self.path.exists())

    def test_unknown_recording(self):
        self.catalog["releases"][0]["tracks"][0]["recording"] = "missing"
        with self.assertRaises(ValueError):
            write_draft(self.path, self.catalog)

    def test_reader_rejects_extra_member(self):
        with ZipFile(self.path, "w") as archive:
            archive.writestr("public.json", json.dumps(self.catalog))
            archive.writestr("private.json", "{}")
        with self.assertRaises(ValueError):
            read_draft(self.path)


class MandateTests(unittest.TestCase):
    def setUp(self):
        self.events = example("mandates.json")
        self.objects = {"W1": "work", "R1": "recording"}
        self.on = date(2028, 1, 1)

    def replay(self, events):
        return project(events, self.objects)

    def test_scope_and_expiry(self):
        model = self.replay(self.events)
        p, m = model["P1"], model["L1"]
        self.assertTrue(p.covers("W1", "publishing_admin", "FR", self.on))
        self.assertFalse(p.covers("W1", "publishing_admin", "IT", self.on))
        self.assertFalse(p.covers("W2", "publishing_admin", "BE", self.on))
        self.assertTrue(m.covers("R1", "master_license", "LU", date(2027, 12, 31)))
        self.assertFalse(m.covers("R1", "master_license", "LU", self.on))

    def test_pending_and_late_acceptance(self):
        proposal = self.events[0]
        pending = self.replay([proposal])["P1"]
        self.assertFalse(pending.covers("W1", "publishing_admin", "FR", self.on))
        late = dict(self.events[1], on="2028-01-02")
        accepted = self.replay([proposal, late])["P1"]
        self.assertFalse(accepted.covers("W1", "publishing_admin", "FR", self.on))

    def test_wrong_recipient(self):
        with self.assertRaises(ValueError):
            self.replay([self.events[0], dict(self.events[1], actor="OTHER")])

    def test_repeated_delivery(self):
        self.assertEqual(self.replay(self.events), self.replay(self.events * 2))

    def test_conflicting_event_id(self):
        with self.assertRaises(ValueError):
            self.replay(self.events + [dict(self.events[0], partner="OTHER")])

    def test_wrong_right_for_entity(self):
        with self.assertRaises(ValueError):
            self.replay([dict(self.events[0], object_id="R1")])
