import unittest
import io
import hashlib
import sqlite3
import tempfile
from pathlib import Path
from decimal import Decimal
import sys

ROOT = Path(__file__).resolve().parents[1]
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
        self.assertEqual(parse_cwr_share("05000"), Decimal("50.00"))
        self.assertEqual(parse_cwr_share("01667"), Decimal("16.67"))

    def test_v22_generation_and_fixed_width_cisac_records(self):
        # Generates experimental CWR 2.2 prototype payload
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
        lines = res["content"].splitlines()
        
        # Rigorous check: verify exact length of each CISAC CWR 2.2 record type
        expected_lengths = {
            "HDR": 89,
            "GRH": 80,
            "NWR": 115,
            "SWR": 112,
            "GRT": 80,
            "TRL": 80
        }
        for idx, line in enumerate(lines):
            rec_tag = line[:3]
            self.assertIn(rec_tag, expected_lengths, f"Unexpected record tag {rec_tag} at line {idx+1}")
            self.assertEqual(
                len(line),
                expected_lengths[rec_tag],
                f"Line {idx+1} ({rec_tag}) must have exact length {expected_lengths[rec_tag]}, found {len(line)}"
            )

        tags = [l[:3] for l in lines]
        self.assertEqual(tags[0], "HDR")
        self.assertEqual(tags[1], "GRH")
        self.assertIn("NWR", tags)
        self.assertIn("SWR", tags)
        self.assertEqual(tags[-2], "GRT")
        self.assertEqual(tags[-1], "TRL")

    def test_ack_parsing_and_work_update_with_dynamic_society(self):
        # Valid SIAE (044) ACK file with HDR and TRL
        ack_text = """HDR04400123456789OMA EDIZIONI MUSICALI SRL                         02.202026120619300020261206
AGR0100001
ACK00000001O-00001        RA12345678      T-000.000.001-0
ACK00000002O-00007        RE              
EXC0000000228Invalid territory specification
TRL010000200000005
"""
        ack_res = parse_cwr_ack(ack_text)
        self.assertEqual(ack_res["status"], "valid")
        self.assertEqual(ack_res["header"]["society_name"], "SIAE")
        self.assertEqual(ack_res["summary"]["accepted"], 1)
        self.assertEqual(ack_res["summary"]["rejected"], 1)
        
        updates = apply_ack_to_database(self.conn, ack_res, "C-00001")
        self.assertTrue(updates["applied"])
        self.assertEqual(updates["society"], "SIAE")
        
        # Verify O-00001 accepted and society code registered dynamically
        w1 = self.conn.execute("SELECT stato_deposito, ente_test, codice_collecting_test FROM works WHERE opera_id='O-00001'").fetchone()
        self.assertEqual(w1["stato_deposito"], "Accettata (SIAE)")
        self.assertEqual(w1["ente_test"], "SIAE")
        self.assertEqual(w1["codice_collecting_test"], "12345678")
        
        code_entry = self.conn.execute("SELECT * FROM work_codes WHERE opera_id='O-00001' AND ente='SIAE'").fetchone()
        self.assertIsNotNone(code_entry)
        self.assertEqual(code_entry["codice"], "12345678")

    def test_ack_idempotency_no_duplicate_mutations(self):
        ack_text = """HDR04400123456789OMA EDIZIONI MUSICALI SRL                         02.202026120619300020261206
AGR0100001
ACK00000001O-00001        RA12345678      T-000.000.001-0
TRL010000100000004
"""
        ack_res = parse_cwr_ack(ack_text)
        # First application
        res1 = apply_ack_to_database(self.conn, ack_res, "C-00001")
        v1 = self.conn.execute("SELECT version FROM works WHERE opera_id='O-00001'").fetchone()["version"]
        
        # Second application of identical ACK -> Idempotent, zero version bump
        res2 = apply_ack_to_database(self.conn, ack_res, "C-00001")
        v2 = self.conn.execute("SELECT version FROM works WHERE opera_id='O-00001'").fetchone()["version"]
        self.assertEqual(v1, v2, "Re-applying identical ACK must be idempotent and not increment version")
        self.assertEqual(res2["updated_works"][0]["status"], "unchanged_idempotent")

    def test_ack_missing_header_or_trailer_quarantined_zero_mutations(self):
        w_before = self.conn.execute("SELECT stato_deposito, version FROM works WHERE opera_id='O-00001'").fetchone()
        
        bad_ack = """HDR04400123456789OMA EDIZIONI MUSICALI SRL                         02.202026120619300020261206
ACK00000001O-00001        RA12345678      T-000.000.001-0
"""
        res = parse_cwr_ack(bad_ack)
        self.assertTrue(res["quarantined"])
        self.assertIn("Missing mandatory TRL", res["quarantine_reasons"][0])
        
        app_res = apply_ack_to_database(self.conn, res, "C-00001")
        self.assertFalse(app_res["applied"])
        self.assertEqual(len(app_res["updated_works"]), 0)
        
        w_after = self.conn.execute("SELECT stato_deposito, version FROM works WHERE opera_id='O-00001'").fetchone()
        self.assertEqual(w_before["stato_deposito"], w_after["stato_deposito"])
        self.assertEqual(w_before["version"], w_after["version"])

    def test_ack_malformed_record_quarantined_never_synthesizes_re(self):
        corrupt_ack = """HDR04400123456789OMA EDIZIONI MUSICALI SRL                         02.202026120619300020261206
AGR0100001
ACK00000001O-CORRUPT_NOT_IN_CISAC
TRL010000100000004
"""
        res = parse_cwr_ack(corrupt_ack)
        self.assertEqual(res["summary"]["quarantined_records"], 1)
        self.assertEqual(res["summary"]["accepted"], 0)
        self.assertEqual(res["summary"]["rejected"], 0, "Parse error must be quarantined, NEVER synthesized as business rejection (RE)")
        
        app_res = apply_ack_to_database(self.conn, res, "C-00001")
        self.assertTrue(app_res["applied"])
        self.assertEqual(len(app_res["updated_works"]), 0)
        self.assertEqual(len(app_res["quarantined_items"]), 1)
        self.assertIn("Malformed transaction", app_res["quarantined_items"][0]["reason"])

    def test_ack_cross_tenant_work_blocked_and_quarantined(self):
        cross_ack = """HDR04400123456789OMA EDIZIONI MUSICALI SRL                         02.202026120619300020261206
ACK00000001O-99999        RA88888888      T-999.999.999-9
TRL010000100000003
"""
        res = parse_cwr_ack(cross_ack)
        app_res = apply_ack_to_database(self.conn, res, "C-00001")
        self.assertEqual(len(app_res["updated_works"]), 0)
        self.assertEqual(len(app_res["quarantined_items"]), 1)
        self.assertIn("Tenant boundary block", app_res["quarantined_items"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
