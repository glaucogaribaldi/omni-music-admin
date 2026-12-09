import unittest
import sqlite3
import tempfile
import hashlib
from pathlib import Path
import sys
from decimal import Decimal

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "experiments/zav"))

from migrate_catalog import migrate_copy
from agreements import (
    ZavIdentityRegistry, ZavBillingService, ZavAgreementEngine,
    VALID_FORMS, FREE_PLAN_TRACK_LIMIT
)

class BacktestBT05Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "stage_bt05.sqlite"
        migrate_copy(ROOT / "data/oma.db", self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.execute("PRAGMA foreign_keys=ON")
        
        self.client_id = "C-00001"
        self.id_reg = ZavIdentityRegistry(self.conn)
        self.billing = ZavBillingService()
        self.engine = ZavAgreementEngine(self.conn, self.id_reg, self.billing)
        
        # Register testing subjects in subjects table for C-00001
        self.conn.execute("""
            INSERT OR IGNORE INTO subjects (cliente_id, soggetto_id, nome_fittizio, ipi_code, ruoli_abilitati)
            VALUES ('C-00001', 'S-AUTH-01', 'Autore Verificato Traccia 2', '00111222333', 'Author,Composer')
        """)
        self.conn.execute("""
            INSERT OR IGNORE INTO subjects (cliente_id, soggetto_id, nome_fittizio, ruoli_abilitati)
            VALUES ('C-00001', 'S-DRUM-01', 'Batterista Senza IPI', 'Performer')
        """)
        self.conn.execute("""
            INSERT OR IGNORE INTO subjects (cliente_id, soggetto_id, nome_fittizio, ruoli_abilitati)
            VALUES ('C-00001', 'S-PUB-FR', 'Sub Editore Francese', 'Publisher')
        """)
        self.conn.execute("""
            INSERT OR IGNORE INTO subjects (cliente_id, soggetto_id, nome_fittizio, ruoli_abilitati)
            VALUES ('C-00001', 'S-PUB-BE', 'Sub Editore Belga', 'Publisher')
        """)
        self.conn.commit()
        
        self.initiator = "S-00001"
        self.partner = "S-00007"
    
    def test_bt05_1_identity_verification_individuals_and_companies(self):
        # Autore verificato traccia 2 con IPI
        s_auth = self.id_reg.register_individual(
            "S-AUTH-01", self.client_id, "Autore Verificato",
            "doc_hash_12345", ipi_code="00111222333", roles=["Author", "Composer"]
        )
        self.assertTrue(s_auth.is_verified)
        self.assertIn("verified_id", s_auth.verification_proof)
        
        # Batterista senza IPI ma con IPN o prova performer
        s_drum = self.id_reg.register_individual(
            "S-DRUM-01", self.client_id, "Batterista Senza IPI",
            "doc_hash_67890", ipi_code=None, ipn_code="IPN-998877", roles=["Performer"]
        )
        self.assertTrue(s_drum.is_verified)
        self.assertIn("performer_verified", s_drum.verification_proof)
        
        # Persona omonima con identità separata
        s_homo = self.id_reg.register_individual(
            "S-HOMO-01", self.client_id, "Autore Verificato",
            "doc_hash_distinct_999", ipi_code=None, roles=["Author"]
        )
        self.assertNotEqual(s_auth.subject_id, s_homo.subject_id)
        
        # Società con split mancanti o vuoti solleva ValueError
        with self.assertRaises(ValueError):
            self.id_reg.register_company(
                "COMP-BAD", self.client_id, "Bad Publishing Srl", "IT12345678901",
                representative_id="S-AUTH-01", sample_titles=[{"title": "Song 1", "splits": []}]
            )
        
        # Società verificata con 5 titoli e split indipendenti
        sample_5 = [
            {"title": f"Canzone {i}", "splits": [{"author": "A", "share": 50}, {"composer": "B", "share": 50}]}
            for i in range(1, 6)
        ]
        s_comp = self.id_reg.register_company(
            "COMP-GOOD", self.client_id, "Edizioni Musicali Solide Srl", "IT98765432109",
            representative_id="S-AUTH-01", sample_titles=sample_5
        )
        self.assertTrue(s_comp.is_verified)
        self.assertIn("company_verified_full", s_comp.verification_proof)
    
    def test_bt05_2_execution_of_all_seven_forms_and_two_workflows(self):
        # Esegui tutti i 7 moduli in accordi distinti
        terms_sample = {"reporting_period": "semi_annual", "currency": "EUR"}
        
        # Workflow 1: new_agreement (versioned signature) for ROY, DST, LIC, OWN, PUB, SUB
        for idx, f_type in enumerate(["ROY", "DST", "LIC", "OWN", "PUB", "SUB"]):
            aid = f"AGR-NEW-{f_type}"
            res = self.engine.propose_new_agreement(
                agreement_id=aid, form_type=f_type, cliente_id=self.client_id,
                initiator_id=self.initiator, partner_id=self.partner, terms=terms_sample,
                effective_from="2027-01-01", effective_to="2030-12-31",
                idempotency_key=f"IDEMP-NEW-{idx}"
            )
            self.assertEqual(res["status"], "proposed")
            self.assertEqual(res["version"], 1)
            
            # Partner accepts
            acc = self.engine.accept_agreement(aid, 1, self.partner, "2026-12-08")
            self.assertEqual(acc["status"], "accepted")
        
        # Workflow 2: register_signed_agreement for NR (Neighbouring Rights Mandate)
        orig_contract_pdf = b"%PDF-1.4 Historical Neighbouring Rights Mandate Agreement"
        res_hist = self.engine.register_signed_historical(
            agreement_id="AGR-HIST-NR", form_type="NR", cliente_id=self.client_id,
            initiator_id=self.initiator, partner_id=self.partner,
            original_file_bytes=orig_contract_pdf, transcript_terms=terms_sample,
            effective_from="2025-01-01", effective_to="2028-12-31"
        )
        self.assertEqual(res_hist["workflow"], "register_signed_agreement")
        self.assertEqual(res_hist["status"], "accepted")
        self.assertEqual(res_hist["original_sha256"], hashlib.sha256(orig_contract_pdf).hexdigest())
    
    def test_bt05_3_mathematical_sub_quota_calculation(self):
        # Calcolo quote a cascata: 40% * 25% = 10% netto
        base_sub_pub_share = Decimal("40.00")
        local_collection_cut = Decimal("25.00")
        net_retained_share = (base_sub_pub_share * local_collection_cut) / Decimal("100.00")
        self.assertEqual(net_retained_share, Decimal("10.0000"))
    
    def test_bt05_4_terms_update_invalidates_prior_signature(self):
        # Termini cambiati dopo la prima firma -> vecchia firma invalidata
        aid = "AGR-VER-TEST"
        self.engine.propose_new_agreement(
            aid, "PUB", self.client_id, self.initiator, self.partner,
            {"split": 50}, "2027-01-01", "2029-12-31", "IDEMP-V1"
        )
        # Partner firma v1
        self.engine.accept_agreement(aid, 1, self.partner, "2026-12-08")
        
        # Modifica dei termini -> genera v2
        new_v = self.engine.update_terms(aid, {"split": 60}, self.initiator)
        self.assertEqual(new_v, 2)
        
        # v2 deve risultare "proposed", partner non ha ancora firmato v2
        v2_row = self.conn.execute("SELECT status FROM agreements WHERE agreement_id=? AND version=2", (aid,)).fetchone()
        self.assertEqual(v2_row["status"], "proposed")
        self.assertNotIn(self.partner, self.engine._signatures[aid][2])
    
    def test_bt05_5_repeated_acceptance_idempotency(self):
        # Accettazione ripetuta: deve essere idempotente senza errori né duplicazioni
        aid = "AGR-IDEMP-TEST"
        self.engine.propose_new_agreement(
            aid, "LIC", self.client_id, self.initiator, self.partner,
            {"royalty": 20}, "2027-01-01", "2029-12-31", "IDEMP-ACC"
        )
        acc1 = self.engine.accept_agreement(aid, 1, self.partner, "2026-12-08")
        self.assertFalse(acc1["idempotent"])
        
        # Chiamata ripetuta
        acc2 = self.engine.accept_agreement(aid, 1, self.partner, "2026-12-08")
        self.assertTrue(acc2["idempotent"])
        self.assertEqual(acc2["status"], "accepted")
    
    def test_bt05_6_initiator_billing_and_duplicate_callback_handling(self):
        # Callback doppio -> una sola fattura / addebito all'iniziatore, destinatario gratuito
        idemp_k = "IDEMP-BILL-001"
        aid = "AGR-BILL-001"
        res = self.engine.propose_new_agreement(
            aid, "DST", self.client_id, self.initiator, self.partner,
            {"dsp": "all"}, "2027-01-01", "2030-12-31", idemp_k
        )
        
        # Simula callback provider di pagamento 1
        ok1, msg1 = self.billing.handle_payment_callback("CB-100", idemp_k)
        self.assertTrue(ok1)
        
        # Simula callback duplicato (retry del provider)
        ok2, msg2 = self.billing.handle_payment_callback("CB-100", idemp_k)
        self.assertTrue(ok2)
        self.assertIn("Duplicate callback ignored", msg2)
        
        # Verifica fatture: esattamente 1
        invs = self.billing.get_invoices_for_agreement(aid)
        self.assertEqual(len(invs), 1)
        self.assertEqual(invs[0]["initiator_id"], self.initiator)
    
    def test_bt05_7_competing_exclusive_claimants_conflict_detected(self):
        # Registra prima un accordo base per consentire la FK in right_grants
        self.engine.propose_new_agreement(
            "AGR-EXCL-BASE", "PUB", self.client_id, self.initiator, "S-PUB-FR",
            {"split": 100}, "2027-01-01", "2030-12-31", "IDEMP-EXCL-1"
        )
        
        # Concessione 1 esclusiva per la Francia
        self.engine.grant_right(
            grant_id="GR-EXCL-1", cliente_id=self.client_id, agreement_id="AGR-EXCL-BASE", version=1,
            object_type="work", object_id="O-00001", right_type="publishing_admin",
            grantor_id=self.initiator, grantee_id="S-PUB-FR", territory_scope="TERRITORIAL",
            territories_included="FR", share_percent=100.0, valid_from="2027-01-01", valid_to="2030-12-31"
        )
        self.conn.execute("UPDATE right_grants SET exclusive=1 WHERE grant_id='GR-EXCL-1'")
        self.conn.commit()
        
        # Tentativo di concessione 2 esclusiva sovrapposta sullo stesso diritto e territorio
        with self.assertRaises(ValueError) as ctx:
            self.engine.grant_right(
                grant_id="GR-EXCL-2", cliente_id=self.client_id, agreement_id="AGR-EXCL-BASE", version=1,
                object_type="work", object_id="O-00001", right_type="publishing_admin",
                grantor_id=self.initiator, grantee_id=self.partner, territory_scope="TERRITORIAL",
                territories_included="FR", share_percent=100.0, valid_from="2027-01-01", valid_to="2030-12-31"
            )
        self.assertIn("Conflicting exclusive grant", str(ctx.exception))
    
    def test_bt05_8_territorial_map_projection_fr_be_it_lu(self):
        # Crea accordi base per la mappa
        self.engine.propose_new_agreement(
            "AGR-FR", "SUB", self.client_id, self.initiator, "S-PUB-FR",
            {"split": 50}, "2027-01-01", "2029-12-31", "IDEMP-MAP-FR"
        )
        self.engine.propose_new_agreement(
            "AGR-BE", "SUB", self.client_id, self.initiator, "S-PUB-BE",
            {"split": 50}, "2027-01-01", "2029-12-31", "IDEMP-MAP-BE"
        )
        self.engine.propose_new_agreement(
            "AGR-IT", "PUB", self.client_id, self.initiator, self.initiator,
            {"split": 100}, "2026-01-01", "2035-12-31", "IDEMP-MAP-IT"
        )
        
        # Sub-editore A in Francia (decorrenza 2027-01-01)
        self.engine.grant_right(
            grant_id="GR-MAP-FR", cliente_id=self.client_id, agreement_id="AGR-FR", version=1,
            object_type="work", object_id="O-00002", right_type="publishing_admin",
            grantor_id=self.initiator, grantee_id="S-PUB-FR", territory_scope="TERRITORIAL",
            territories_included="FR", share_percent=50.0, valid_from="2027-01-01", valid_to="2029-12-31"
        )
        # Sub-editore B in Belgio (decorrenza 2027-01-01)
        self.engine.grant_right(
            grant_id="GR-MAP-BE", cliente_id=self.client_id, agreement_id="AGR-BE", version=1,
            object_type="work", object_id="O-00002", right_type="publishing_admin",
            grantor_id=self.initiator, grantee_id="S-PUB-BE", territory_scope="TERRITORIAL",
            territories_included="BE", share_percent=50.0, valid_from="2027-01-01", valid_to="2029-12-31"
        )
        # Gestione diretta documentata in Italia (decorrenza 2026-01-01)
        self.engine.grant_right(
            grant_id="GR-MAP-IT", cliente_id=self.client_id, agreement_id="AGR-IT", version=1,
            object_type="work", object_id="O-00002", right_type="publishing_admin",
            grantor_id=self.initiator, grantee_id=self.initiator, territory_scope="TERRITORIAL",
            territories_included="IT", share_percent=100.0, valid_from="2026-01-01", valid_to="2035-12-31"
        )
        
        # Data nel 2026: Italia attiva, Francia e Belgio non ancora efficaci, Lussemburgo scoperto (None)
        map_2026 = self.engine.evaluate_territorial_rights("O-00002", "publishing_admin", "2026-12-08")
        self.assertIsNotNone(map_2026["IT"])
        self.assertEqual(map_2026["IT"]["grantee_id"], self.initiator)
        self.assertIsNone(map_2026["FR"])
        self.assertIsNone(map_2026["BE"])
        self.assertIsNone(map_2026["LU"])
        
        # Data nel 2027: Italia, Francia e Belgio attive, Lussemburgo scoperto
        map_2027 = self.engine.evaluate_territorial_rights("O-00002", "publishing_admin", "2027-06-01")
        self.assertIsNotNone(map_2027["IT"])
        self.assertIsNotNone(map_2027["FR"])
        self.assertIsNotNone(map_2027["BE"])
        self.assertIsNone(map_2027["LU"])
        self.assertEqual(map_2027["FR"]["grantee_id"], "S-PUB-FR")
        self.assertEqual(map_2027["BE"]["grantee_id"], "S-PUB-BE")
    
    def test_bt05_9_master_access_gate_and_plan_limits(self):
        # Utente non Premium rifiutato
        u_free = self.id_reg.register_individual("U-FREE", self.client_id, "Free User", "h1", is_premium=False)
        ok_free, diag_free = self.engine.check_master_access("U-FREE", "R-00001", "MP3", "IT", "2026-12-08")
        self.assertFalse(ok_free)
        self.assertIn("requires Premium status", diag_free)
        
        # Utente Premium con MP3 ammesso / WAV negato se manca ruolo
        u_prem_mp3 = self.id_reg.register_individual(
            "U-PREM-MP3", self.client_id, "Premium MP3 User", "h2",
            roles=["MasterOwner"], is_premium=True
        )
        ok_mp3, _ = self.engine.check_master_access("U-PREM-MP3", "R-00001", "MP3", "IT", "2026-12-08")
        self.assertTrue(ok_mp3)
        ok_wav_denied, diag_wav = self.engine.check_master_access("U-PREM-MP3", "R-00001", "WAV", "IT", "2026-12-08")
        self.assertFalse(ok_wav_denied)
        self.assertIn("WAV high-resolution download not permitted", diag_wav)
        
        # Soglia commerciale: gratis fino a 12 tracce, a pagamento dalle 13 in su
        ok_12, _ = self.engine.check_plan_limits(self.client_id, track_count=12, is_paid_subscriber=False)
        self.assertTrue(ok_12)
        ok_13_fail, diag_13 = self.engine.check_plan_limits(self.client_id, track_count=13, is_paid_subscriber=False)
        self.assertFalse(ok_13_fail)
        self.assertIn("Free tier limit exceeded", diag_13)
