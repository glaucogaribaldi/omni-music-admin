"""
Astra Third Audit Remediation — Block 1 Acceptance & Rejection Suite:
Strict Separation Between Authorization Time (Authoritative Server UTC Clock)
and Historical Accounting Period Filters.

Verifies over live loopback HTTP with a server-side controlled UTC clock:
  1. Today within window (2026-06-15T12:00:00Z):
     - Active mandate (2026-01-01..2026-12-31) reads contract & current statement (200).
     - Active temporary operator exception (2026-06-01..2026-06-30) reads bound document (200).
  2. Consultation of a HISTORICAL statement (periodo=2026-03) while mandate is active today
     (server UTC = 2026-09-10T10:00:00Z):
     - Returns 200 ALLOWED with ONLY the mandated historical slice (W-R3-01 / publishing / FR).
  3. Today AFTER operator exception expiry (server UTC = 2026-07-01T00:00:01Z):
     - Operator is DENIED (403), EVEN IF the HTTP request injects `?on_date=2026-06-15`.
  4. Today AFTER mandate expiry (server UTC = 2027-01-02T09:00:00Z):
     - Mandatary attempting to read a HISTORICAL statement (`periodo=2026-03` or `periodo=2026-06`)
       OR historical contract (`AGR-R3-W1-FR`) is DENIED (403), EVEN IF the HTTP request injects
       `?on_date=2026-06-15`! (Astra closing criterion: "mandato scaduto con rendiconto storico").
     - Direct rightsholder (`S-R3-ALPHA`) STILL reads their own historical statement (200).
  5. Immediate revocation inside the active window (server UTC = 2026-06-15T12:00:00Z):
     - Revoking the operator exception immediately returns 403.
     - Revoking the mandatary's representation immediately returns 403 on historical statement.
"""
import base64
from contextlib import closing
from datetime import datetime, timezone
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


class AuditR3Step1ServerClockAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "audit_r3_step1.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {
            "giacomo@oma.internal": "GiacomoR3_!2026",
            "op.r3@oma.internal": "OpR3_!2026",
            "alpha.r3@oma.internal": "AlphaR3_!2026",
            "beta.r3@oma.internal": "BetaR3_!2026",
            "mand.r3@oma.internal": "MandR3_!2026",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        with closing(sqlite3.connect(cls.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                conn.execute(
                    "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES ('giacomo@oma.internal', 'test:r3s1', 'sub|giacomo', 1)"
                )
                for uid in ("op.r3@oma.internal", "alpha.r3@oma.internal", "beta.r3@oma.internal", "mand.r3@oma.internal"):
                    conn.execute(
                        "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:r3s1', ?, 0)",
                        (uid, f"sub|{uid}"),
                    )
                conn.execute("INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'op.r3@oma.internal', 'catalog_manager')")
                conn.executemany(
                    "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES (?, 'C-00001', ?, ?, ?, 1)",
                    [
                        ("S-R3-ALPHA", "Alpha Rightsholder Srl", "00511223341", "Editore"),
                        ("S-R3-BETA", "Beta Partner SAS", "00511223342", "Sub-Editore"),
                        ("S-R3-MAND", "Scoped FR Mandatary", "00511223343", "Amministratore"),
                        ("S-R3-OP", "Catalog Operator R3", "00511223344", "Operatore"),
                    ],
                )
                conn.executemany(
                    """INSERT INTO zav_account_representations (
                        rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                    ) VALUES (?, 'C-00001', ?, ?, ?, ?, 'active', ?, '2025-01-01', NULL)""",
                    [
                        ("REP-R3-A", "alpha.r3@oma.internal", "S-R3-ALPHA", "rightsholder", 1, "1" * 64),
                        ("REP-R3-B", "beta.r3@oma.internal", "S-R3-BETA", "external_partner", 0, "2" * 64),
                        ("REP-R3-M", "mand.r3@oma.internal", "S-R3-MAND", "external_partner", 0, "3" * 64),
                        ("REP-R3-O", "op.r3@oma.internal", "S-R3-OP", "operator", 1, "4" * 64),
                    ],
                )
                conn.executemany(
                    "INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES (?, 'C-00001', ?, ?, ?, 'SIAE', 'IT', 'Pronta', 1)",
                    [
                        ("W-R3-01", "Work R3 Mandated", "T8000000001", "REP-R3-01"),
                        ("W-R3-02", "Work R3 Excluded", "T8000000002", "REP-R3-02"),
                    ],
                )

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

    def _hdr(self, uid, subject=None):
        data = json.dumps({"user_id": uid, "password": self.passwords[uid]}).encode("utf-8")
        req = urllib.request.Request(f"{self.base_url}/api/auth/login", data=data, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            tok = json.loads(r.read().decode())["token"]
        h = {"Authorization": f"Bearer {tok}", "X-OMA-Client": "C-00001"}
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

    def _set_server_utc(self, iso_ts: str):
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).astimezone(timezone.utc)
        contracts_accounting.set_server_utc_clock(lambda _dt=dt: _dt)

    def test_r3_step1_server_clock_controls_authorization_separately_from_historical_statement_period(self):
        hdr_a = self._hdr("alpha.r3@oma.internal", subject="S-R3-ALPHA")
        hdr_b = self._hdr("beta.r3@oma.internal", subject="S-R3-BETA")
        hdr_m = self._hdr("mand.r3@oma.internal", subject="S-R3-MAND")
        hdr_op = self._hdr("op.r3@oma.internal", subject="S-R3-OP")
        hdr_g = self._hdr("giacomo@oma.internal")

        # Setup mandate: S-R3-ALPHA grants S-R3-MAND publishing_admin on W-R3-01 in FR for 2026-01-01..2026-12-31
        self.assertEqual(self._req("POST", "/api/zav/agreements", {
            "action": "propose", "agreement_id": "AGR-R3-MAND", "form_type": "PUB",
            "initiator_id": "S-R3-ALPHA", "partner_id": "S-R3-MAND",
            "effective_from": "2026-01-01", "effective_to": "2026-12-31",
            "terms": {"object_type": "work", "objects": ["W-R3-01"], "right_types": ["publishing_admin"], "territories": "FR"},
        }, headers=hdr_a)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/agreements", {
            "action": "accept", "agreement_id": "AGR-R3-MAND", "version": 1, "on_date": "2026-01-02",
        }, headers=hdr_m)[0], 200)
        self.assertEqual(self._req("POST", "/api/zav/agreements", {
            "action": "grant_right", "grant_id": "GRT-R3-MAND",
            "agreement_id": "AGR-R3-MAND", "agreement_version": 1,
            "object_type": "work", "object_id": "W-R3-01", "right_type": "publishing_admin",
            "grantor_id": "S-R3-ALPHA", "grantee_id": "S-R3-MAND",
            "territory_scope": "REGIONAL", "territories_included": "FR",
            "share_percent": 100.0, "exclusive": False,
            "valid_from": "2026-01-01", "valid_to": "2026-12-31",
        }, headers=hdr_a)[0], 201)

        # Contract on W-R3-01 FR 2026 between S-R3-ALPHA and S-R3-BETA with encrypted PDF
        pdf_w1 = b"%PDF-1.7 R3 WORK1 FR 2026 CONTRACT"
        self.assertEqual(self._req("POST", "/api/zav/agreements", {
            "action": "propose", "agreement_id": "AGR-R3-W1-FR", "form_type": "SUB",
            "initiator_id": "S-R3-ALPHA", "partner_id": "S-R3-BETA",
            "effective_from": "2026-01-01", "effective_to": "2026-12-31",
            "terms": {"object_type": "work", "objects": ["W-R3-01"], "right_types": ["publishing_admin"], "territories": "FR"},
            "document_b64": base64.b64encode(pdf_w1).decode("ascii"), "filename": "r3_w1_fr.pdf",
        }, headers=hdr_a)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/agreements", {
            "action": "accept", "agreement_id": "AGR-R3-W1-FR", "version": 1, "on_date": "2026-01-05",
        }, headers=hdr_b)[0], 200)

        # Post historical March 2026 accounting lines (W-R3-01 FR = 7500c; W-R3-02 FR = 2500c)
        for wid, amt, ikey in (("W-R3-01", 7500, "r3:hist:w1"), ("W-R3-02", 2500, "r3:hist:w2")):
            self.assertEqual(self._req("POST", "/api/zav/accounting", {
                "action": "register_split", "domain": "publishing", "object_type": "work", "object_id": wid,
                "soggetto_id": "S-R3-ALPHA", "territory": "FR", "share_bps": 10000,
                "valid_from": "2026-01-01", "valid_to": "2026-12-31",
            }, headers=hdr_op)[0], 201)
            self.assertEqual(self._req("POST", "/api/zav/accounting", {
                "action": "post_line", "domain": "publishing", "object_type": "work", "object_id": wid,
                "territory": "FR", "periodo": "2026-03", "usage_date": "2026-03-20",
                "net_cents": amt, "idempotency_key": ikey,
            }, headers=hdr_op)[0], 201)

        # Grant op.r3 a temporary single-document exception on AGR-R3-W1-FR@v1 for June 2026 only
        st_exc, exc = self._req("POST", "/api/zav/private/exceptions", {
            "action": "grant", "beneficiary_user_id": "op.r3@oma.internal",
            "resource_type": "agreement_document", "resource_key": "AGR-R3-W1-FR@v1",
            "valid_from": "2026-06-01T00:00:00Z", "expires_at": "2026-06-30T23:59:59Z",
            "reason": "June audit window for op.r3",
        }, headers=hdr_g)
        self.assertEqual(st_exc, 201, exc)
        exc_id = exc["exception_id"]

        try:
            # 1. TODAY WITHIN WINDOW (2026-06-15): both mandate & operator exception succeed (200)
            self._set_server_utc("2026-06-15T12:00:00Z")
            st_op_in, raw_op_in = self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-R3-W1-FR&version=1&client=C-00001",
                headers=hdr_op,
            )
            self.assertEqual(st_op_in, 200)
            self.assertEqual(raw_op_in, pdf_w1)

            st_m_doc, raw_m_doc = self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-R3-W1-FR&version=1&territory=FR&client=C-00001",
                headers=hdr_m,
            )
            self.assertEqual(st_m_doc, 200)
            self.assertEqual(raw_m_doc, pdf_w1)

            # 2. HISTORICAL STATEMENT CONSULTATION WHILE MANDATE IS ACTIVE TODAY (server UTC = 2026-09-10, reading periodo=2026-03)
            self._set_server_utc("2026-09-10T10:00:00Z")
            st_hist_ok, hist_ex = self._req(
                "GET", "/api/zav/private/read?resource_type=statement_extract&resource_id=S-R3-ALPHA&periodo=2026-03&client=C-00001",
                headers=hdr_m,
            )
            self.assertEqual(st_hist_ok, 200, hist_ex)
            self.assertTrue(hist_ex.get("mandate_scoped"))
            self.assertEqual(hist_ex["total_cents"], 7500)
            self.assertEqual([a["object_id"] for a in hist_ex["allocations"]], ["W-R3-01"])

            # 3. TODAY AFTER OPERATOR EXCEPTION EXPIRY (2026-07-01): DENIED EVEN WITH SPOOFED ?on_date=2026-06-15!
            self._set_server_utc("2026-07-01T00:00:01Z")
            st_op_exp, _ = self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-R3-W1-FR&version=1&on_date=2026-06-15&client=C-00001",
                headers=hdr_op,
            )
            self.assertEqual(st_op_exp, 403)

            # 4. TODAY AFTER MANDATE EXPIRY (2027-01-02): EXPIRED MANDATE + HISTORICAL STATEMENT (periodo=2026-03) -> 403 DENIED!
            #    EVEN IF the client injects ?on_date=2026-06-15 in the HTTP query!
            self._set_server_utc("2027-01-02T09:00:00Z")
            st_m_hist_exp, _ = self._req(
                "GET", "/api/zav/private/read?resource_type=statement_extract&resource_id=S-R3-ALPHA&periodo=2026-03&on_date=2026-06-15&client=C-00001",
                headers=hdr_m,
            )
            self.assertEqual(st_m_hist_exp, 403)

            st_m_doc_exp, _ = self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-R3-W1-FR&version=1&territory=FR&on_date=2026-06-15&client=C-00001",
                headers=hdr_m,
            )
            self.assertEqual(st_m_doc_exp, 403)

            # Direct rightsholder S-R3-ALPHA STILL accesses their own historical statement (200, full 10000c)
            st_a_hist, a_hist = self._req(
                "GET", "/api/zav/private/read?resource_type=statement_extract&resource_id=S-R3-ALPHA&periodo=2026-03&client=C-00001",
                headers=hdr_a,
            )
            self.assertEqual(st_a_hist, 200, a_hist)
            self.assertEqual(a_hist["total_cents"], 10000)

            # 5. IMMEDIATE REVOCATION INSIDE ACTIVE WINDOW (2026-06-15):
            #    (a) Revoking op.r3's exception cuts off access immediately (403)
            self._set_server_utc("2026-06-15T12:00:00Z")
            self.assertEqual(self._req("POST", "/api/zav/private/exceptions", {
                "action": "revoke", "exception_id": exc_id,
            }, headers=hdr_g)[0], 200)
            self.assertEqual(self._req(
                "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-R3-W1-FR&version=1&client=C-00001",
                headers=hdr_op,
            )[0], 403)

            #    (b) Revoking S-R3-MAND's representation cuts off historical statement consultation immediately (403)
            self.assertEqual(self._req("POST", "/api/zav/identity/revoke", {
                "user_id": "mand.r3@oma.internal", "soggetto_id": "S-R3-MAND", "reason": "Immediate mandate termination",
            }, headers=hdr_g)[0], 200)
            self.assertEqual(self._req(
                "GET", "/api/zav/private/read?resource_type=statement_extract&resource_id=S-R3-ALPHA&periodo=2026-03&client=C-00001",
                headers=hdr_m,
            )[0], 403)
        finally:
            contracts_accounting.set_server_utc_clock(None)


if __name__ == "__main__":
    unittest.main()
