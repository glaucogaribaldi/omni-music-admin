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
    build_cwr_v22_payload, parse_cwr_ack, apply_ack_to_database,
    cwr_ascii, cwr_party_id9
)
from zav.adapters import validate_cwr_payload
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
        
        # Ensure Global Admin user exists for approval trigger compliance
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES ('giacomo.admin@pianodivino.com', 'openclaw:sovereign', 'giacomo_admin', 1)")

    def test_canonical_shares_strict_validation(self):
        # 1. Valid conversions
        self.assertEqual(compute_cwr_share(50.0), "05000")
        self.assertEqual(compute_cwr_share(16.67), "01667")
        self.assertEqual(compute_cwr_share(33.33), "03333")
        self.assertEqual(compute_cwr_share(100.0), "10000")
        self.assertEqual(compute_cwr_share(0.0), "00000")
        self.assertEqual(compute_cwr_share(12.5), "01250")
        self.assertEqual(parse_cwr_share("05000"), Decimal("50.00"))
        self.assertEqual(parse_cwr_share("01667"), Decimal("16.67"))

        # 2. Strict rejection: None, negative, or > 100% must raise ValueError (NO silent clamp)
        with self.assertRaises(ValueError):
            compute_cwr_share(None)
        with self.assertRaises(ValueError):
            compute_cwr_share(-0.01)
        with self.assertRaises(ValueError):
            compute_cwr_share(-50.0)
        with self.assertRaises(ValueError):
            compute_cwr_share(100.01)
        with self.assertRaises(ValueError):
            compute_cwr_share(150.0)
        with self.assertRaises(ValueError):
            compute_cwr_share("invalid_non_numeric")

    def test_v22_generation_and_fixed_width_cisac_records(self):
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

        expected_lengths = {
            "HDR": 89,
            "GRH": 80,
            "NWR": 115,
            "SWR": 112,
            "SWT": 80,
            "SPU": 112,
            "SPT": 80,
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

    def test_round_trip_work_with_author_publisher_and_territories(self):
        work_id = "O-FULL-CWR-DEMO"
        with self.conn:
            self.conn.execute(
                "INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, version) VALUES (?, ?, ?, ?, 1)",
                (work_id, self.client, "Sinfonia del Sole", "T-000.111.222-3")
            )
            self.conn.execute(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati) VALUES (?, ?, ?, ?, ?)",
                ("S-PUB-01", self.client, "Solar Music Publishing Srl", "00987654321", "Editore")
            )
            self.conn.execute(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati) VALUES (?, ?, ?, ?, ?)",
                ("S-AUT-01", self.client, "Giacomo Autore", "00112233445", "Autore")
            )

            # Publisher Ownership
            self.conn.execute(
                "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES (?, ?, ?, 'E', 'ownership', '', 5000, 5000, 0)",
                (self.client, work_id, "S-PUB-01")
            )
            # Publisher Collection Territory (Worldwide = 2136)
            self.conn.execute(
                "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES (?, ?, ?, 'E', 'collection', '2136', 5000, 5000, 0)",
                (self.client, work_id, "S-PUB-01")
            )
            # Writer Ownership
            self.conn.execute(
                "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES (?, ?, ?, 'C', 'ownership', '', 5000, 5000, 0)",
                (self.client, work_id, "S-AUT-01")
            )
            # Writer Collection Territory (Worldwide = 2136)
            self.conn.execute(
                "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES (?, ?, ?, 'C', 'collection', '2136', 5000, 5000, 0)",
                (self.client, work_id, "S-AUT-01")
            )

        res = build_cwr_v22_payload(
            conn=self.conn,
            client_id=self.client,
            work_ids=[work_id],
            sender_ipi="00123456789",
            sender_name="OMA EDIZIONI MUSICALI SRL",
            recipient_society="SIAE"
        )
        lines = res["content"].splitlines()
        tags = [l[:3] for l in lines]
        self.assertIn("SPU", tags, "SPU publisher record must be generated")
        self.assertIn("SPT", tags, "SPT publisher territory record must be generated")
        self.assertIn("SWR", tags, "SWR writer record must be generated")
        self.assertIn("SWT", tags, "SWT writer territory record must be generated")
        self.assertTrue(all(len(l) in (80, 89, 112, 115) for l in lines))

    def test_ack_batch_correlation_and_partial_quarantine(self):
        ack_text = """HDR04400123456789OMA EDIZIONI MUSICALI SRL                         02.202026120619300020261206
AGR0100001
ACK00000001O-00001        RA12345678      T-000.000.001-0
TRL010000100000004
"""
        ack_res = parse_cwr_ack(ack_text)
        
        # 1. Missing or unapproved batch SHA-256 -> must refuse with error
        bad_batch_res = apply_ack_to_database(self.conn, ack_res, self.client, expected_batch_sha256="deadbeef"*8)
        self.assertFalse(bad_batch_res["applied"])
        self.assertIn("Batch correlation failure", bad_batch_res["error"])

        # 2. Register approved batch snapshot in database with explicit commit
        valid_batch_hash = "11223344556677889900aabbccddeeff11223344556677889900aabbccddeeff"
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES ('giacomo.admin@pianodivino.com', 'openclaw:sovereign', 'giacomo_admin', 1)")
            self.conn.execute("""
                INSERT OR REPLACE INTO approval_snapshots 
                (decision_id, cliente_id, action, recipient, payload_sha256, actor_id, decision)
                VALUES ('DEC-TEST-BATCH', ?, 'cwr_transmission', 'SIAE', ?, 'giacomo.admin@pianodivino.com', 'approve')
            """, (self.client, valid_batch_hash))

        ok_batch_res = apply_ack_to_database(self.conn, ack_res, self.client, expected_batch_sha256=valid_batch_hash)
        self.assertTrue(ok_batch_res["applied"])
        self.assertEqual(len(ok_batch_res["updated_works"]), 1)

        # 3. Partial quarantine BLOCKS entire batch application
        partial_ack_text = """HDR04400123456789OMA EDIZIONI MUSICALI SRL                         02.202026120619300020261206
AGR0100001
ACK00000001O-00001        RA12345678      T-000.000.001-0
ACK00000002O-MALFORMED_ROW_NO_STATUS
TRL010000200000005
"""
        partial_res = parse_cwr_ack(partial_ack_text)
        self.assertEqual(partial_res["status"], "partial_quarantine")
        partial_app = apply_ack_to_database(self.conn, partial_res, self.client, expected_batch_sha256=valid_batch_hash)
        self.assertFalse(partial_app["applied"])
        self.assertIn("partial quarantine", partial_app["error"])

    def test_ack_missing_header_or_trailer_quarantined_zero_mutations(self):
        w_before = self.conn.execute("SELECT stato_deposito, version FROM works WHERE opera_id='O-00001'").fetchone()
        bad_ack = """HDR04400123456789OMA EDIZIONI MUSICALI SRL                         02.202026120619300020261206
ACK00000001O-00001        RA12345678      T-000.000.001-0
"""
        res = parse_cwr_ack(bad_ack)
        self.assertTrue(res["quarantined"])
        app_res = apply_ack_to_database(self.conn, res, "C-00001")
        self.assertFalse(app_res["applied"])
        self.assertEqual(len(app_res["updated_works"]), 0)
        w_after = self.conn.execute("SELECT stato_deposito, version FROM works WHERE opera_id='O-00001'").fetchone()
        self.assertEqual(w_before["stato_deposito"], w_after["stato_deposito"])
        self.assertEqual(w_before["version"], w_after["version"])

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

    def test_cwr_ascii_normalization_and_zero_sid9_collisions(self):
        work_id = "O-DS-COLLISION-1"
        with self.conn:
            self.conn.execute(
                "INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, version) VALUES (?, ?, ?, ?, 1)",
                (work_id, self.client, "Città d’étoiles & façade", "T3391342948")
            )
            self.conn.execute(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati) VALUES (?, ?, ?, ?, ?)",
                ("S-DS-00824148349", self.client, "De Faccio Jesé", "00824148349", "Autore")
            )
            self.conn.execute(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati) VALUES (?, ?, ?, ?, ?)",
                ("S-DS-00824148055", self.client, "Novak Michèle", "00824148055", "Compositore")
            )
            self.conn.execute(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati) VALUES (?, ?, ?, ?, ?)",
                ("S-DS-01003544217", self.client, "Big Maff Edizioni", "01003544217", "Editore")
            )
            self.conn.execute(
                "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES (?, ?, ?, 'C', 'ownership', '', 2500, 2500, NULL)",
                (self.client, work_id, "S-DS-00824148349")
            )
            self.conn.execute(
                "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES (?, ?, ?, 'C', 'ownership', '', 2500, 2500, NULL)",
                (self.client, work_id, "S-DS-00824148055")
            )
            self.conn.execute(
                "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES (?, ?, ?, 'E', 'ownership', '', 5000, 5000, NULL)",
                (self.client, work_id, "S-DS-01003544217")
            )
            self.conn.execute(
                "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES (?, ?, ?, 'E', 'collection', '2136', 5000, 5000, NULL)",
                (self.client, work_id, "S-DS-01003544217")
            )

        res = build_cwr_v22_payload(
            conn=self.conn,
            client_id=self.client,
            work_ids=[work_id],
            sender_ipi="01003544217",
            sender_name="BIG MAFF EDIZIONI",
            recipient_society="SIAE"
        )
        content = res["content"]
        # Pure 7-bit ASCII
        self.assertTrue(all(ord(ch) <= 0x7E for ch in content))
        self.assertIn("CITTA D'ETOILES & FACADE", content)
        # Distinct 9-char IDs for colliding prefixes S-DS-0082...
        swr_lines = [l for l in content.splitlines() if l.startswith("SWR")]
        self.assertEqual(len(swr_lines), 2)
        self.assertNotEqual(swr_lines[0][19:28], swr_lines[1][19:28])
        # Matching 9-char ID between SPU and SPT for same publisher
        spu_line = next(l for l in content.splitlines() if l.startswith("SPU"))
        spt_line = next(l for l in content.splitlines() if l.startswith("SPT"))
        self.assertEqual(spu_line[19:28], spt_line[19:28])
        # Strict validator passes
        ok, _vn, _vv, diag = validate_cwr_payload(content)
        self.assertTrue(ok, diag)

        # Strict validator rejects non-ASCII and duplicate party_id9/role fail-closed
        ok_bad_ascii, _, _, diag_ascii = validate_cwr_payload(content.replace("CITTA", "CITTÀ"))
        self.assertFalse(ok_bad_ascii)
        self.assertIn("non-ASCII", diag_ascii)
        dup_swr = content.replace(swr_lines[1][19:28], swr_lines[0][19:28], 1)
        ok_dup, _, _, diag_dup = validate_cwr_payload(dup_swr)
        self.assertFalse(ok_dup)
        self.assertIn("collision", diag_dup)


if __name__ == "__main__":
    unittest.main()
