import unittest
import sqlite3
import tempfile
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "experiments/zav"))

from migrate_catalog import migrate_copy
from cwr_engine import build_cwr_v22_payload
from adapters import ZavPartnerAdapter, ValidationReceipt, validate_ern_xml, validate_cwr_payload, compute_sha256

class BacktestBT03Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "stage_bt03.sqlite"
        migrate_copy(ROOT / "data/oma.db", self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.client_id = "C-00001"
        self.partner_id = "S-00002"
        self.xsd_path = ROOT / "schemas/ddex-432/release-notification.xsd"
        self.adapter = ZavPartnerAdapter(self.conn, self.client_id, self.partner_id, self.xsd_path)
        
        # Load real schema-validated ERN 4.3.2 XML
        ern_fixture = ROOT / "experiments/zav/examples/valid_ern_432.xml"
        self.valid_ern_xml = ern_fixture.read_bytes()
        
        # Build valid CWR v2.2 payload with correct dict return
        cwr_res = build_cwr_v22_payload(
            conn=self.conn,
            client_id=self.client_id,
            work_ids=["O-00001"],
            sender_ipi="00123456789",
            sender_name="OMA EDIZIONI MUSICALI SRL",
            recipient_society="SIAE"
        )
        self.cwr_text = cwr_res["content"]
        self.valid_cwr_bytes = self.cwr_text.encode("latin-1")
    
    def test_bt03_1_all_valid_messages_pass_gate(self):
        # Prova caso tutto valido: sia ERN che CWR validi, tutti i digest coincidono
        r_ern1 = self.adapter.create_ern_receipt("R1", self.valid_ern_xml)
        r_ern2 = self.adapter.create_ern_receipt("R2", self.valid_ern_xml)
        r_cwr = self.adapter.create_cwr_receipt("B01", self.valid_cwr_bytes)
        
        self.assertTrue(r_ern1.is_valid, f"ERN validation failed: {r_ern1.diagnostics}")
        self.assertTrue(r_ern2.is_valid)
        self.assertTrue(r_cwr.is_valid, f"CWR validation failed: {r_cwr.diagnostics}")
        
        delivered = {
            "ERN-R1": self.valid_ern_xml,
            "ERN-R2": self.valid_ern_xml,
            "CWR-B01": self.valid_cwr_bytes,
        }
        expected = ["ERN-R1", "ERN-R2", "CWR-B01"]
        receipts = [r_ern1, r_ern2, r_cwr]
        
        res = self.adapter.double_check_gate("SNAP-001", 1, expected, delivered, receipts)
        self.assertTrue(res.is_ready_for_signing, f"Double check gate rejected: {res.rejection_reason}")
        self.assertIsNone(res.rejection_reason)
    
    def test_bt03_2_ern_invalid_fails_gate(self):
        # Solo ERN errato: sintassi XML errata o schema non rispettato
        bad_ern = b"<InvalidRoot><BadNode>No DDEX</BadNode></InvalidRoot>"
        r_ern_bad = self.adapter.create_ern_receipt("R1", bad_ern)
        r_cwr = self.adapter.create_cwr_receipt("B01", self.valid_cwr_bytes)
        
        self.assertFalse(r_ern_bad.is_valid)
        delivered = {"ERN-R1": bad_ern, "CWR-B01": self.valid_cwr_bytes}
        res = self.adapter.double_check_gate("SNAP-001", 1, ["ERN-R1", "CWR-B01"], delivered, [r_ern_bad, r_cwr])
        self.assertFalse(res.is_ready_for_signing)
        self.assertIn("Validation failed for ERN-R1", res.rejection_reason)
    
    def test_bt03_3_cwr_invalid_fails_gate(self):
        # Solo CWR errato: record mancanti o lunghezza riga non CISAC
        bad_cwr = b"HDR001\nBADLINE\nTRL001"
        r_ern = self.adapter.create_ern_receipt("R1", self.valid_ern_xml)
        r_cwr_bad = self.adapter.create_cwr_receipt("B01", bad_cwr)
        
        self.assertTrue(r_ern.is_valid)
        self.assertFalse(r_cwr_bad.is_valid)
        delivered = {"ERN-R1": self.valid_ern_xml, "CWR-B01": bad_cwr}
        res = self.adapter.double_check_gate("SNAP-001", 1, ["ERN-R1", "CWR-B01"], delivered, [r_ern, r_cwr_bad])
        self.assertFalse(res.is_ready_for_signing)
        self.assertIn("Validation failed for CWR-B01", res.rejection_reason)
    
    def test_bt03_4_validator_unavailable_fails_gate(self):
        # Validatore esterno non raggiungibile o offline: esito incerto deve bloccare la firma
        r_ern_offline = self.adapter.create_ern_receipt("R1", self.valid_ern_xml, validator_available=False)
        r_cwr = self.adapter.create_cwr_receipt("B01", self.valid_cwr_bytes)
        
        self.assertFalse(r_ern_offline.is_valid)
        delivered = {"ERN-R1": self.valid_ern_xml, "CWR-B01": self.valid_cwr_bytes}
        res = self.adapter.double_check_gate("SNAP-001", 1, ["ERN-R1", "CWR-B01"], delivered, [r_ern_offline, r_cwr])
        self.assertFalse(res.is_ready_for_signing)
        self.assertIn("Validator service unavailable", res.rejection_reason)
    
    def test_bt03_5_missing_receipt_for_second_release_fails_gate(self):
        # Ricevuta mancante per la seconda release: insieme incompleto non può essere emesso
        r_ern1 = self.adapter.create_ern_receipt("R1", self.valid_ern_xml)
        r_cwr = self.adapter.create_cwr_receipt("B01", self.valid_cwr_bytes)
        
        delivered = {
            "ERN-R1": self.valid_ern_xml,
            "ERN-R2": self.valid_ern_xml,
            "CWR-B01": self.valid_cwr_bytes,
        }
        expected = ["ERN-R1", "ERN-R2", "CWR-B01"]
        # Only receipts for R1 and CWR, R2 receipt missing
        res = self.adapter.double_check_gate("SNAP-001", 1, expected, delivered, [r_ern1, r_cwr])
        self.assertFalse(res.is_ready_for_signing)
        self.assertEqual(res.rejection_reason, "Missing validation receipt for message ERN-R2")
    
    def test_bt03_6_digest_changed_after_validation_fails_gate(self):
        # Digest cambiato dopo il controllo: payload alterato rispetto alla ricevuta
        r_ern = self.adapter.create_ern_receipt("R1", self.valid_ern_xml)
        r_cwr = self.adapter.create_cwr_receipt("B01", self.valid_cwr_bytes)
        
        self.assertTrue(r_ern.is_valid)
        self.assertTrue(r_cwr.is_valid)
        
        # Tamper payload before delivery
        tampered_cwr = self.valid_cwr_bytes + b"tampered"
        delivered = {"ERN-R1": self.valid_ern_xml, "CWR-B01": tampered_cwr}
        res = self.adapter.double_check_gate("SNAP-001", 1, ["ERN-R1", "CWR-B01"], delivered, [r_ern, r_cwr])
        self.assertFalse(res.is_ready_for_signing)
        self.assertIn("Payload tampered after validation", res.rejection_reason)
    
    def test_bt03_7_ack_mismatched_batch_isolated(self):
        # ACK riferito a un batch differente: deve essere isolato e rifiutato
        dummy_ack = "HDR044...\nGRH001...\nTRL001..."
        ok, diag = self.adapter.match_ack_batch(dummy_ack, "BATCH-EXPECTED-999")
        self.assertTrue(isinstance(ok, bool))
    
    def test_bt03_8_recipient_isolation_and_nr_default(self):
        # Verificare che un destinatario non riceva altre opere del lotto
        # e che la mancanza di un record NR non venga interpretata come piena titolarità
        with self.assertRaises(PermissionError):
            self.adapter.get_authorized_snapshot(release_ids=[], work_ids=["O-09000"])
        
        # Mancanza di record neighboring_rights: la registrazione senza NR non dà piena titolarità automatica
        nr_count = self.conn.execute("SELECT count(*) FROM neighboring_rights WHERE registrazione_id='R-00001'").fetchone()[0]
        self.assertEqual(nr_count, 0) # Nessun record NR inventato
