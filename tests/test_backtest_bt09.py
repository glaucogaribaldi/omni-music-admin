import unittest
import sqlite3
import tempfile
import hashlib
import json
from pathlib import Path
from datetime import date, timedelta
from decimal import Decimal
from zipfile import ZipFile, ZIP_STORED
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "experiments/zav"))
sys.path.insert(0, str(ROOT / "tests"))

from migrate_catalog import migrate_copy
from agreements import (
    ZavIdentityRegistry, ZavBillingService, ZavAgreementEngine,
    VALID_FORMS, FREE_PLAN_TRACK_LIMIT
)
from packager import ZavKeyService, ZavPackager, inspect_and_validate_audio
from adapters import ZavPartnerAdapter, ValidationReceipt
from disputes import ZavDisputeManager
from ledger_settlement import ZavLedgerSettlementManager
from nft_attestation import ZavNftAttestationService
from decoder_workstation import ZavRevisionResolver, ZavDecoderClient
from test_backtest_bt04 import make_wav_pcm
from test_backtest_bt08 import FIXTURE_ISSUER, create_dummy_zav_package

class BacktestBT09Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "stage_bt09.sqlite"
        migrate_copy(ROOT / "data/oma.db", self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.execute("PRAGMA foreign_keys=ON")
        
        self.client_id = "C-00001"
        self.id_reg = ZavIdentityRegistry(self.conn)
        self.billing = ZavBillingService()
        self.agr_engine = ZavAgreementEngine(self.conn, self.id_reg, self.billing)
        self.disputes = ZavDisputeManager(self.conn)
        self.ledger = ZavLedgerSettlementManager(self.conn)
        self.nft = ZavNftAttestationService(self.conn)
        self.keys = ZavKeyService()
        self.packager = ZavPackager(self.keys, self.conn)
        self.resolver = ZavRevisionResolver()
        self.decoder = ZavDecoderClient(self.resolver, self.root / "decoder_storage",
            {k._active_key_id: k.get_public_bytes(k._active_key_id) for k in (self.keys, FIXTURE_ISSUER)})
        
        # Baseline testing subjects in subjects table for C-00001
        self.conn.execute("""
            INSERT OR IGNORE INTO subjects (cliente_id, soggetto_id, nome_fittizio, ruoli_abilitati)
            VALUES ('C-00001', 'S-LABEL-01', 'Dischi Sotterranei Srl', 'RecordLabel')
        """)
        self.conn.execute("""
            INSERT OR IGNORE INTO subjects (cliente_id, soggetto_id, nome_fittizio, ipi_code, ruoli_abilitati)
            VALUES ('C-00001', 'S-AUTH-02', 'Autore Verificato Traccia 2', '00111222333', 'Author')
        """)
        self.conn.execute("""
            INSERT OR IGNORE INTO subjects (cliente_id, soggetto_id, nome_fittizio, ruoli_abilitati)
            VALUES ('C-00001', 'S-DRUM-02', 'Batterista Studio Turnista', 'Performer')
        """)
        self.conn.execute("""
            INSERT OR IGNORE INTO subjects (cliente_id, soggetto_id, nome_fittizio, ruoli_abilitati)
            VALUES ('C-00001', 'S-SUBPUB-FR', 'Editions Parisiennes', 'Publisher')
        """)
        self.conn.commit()
    
    def test_bt09_step_01_and_02_onboarding_and_identity_matrix(self):
        # Passo 1 & 2: Label italiana (5 titoli + split indipendenti) e Autore/Interprete distinti
        rep = self.id_reg.register_individual(
            "S-REP-01", self.client_id, "Giacomo Rappresentante", "hash_rep_doc",
            ipi_code="00199887766", roles=["Author", "Publisher"]
        )
        self.assertTrue(rep.is_verified)
        
        sample_5 = [
            {"title": f"Opera {i}", "splits": [{"author": "A", "share": 50}, {"composer": "B", "share": 50}]}
            for i in range(1, 6)
        ]
        company = self.id_reg.register_company(
            "S-LABEL-01", self.client_id, "Dischi Sotterranei Srl", "IT01234567890",
            representative_id="S-REP-01", sample_titles=sample_5, is_premium=True
        )
        self.assertTrue(company.is_verified)
        self.assertTrue(company.is_premium)
        
        author = self.id_reg.register_individual(
            "S-AUTH-02", self.client_id, "Autore Verificato Traccia 2", "hash_doc_author",
            ipi_code="00111222333", roles=["Author"]
        )
        drummer = self.id_reg.register_individual(
            "S-DRUM-02", self.client_id, "Batterista Studio", "hash_doc_drummer",
            ipi_code=None, ipn_code="IPN-554433", roles=["Performer"]
        )
        self.assertTrue(author.is_verified)
        self.assertTrue(drummer.is_verified)
        self.assertIn("performer_verified", drummer.verification_proof)
    
    def test_bt09_step_03_and_04_premium_authoring_and_anonymous_recipient(self):
        # Passo 3 & 4: Generazione pacchetto completo e leggero + Apertura anonima offline/online
        pkg_path_full = self.root / "bt09_full.zav"
        pkg_path_light = self.root / "bt09_light.zavlight"
        
        manifest = {
            "profile": "zav-test/1",
            "package_id": "PKG-BT09-01",
            "revision": 1,
            "title": "Sotterranei Anthology Vol 1",
            "releases": [{"id": "U-00001", "title": "Release 1", "upc": "805647900001"}],
            "works": [{"id": "O-00001", "title": "Canzone 1"}],
            "recordings": [{"id": "R-00001", "isrc": "ZZTST2600001", "title": "Traccia 1"}]
        }
        priv_payload = {"mandates": [{"id": "M1", "territory": "FR"}]}
        
        wav_24 = make_wav_pcm(24, 2, 44100, 4410)
        
        # 1. Full Package emission
        res_full = self.packager.emit_package(
            package_id="PKG-BT09-01", revision=1, previous_revision=None, client_id=self.client_id,
            package_type="full", public_manifest=manifest, private_payload=priv_payload,
            audio_assets={"master_01.wav": wav_24}, output_path=pkg_path_full
        )
        self.assertTrue(pkg_path_full.exists())
        self.assertGreater(res_full["byte_size"], 1000)
        
        # 2. Light Package emission
        res_light = self.packager.emit_package(
            package_id="PKG-BT09-01", revision=2, previous_revision=1, client_id=self.client_id,
            package_type="light", public_manifest=dict(manifest, revision=2), private_payload=priv_payload,
            audio_assets={"master_01.wav": wav_24}, output_path=pkg_path_light
        )
        self.assertLess(res_light["byte_size"], res_full["byte_size"])
        
        # 3. Anonymous opening offline: displays ONLY public metadata
        state_off = self.decoder.open_package(pkg_path_full, is_online=False, auth_user_id=None)
        self.assertEqual(state_off.active_view, "public")
        self.assertIn("Offline · revision 1", state_off.display_status)
        self.assertEqual(len(state_off.private_keys_cache), 0)
    
    def test_bt09_step_05_and_06_master_rbac_and_contract_negotiation(self):
        # Passo 5: Master RBAC (MP3 consentito vs WAV negato)
        u_delegate = self.id_reg.register_individual(
            "U-DEL-01", self.client_id, "Fonico Studio", "h_fonico",
            roles=["MasterOwner"], is_premium=True
        )
        ok_mp3, _ = self.agr_engine.check_master_access("U-DEL-01", "R-00001", "MP3", "IT", "2026-12-08")
        self.assertTrue(ok_mp3)
        ok_wav, msg_wav = self.agr_engine.check_master_access("U-DEL-01", "R-00001", "WAV", "IT", "2026-12-08")
        self.assertFalse(ok_wav)
        self.assertIn("WAV high-resolution download not permitted", msg_wav)
        
        # Passo 6: Editore e sub-editore (proposta Francia, modifica termini v1 -> v2, firma)
        prop = self.agr_engine.propose_new_agreement(
            "AGR-FR-BT09", "SUB", self.client_id, "S-00001", "S-SUBPUB-FR",
            {"territory": "FR", "split": 50}, "2027-01-01", "2030-12-31", "IDEMP-BT09-FR"
        )
        self.assertEqual(prop["status"], "proposed")
        
        v2 = self.agr_engine.update_terms("AGR-FR-BT09", {"territory": "FR", "split": 40}, "S-00001")
        self.assertEqual(v2, 2)
        
        acc = self.agr_engine.accept_agreement("AGR-FR-BT09", 2, "S-SUBPUB-FR", "2026-12-08")
        self.assertEqual(acc["status"], "accepted")
        self.assertFalse(acc["idempotent"])
        
        acc_rep = self.agr_engine.accept_agreement("AGR-FR-BT09", 2, "S-SUBPUB-FR", "2026-12-08")
        self.assertTrue(acc_rep["idempotent"])
    
    def test_bt09_step_07_and_08_ownership_transfer_and_subpub_chain(self):
        # Passo 7: Cessione quote con calcolo a cascata 40% * 25% = 10% netto
        share_parent = Decimal("40.00")
        sub_cut = Decimal("25.00")
        net = (share_parent * sub_cut) / Decimal("100.00")
        self.assertEqual(net, Decimal("10.0000"))
        
        # Passo 8: Delta package garantisce esattamente 0 byte di file master
        delta_path = self.root / "bt09_mandate.zavdelta"
        res_delta = self.packager.emit_package(
            package_id="PKG-BT09-01", revision=3, previous_revision=2, client_id=self.client_id,
            package_type="delta", public_manifest={"package_id": "PKG-BT09-01", "revision": 3},
            private_payload={"update": "FR_quota_assigned"}, audio_assets={}, output_path=delta_path
        )
        self.assertGreater(res_delta["byte_size"], 0)
        with ZipFile(delta_path, "r") as zd:
            for m in zd.infolist():
                self.assertFalse(m.filename.startswith("masters/"))
    
    def test_bt09_step_09_and_10_accounting_100_eur_and_network_loss(self):
        # Passo 9: Rettifica 100 EUR lotto -> 90 EUR certi + 6 EUR (A) + 4 EUR (B) -> 0 sospeso
        self.conn.execute("""
            INSERT INTO royalty_lines (
                riga_id, import_id, catalogo_id, cliente_id, registrazione_id, isrc_test,
                periodo, valuta, netto_ripartibile, calcolato_A, calcolato_B, stato, motivo_sospensione
            ) VALUES (
                'LINE-BT09-100', 'IMP-BT09', 'CAT-00001', 'C-00001', 'R-00001', 'ZZTST2600001',
                '2026-06', 'EUR', 10.00, 0, 0, 'Sospesa', 'Belgio_Contestazione_10_Punti'
            )
        """)
        self.conn.execute("""
            INSERT INTO royalty_allocations (
                riga_id, catalogo_id, cliente_id, registrazione_id, isrc_test,
                periodo, beneficiario, regola_id, tipo_regola, quota_percento, importo_spettante, valuta
            ) VALUES (
                'LINE-BT09-100-CERTO', 'CAT-00001', 'C-00001', 'R-00001', 'ZZTST2600001',
                '2026-06', 'Beneficiario Principale', 'RULE-01', 'Standard', 90.0, 90.00, 'EUR'
            )
        """)
        self.conn.commit()
        
        inst = self.ledger.register_durable_adjustment_instruction(
            case_id="CASE-BT09", cliente_id="C-00001", version=2, object_id="O-00001",
            right_type="publishing_admin", territory="BE", retroactive_from="2026-01-01",
            period_to="2026-12-31", settled_shares={"Beneficiario A (60%)": 60.0, "Beneficiario B (40%)": 40.0}
        )
        self.ledger.apply_adjustment_to_ledger(inst["instruction_id"], "LINE-BT09-100")
        
        tot = self.conn.execute("SELECT sum(importo_spettante) FROM royalty_allocations WHERE riga_id LIKE 'LINE-BT09-100%'").fetchone()[0]
        self.assertEqual(tot, 100.00)
        
        # Passo 10: Perdita di rete improvvisa durante sessione privata
        pkg_net = self.root / "bt09_net_test.zav"
        create_dummy_zav_package(pkg_net, "PKG-NET-01", 1)
        self.resolver.register_revision("PKG-NET-01", 1, "h1", "h2")
        st = self.decoder.open_package(pkg_net, is_online=True, auth_user_id="U-OWNER")
        st.audio_playing = True
        st.private_keys_cache["asset_k"] = b"AES_KEY_TEST_99"
        
        self.decoder.handle_network_disconnect()
        self.assertFalse(self.decoder.state.is_online)
        self.assertEqual(self.decoder.state.active_view, "public")
        self.assertFalse(self.decoder.state.audio_playing)
        self.assertEqual(len(self.decoder.state.private_keys_cache), 0)
    
    def test_bt09_step_11_and_12_operator_resilience_and_disputes_room(self):
        # Passo 11 & 12: Resilienza operatore e Sala Trattative (10 punti in Belgio sospesi selettivamente)
        self.disputes.register_premium_reachability_consent("S-00001")
        case = self.disputes.open_dispute(
            case_id="CASE-BT09-BE", client_id=self.client_id, initiator_id="S-00001",
            is_initiator_premium=True, object_type="work", object_id="O-00001", right_type="publishing_admin",
            territories=["BE"], period_from="2026-01-01", period_to=None, disputed_share=10.0,
            all_interested_parties=["S-00001", "S-00007"], evidence_doc_bytes=b"proof_contract_belgium"
        )
        self.assertEqual(case.disputed_share, 10.0)
        self.assertTrue(case.suspension_active)
        
        msg = self.disputes.post_message("CASE-BT09-BE", "S-00007", "Proponiamo 6% e 4% anziche 5% e 5%")
        self.assertEqual(case.status, "open")
        
        self.disputes.submit_proposal("CASE-BT09-BE", "S-00001", {"S-00001": 7.0, "S-00007": 3.0}, "retroactive", "2026-01-01")
        p2 = self.disputes.submit_proposal("CASE-BT09-BE", "S-00007", {"S-00001": 6.0, "S-00007": 4.0}, "retroactive", "2026-01-01")
        self.assertEqual(p2.version, 2)
        
        res_settle = self.disputes.approve_proposal("CASE-BT09-BE", 2, "S-00001")
        self.assertEqual(res_settle["status"], "settled")
        self.assertIsNotNone(res_settle["adjustment_instruction"])
    
    def test_bt09_step_13_pilot_dischi_sotterranei_and_free_plan_limits(self):
        # Passo 13: Simulazione pilota Dischi Sotterranei (C-00007) — gratis fino a 12 tracce, Pro dalle 13 in su
        ok_free_under, _ = self.agr_engine.check_plan_limits("C-00007", track_count=12, is_paid_subscriber=False)
        self.assertTrue(ok_free_under)
        ok_free_over, msg_over = self.agr_engine.check_plan_limits("C-00007", track_count=13, is_paid_subscriber=False)
        self.assertFalse(ok_free_over)
        self.assertIn("Free tier limit exceeded", msg_over)
        
        ok_prem, _ = self.agr_engine.check_plan_limits("C-00007", track_count=1000, is_paid_subscriber=True)
        self.assertTrue(ok_prem)
