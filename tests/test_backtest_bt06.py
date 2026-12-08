import unittest
import sqlite3
import tempfile
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "experiments/zav"))

from migrate_catalog import migrate_copy
from disputes import ZavDisputeManager

class BacktestBT06Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "stage_bt06.sqlite"
        migrate_copy(ROOT / "data/oma.db", self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.execute("PRAGMA foreign_keys=ON")
        
        self.manager = ZavDisputeManager(self.conn)
        self.client_id = "C-00001"
        self.initiator = "S-00001"
        self.claimant_b = "S-00007"
        self.claimant_c = "S-PUB-BE"
    
    def test_bt06_1_targeted_suspension_without_freezing_catalog(self):
        # Due rivendicazioni sui medesimi 10 punti in Belgio:
        # Apertura senza blocco automatico del catalogo, sospensione dei soli 10 punti
        self.manager.register_premium_reachability_consent(self.initiator, "v2026.1")
        
        evidence_pdf = b"%PDF-1.4 Evidence of Belgian sub-publishing contract 2026"
        case = self.manager.open_dispute(
            case_id="CASE-BE-01",
            client_id=self.client_id,
            initiator_id=self.initiator,
            is_initiator_premium=True,
            object_type="work",
            object_id="O-00001",
            right_type="publishing_admin",
            territories=["BE"],
            period_from="2026-01-01",
            period_to="2028-12-31",
            disputed_share=10.0, # Solo 10 punti percentuali in contestazione
            all_interested_parties=[self.initiator, self.claimant_b],
            evidence_doc_bytes=evidence_pdf
        )
        self.assertEqual(case.status, "open")
        self.assertEqual(case.disputed_share, 10.0)
        self.assertTrue(case.suspension_active)
        
        # I restanti 90 punti del catalogo rimangono attivi e non bloccati
        log = self.manager._action_logs[-1]
        self.assertEqual(log["catalog_unfrozen_share"], 90.0)
    
    def test_bt06_2_reachability_consent_and_stranger_attempts(self):
        # Utente non Premium o senza consenso di reperibilità non può aprire contestazioni
        with self.assertRaises(PermissionError) as ctx1:
            self.manager.open_dispute(
                case_id="CASE-NO-PREM", client_id=self.client_id, initiator_id="S-STRANGER",
                is_initiator_premium=False, object_type="work", object_id="O-00001", right_type="publishing_admin",
                territories=["IT"], period_from="2027-01-01", period_to=None, disputed_share=10.0,
                all_interested_parties=["S-STRANGER"], evidence_doc_bytes=b"doc"
            )
        self.assertIn("requires Premium tier account", str(ctx1.exception))
        
        # Utente Premium senza aver accettato la clausola di reperibilità
        with self.assertRaises(PermissionError) as ctx2:
            self.manager.open_dispute(
                case_id="CASE-NO-CONSENT", client_id=self.client_id, initiator_id="S-00007",
                is_initiator_premium=True, object_type="work", object_id="O-00001", right_type="publishing_admin",
                territories=["IT"], period_from="2027-01-01", period_to=None, disputed_share=10.0,
                all_interested_parties=["S-00007"], evidence_doc_bytes=b"doc"
            )
        self.assertIn("must accept the Premium reachability rule", str(ctx2.exception))
    
    def test_bt06_3_chat_does_not_transfer_rights_and_free_counterparty(self):
        # Controparte gratuita partecipa alla stanza; i messaggi chat non trasferiscono quote
        self.manager.register_premium_reachability_consent(self.initiator)
        case = self.manager.open_dispute(
            case_id="CASE-CHAT", client_id=self.client_id, initiator_id=self.initiator,
            is_initiator_premium=True, object_type="work", object_id="O-00001", right_type="publishing_admin",
            territories=["BE"], period_from="2026-01-01", period_to=None, disputed_share=10.0,
            all_interested_parties=[self.initiator, self.claimant_b], evidence_doc_bytes=b"proof"
        )
        
        # Post message da parte della controparte gratuita
        msg = self.manager.post_message("CASE-CHAT", self.claimant_b, "Confermo che siamo d'accordo su 5% ciascuno.")
        self.assertEqual(msg["sender_id"], self.claimant_b)
        
        # La chat non ha cambiato lo stato della contestazione né ha mutato le quote
        self.assertEqual(case.status, "open")
        self.assertEqual(len(self.manager._proposals["CASE-CHAT"]), 0)
        
        # Tentativo da estraneo non autorizzato viene respinto
        with self.assertRaises(PermissionError):
            self.manager.post_message("CASE-CHAT", "S-ESTRANEO", "Messaggio illegale")
    
    def test_bt06_4_counterproposal_invalidates_prior_approvals(self):
        # Controproposta che invalida le precedenti conferme
        self.manager.register_premium_reachability_consent(self.initiator)
        self.manager.open_dispute(
            case_id="CASE-PROPS", client_id=self.client_id, initiator_id=self.initiator,
            is_initiator_premium=True, object_type="work", object_id="O-00001", right_type="publishing_admin",
            territories=["BE"], period_from="2027-01-01", period_to=None, disputed_share=10.0,
            all_interested_parties=[self.initiator, self.claimant_b], evidence_doc_bytes=b"proof"
        )
        
        # Proposta v1: 7% a initiator, 3% a claimant_b
        p1 = self.manager.submit_proposal("CASE-PROPS", self.initiator, {self.initiator: 7.0, self.claimant_b: 3.0}, "future", "2027-01-01")
        self.assertEqual(p1.version, 1)
        self.assertEqual(p1.status, "pending")
        
        # Claimant B invia una controproposta v2 (50/50 sui 10 punti: 5% e 5%)
        p2 = self.manager.submit_proposal("CASE-PROPS", self.claimant_b, {self.initiator: 5.0, self.claimant_b: 5.0}, "future", "2027-01-01")
        self.assertEqual(p2.version, 2)
        
        # La proposta v1 precedente è ora "superseded"
        self.assertEqual(p1.status, "superseded")
        
        # Tentativo di approvare la vecchia v1 viene respinto
        with self.assertRaises(ValueError) as ctx:
            self.manager.approve_proposal("CASE-PROPS", 1, self.claimant_b)
        self.assertIn("superseded by a newer counterproposal", str(ctx.exception))
    
    def test_bt06_5_missing_co_claimant_blocks_settlement(self):
        # Partecipante mancante: se ci sono 3 parti interessate, 2 approvazioni non bastano
        self.manager.register_premium_reachability_consent(self.initiator)
        self.manager.open_dispute(
            case_id="CASE-3PARTIES", client_id=self.client_id, initiator_id=self.initiator,
            is_initiator_premium=True, object_type="work", object_id="O-00001", right_type="publishing_admin",
            territories=["BE"], period_from="2027-01-01", period_to=None, disputed_share=10.0,
            all_interested_parties=[self.initiator, self.claimant_b, self.claimant_c], evidence_doc_bytes=b"proof"
        )
        
        # Proposta approvata da initiator e claimant_b
        p = self.manager.submit_proposal("CASE-3PARTIES", self.initiator, {self.initiator: 4.0, self.claimant_b: 3.0, self.claimant_c: 3.0}, "future", "2027-01-01")
        res_b = self.manager.approve_proposal("CASE-3PARTIES", 1, self.claimant_b)
        self.assertEqual(res_b["status"], "in_negotiation")
        self.assertIn(self.claimant_c, res_b["pending_parties"])
        
        # Silenzio del terzo partecipante: il caso NON si chiude unilateralmente
        self.assertEqual(self.manager._cases["CASE-3PARTIES"].status, "in_negotiation")
    
    def test_bt06_6_double_click_idempotency_and_rejection(self):
        # Doppio clic su approvazione gestito in modo idempotente
        self.manager.register_premium_reachability_consent(self.initiator)
        self.manager.open_dispute(
            case_id="CASE-IDEMP", client_id=self.client_id, initiator_id=self.initiator,
            is_initiator_premium=True, object_type="work", object_id="O-00001", right_type="publishing_admin",
            territories=["BE"], period_from="2027-01-01", period_to=None, disputed_share=10.0,
            all_interested_parties=[self.initiator, self.claimant_b], evidence_doc_bytes=b"proof"
        )
        self.manager.submit_proposal("CASE-IDEMP", self.initiator, {self.initiator: 5.0, self.claimant_b: 5.0}, "future", "2027-01-01")
        
        app1 = self.manager.approve_proposal("CASE-IDEMP", 1, self.claimant_b)
        self.assertEqual(app1["status"], "settled")
        self.assertFalse(app1["idempotent"])
        
        # Secondo clic
        app2 = self.manager.approve_proposal("CASE-IDEMP", 1, self.claimant_b)
        self.assertEqual(app2["status"], "settled")
        self.assertTrue(app2["idempotent"])
        
        # Rifiuto esplicito
        rej_case = self.manager.open_dispute(
            case_id="CASE-REJ", client_id=self.client_id, initiator_id=self.initiator,
            is_initiator_premium=True, object_type="work", object_id="O-00001", right_type="publishing_admin",
            territories=["BE"], period_from="2027-01-01", period_to=None, disputed_share=10.0,
            all_interested_parties=[self.initiator, self.claimant_b], evidence_doc_bytes=b"proof"
        )
        self.manager.submit_proposal("CASE-REJ", self.initiator, {self.initiator: 10.0, self.claimant_b: 0.0}, "future", "2027-01-01")
        rej = self.manager.reject_proposal("CASE-REJ", 1, self.claimant_b, "Quote inaccettabili")
        self.assertEqual(rej["status"], "rejected")
    
    def test_bt06_7_future_agreement_vs_retroactive_adjustment_instruction(self):
        # Accordo futuro lascia intatto il passato; accordo retroattivo genera istruzione di rettifica per BT07
        self.manager.register_premium_reachability_consent(self.initiator)
        
        # Caso 1: Accordo futuro
        self.manager.open_dispute(
            case_id="CASE-FUTURE", client_id=self.client_id, initiator_id=self.initiator,
            is_initiator_premium=True, object_type="work", object_id="O-00001", right_type="publishing_admin",
            territories=["BE"], period_from="2028-01-01", period_to=None, disputed_share=10.0,
            all_interested_parties=[self.initiator, self.claimant_b], evidence_doc_bytes=b"proof"
        )
        self.manager.submit_proposal("CASE-FUTURE", self.initiator, {self.initiator: 6.0, self.claimant_b: 4.0}, "future", "2028-01-01")
        res_fut = self.manager.approve_proposal("CASE-FUTURE", 1, self.claimant_b)
        self.assertEqual(res_fut["status"], "settled")
        self.assertIsNone(res_fut["adjustment_instruction"]) # Nessuna rettifica contabile passata
        
        # Caso 2: Accordo retroattivo sul periodo storico (dal 2024)
        self.manager.open_dispute(
            case_id="CASE-RETRO", client_id=self.client_id, initiator_id=self.initiator,
            is_initiator_premium=True, object_type="work", object_id="O-00001", right_type="publishing_admin",
            territories=["BE"], period_from="2024-01-01", period_to="2026-12-31", disputed_share=10.0,
            all_interested_parties=[self.initiator, self.claimant_b], evidence_doc_bytes=b"proof"
        )
        self.manager.submit_proposal("CASE-RETRO", self.initiator, {self.initiator: 5.0, self.claimant_b: 5.0}, "retroactive", "2024-01-01")
        res_retro = self.manager.approve_proposal("CASE-RETRO", 1, self.claimant_b)
        self.assertEqual(res_retro["status"], "settled")
        
        # Deve aver generato un'istruzione di rettifica contabile per il ledger (interfaccia verso Fase 7)
        adj = res_retro["adjustment_instruction"]
        self.assertIsNotNone(adj)
        self.assertEqual(adj["case_id"], "CASE-RETRO")
        self.assertEqual(adj["action_required"], "LEDGER_ADJUSTMENT_POSTING")
        self.assertEqual(adj["retroactive_from"], "2024-01-01")
        self.assertEqual(adj["settled_shares"], {self.initiator: 5.0, self.claimant_b: 5.0})
        
        # Verifica che l'istruzione è presente nell'elenco globale pronto per BT07
        all_adjs = self.manager.get_adjustment_instructions()
        self.assertEqual(len(all_adjs), 1)
        self.assertEqual(all_adjs[0]["case_id"], "CASE-RETRO")
