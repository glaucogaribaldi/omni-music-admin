"""
Astra Second Audit Remediation — Block 1 Acceptance & Rejection Suite:
Strict Private Scope Binding (Mandate Object/Right/Territory/Period + Beneficiary/Expiry-Bound Owner Exceptions).

Verifies over live loopback HTTP on Schema v12:
  1. Same two parties (S-ALPHA & S-BETA), TWO distinct works (W-R2-01, W-R2-02), administrative
     mandate granted to S-MANDATARY ONLY on W-R2-01 (publishing_admin, FR, 2026-01-01..2026-12-31):
     - AGR-W1-FR-2026 (W-R2-01, publishing_admin, FR, 2026) -> 200 ALLOWED (byte-exact).
     - AGR-W2-FR-2026 (same parties, W-R2-02, FR, 2026)     -> 403 DENIED (different work).
     - AGR-W1-IT-2026 (same parties, W-R2-01, IT, 2026)     -> 403 DENIED (different territory).
     - AGR-W1-SYNC-26 (same parties, W-R2-01, sync, FR)     -> 403 DENIED (different right_type).
     - AGR-W1-FR-2027 (same parties, W-R2-01, FR, 2027)     -> 403 DENIED (outside mandate period).
     - AGR-W1-FR-2026 queried after mandate expiry (2027)   -> 403 DENIED (mandate expired).
  2. Mandate-scoped statement_extract on S-ALPHA returns ONLY allocations matching
     (W-R2-01, publishing, FR, 2026) and DENIES queries for IT, master, or 2027 (403).
  3. Two distinct operators (op1@oma.internal, op2@oma.internal) + temporary single-document
     Owner exception granted by Giacomo ONLY to op1 on AGR-W1-FR-2026@v1 (2026-06-01..2026-06-30):
     - op1 inside window on AGR-W1-FR-2026@v1 -> 200 ALLOWED.
     - op2 (other operator) on AGR-W1-FR-2026@v1 inside window -> 403 DENIED.
     - op1 on AGR-W2-FR-2026@v1 inside window -> 403 DENIED.
     - op1 on AGR-W1-FR-2026@v1 AFTER expires_at (2026-07-01) -> 403 DENIED.
     - After explicit revocation -> op1 inside window -> 403 DENIED.
     - Wildcard 'ALL' resource_key -> 422; non-admin grant attempt -> 403.
"""
from datetime import datetime, timezone
import base64
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from auth import hash_password
import contracts_accounting
from migrate_catalog import migrate_copy
import server
from server import OMARequestHandler


class AuditR2Step1PrivateScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "audit_r2_step1_v12.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {
            "giacomo@oma.internal": "GiacomoR2_!2026",
            "op1@oma.internal": "OpOneR2_!2026",
            "op2@oma.internal": "OpTwoR2_!2026",
            "alpha@oma.internal": "AlphaR2_!2026",
            "beta@oma.internal": "BetaR2_!2026",
            "mandatary@oma.internal": "MandR2_!2026",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        conn = sqlite3.connect(cls.db_path)
        conn.row_factory = sqlite3.Row
        with conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] >= 12
            conn.execute(
                "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES ('giacomo@oma.internal', 'test:r2s1', 'sub|giacomo', 1)"
            )
            for uid in ("op1@oma.internal", "op2@oma.internal", "alpha@oma.internal", "beta@oma.internal", "mandatary@oma.internal"):
                conn.execute(
                    "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:r2s1', ?, 0)",
                    (uid, f"sub|{uid}"),
                )
            for op_uid in ("op1@oma.internal", "op2@oma.internal"):
                conn.execute(
                    "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', ?, 'catalog_manager')",
                    (op_uid,),
                )
            conn.executemany(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES (?, 'C-00001', ?, ?, ?, 1)",
                [
                    ("S-ALPHA", "Alpha Publishing Srl", "00112233441", "Editore"),
                    ("S-BETA", "Beta Counterparty SAS", "00112233442", "Sub-Editore"),
                    ("S-MANDATARY", "Scoped Work1 FR Admin", "00112233443", "Amministratore"),
                    ("S-OP1", "Operator One", "00112233444", "Operatore"),
                    ("S-OP2", "Operator Two", "00112233445", "Operatore"),
                ],
            )
            conn.executemany(
                """INSERT INTO zav_account_representations (
                    rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                ) VALUES (?, 'C-00001', ?, ?, ?, ?, 'active', ?, '2025-01-01', NULL)""",
                [
                    ("REP-R2-A", "alpha@oma.internal", "S-ALPHA", "rightsholder", 1, "1" * 64),
                    ("REP-R2-B", "beta@oma.internal", "S-BETA", "external_partner", 0, "2" * 64),
                    ("REP-R2-M", "mandatary@oma.internal", "S-MANDATARY", "external_partner", 0, "3" * 64),
                    ("REP-R2-O1", "op1@oma.internal", "S-OP1", "operator", 1, "4" * 64),
                    ("REP-R2-O2", "op2@oma.internal", "S-OP2", "operator", 1, "5" * 64),
                ],
            )
            # Two distinct works + one recording for multi-domain statement tests
            conn.executemany(
                "INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES (?, 'C-00001', ?, ?, ?, 'SIAE', 'IT', 'Pronta', 1)",
                [
                    ("W-R2-01", "Work One (Mandated FR)", "T5000000001", "REP-R2-01"),
                    ("W-R2-02", "Work Two (NOT Mandated)", "T5000000002", "REP-R2-02"),
                ],
            )
            conn.execute(
                """INSERT INTO recordings (
                    registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                    titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                    etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                ) VALUES ('R-R2-01', 'CAT-00001', 'C-00001', 'ITR202600001', 'ITR202600001',
                          'Master One', 'Original', 'S-ALPHA', 'Alpha Artist', 180, 'Audio', 'IT',
                          'Alpha Label', 2026, '2026 Alpha', 'Pronto', 1, 0, 1)"""
            )
        conn.close()

        os.environ["OMA_CONFIG_DIR"] = str(cls.config_dir)
        os.environ["OMA_DB_PATH"] = str(cls.db_path)
        os.environ["OMA_ERN_XSD"] = str(ROOT / "schemas/ddex-432/release-notification.xsd")
        server.DB_PATH = str(cls.db_path)

        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), OMARequestHandler)
        cls.port = cls.srv.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()
        time.sleep(0.08)

    @classmethod
    def tearDownClass(cls):
        contracts_accounting.set_server_utc_clock(None)
        cls.srv.shutdown()
        cls.srv.server_close()
        os.environ.pop("OMA_CONFIG_DIR", None)
        os.environ.pop("OMA_DB_PATH", None)
        cls.tmp.cleanup()

    def _login(self, uid):
        data = json.dumps({"user_id": uid, "password": self.passwords[uid]}).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/api/auth/login", data=data,
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode())["token"]

    def _hdr(self, uid, subject=None):
        h = {"Authorization": f"Bearer {self._login(uid)}", "X-OMA-Client": "C-00001"}
        if subject:
            h["X-OMA-Subject"] = subject
        return h

    def _req(self, method, path, payload=None, headers=None):
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                raw = r.read()
                if "application/json" in (r.headers.get("Content-Type") or ""):
                    return r.status, json.loads(raw.decode())
                return r.status, raw
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"raw": raw}

    def test_r2_step1_mandate_scope_boundaries_and_temporary_operator_exception(self):
        hdr_a = self._hdr("alpha@oma.internal", subject="S-ALPHA")
        hdr_b = self._hdr("beta@oma.internal", subject="S-BETA")
        hdr_m = self._hdr("mandatary@oma.internal", subject="S-MANDATARY")
        hdr_op1 = self._hdr("op1@oma.internal", subject="S-OP1")
        hdr_op2 = self._hdr("op2@oma.internal", subject="S-OP2")
        hdr_g = self._hdr("giacomo@oma.internal")

        # 1. Grant S-MANDATARY an explicit accepted mandate from S-ALPHA ONLY on:
        #    work=W-R2-01, right=publishing_admin, territory=FR, period=2026-01-01..2026-12-31
        self.assertEqual(self._req("POST", "/api/zav/agreements", {
            "action": "propose", "agreement_id": "AGR-MANDATE-W1-FR", "form_type": "PUB",
            "initiator_id": "S-ALPHA", "partner_id": "S-MANDATARY",
            "effective_from": "2026-01-01", "effective_to": "2026-12-31",
            "terms": {
                "object_type": "work", "objects": ["W-R2-01"],
                "right_types": ["publishing_admin"], "territories": "FR",
                "territories_excluded": "IT", "max_share_percent": 100.0,
            },
        }, headers=hdr_a)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/agreements", {
            "action": "accept", "agreement_id": "AGR-MANDATE-W1-FR", "version": 1, "on_date": "2026-01-05",
        }, headers=hdr_m)[0], 200)
        self.assertEqual(self._req("POST", "/api/zav/agreements", {
            "action": "grant_right", "grant_id": "GRT-MANDATE-W1-FR",
            "agreement_id": "AGR-MANDATE-W1-FR", "agreement_version": 1,
            "object_type": "work", "object_id": "W-R2-01", "right_type": "publishing_admin",
            "grantor_id": "S-ALPHA", "grantee_id": "S-MANDATARY",
            "territory_scope": "REGIONAL", "territories_included": "FR", "territories_excluded": "IT",
            "share_percent": 100.0, "exclusive": False,
            "valid_from": "2026-01-01", "valid_to": "2026-12-31",
        }, headers=hdr_a)[0], 201)

        # 2. Create FIVE contracts between the EXACT SAME TWO PARTIES (S-ALPHA & S-BETA)
        #    with distinct encrypted PDFs to test every single scope dimension:
        contracts_spec = [
            ("AGR-W1-FR-2026", "W-R2-01", "publishing_admin", "FR", "2026-01-01", "2026-12-31", b"%PDF-1.7 WORK1 FR 2026 PUB"),
            ("AGR-W2-FR-2026", "W-R2-02", "publishing_admin", "FR", "2026-01-01", "2026-12-31", b"%PDF-1.7 WORK2 FR 2026 PUB SECRET"),
            ("AGR-W1-IT-2026", "W-R2-01", "publishing_admin", "IT", "2026-01-01", "2026-12-31", b"%PDF-1.7 WORK1 IT 2026 PUB SECRET"),
            ("AGR-W1-SYNC-26", "W-R2-01", "synchronization", "FR", "2026-01-01", "2026-12-31", b"%PDF-1.7 WORK1 FR 2026 SYNC SECRET"),
            ("AGR-W1-FR-2027", "W-R2-01", "publishing_admin", "FR", "2027-01-01", "2027-12-31", b"%PDF-1.7 WORK1 FR 2027 PUB SECRET"),
        ]
        for aid, wid, rtype, terr, ef, et, pdf_bytes in contracts_spec:
            st, res = self._req("POST", "/api/zav/agreements", {
                "action": "propose", "agreement_id": aid, "form_type": "SUB",
                "initiator_id": "S-ALPHA", "partner_id": "S-BETA",
                "effective_from": ef, "effective_to": et,
                "terms": {
                    "object_type": "work", "objects": [wid],
                    "right_types": [rtype], "territories": terr, "max_share_percent": 50.0,
                },
                "document_b64": base64.b64encode(pdf_bytes).decode("ascii"),
                "filename": f"{aid}.pdf",
            }, headers=hdr_a)
            self.assertEqual(st, 201, res)
            self.assertEqual(self._req("POST", "/api/zav/agreements", {
                "action": "accept", "agreement_id": aid, "version": 1, "on_date": "2026-01-10",
            }, headers=hdr_b)[0], 200)

        def _set_server_utc(iso_ts: str):
            dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).astimezone(timezone.utc)
            contracts_accounting.set_server_utc_clock(lambda _dt=dt: _dt)

        try:
            # ---- CHECK A: S-MANDATARY BOUNDARY MATRIX ON CONTRACTS (SERVER UTC = 2026-06-15) ----
            _set_server_utc("2026-06-15T12:00:00Z")
            # 1) Exact match (W-R2-01, publishing_admin, FR, 2026) -> 200 ALLOWED!
            st_ok, raw_ok = self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-W1-FR-2026&version=1&territory=FR&client=C-00001",
                headers=hdr_m,
            )
            self.assertEqual(st_ok, 200, raw_ok)
            self.assertEqual(raw_ok, b"%PDF-1.7 WORK1 FR 2026 PUB")

            # 2) Same parties, DIFFERENT WORK (W-R2-02) -> 403 DENIED!
            st_w2, err_w2 = self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-W2-FR-2026&version=1&territory=FR&client=C-00001",
                headers=hdr_m,
            )
            self.assertEqual(st_w2, 403, err_w2)

            # 3) Same work, DIFFERENT TERRITORY (IT) -> 403 DENIED!
            st_it, err_it = self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-W1-IT-2026&version=1&territory=IT&client=C-00001",
                headers=hdr_m,
            )
            self.assertEqual(st_it, 403, err_it)

            # 4) Same work & FR, DIFFERENT RIGHT (synchronization) -> 403 DENIED!
            st_sy, err_sy = self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-W1-SYNC-26&version=1&territory=FR&client=C-00001",
                headers=hdr_m,
            )
            self.assertEqual(st_sy, 403, err_sy)

            # 5) Same work & FR & right, OUTSIDE MANDATE PERIOD (2027) -> 403 DENIED!
            st_p27, err_p27 = self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-W1-FR-2027&version=1&territory=FR&client=C-00001",
                headers=hdr_m,
            )
            self.assertEqual(st_p27, 403, err_p27)

            # 6) Valid contract queried AFTER mandate expiry (SERVER UTC = 2027-01-02; client spoofed ?on_date=2026-06-15 IGNORED!) -> 403 DENIED!
            _set_server_utc("2027-01-02T09:00:00Z")
            st_exp, err_exp = self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-W1-FR-2026&version=1&territory=FR&on_date=2026-06-15&client=C-00001",
                headers=hdr_m,
            )
            self.assertEqual(st_exp, 403, err_exp)

            _set_server_utc("2026-06-15T12:00:00Z")
            # Direct party S-BETA STILL reads ALL 5 contracts (including AGR-W2-FR-2026) cleanly (200)
            st_b_w2, raw_b_w2 = self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-W2-FR-2026&version=1&client=C-00001",
                headers=hdr_b,
            )
            self.assertEqual(st_b_w2, 200)
            self.assertEqual(raw_b_w2, b"%PDF-1.7 WORK2 FR 2026 PUB SECRET")

            # ---- CHECK B: MANDATE-SCOPED STATEMENT EXTRACT FILTERING ----
            for dom, otype, oid, terr, amt, key in (
                ("publishing", "work", "W-R2-01", "FR", 6000, "r2:w1:fr"),
                ("publishing", "work", "W-R2-02", "FR", 4000, "r2:w2:fr"),
                ("publishing", "work", "W-R2-01", "IT", 3000, "r2:w1:it"),
                ("master", "recording", "R-R2-01", "FR", 5000, "r2:m1:fr"),
            ):
                self.assertEqual(self._req("POST", "/api/zav/accounting", {
                    "action": "register_split", "domain": dom, "object_type": otype, "object_id": oid,
                    "soggetto_id": "S-ALPHA", "territory": terr, "share_bps": 10000,
                    "valid_from": "2026-06-01", "valid_to": "2026-06-30",
                }, headers=hdr_op1)[0], 201)
                self.assertEqual(self._req("POST", "/api/zav/accounting", {
                    "action": "post_line", "domain": dom, "object_type": otype, "object_id": oid,
                    "territory": terr, "periodo": "2026-06", "usage_date": "2026-06-15",
                    "net_cents": amt, "idempotency_key": key,
                }, headers=hdr_op1)[0], 201)

            # S-MANDATARY querying S-ALPHA's extract sees ONLY W-R2-01 / publishing / FR (6000 cents), NOT W-R2-02 (4000), IT (3000), or master (5000)!
            st_m_ex, m_ex = self._req(
                "GET", "/api/zav/private/read?resource_type=statement_extract&resource_id=S-ALPHA&periodo=2026-06&client=C-00001",
                headers=hdr_m,
            )
            self.assertEqual(st_m_ex, 200, m_ex)
            self.assertTrue(m_ex.get("mandate_scoped"))
            self.assertEqual(m_ex["total_cents"], 6000)
            self.assertEqual([(a["object_id"], a["domain"], a["territory"]) for a in m_ex["allocations"]], [("W-R2-01", "publishing", "FR")])

            # Requesting unmandated territory (IT), domain (master), or period (2027-01) -> 403 DENIED!
            self.assertEqual(self._req("GET", "/api/zav/private/read?resource_type=statement_extract&resource_id=S-ALPHA&territory=IT&client=C-00001", headers=hdr_m)[0], 403)
            self.assertEqual(self._req("GET", "/api/zav/private/read?resource_type=statement_extract&resource_id=S-ALPHA&domain=master&client=C-00001", headers=hdr_m)[0], 403)
            self.assertEqual(self._req("GET", "/api/zav/private/read?resource_type=statement_extract&resource_id=S-ALPHA&periodo=2027-01&client=C-00001", headers=hdr_m)[0], 403)

            # ---- CHECK C: TWO OPERATORS (op1, op2) + TEMPORARY SINGLE-DOCUMENT OWNER EXCEPTION ----
            # Neither op1 nor op2 can read either contract without an exception
            self.assertEqual(self._req("GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-W1-FR-2026&version=1&client=C-00001", headers=hdr_op1)[0], 403)
            self.assertEqual(self._req("GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-W1-FR-2026&version=1&client=C-00001", headers=hdr_op2)[0], 403)

            # Rejection: non-Global-Admin cannot grant exceptions (403)
            self.assertEqual(self._req("POST", "/api/zav/private/exceptions", {
                "action": "grant", "beneficiary_user_id": "op1@oma.internal",
                "resource_type": "agreement_document", "resource_key": "AGR-W1-FR-2026@v1",
                "valid_from": "2026-06-01T00:00:00Z", "expires_at": "2026-06-30T23:59:59Z", "reason": "Self grant",
            }, headers=hdr_op1)[0], 403)

            # Rejection: wildcard 'ALL' resource_key forbidden (422) & expires_at < valid_from forbidden (422)
            self.assertEqual(self._req("POST", "/api/zav/private/exceptions", {
                "action": "grant", "beneficiary_user_id": "op1@oma.internal",
                "resource_type": "agreement_document", "resource_key": "ALL",
                "valid_from": "2026-06-01T00:00:00Z", "expires_at": "2026-06-30T23:59:59Z", "reason": "Wildcard attempt",
            }, headers=hdr_g)[0], 422)
            self.assertEqual(self._req("POST", "/api/zav/private/exceptions", {
                "action": "grant", "beneficiary_user_id": "op1@oma.internal",
                "resource_type": "agreement_document", "resource_key": "AGR-W1-FR-2026@v1",
                "valid_from": "2026-06-30T00:00:00Z", "expires_at": "2026-06-01T00:00:00Z", "reason": "Backwards dates",
            }, headers=hdr_g)[0], 422)

            # Giacomo grants temporary single-document exception ONLY to op1 on AGR-W1-FR-2026@v1 (2026-06-01..2026-06-30)
            st_ge, exc = self._req("POST", "/api/zav/private/exceptions", {
                "action": "grant", "beneficiary_user_id": "op1@oma.internal",
                "resource_type": "agreement_document", "resource_key": "AGR-W1-FR-2026@v1",
                "valid_from": "2026-06-01T00:00:00Z", "expires_at": "2026-06-30T23:59:59Z",
                "reason": "Time-boxed June audit exception for op1 only",
            }, headers=hdr_g)
            self.assertEqual(st_ge, 201, exc)
            exc_id = exc["exception_id"]

            # 1) op1 inside server UTC window (2026-06-15) on AGR-W1-FR-2026@v1 -> 200 ALLOWED!
            st_o1_ok, raw_o1 = self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-W1-FR-2026&version=1&client=C-00001",
                headers=hdr_op1,
            )
            self.assertEqual(st_o1_ok, 200)
            self.assertEqual(raw_o1, b"%PDF-1.7 WORK1 FR 2026 PUB")

            # 2) op2 (DIFFERENT operator) on the SAME document inside the SAME window -> 403 DENIED!
            st_o2_no, _ = self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-W1-FR-2026&version=1&client=C-00001",
                headers=hdr_op2,
            )
            self.assertEqual(st_o2_no, 403)

            # 3) op1 on the SECOND document (AGR-W2-FR-2026@v1) inside the SAME window -> 403 DENIED!
            st_o1_w2, _ = self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-W2-FR-2026&version=1&client=C-00001",
                headers=hdr_op1,
            )
            self.assertEqual(st_o1_w2, 403)

            # 4) op1 on AGR-W1-FR-2026@v1 AFTER expiry (SERVER UTC = 2026-07-01, spoofed ?on_date=2026-06-15 IGNORED!) -> 403 DENIED!
            _set_server_utc("2026-07-01T00:00:01Z")
            st_o1_exp, _ = self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-W1-FR-2026&version=1&on_date=2026-06-15&client=C-00001",
                headers=hdr_op1,
            )
            self.assertEqual(st_o1_exp, 403)

            # 5) Immediate revocation by Giacomo -> op1 DENIED (403) even when SERVER UTC is back inside June window!
            _set_server_utc("2026-06-15T12:00:00Z")
            self.assertEqual(self._req("POST", "/api/zav/private/exceptions", {
                "action": "revoke", "exception_id": exc_id,
            }, headers=hdr_g)[0], 200)
            st_o1_rev, _ = self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-W1-FR-2026&version=1&client=C-00001",
                headers=hdr_op1,
            )
            self.assertEqual(st_o1_rev, 403)
        finally:
            contracts_accounting.set_server_utc_clock(None)


if __name__ == "__main__":
    unittest.main()
