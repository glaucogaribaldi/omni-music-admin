"""
Block 7 (P1 · NFT e addebiti) Comprehensive Acceptance & Integration Test Suite.

Verifies end-to-end against real HTTP servers (OMA Backend + Local ERC-5192 JSON-RPC Node + Sandbox PSP):
  1. SQLite Schema v10 migration & explicit separation between:
     - local_simulation vs local_evm_rpc / public_testnet_rpc (ERC-5192)
     - local_simulation vs sandbox_provider (Payments)
  2. Sandbox Payment Provider with persistent SQLite idempotency key & signed HMAC-SHA256 webhooks:
     - Single charge & single invoice across double-submit, altered key, duplicate webhook, and cold OMA restart
     - Fail-closed rejection of non-initiator billing, invalid HMAC signature, amount mismatch, unknown charge
  3. Real JSON-RPC 2.0 ERC-5192 Soulbound minting & crash/lost-receipt reconciliation:
     - Mainnet chain ID strictly forbidden
     - Unconfirmed/proposed agreement rejected
     - Unauthorized minter reverted on EVM
     - Dropped RPC response after on-chain commit -> cold OMA restart -> reconciled without double mint (totalSupply == 1)
     - ERC-5192 transferFrom strictly reverts
     - Zero PII on-chain, zero royalty lines created by mint/billing
  4. Independent JSON-RPC verification (Python + standalone CLI subprocess) with OMA server STOPPED:
     - Verifies chain_id, deployed bytecode, ERC-165/721/5192, ownerOf, locked, and canonical SHA-256 commitment
     - Fails cleanly on wrong chain_id, wrong contract, wrong salt, tampered terms, wrong owner
  5. Strict legal/access separation:
     - Holding a valid on-chain ERC-5192 token confers ZERO access to masters or private contracts
     - Any rights transfer/amendment still requires formal bilateral acceptance inside OMA
     - Renewed/amended v2 mints a chained attestation (supersedes_job_id) while v1 stays verifiable
"""
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from migrate_catalog import migrate_copy
from zav.evm_rpc import (
    EvmJsonRpcClient,
    EvmRpcRevertError,
    LocalEvmTestnetRpcServer,
    independent_rpc_verify_attestation,
)
from zav.payment_sandbox import (
    SandboxPaymentProviderServer,
)

CLIENT_ID = "C-00001"
SANDBOX_WEBHOOK_SECRET = "oma-b7-sandbox-test-secret-0123456789abcdef"
ISSUER_WALLET = "0x0a0a000000000000000000000000000000000001"
CONTRACT_ADDR = "0x5192000000000000000000000000000000007210"
RECIPIENT_WALLET = "0x7777777777777777777777777777777777777777"
ATTACKER_WALLET = "0x9999999999999999999999999999999999999999"
TESTNET_CHAIN_ID = 11155111  # Sepolia testnet chain ID (non-mainnet)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _make_wav_bytes(duration_sec: float = 0.25, sr: int = 44100) -> bytes:
    import io
    buf = io.BytesIO()
    n = int(sr * duration_sec)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x01\x02\x03\x04" * n)
    return buf.getvalue()


class OmaServerRunner:
    """Manages a real OMA backend subprocess on an ephemeral loopback port."""

    def __init__(self, db_path: Path, config_dir: Path, extra_env: dict):
        self.db_path = db_path
        self.config_dir = config_dir
        self.extra_env = dict(extra_env)
        self.port = _free_port()
        self.proc = None

    def start(self):
        env = os.environ.copy()
        env.update({
            "OMA_PORT": str(self.port),
            "OMA_DB_PATH": str(self.db_path),
            "OMA_CONFIG_DIR": str(self.config_dir),
            "OMA_ERN_XSD": str(ROOT / "schemas/ddex-432/release-notification.xsd"),
            "OMA_SANDBOX_WEBHOOK_SECRET": SANDBOX_WEBHOOK_SECRET,
            "PYTHONUNBUFFERED": "1",
        })
        env.update(self.extra_env)
        self.proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "backend/server.py")],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        deadline = time.time() + 12
        while time.time() < deadline:
            try:
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=1)
                conn.request("GET", "/api/zav/public/keys")
                r = conn.getresponse()
                r.read()
                conn.close()
                if r.status == 200:
                    return
            except Exception:
                time.sleep(0.1)
        err = self.proc.stderr.read().decode("utf-8", errors="replace") if self.proc else ""
        raise RuntimeError(f"OMA server failed to start on port {self.port}: {err}")

    def stop(self):
        if self.proc:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=3)
            for stream in (self.proc.stdout, self.proc.stderr):
                if stream:
                    try:
                        stream.close()
                    except Exception:
                        pass
        self.proc = None

    def restart(self):
        self.stop()
        self.port = _free_port()
        self.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def req(self, method: str, path: str, body=None, token: str = None, headers: dict = None):
        hdrs = {"X-OMA-Client": CLIENT_ID}
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        if headers:
            hdrs.update(headers)
        raw = None
        if isinstance(body, (dict, list)):
            raw = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        elif isinstance(body, (bytes, bytearray)):
            raw = bytes(body)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            conn.request(method, path, body=raw, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            ct = resp.getheader("Content-Type", "")
            parsed = json.loads(data.decode("utf-8")) if "application/json" in ct and data else data
            return resp.status, parsed
        finally:
            conn.close()


class P1NftAndBillingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="oma-p1-b7-")
        cls.tmp_path = Path(cls.tmp.name)
        cls.db_path = cls.tmp_path / "oma_b7.sqlite"
        cls.config_dir = cls.tmp_path / "config"
        cls.config_dir.mkdir(parents=True, exist_ok=True)

        # Migrate a fresh copy of seed DB to Schema v10
        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        # Provision isolated test users, credentials, and verified representations
        from auth import hash_password
        cls.passwords = {
            "u-b7-admin": "admin-pass-b7!",
            "u-b7-init": "init-pass-b7!",
            "u-b7-partner": "partner-pass-b7!",
            "u-b7-outsider": "outsider-pass-b7!",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        conn = sqlite3.connect(cls.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        with conn:
            # Ensure test subjects exist in C-00001
            for sid, name, ipi, roles in [
                ("S-B7-INIT", "Editore Titolare Italia B7", "00123456789", "Publisher,Author"),
                ("S-B7-PARTNER", "SubEditore Francia B7", "00987654321", "Publisher"),
                ("S-B7-OUTSIDER", "Utente Registrato Senza Diritti B7", None, "Listener"),
            ]:
                conn.execute(
                    """INSERT OR IGNORE INTO subjects (cliente_id, soggetto_id, nome_fittizio, ipi_code, ruoli_abilitati, version)
                       VALUES (?, ?, ?, ?, ?, 1)""",
                    (CLIENT_ID, sid, name, ipi, roles),
                )

            # Create test users
            for uid, is_admin in [
                ("u-b7-admin", 1),
                ("u-b7-init", 0),
                ("u-b7-partner", 0),
                ("u-b7-outsider", 0),
            ]:
                conn.execute(
                    """INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin)
                       VALUES (?, 'test:p1b7', ?, ?)""",
                    (uid, f"sub|{uid}", is_admin),
                )
            conn.execute(
                "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES (?, 'u-b7-admin', 'catalog_manager')",
                (CLIENT_ID,),
            )

            # Verified representations (u-b7-init -> S-B7-INIT premium; u-b7-partner -> S-B7-PARTNER free; u-b7-outsider -> NO rights)
            for rep_id, uid, sid, scope, prem in [
                ("REP-B7-INIT", "u-b7-init", "S-B7-INIT", "rightsholder", 1),
                ("REP-B7-PART", "u-b7-partner", "S-B7-PARTNER", "external_partner", 0),
                ("REP-B7-OUT", "u-b7-outsider", "S-B7-OUTSIDER", "external_partner", 0),
            ]:
                conn.execute(
                    """INSERT OR REPLACE INTO zav_account_representations (
                        rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                    ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, '2025-01-01', NULL)""",
                    (rep_id, CLIENT_ID, uid, sid, scope, prem, hashlib.sha256(f"{uid}:{sid}".encode()).hexdigest()),
                )

            # Dedicated recording & work for master access test
            conn.execute(
                """INSERT OR IGNORE INTO recordings (
                    registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                    titolo, versione, artista_id, artista_nome, durata_sec, etichetta, version
                ) VALUES ('R-B7-MASTER', 'CAT-00001', ?, 'ITB7T2600001', 'ITB7T2600001',
                          'Brano Test B7 Master', 'Original', 'S-B7-INIT', 'Artista B7', 180, 'Etichetta B7', 1)""",
                (CLIENT_ID,),
            )
            conn.execute(
                """INSERT OR IGNORE INTO works (opera_id, cliente_id, titolo, iswc_test, stato_deposito, version)
                   VALUES ('O-B7-WORK', ?, 'Opera Test B7', 'T0000007771', 'Deposito Test', 1)""",
                (CLIENT_ID,),
            )
        conn.close()

        # Start Local Deterministic ERC-5192 EVM JSON-RPC Server (persisted to disk)
        cls.rpc_server = LocalEvmTestnetRpcServer(
            chain_id=TESTNET_CHAIN_ID,
            contract_address=CONTRACT_ADDR,
            technical_issuer=ISSUER_WALLET,
            state_file=cls.tmp_path / "evm_state.json",
        ).start()

        # Start Standalone Sandbox Payment Provider Server (persisted to disk)
        cls.psp_server = SandboxPaymentProviderServer(
            webhook_secret=SANDBOX_WEBHOOK_SECRET,
            provider_name="oma_sandbox_psp",
            state_file=cls.tmp_path / "psp_state.json",
        ).start()

        # Start Real OMA Backend HTTP Server
        cls.oma = OmaServerRunner(
            db_path=cls.db_path,
            config_dir=cls.config_dir,
            extra_env={"OMA_SANDBOX_PSP_URL": cls.psp_server.url},
        )
        cls.oma.start()

        # Login sessions
        cls.tok_admin = cls._login("u-b7-admin", "admin-pass-b7!")
        cls.tok_init = cls._login("u-b7-init", "init-pass-b7!")
        cls.tok_partner = cls._login("u-b7-partner", "partner-pass-b7!")
        cls.tok_outsider = cls._login("u-b7-outsider", "outsider-pass-b7!")

    @classmethod
    def _login(cls, uid: str, pwd: str) -> str:
        code, body = cls.oma.req("POST", "/api/auth/login", {"user_id": uid, "password": pwd})
        assert code == 200, f"Login failed for {uid}: {code} {body}"
        return body["token"]

    @classmethod
    def tearDownClass(cls):
        cls.oma.stop()
        cls.psp_server.stop()
        cls.rpc_server.stop()
        cls.tmp.cleanup()

    def _propose_and_accept_mandate(self, agr_id: str, terms: dict, accept: bool = True) -> dict:
        code, prop = self.oma.req(
            "POST",
            "/api/zav/agreements",
            {
                "action": "propose",
                "agreement_id": agr_id,
                "form_type": "SUB",
                "initiator_id": "S-B7-INIT",
                "partner_id": "S-B7-PARTNER",
                "effective_from": "2027-01-01",
                "effective_to": "2030-12-31",
                "terms": terms,
                "idempotency_key": f"IDEM-AGR-{agr_id}",
            },
            token=self.tok_init,
        )
        self.assertEqual(code, 201, f"Propose failed: {prop}")
        if accept:
            code_a, acc = self.oma.req(
                "POST",
                "/api/zav/agreements",
                {
                    "action": "accept",
                    "agreement_id": agr_id,
                    "version": 1,
                    "partner_id": "S-B7-PARTNER",
                },
                token=self.tok_partner,
            )
            self.assertEqual(code_a, 200, f"Accept failed: {acc}")
        return prop

    # ------------------------------------------------------------------
    # TEST 1: Schema v10 & Explicit Mode Separation
    # ------------------------------------------------------------------
    def test_01_schema_v10_and_explicit_mode_separation(self):
        conn = sqlite3.connect(self.db_path)
        try:
            uv = conn.execute("PRAGMA user_version").fetchone()[0]
            self.assertGreaterEqual(uv, 10)
            self.assertIsNone(conn.execute("PRAGMA foreign_key_check").fetchone())
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            self.assertTrue({
                "zav_nft_attestation_jobs",
                "zav_payment_transactions",
                "zav_payment_webhook_events",
            }.issubset(tables))
        finally:
            conn.close()

        terms = {
            "mandate": "sub_publishing_fr_mode_sep",
            "territories": ["FR"],
            "share_percent": 50.0,
            "object_id": "O-B7-WORK",
        }
        self._propose_and_accept_mandate("AGR-B7-MODES", terms, accept=True)

        # 1a. Local simulation NFT mint -> explicitly marked local_simulation & is_simulated=True
        c_sim, r_sim = self.oma.req(
            "POST",
            "/api/zav/agreements",
            {
                "action": "mint_nft",
                "agreement_id": "AGR-B7-MODES",
                "version": 1,
                "owner_wallet": RECIPIENT_WALLET,
                "network_mode": "local_simulation",
            },
            token=self.tok_init,
        )
        self.assertEqual(c_sim, 201, r_sim)
        self.assertEqual(r_sim["network_mode"], "local_simulation")
        self.assertTrue(r_sim["is_simulated"])
        self.assertFalse(r_sim["rights_transfer_effect"])
        self.assertEqual(r_sim["chain_id"], 1337)

        # 1b. Local simulation payment charge -> explicitly marked local_simulation & is_simulated=True
        c_psim, r_psim = self.oma.req(
            "POST",
            "/api/zav/billing/charge",
            {
                "agreement_id": "AGR-B7-MODES",
                "agreement_version": 1,
                "initiator_id": "S-B7-INIT",
                "amount_cents": 1500,
                "currency": "EUR",
                "payment_mode": "local_simulation",
                "idempotency_key": "IDEM-SIM-MODES-01",
            },
            token=self.tok_init,
        )
        self.assertEqual(c_psim, 201, r_psim)
        self.assertEqual(r_psim["payment_mode"], "local_simulation")
        self.assertTrue(r_psim["is_simulated"])
        self.assertEqual(r_psim["status"], "settled")

        # 1c. Sandbox provider payment charge on same agreement -> separate mode, is_simulated=False
        c_psbx, r_psbx = self.oma.req(
            "POST",
            "/api/zav/billing/charge",
            {
                "agreement_id": "AGR-B7-MODES",
                "agreement_version": 1,
                "initiator_id": "S-B7-INIT",
                "amount_cents": 1500,
                "currency": "EUR",
                "payment_mode": "sandbox_provider",
                "idempotency_key": "IDEM-SBX-MODES-01",
                "sandbox_provider_url": self.psp_server.url,
            },
            token=self.tok_init,
        )
        self.assertEqual(c_psbx, 201, r_psbx)
        self.assertEqual(r_psbx["payment_mode"], "sandbox_provider")
        self.assertFalse(r_psbx["is_simulated"])
        self.assertEqual(r_psbx["status"], "authorized")
        self.assertTrue(r_psbx["provider_charge_id"].startswith("sbx_chg_"))

    # ------------------------------------------------------------------
    # TEST 2: Sandbox Payment Provider + Persistent Webhook Idempotency + Cold Restart
    # ------------------------------------------------------------------
    def test_02_sandbox_payment_idempotency_double_submit_and_cold_restart_webhook(self):
        self._propose_and_accept_mandate(
            "AGR-B7-PAY",
            {"mandate": "sub_publishing_fr_pay", "territories": ["FR", "BE"], "share_percent": 40.0},
            accept=True,
        )

        # Rejection 1: Partner (recipient) attempts to initiate billing -> 403 INITIATOR_ONLY_BILLING
        c_part, r_part = self.oma.req(
            "POST",
            "/api/zav/billing/charge",
            {
                "agreement_id": "AGR-B7-PAY",
                "agreement_version": 1,
                "initiator_id": "S-B7-PARTNER",
                "amount_cents": 1500,
                "currency": "EUR",
                "payment_mode": "sandbox_provider",
                "sandbox_provider_url": self.psp_server.url,
            },
            token=self.tok_partner,
        )
        self.assertEqual(c_part, 403, r_part)
        self.assertEqual(r_part.get("code"), "INITIATOR_ONLY_BILLING")

        psp_before = self.psp_server.creation_count
        idem = "IDEM-B7-SANDBOX-PAY-001"

        # First sandbox charge call
        c1, tx1 = self.oma.req(
            "POST",
            "/api/zav/billing/charge",
            {
                "agreement_id": "AGR-B7-PAY",
                "agreement_version": 1,
                "initiator_id": "S-B7-INIT",
                "amount_cents": 1500,
                "currency": "EUR",
                "payment_mode": "sandbox_provider",
                "idempotency_key": idem,
                "sandbox_provider_url": self.psp_server.url,
            },
            token=self.tok_init,
        )
        self.assertEqual(c1, 201, tx1)
        self.assertFalse(tx1["idempotent_replay"])
        self.assertEqual(self.psp_server.creation_count, psp_before + 1)
        charge_id = tx1["provider_charge_id"]
        invoice_id = tx1["invoice_id"]

        # Double submit with SAME idempotency key -> returns identical charge/invoice, zero new PSP call
        c2, tx2 = self.oma.req(
            "POST",
            "/api/zav/billing/charge",
            {
                "agreement_id": "AGR-B7-PAY",
                "agreement_version": 1,
                "initiator_id": "S-B7-INIT",
                "amount_cents": 1500,
                "currency": "EUR",
                "payment_mode": "sandbox_provider",
                "idempotency_key": idem,
                "sandbox_provider_url": self.psp_server.url,
            },
            token=self.tok_init,
        )
        self.assertEqual(c2, 200, tx2)
        self.assertTrue(tx2["idempotent_replay"])
        self.assertEqual(tx2["provider_charge_id"], charge_id)
        self.assertEqual(tx2["invoice_id"], invoice_id)
        self.assertEqual(self.psp_server.creation_count, psp_before + 1)

        # Double submit with DIFFERENT idempotency key on SAME agreement version -> still deduplicated!
        c3, tx3 = self.oma.req(
            "POST",
            "/api/zav/billing/charge",
            {
                "agreement_id": "AGR-B7-PAY",
                "agreement_version": 1,
                "initiator_id": "S-B7-INIT",
                "amount_cents": 1500,
                "currency": "EUR",
                "payment_mode": "sandbox_provider",
                "idempotency_key": "IDEM-B7-SANDBOX-PAY-ALTERED-KEY",
                "sandbox_provider_url": self.psp_server.url,
            },
            token=self.tok_init,
        )
        self.assertEqual(c3, 200, tx3)
        self.assertTrue(tx3["idempotent_replay"])
        self.assertEqual(tx3["provider_charge_id"], charge_id)
        self.assertEqual(self.psp_server.creation_count, psp_before + 1)

        webhook_url = f"{self.oma.base_url}/api/zav/billing/webhook"

        # Rejection 2: Invalid HMAC signature -> 401 INVALID_WEBHOOK_SIGNATURE
        st_bad, body_bad = self.psp_server.dispatch_webhook(
            webhook_url, charge_id, event_id="evt-bad-sig", webhook_secret="wrong-secret"
        )
        self.assertEqual(st_bad, 401, body_bad)
        self.assertEqual(body_bad.get("code"), "INVALID_WEBHOOK_SIGNATURE")

        # Rejection 3: Tampered amount (valid secret, wrong amount) -> 409 AMOUNT_MISMATCH
        st_amt, body_amt = self.psp_server.dispatch_webhook(
            webhook_url, charge_id, event_id="evt-bad-amt", override_amount_cents=99999
        )
        self.assertEqual(st_amt, 409, body_amt)
        self.assertEqual(body_amt.get("code"), "AMOUNT_MISMATCH")

        # Legitimate signed settlement webhook -> 200 processed
        evt_id = "sbx_evt_b7_settle_001"
        st_ok, body_ok = self.psp_server.dispatch_webhook(webhook_url, charge_id, event_id=evt_id)
        self.assertEqual(st_ok, 200, body_ok)
        self.assertFalse(body_ok["duplicate"])
        self.assertEqual(body_ok["charge_status"], "settled")
        self.assertEqual(body_ok["invoice_id"], invoice_id)
        self.assertTrue(body_ok["provider_receipt_id"].startswith("sbx_rcpt_"))

        # Duplicate webhook delivery BEFORE restart -> 200 duplicate_ignored
        st_dup1, body_dup1 = self.psp_server.dispatch_webhook(webhook_url, charge_id, event_id=evt_id)
        self.assertEqual(st_dup1, 200, body_dup1)
        self.assertTrue(body_dup1["duplicate"])
        self.assertEqual(body_dup1["processing_status"], "duplicate_ignored")

        # COLD RESTART of OMA HTTP server!
        self.oma.restart()
        webhook_url_after = f"{self.oma.base_url}/api/zav/billing/webhook"

        # Duplicate webhook delivery AFTER cold restart (same event_id) -> still deduplicated via SQLite!
        st_dup2, body_dup2 = self.psp_server.dispatch_webhook(webhook_url_after, charge_id, event_id=evt_id)
        self.assertEqual(st_dup2, 200, body_dup2)
        self.assertTrue(body_dup2["duplicate"])
        self.assertEqual(body_dup2["processing_status"], "duplicate_ignored")

        # New event_id for already-settled charge AFTER cold restart -> already_settled duplicate_ignored
        st_dup3, body_dup3 = self.psp_server.dispatch_webhook(
            webhook_url_after, charge_id, event_id="sbx_evt_b7_settle_002_retry"
        )
        self.assertEqual(st_dup3, 200, body_dup3)
        self.assertTrue(body_dup3["duplicate"])
        self.assertTrue(body_dup3.get("already_settled"))

        # Re-submitting charge request AFTER cold restart -> idempotent replay!
        c_post, tx_post = self.oma.req(
            "POST",
            "/api/zav/billing/charge",
            {
                "agreement_id": "AGR-B7-PAY",
                "agreement_version": 1,
                "initiator_id": "S-B7-INIT",
                "amount_cents": 1500,
                "currency": "EUR",
                "payment_mode": "sandbox_provider",
                "idempotency_key": idem,
                "sandbox_provider_url": self.psp_server.url,
            },
            token=self.tok_init,
        )
        self.assertEqual(c_post, 200, tx_post)
        self.assertTrue(tx_post["idempotent_replay"])
        self.assertEqual(tx_post["status"], "settled")
        self.assertEqual(tx_post["invoice_id"], invoice_id)

        # Verify SQLite state: exactly ONE transaction, ONE invoice for sandbox charge, ZERO royalty lines
        c_list, data_list = self.oma.req("GET", "/api/zav/billing/charges?agreement_id=AGR-B7-PAY", token=self.tok_init)
        self.assertEqual(c_list, 200, data_list)
        self.assertEqual(len(data_list["transactions"]), 1)
        self.assertEqual(data_list["transactions"][0]["status"], "settled")
        self.assertEqual(data_list["transactions"][0]["provider_charge_id"], charge_id)
        self.assertEqual(len(data_list["webhook_events"]), 2)  # evt_001 processed + evt_002 duplicate_ignored

    # ------------------------------------------------------------------
    # TEST 3: Real JSON-RPC ERC-5192 Mint + Lost-Receipt Crash Reconciliation + Rejection Gates
    # ------------------------------------------------------------------
    def test_03_erc5192_rpc_mint_reconciliation_and_rejection_gates(self):
        # 3a. Unconfirmed (proposed) agreement MUST be rejected for NFT minting
        self._propose_and_accept_mandate(
            "AGR-B7-PENDING",
            {"mandate": "pending_no_mint", "territories": ["FR"]},
            accept=False,
        )
        c_pend, r_pend = self.oma.req(
            "POST",
            "/api/zav/agreements",
            {
                "action": "mint_nft",
                "agreement_id": "AGR-B7-PENDING",
                "version": 1,
                "owner_wallet": RECIPIENT_WALLET,
                "network_mode": "local_evm_rpc",
                "rpc_url": self.rpc_server.url,
                "chain_id": TESTNET_CHAIN_ID,
                "contract_address": CONTRACT_ADDR,
            },
            token=self.tok_init,
        )
        self.assertEqual(c_pend, 422, r_pend)
        self.assertIn("must be accepted", r_pend["error"])

        # 3b. Confirmed agreement for real JSON-RPC minting
        terms_rpc = {
            "mandate": "sub_publishing_fr_rpc_b7",
            "territories": ["FR", "BE", "LU"],
            "share_percent": 50.0,
            "effective_from": "2027-01-01",
            "effective_to": "2030-12-31",
            "object_id": "O-B7-WORK",
        }
        prop_rpc = self._propose_and_accept_mandate("AGR-B7-RPC", terms_rpc, accept=True)

        # Rejection: Targeting Mainnet (chain_id=1) MUST be strictly forbidden (403 MAINNET_FORBIDDEN)
        c_main, r_main = self.oma.req(
            "POST",
            "/api/zav/agreements",
            {
                "action": "mint_nft",
                "agreement_id": "AGR-B7-RPC",
                "version": 1,
                "owner_wallet": RECIPIENT_WALLET,
                "network_mode": "public_testnet_rpc",
                "rpc_url": self.rpc_server.url,
                "chain_id": 1,
                "contract_address": CONTRACT_ADDR,
            },
            token=self.tok_init,
        )
        self.assertEqual(c_main, 403, r_main)
        self.assertEqual(r_main.get("code"), "MAINNET_FORBIDDEN")

        # Rejection: Direct unauthorized minter on EVM RPC reverts
        rpc_cli = EvmJsonRpcClient(self.rpc_server.url)
        with self.assertRaises(EvmRpcRevertError) as rev_ctx:
            rpc_cli.mint_locked_token(
                from_issuer=ATTACKER_WALLET,
                contract_address=CONTRACT_ADDR,
                owner_wallet=ATTACKER_WALLET,
                commitment_hex="11" * 32,
                issuance_id_hex="22" * 32,
            )
        self.assertIn("Only authorized OMA technical issuer", str(rev_ctx.exception))

        # Count royalty lines before minting (must stay identical!)
        conn_chk = sqlite3.connect(self.db_path)
        roy_lines_before = conn_chk.execute("SELECT COUNT(*) FROM royalty_lines").fetchone()[0]
        roy_alloc_before = conn_chk.execute("SELECT COUNT(*) FROM royalty_allocations").fetchone()[0]
        conn_chk.close()

        supply_before = rpc_cli.total_supply(CONTRACT_ADDR)

        # CRASH / LOST-RECEIPT SIMULATION:
        # EVM node commits token on-chain, then drops the HTTP response!
        self.rpc_server.state.drop_response_after_mint = True
        c_drop, r_drop = self.oma.req(
            "POST",
            "/api/zav/agreements",
            {
                "action": "mint_nft",
                "agreement_id": "AGR-B7-RPC",
                "version": 1,
                "owner_wallet": RECIPIENT_WALLET,
                "network_mode": "local_evm_rpc",
                "rpc_url": self.rpc_server.url,
                "chain_id": TESTNET_CHAIN_ID,
                "contract_address": CONTRACT_ADDR,
            },
            token=self.tok_init,
        )
        self.assertEqual(c_drop, 502, r_drop)
        self.assertEqual(r_drop.get("code"), "EVM_RPC_ERROR")
        # Token IS already minted on-chain!
        self.assertEqual(rpc_cli.total_supply(CONTRACT_ADDR), supply_before + 1)

        # COLD RESTART of OMA server before retry!
        self.oma.restart()

        # Retry after cold restart -> OMA reconciles on-chain tokenByIssuanceId WITHOUT minting a second token!
        c_rec, r_rec = self.oma.req(
            "POST",
            "/api/zav/agreements",
            {
                "action": "mint_nft",
                "agreement_id": "AGR-B7-RPC",
                "version": 1,
                "owner_wallet": RECIPIENT_WALLET,
                "network_mode": "local_evm_rpc",
                "rpc_url": self.rpc_server.url,
                "chain_id": TESTNET_CHAIN_ID,
                "contract_address": CONTRACT_ADDR,
            },
            token=self.tok_init,
        )
        self.assertEqual(c_rec, 201, r_rec)
        self.assertTrue(r_rec["reconciled"])
        self.assertEqual(r_rec["job_status"], "reconciled")
        self.assertEqual(r_rec["network_mode"], "local_evm_rpc")
        self.assertFalse(r_rec["is_simulated"])
        self.assertFalse(r_rec["rights_transfer_effect"])
        self.assertEqual(r_rec["chain_id"], TESTNET_CHAIN_ID)
        tid = r_rec["token_id"]
        self.assertEqual(rpc_cli.total_supply(CONTRACT_ADDR), supply_before + 1)  # ZERO double mint!

        # Third duplicate mint submit -> 200 idempotent_replay, same token_id, still ZERO double mint
        c_dup, r_dup = self.oma.req(
            "POST",
            "/api/zav/agreements",
            {
                "action": "mint_nft",
                "agreement_id": "AGR-B7-RPC",
                "version": 1,
                "owner_wallet": RECIPIENT_WALLET,
                "network_mode": "local_evm_rpc",
                "rpc_url": self.rpc_server.url,
                "chain_id": TESTNET_CHAIN_ID,
                "contract_address": CONTRACT_ADDR,
            },
            token=self.tok_init,
        )
        self.assertEqual(c_dup, 200, r_dup)
        self.assertTrue(r_dup["idempotent_replay"])
        self.assertEqual(r_dup["token_id"], tid)
        self.assertEqual(rpc_cli.total_supply(CONTRACT_ADDR), supply_before + 1)

        # ERC-5192 Soulbound lock: transferFrom MUST revert on-chain!
        with self.assertRaises(EvmRpcRevertError) as tr_ctx:
            rpc_cli.attempt_transfer_from(
                caller=RECIPIENT_WALLET,
                contract_address=CONTRACT_ADDR,
                from_addr=RECIPIENT_WALLET,
                to_addr=ATTACKER_WALLET,
                token_id=tid,
            )
        self.assertIn("ERC-5192: Token is locked", str(tr_ctx.exception))

        # Zero PII leaked in on-chain state file
        onchain_dump = (self.tmp_path / "evm_state.json").read_text(encoding="utf-8")
        for forbidden_pii in ("Editore Titolare", "SubEditore Francia", "00123456789", "O-B7-WORK", "sub_publishing_fr_rpc_b7"):
            self.assertNotIn(forbidden_pii, onchain_dump)

        # Zero royalty lines created by NFT mint
        conn_chk2 = sqlite3.connect(self.db_path)
        self.assertEqual(conn_chk2.execute("SELECT COUNT(*) FROM royalty_lines").fetchone()[0], roy_lines_before)
        self.assertEqual(conn_chk2.execute("SELECT COUNT(*) FROM royalty_allocations").fetchone()[0], roy_alloc_before)
        conn_chk2.close()

        # Save details for independent verification test
        self.__class__._rpc_attestation = {
            "token_id": tid,
            "chain_id": TESTNET_CHAIN_ID,
            "contract_address": CONTRACT_ADDR,
            "owner_wallet": RECIPIENT_WALLET,
            "version": 1,
            "document_sha256": prop_rpc["document_sha256"],
            "terms": terms_rpc,
            "private_salt": r_rec["private_salt"],
            "commitment_hash": r_rec["commitment_hash"],
        }

    # ------------------------------------------------------------------
    # TEST 4: Independent JSON-RPC Verification (Python + CLI) WITH OMA COMPLETELY STOPPED
    # ------------------------------------------------------------------
    def test_04_independent_jsonrpc_verification_without_oma(self):
        att = getattr(self.__class__, "_rpc_attestation", None)
        if not att:
            self.test_03_erc5192_rpc_mint_reconciliation_and_rejection_gates()
            att = self.__class__._rpc_attestation

        # STOP OMA COMPLETELY to prove 100% independent verification without any OMA API or SQLite!
        self.oma.stop()
        try:
            # 4a. Valid independent verification via Python client
            res_ok = independent_rpc_verify_attestation(
                rpc_url=self.rpc_server.url,
                expected_chain_id=att["chain_id"],
                contract_address=att["contract_address"],
                token_id=att["token_id"],
                agreement_version=att["version"],
                document_sha256=att["document_sha256"],
                terms_payload=att["terms"],
                private_salt=att["private_salt"],
                expected_owner_wallet=att["owner_wallet"],
            )
            self.assertTrue(res_ok.verified, res_ok.diagnostics)
            self.assertFalse(res_ok.rights_transfer_effect)
            self.assertTrue(all(res_ok.checks.values()), res_ok.checks)

            # 4b. Standalone CLI subprocess verification (--rpc-url --json)
            cli_cmd = [
                sys.executable,
                "-B",
                str(ROOT / "experiments/zav/verify_attestation.py"),
                "--rpc-url", self.rpc_server.url,
                "--chain-id", str(att["chain_id"]),
                "--contract", att["contract_address"],
                "--token-id", str(att["token_id"]),
                "--version", str(att["version"]),
                "--doc-sha", att["document_sha256"],
                "--terms-json", json.dumps(att["terms"], sort_keys=True),
                "--salt", att["private_salt"],
                "--expected-owner", att["owner_wallet"],
                "--json",
            ]
            proc = subprocess.run(cli_cmd, capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            cli_out = json.loads(proc.stdout)
            self.assertTrue(cli_out["verified"])
            self.assertTrue(cli_out["checks"]["erc5192_locked"])
            self.assertTrue(cli_out["checks"]["commitment_match"])
            self.assertFalse(cli_out["rights_transfer_effect"])

            # 4c. Failure cases: wrong chain ID, wrong contract, wrong salt, tampered terms, wrong owner
            res_chain = independent_rpc_verify_attestation(
                rpc_url=self.rpc_server.url,
                expected_chain_id=80002,
                contract_address=att["contract_address"],
                token_id=att["token_id"],
                agreement_version=att["version"],
                document_sha256=att["document_sha256"],
                terms_payload=att["terms"],
                private_salt=att["private_salt"],
            )
            self.assertFalse(res_chain.verified)
            self.assertIn("Chain ID mismatch", res_chain.diagnostics)

            res_ctr = independent_rpc_verify_attestation(
                rpc_url=self.rpc_server.url,
                expected_chain_id=att["chain_id"],
                contract_address="0x000000000000000000000000000000000000dead",
                token_id=att["token_id"],
                agreement_version=att["version"],
                document_sha256=att["document_sha256"],
                terms_payload=att["terms"],
                private_salt=att["private_salt"],
            )
            self.assertFalse(res_ctr.verified)
            self.assertIn("No deployed contract bytecode", res_ctr.diagnostics)

            res_salt = independent_rpc_verify_attestation(
                rpc_url=self.rpc_server.url,
                expected_chain_id=att["chain_id"],
                contract_address=att["contract_address"],
                token_id=att["token_id"],
                agreement_version=att["version"],
                document_sha256=att["document_sha256"],
                terms_payload=att["terms"],
                private_salt="tampered-wrong-salt",
            )
            self.assertFalse(res_salt.verified)
            self.assertIn("Commitment hash mismatch", res_salt.diagnostics)

            bad_terms = dict(att["terms"], share_percent=99.0)
            res_terms = independent_rpc_verify_attestation(
                rpc_url=self.rpc_server.url,
                expected_chain_id=att["chain_id"],
                contract_address=att["contract_address"],
                token_id=att["token_id"],
                agreement_version=att["version"],
                document_sha256=att["document_sha256"],
                terms_payload=bad_terms,
                private_salt=att["private_salt"],
            )
            self.assertFalse(res_terms.verified)
            self.assertIn("Commitment hash mismatch", res_terms.diagnostics)

            res_own = independent_rpc_verify_attestation(
                rpc_url=self.rpc_server.url,
                expected_chain_id=att["chain_id"],
                contract_address=att["contract_address"],
                token_id=att["token_id"],
                agreement_version=att["version"],
                document_sha256=att["document_sha256"],
                terms_payload=att["terms"],
                private_salt=att["private_salt"],
                expected_owner_wallet=ATTACKER_WALLET,
            )
            self.assertFalse(res_own.verified)
            self.assertIn("Owner wallet mismatch", res_own.diagnostics)
        finally:
            self.oma.start()

    # ------------------------------------------------------------------
    # TEST 5: NFT Possession Grants ZERO Access & Transfers ZERO Rights
    # ------------------------------------------------------------------
    def test_05_nft_possession_grants_zero_access_and_requires_formal_oma_acceptance(self):
        # Upload a real master WAV for R-B7-MASTER as admin
        wav_bytes = _make_wav_bytes()
        q = urllib.parse.urlencode({
            "entity": "recording",
            "owner": "R-B7-MASTER",
            "kind": "audio",
            "name": "b7_master.wav",
        })
        c_up, up = self.oma.req(
            "POST",
            f"/api/media?{q}",
            body=wav_bytes,
            token=self.tok_admin,
            headers={"Content-Type": "audio/wav"},
        )
        self.assertEqual(c_up, 201, up)
        master_fid = up["file_id"]

        # Deposit a private encrypted contract document for AGR-B7-RPC
        import base64
        contract_raw = b"%PDF-1.4 PRIVATE MANDATE ORIGINAL B7"
        c_doc, doc = self.oma.req(
            "POST",
            "/api/zav/agreements/document",
            {
                "agreement_id": "AGR-B7-RPC",
                "version": 1,
                "filename": "mandato_subpub_fr_v1.pdf",
                "mime_type": "application/pdf",
                "document_b64": base64.b64encode(contract_raw).decode("ascii"),
            },
            token=self.tok_init,
        )
        self.assertEqual(c_doc, 201, doc)
        self.assertEqual(doc["agreement_id"], "AGR-B7-RPC")

        # Sanity check: authorized contract party CAN read the private original
        st_doc_party, raw_party = self.oma.req(
            "GET",
            "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-B7-RPC&version=1",
            token=self.tok_init,
        )
        self.assertEqual(st_doc_party, 200)
        self.assertEqual(raw_party, contract_raw)

        # 5a. Anonymous caller waving the valid on-chain ERC-5192 wallet/token gets ZERO access (401)
        token_headers = {
            "X-OMA-Wallet": RECIPIENT_WALLET,
            "X-OMA-NFT-Contract": CONTRACT_ADDR,
            "X-OMA-NFT-Token-Id": "1",
        }
        st_aud_anon, _ = self.oma.req("GET", f"/api/audio/{master_fid}", headers=token_headers)
        self.assertEqual(st_aud_anon, 401)

        st_doc_anon, _ = self.oma.req(
            "GET",
            "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-B7-RPC&version=1",
            headers=token_headers,
        )
        self.assertEqual(st_doc_anon, 401)

        # 5b. Authenticated registered user WITHOUT OMA rights (u-b7-outsider) waving the valid token gets ZERO access (403)
        st_aud_out, _ = self.oma.req("GET", f"/api/audio/{master_fid}", token=self.tok_outsider, headers=token_headers)
        self.assertEqual(st_aud_out, 403)

        st_doc_out, _ = self.oma.req(
            "GET",
            "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-B7-RPC&version=1",
            token=self.tok_outsider,
            headers=token_headers,
        )
        self.assertEqual(st_doc_out, 403)

        # 5c. Rights transfer / amendment ALWAYS requires formal bilateral acceptance in OMA:
        # Propose v2 terms (extending territory to DE) -> still status='proposed' (partner has NOT accepted yet)
        c_upd, upd = self.oma.req(
            "POST",
            "/api/zav/agreements",
            {
                "action": "update_terms",
                "agreement_id": "AGR-B7-RPC",
                "actor_id": "S-B7-INIT",
                "terms": {
                    "mandate": "sub_publishing_fr_de_rpc_b7_v2",
                    "territories": ["FR", "BE", "LU", "DE"],
                    "share_percent": 50.0,
                    "effective_from": "2027-01-01",
                    "effective_to": "2030-12-31",
                    "object_id": "O-B7-WORK",
                },
            },
            token=self.tok_init,
        )
        self.assertEqual(c_upd, 200, upd)
        self.assertEqual(upd["version"], 2)

        # Attempt to register a right grant for DE under unaccepted v2 -> REJECTED!
        c_gr_fail, r_gr_fail = self.oma.req(
            "POST",
            "/api/zav/agreements",
            {
                "action": "grant_right",
                "agreement_id": "AGR-B7-RPC",
                "agreement_version": 2,
                "object_type": "work",
                "object_id": "O-B7-WORK",
                "right_type": "publishing_admin",
                "grantor_id": "S-B7-INIT",
                "grantee_id": "S-B7-PARTNER",
                "territories_included": "DE",
                "share_percent": 50.0,
                "valid_from": "2027-01-01",
                "valid_to": "2030-12-31",
            },
            token=self.tok_init,
        )
        self.assertIn(c_gr_fail, (403, 422), r_gr_fail)

        # Attempt to mint NFT for unaccepted v2 -> REJECTED!
        c_m2_fail, r_m2_fail = self.oma.req(
            "POST",
            "/api/zav/agreements",
            {
                "action": "mint_nft",
                "agreement_id": "AGR-B7-RPC",
                "version": 2,
                "owner_wallet": RECIPIENT_WALLET,
                "network_mode": "local_evm_rpc",
                "rpc_url": self.rpc_server.url,
                "chain_id": TESTNET_CHAIN_ID,
                "contract_address": CONTRACT_ADDR,
            },
            token=self.tok_init,
        )
        self.assertEqual(c_m2_fail, 422, r_m2_fail)

        # Now partner formally accepts v2 in OMA!
        c_acc2, r_acc2 = self.oma.req(
            "POST",
            "/api/zav/agreements",
            {
                "action": "accept",
                "agreement_id": "AGR-B7-RPC",
                "version": 2,
                "partner_id": "S-B7-PARTNER",
            },
            token=self.tok_partner,
        )
        self.assertEqual(c_acc2, 200, r_acc2)

        # After formal bilateral acceptance in OMA, registering the DE right grant SUCCEEDS (201)
        c_gr_ok, r_gr_ok = self.oma.req(
            "POST",
            "/api/zav/agreements",
            {
                "action": "grant_right",
                "agreement_id": "AGR-B7-RPC",
                "agreement_version": 2,
                "object_type": "work",
                "object_id": "O-B7-WORK",
                "right_type": "publishing_admin",
                "grantor_id": "S-B7-INIT",
                "grantee_id": "S-B7-PARTNER",
                "territories_included": "DE",
                "share_percent": 50.0,
                "valid_from": "2027-01-01",
                "valid_to": "2030-12-31",
            },
            token=self.tok_init,
        )
        self.assertEqual(c_gr_ok, 201, r_gr_ok)

        # Now minting v2 succeeds and chains to v1 via supersedes_job_id while v1 remains independently verifiable!
        c_m2_ok, r_m2_ok = self.oma.req(
            "POST",
            "/api/zav/agreements",
            {
                "action": "mint_nft",
                "agreement_id": "AGR-B7-RPC",
                "version": 2,
                "owner_wallet": RECIPIENT_WALLET,
                "network_mode": "local_evm_rpc",
                "rpc_url": self.rpc_server.url,
                "chain_id": TESTNET_CHAIN_ID,
                "contract_address": CONTRACT_ADDR,
            },
            token=self.tok_init,
        )
        self.assertEqual(c_m2_ok, 201, r_m2_ok)
        self.assertIsNotNone(r_m2_ok["supersedes_job_id"])
        self.assertNotEqual(r_m2_ok["token_id"], self.__class__._rpc_attestation["token_id"])

        # Both v1 (historical) and v2 (current) verify independently via JSON-RPC!
        v1 = self.__class__._rpc_attestation
        res_v1_still_valid = independent_rpc_verify_attestation(
            rpc_url=self.rpc_server.url,
            expected_chain_id=TESTNET_CHAIN_ID,
            contract_address=CONTRACT_ADDR,
            token_id=v1["token_id"],
            agreement_version=1,
            document_sha256=v1["document_sha256"],
            terms_payload=v1["terms"],
            private_salt=v1["private_salt"],
            expected_owner_wallet=RECIPIENT_WALLET,
        )
        self.assertTrue(res_v1_still_valid.verified, res_v1_still_valid.diagnostics)


if __name__ == "__main__":
    unittest.main()
