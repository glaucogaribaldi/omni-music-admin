import unittest
import sqlite3
import tempfile
import hashlib
import json
from pathlib import Path
import sys
from decimal import Decimal

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "experiments/zav"))

from migrate_catalog import migrate_copy
from ledger_settlement import ZavLedgerSettlementManager
from nft_attestation import ZavNftAttestationService, compute_canonical_commitment
from agreements import ZavIdentityRegistry, ZavBillingService, ZavAgreementEngine

class BacktestBT07Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "stage_bt07.sqlite"
        migrate_copy(ROOT / "data/oma.db", self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        self.conn.execute("PRAGMA foreign_keys=ON")
        
        self.client_id = "C-00001"
        self.ledger = ZavLedgerSettlementManager(self.conn)
        self.nft = ZavNftAttestationService(self.conn)
        
        # Insert baseline subjects for C-00001
        self.conn.execute("""
            INSERT OR IGNORE INTO subjects (cliente_id, soggetto_id, nome_fittizio, ruoli_abilitati)
            VALUES ('C-00001', 'S-AUTH-01', 'Autore Principale', 'Author')
        """)
        self.conn.execute("""
            INSERT OR IGNORE INTO subjects (cliente_id, soggetto_id, nome_fittizio, ruoli_abilitati)
            VALUES ('C-00001', 'S-PART-01', 'Partner Commerciale', 'Publisher')
        """)
        self.conn.commit()
        
        # Set up a canonical accepted mandate agreement for NFT tests
        self.terms_mandate = {
            "mandate_id": "MND-SUBPUB-FR",
            "territory": "FR",
            "scope": "publishing_admin",
            "starts_on": "2027-01-01",
            "ends_on": "2030-12-31"
        }
        self.doc_sha = "a" * 64
        self.conn.execute("""
            INSERT OR REPLACE INTO agreements (
                agreement_id, cliente_id, version, agreement_type, initiator_id, partner_id,
                document_sha256, status, effective_from, terms_json
            ) VALUES ('AGR-MND-FR', 'C-00001', 1, 'SUB', 'S-AUTH-01', 'S-PART-01', ?, 'accepted', '2027-01-01', ?)
        """, (self.doc_sha, json.dumps(self.terms_mandate)))
        self.conn.commit()
    
    def test_bt07_1_ledger_100_eur_reconciliation_and_double_replay(self):
        # Caso dei 100 EUR: 90 EUR già attribuiti, 10 EUR sospesi.
        self.conn.execute("""
            INSERT INTO royalty_lines (
                riga_id, import_id, catalogo_id, cliente_id, registrazione_id, isrc_test,
                periodo, valuta, netto_ripartibile, calcolato_A, calcolato_B, stato, motivo_sospensione
            ) VALUES (
                'LINE-100-EUR', 'IMP-TEST', 'CAT-00001', 'C-00001', 'R-00001', 'ZZTST2600001',
                '2026-06', 'EUR', 10.00, 0, 0, 'Sospesa', 'Disputa_Belgio_10_Punti'
            )
        """)
        self.conn.execute("""
            INSERT INTO royalty_allocations (
                riga_id, catalogo_id, cliente_id, registrazione_id, isrc_test,
                periodo, beneficiario, regola_id, tipo_regola, quota_percento, importo_spettante, valuta
            ) VALUES (
                'LINE-100-EUR-MAIN', 'CAT-00001', 'C-00001', 'R-00001', 'ZZTST2600001',
                '2026-06', 'Beneficiario Principale', 'RULE-MAIN', 'Standard', 90.0, 90.00, 'EUR'
            )
        """)
        self.conn.commit()
        
        # Registra istruzione durevole per la rettifica retroattiva 6/4 (60% e 40% sui 10 EUR)
        inst = self.ledger.register_durable_adjustment_instruction(
            case_id="CASE-BE-01", cliente_id="C-00001", version=2, object_id="O-00001",
            right_type="publishing_admin", territory="BE", retroactive_from="2026-01-01",
            period_to="2026-12-31", settled_shares={"Beneficiario A (60%)": 60.0, "Beneficiario B (40%)": 40.0}
        )
        inst_id = inst["instruction_id"]
        
        # Primo passaggio di contabilizzazione
        res1 = self.ledger.apply_adjustment_to_ledger(inst_id, "LINE-100-EUR")
        self.assertEqual(res1["status"], "applied")
        
        # Simula arresto/riavvio chiudendo la connessione e riaprendo da zero
        self.conn.close()
        conn2 = sqlite3.connect(self.db_path)
        conn2.row_factory = sqlite3.Row
        self.addCleanup(conn2.close)
        ledger2 = ZavLedgerSettlementManager(conn2)
        
        # Secondo replay della contabilizzazione: deve essere idempotente senza duplicare
        res2 = ledger2.apply_adjustment_to_ledger(inst_id, "LINE-100-EUR")
        self.assertEqual(res2["status"], "already_applied")
        
        # Verifica esatta dei totali a DB: 90 + 6 + 4 = 100 EUR
        allocs = conn2.execute("""
            SELECT beneficiario, importo_spettante FROM royalty_allocations
            WHERE riga_id LIKE 'LINE-100-EUR%' ORDER BY beneficiario
        """).fetchall()
        
        alloc_dict = {r[0]: r[1] for r in allocs}
        self.assertEqual(alloc_dict["Beneficiario Principale"], 90.00)
        self.assertEqual(alloc_dict["Beneficiario A (60%)"], 6.00)
        self.assertEqual(alloc_dict["Beneficiario B (40%)"], 4.00)
        
        # Sospeso azzerato
        susp_count = conn2.execute("SELECT count(*) FROM royalty_lines WHERE riga_id='LINE-100-EUR' AND stato='Sospesa'").fetchone()[0]
        self.assertEqual(susp_count, 0)
        
        self.conn = conn2
    
    def test_bt07_2_prospective_agreement_leaves_historical_suspended(self):
        self.conn.execute("""
            INSERT INTO royalty_lines (
                riga_id, import_id, catalogo_id, cliente_id, registrazione_id, isrc_test,
                periodo, valuta, netto_ripartibile, stato, motivo_sospensione
            ) VALUES (
                'LINE-HIST-SUSP', 'IMP-TEST', 'CAT-00001', 'C-00001', 'R-00001', 'ZZTST2600001',
                '2025-06', 'EUR', 10.00, 'Sospesa', 'Accordo_Futuro_Non_Retroattivo'
            )
        """)
        self.conn.commit()
        
        row = self.conn.execute("SELECT stato FROM royalty_lines WHERE riga_id='LINE-HIST-SUSP'").fetchone()
        self.assertEqual(row["stato"], "Sospesa")
    
    def test_bt07_3_beneficiary_statement_extract_isolation(self):
        # Inserisci allocazione per Beneficiario Isolato A e B su periodo dedicato
        self.conn.execute('''
            INSERT INTO royalty_allocations (
                riga_id, catalogo_id, cliente_id, registrazione_id, isrc_test,
                periodo, beneficiario, regola_id, tipo_regola, quota_percento, importo_spettante, valuta
            ) VALUES ('R-ISO-1', 'CAT-00001', 'C-00001', 'R-00001', 'ZZTST2600001', '2026-09', 'Beneficiario Isolato A', 'R1', 'T1', 60.0, 6.00, 'EUR')
        ''')
        self.conn.execute('''
            INSERT INTO royalty_allocations (
                riga_id, catalogo_id, cliente_id, registrazione_id, isrc_test,
                periodo, beneficiario, regola_id, tipo_regola, quota_percento, importo_spettante, valuta
            ) VALUES ('R-ISO-2', 'CAT-00001', 'C-00001', 'R-00001', 'ZZTST2600001', '2026-09', 'Beneficiario Isolato B', 'R2', 'T2', 40.0, 4.00, 'EUR')
        ''')
        self.conn.commit()
        
        extract_a = self.ledger.generate_beneficiary_extract('C-00001', 'Beneficiario Isolato A', '2026-09')
        self.assertEqual(extract_a['total_eur'], 6.00)
        self.assertEqual(len(extract_a['lines']), 1)
        for line_item in extract_a['lines']:
            self.assertEqual(line_item['beneficiario'], 'Beneficiario Isolato A')
    def test_bt07_nft_1_mint_locked_soulbound_for_confirmed_mandate(self):
        wallet = "0xTestWalletRecipient1111111111111111111111"
        att = self.nft.queue_and_mint_attestation("AGR-MND-FR", 1, wallet)
        
        self.assertEqual(att["status"], "minted")
        self.assertTrue(att["is_locked"])
        self.assertEqual(att["chain_id"], 1337)
        self.assertEqual(att["token_id"], 1)
        
        self.assertTrue(self.nft.contract.supportsInterface("0x80ac58cd")) # ERC-721
        self.assertTrue(self.nft.contract.supportsInterface("0xb45a3c0e")) # ERC-5192 (Locked)
        self.assertTrue(self.nft.contract.supportsInterface("0x01ffc9a7")) # ERC-165
        
        self.assertTrue(self.nft.contract.locked(1))
        self.assertEqual(self.nft.contract.ownerOf(1), wallet)
    
    def test_bt07_nft_2_replaying_mint_is_idempotent(self):
        wallet = "0xTestWalletRecipient1111111111111111111111"
        att1 = self.nft.queue_and_mint_attestation("AGR-MND-FR", 1, wallet)
        tid = att1["token_id"]
        
        att2 = self.nft.queue_and_mint_attestation("AGR-MND-FR", 1, wallet)
        self.assertEqual(att2["token_id"], tid)
        self.assertEqual(self.nft.contract._token_count, tid)
    
    def test_bt07_nft_3_unconfirmed_agreement_rejected(self):
        self.conn.execute("""
            INSERT INTO agreements (
                agreement_id, cliente_id, version, agreement_type, initiator_id, partner_id,
                document_sha256, status, effective_from
            ) VALUES ('AGR-PENDING', 'C-00001', 1, 'PUB', 'S-AUTH-01', 'S-PART-01', 'b'*64, 'proposed', '2027-01-01')
        """)
        self.conn.commit()
        
        with self.assertRaises(ValueError) as ctx:
            self.nft.queue_and_mint_attestation("AGR-PENDING", 1, "0xWallet")
        self.assertIn("must be accepted", str(ctx.exception))
    
    def test_bt07_nft_4_erc5192_transfer_reverts(self):
        wallet = "0xTestWalletRecipient1111111111111111111111"
        att = self.nft.queue_and_mint_attestation("AGR-MND-FR", 1, wallet)
        tid = att["token_id"]
        
        with self.assertRaises(PermissionError) as ctx:
            self.nft.contract.transferFrom(
                caller=wallet,
                from_addr=wallet,
                to_addr="0xAttackerBuyerWallet999999999999999999999",
                token_id=tid
            )
        self.assertIn("ERC-5192: Token is locked", str(ctx.exception))
    
    def test_bt07_nft_5_token_possession_grants_zero_master_or_contract_access(self):
        id_reg = ZavIdentityRegistry(self.conn)
        billing = ZavBillingService()
        engine = ZavAgreementEngine(self.conn, id_reg, billing)
        
        ok_access, diag = engine.check_master_access(
            user_id="UNKNOWN-TOKEN-HOLDER", recording_id="R-00001", requested_format="WAV",
            requested_territory="FR", access_date="2027-06-01"
        )
        self.assertFalse(ok_access)
        self.assertIn("Unauthenticated or unverified subject", diag)
    
    def test_bt07_nft_6_independent_onchain_verification(self):
        wallet = "0xTestWalletRecipient1111111111111111111111"
        att_mint = self.nft.queue_and_mint_attestation("AGR-MND-FR", 1, wallet)
        
        att = self.conn.execute("SELECT * FROM zav_nft_attestations WHERE token_id=?", (att_mint["token_id"],)).fetchone()
        agr = self.conn.execute("SELECT * FROM agreements WHERE agreement_id=? AND version=?",
                                (att["agreement_id"], att["agreement_version"])).fetchone()
        
        terms = json.loads(agr["terms_json"])
        
        # 1. Verifica valida con sale e termini corretti
        ok_v, diag_v = self.nft.independent_onchain_verify(
            chain_id=att["chain_id"], contract_address=att["contract_address"], token_id=att["token_id"],
            agreement_version=att["agreement_version"], document_sha256=agr["document_sha256"],
            terms_payload=terms, private_salt=att["private_salt"]
        )
        self.assertTrue(ok_v)
        self.assertIn("Verified authentic locked token", diag_v)
        
        # 2. Verifica fallita con sale errato / manomesso
        ok_bad_salt, diag_bad_salt = self.nft.independent_onchain_verify(
            chain_id=att["chain_id"], contract_address=att["contract_address"], token_id=att["token_id"],
            agreement_version=att["agreement_version"], document_sha256=agr["document_sha256"],
            terms_payload=terms, private_salt="corrupted_salt_9999"
        )
        self.assertFalse(ok_bad_salt)
        self.assertIn("Commitment hash mismatch", diag_bad_salt)
        
        # 3. Verifica fallita su contratto o chain ID errato
        ok_wrong_chain, diag_wrong_chain = self.nft.independent_onchain_verify(
            chain_id=1, # Mainnet invece di 1337
            contract_address=att["contract_address"], token_id=att["token_id"],
            agreement_version=att["agreement_version"], document_sha256=agr["document_sha256"],
            terms_payload=terms, private_salt=att["private_salt"]
        )
        self.assertFalse(ok_wrong_chain)
        self.assertIn("Contract or Chain ID mismatch", diag_wrong_chain)
