
import unittest
import io
import hashlib
import sqlite3
import tempfile
from pathlib import Path
from decimal import Decimal

ROOT = Path("/home/pianodivino/.openclaw/workspace/oma")
import sys
sys.path.insert(0, str(ROOT / "backend"))

from cwr_engine import (
    compute_cwr_share, parse_cwr_share, generate_cwr_filename,
    build_cwr_v22_payload, parse_cwr_ack, apply_ack_to_database
)
from migrate_catalog import migrate_copy


class CwrV22AndAckTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.db_path = self.root / "stage_test.sqlite"

        migrate_copy(ROOT / "data/oma.db", self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.client = "C-00001"

    def test_canonical_shares_calculation(self):
        # 50.00% = 05000, 16.67% = 01667, 33.33% = 03333, 100.00% = 10000
        self.assertEqual(compute_cwr_share(50.0), "05000")
        self.assertEqual(compute_cwr_share(16.67), "01667")
        self.assertEqual(compute_cwr_share(33.33), "03333")
        self.assertEqual(compute_cwr_share(100.0), "10000")
        self.assertEqual(compute_cwr_share(0.0), "00000")
        self.assertEqual(compute_cwr_share(12.5), "01250")
        # Reverse conversion
        self.assertEqual(parse_cwr_share("05000"), Decimal("50.00"))
        self.assertEqual(parse_cwr_share("01667"), Decimal("16.67"))

    def test_v22_generation_and_fixed_width(self):
        res = build_cwr_v22_payload(
            conn=self.conn,
            client_id="C-00001",
            work_ids=["O-00001", "O-00007"],
            sender_ipi="00123456789",
            sender_name="OMA EDIZIONI MUSICALI SRL",
            recipient_society="SIAE"
        )
        self.assertTrue(res["filename"].endswith("_044.V22"))
        self.assertEqual(res["total_transactions"], 2)
        lines = res["content"].strip().split("\r\n")
        # Verify CISAC record tags and valid line structure
        self.assertTrue(all(len(l) >= 20 for l in lines))
        tags = [l[:3] for l in lines]
        self.assertEqual(tags[0], "HDR")
        self.assertEqual(tags[1], "GRH")
        self.assertIn("NWR", tags)
        self.assertIn("SWR", tags)
        self.assertEqual(tags[-2], "GRT")
        self.assertEqual(tags[-1], "TRL")
        self.assertTrue(lines[0].startswith("HDR044"))
        self.assertTrue(any(l.startswith("NWR") and "O-00001" in l for l in lines))
        self.assertTrue(any(l.startswith("SWR") and "05000" in l for l in lines))
        self.assertTrue(lines[-2].startswith("GRT01"))
        self.assertTrue(lines[-1].startswith("TRL01"))

    def test_ack_parsing_and_work_update(self):
        ack_text = """HDR04400123456789OMA EDIZIONI MUSICALI SRL                         02.202026120619300020261206
AGR0100001
ACK00000001O-00001        RA12345678      T-000.000.001-0
ACK00000002O-00007        RE              
EXC0000000228Invalid territory specification
TRL010000200000005
"""
        ack_res = parse_cwr_ack(ack_text)
        self.assertEqual(ack_res["summary"]["accepted"], 1)
        self.assertEqual(ack_res["summary"]["rejected"], 1)
        
        updates = apply_ack_to_database(self.conn, ack_res, "C-00001")
        self.assertEqual(len(updates), 2)
        
        # Verify O-00001 accepted and society code registered
        w1 = self.conn.execute("SELECT stato_deposito, codice_collecting_test FROM works WHERE opera_id='O-00001'").fetchone()
        self.assertIn("Accettata", w1["stato_deposito"])
        self.assertEqual(w1["codice_collecting_test"], "12345678")
        
        # Verify O-00007 flagged for correction
        w7 = self.conn.execute("SELECT stato_deposito FROM works WHERE opera_id='O-00007'").fetchone()
        self.assertIn("Da correggere", w7["stato_deposito"])


    def test_ack_parser_fails_closed_never_defaults_to_ra(self):
        # Malformed or unparseable status in ACK
        bad_ack_text = '''HDR04400123456789OMA EDIZIONI MUSICALI SRL                         02.202026120619300020261206
AGR0100001
ACK00000001O-CORRUPT     XX              
ACK00000002O-MALFORMED
TRL010000200000004
'''
        res = parse_cwr_ack(bad_ack_text)
        self.assertEqual(res["summary"]["accepted"], 0, "Corrupted status MUST NEVER default to acceptance (RA)")
        self.assertEqual(res["summary"]["rejected"], 2)
        for tx in res["transactions"]:
            self.assertEqual(tx["status_code"], "RE", "Malformed status MUST fail closed as Rejected (RE)")


if __name__ == "__main__":
    unittest.main()
