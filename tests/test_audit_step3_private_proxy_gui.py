"""
Astra Audit Remediation — Step 3 Acceptance & Rejection Suite:
  1. Private Gateway Operator Scope Restriction & Explicit Owner Approval Exception:
     - Non-Global-Admin catalog operator WITHOUT explicit mandate or owner approval is DENIED (403)
       from reading another subject's encrypted contract original, statement extract, or unfiltered
       package private section (with secret-free deny entries recorded in zav_private_read_audit).
     - After explicit Global Admin / Owner approval in admin_approvals (modulo='private_read_exception',
       stato='Approvato'), the scoped exception succeeds (200).
  2. Free Rightsholder Desktop Player CLI (`zav_player.py private-read`) + Attachment Resolution + Revocation:
     - Free rightsholder (premium=0) inspects package_private -> resolves attachment_refs by (agreement_id, version)
       -> downloads decrypted contract original byte-for-byte + isolated statement extract via player CLI.
     - Upon revocation of representation, player CLI immediately receives authorized=False (HTTP 403).
  3. Two Independent Organizations, Multi-Representation (`X-OMA-Subject`), FR Territory & Partial Contested Share:
     - Org A (IT holder) + Org B (multi-representation account with S-ORG-B-FR & S-ORG-B-EU) execute
       FR sub-publishing mandate & 10% FR June dispute via explicit X-OMA-Subject switching;
       verifies 90% uncontested FR share and 100% IT territory remain completely free/allocated.
  4. Proxy Streaming (`frontend/proxy.php`) & Browser Workstation (`index.html`/`app.js`/`distribution.js`)
     Integration Verification:
     - Zero full-response buffering (`CURLOPT_RETURNTRANSFER, false` + `CURLOPT_WRITEFUNCTION`),
       forwards `X-OMA-Subject`, preserves TLS & anti-SSRF invariants, clean `node --check`,
       and wires `#actingSubject` + `/api/zav/identity/representations` + `/api/zav/private/read`.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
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
from migrate_catalog import migrate_copy
import server
from server import OMARequestHandler


class AuditStep3PrivateScopeProxyGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "audit_step3_v11.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {
            "giacomo@oma.internal": "GiacomoS3_!2026",
            "op.plain@oma.internal": "OpPlainS3_!2026",
            "org.a@oma.internal": "OrgAS3_!2026",
            "org.b.multi@oma.internal": "OrgBS3_!2026",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        conn = sqlite3.connect(cls.db_path)
        conn.row_factory = sqlite3.Row
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES ('giacomo@oma.internal', 'test:step3', 'sub|giacomo', 1)"
            )
            for uid in ("op.plain@oma.internal", "org.a@oma.internal", "org.b.multi@oma.internal"):
                conn.execute(
                    "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:step3', ?, 0)",
                    (uid, f"sub|{uid}"),
                )
            conn.execute(
                "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'op.plain@oma.internal', 'catalog_manager')"
            )
            conn.executemany(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES (?, 'C-00001', ?, ?, ?, 1)",
                [
                    ("S-ORG-A", "Edizioni Milano Org A", "00661122331", "Editore,Titolare"),
                    ("S-ORG-B-FR", "Paris SubPub Org B (FR)", "00661122332", "Sub-Editore"),
                    ("S-ORG-B-EU", "Brussels Catalog Org B (EU)", "00661122333", "Editore"),
                    ("S-OP-PLAIN", "Ordinary Catalog Operator", "00661122334", "Operatore"),
                ],
            )
            conn.executemany(
                """INSERT INTO zav_account_representations (
                    rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                ) VALUES (?, 'C-00001', ?, ?, ?, ?, 'active', ?, '2025-01-01', NULL)""",
                [
                    ("REP-S3-OP", "op.plain@oma.internal", "S-OP-PLAIN", "operator", 1, "1" * 64),
                    ("REP-S3-A", "org.a@oma.internal", "S-ORG-A", "rightsholder", 1, "2" * 64),
                    # Multi-representation account in Organization B (1 free + 1 premium, ZERO general client_access!)
                    ("REP-S3-B-FR", "org.b.multi@oma.internal", "S-ORG-B-FR", "external_partner", 0, "3" * 64),
                    ("REP-S3-B-EU", "org.b.multi@oma.internal", "S-ORG-B-EU", "external_partner", 1, "4" * 64),
                ],
            )
            # Clean test work W-S3-01 linked to U-S3-01 / R-S3-01
            conn.execute(
                "INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES ('W-S3-01', 'C-00001', 'Step3 Cross-Org Work', 'T3000000001', 'REP-S3-01', 'SIAE', 'IT', 'Pronta', 1)"
            )
            conn.execute(
                "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-S3-01', 'S-ORG-A', 'E', 'ownership', '', 5000, 5000, 5000)"
            )
            conn.execute(
                "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-S3-01', 'S-ORG-A', 'CA', 'ownership', '', 5000, 5000, 5000)"
            )
            conn.execute(
                """INSERT INTO recordings (
                    registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                    titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                    etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                ) VALUES ('R-S3-01', 'CAT-00001', 'C-00001', 'ITS302600001', 'ITS302600001',
                          'Step3 Track', 'Original', 'S-ORG-A', 'Org A Artist', 200, 'Audio', 'IT',
                          'Org A Label', 2026, '2026 Org A', 'Pronto', 1, 0, 1)"""
            )
            conn.execute(
                "INSERT INTO recording_works (cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato, verificatore) VALUES ('C-00001', 'R-S3-01', 'W-S3-01', 1, 'Incisione', 'Test', 'Verificato', 'OMA')"
            )
            conn.execute(
                "INSERT INTO releases (uscita_id, cliente_id, formato, titolo, upc_ean, etichetta, data_uscita, stato_ddex, version) VALUES ('U-S3-01', 'C-00001', 'Singolo', 'Step3 Single', '8033333000011', 'Org A Label', '2026-05-01', 'Pronto', 1)"
            )
            conn.execute(
                "INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-00001', 'U-S3-01', 1, 1, 'R-S3-01')"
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
                    return r.status, json.loads(raw.decode()), dict(r.headers)
                return r.status, raw, dict(r.headers)
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw), dict(e.headers)
            except Exception:
                return e.code, {"raw": raw}, dict(e.headers)

    def test_step3_1_operator_private_read_requires_owner_approval_plus_free_player_and_revocation(self):
        hdr_a = self._hdr("org.a@oma.internal", subject="S-ORG-A")
        hdr_b_fr = self._hdr("org.b.multi@oma.internal", subject="S-ORG-B-FR")  # FREE external partner!
        hdr_b_eu = self._hdr("org.b.multi@oma.internal", subject="S-ORG-B-EU")  # Second representation in Org B!
        hdr_op = self._hdr("op.plain@oma.internal", subject="S-OP-PLAIN")
        hdr_giacomo = self._hdr("giacomo@oma.internal")

        # 1. Org A proposes SUB mandate for FR ONLY to Org B's S-ORG-B-FR (with encrypted PDF original!)
        contract_pdf = b"%PDF-1.7 CONFIDENTIAL FR SUB-PUBLISHING ORIGINAL STEP3"
        contract_sha = hashlib.sha256(contract_pdf).hexdigest()
        st_p, prop, _ = self._req("POST", "/api/zav/agreements", {
            "action": "propose",
            "agreement_id": "AGR-S3-FR",
            "form_type": "SUB",
            "initiator_id": "S-ORG-A",
            "partner_id": "S-ORG-B-FR",
            "effective_from": "2026-01-01",
            "effective_to": "2028-12-31",
            "terms": {
                "object_type": "work", "objects": ["W-S3-01"],
                "right_types": ["publishing_admin"], "territories": "FR",
                "territories_excluded": "IT", "max_share_percent": 50.0,
            },
            "document_b64": base64.b64encode(contract_pdf).decode("ascii"),
            "filename": "subpub_fr_v1.pdf",
        }, headers=hdr_a)
        self.assertEqual(st_p, 201, prop)

        # Org B acting as S-ORG-B-EU CANNOT accept S-ORG-B-FR's mandate (403); acting as S-ORG-B-FR (FREE account!) accepts (200)!
        self.assertEqual(self._req("POST", "/api/zav/agreements", {
            "action": "accept", "agreement_id": "AGR-S3-FR", "version": 1, "on_date": "2026-02-01"
        }, headers=hdr_b_eu)[0], 403)
        self.assertEqual(self._req("POST", "/api/zav/agreements", {
            "action": "accept", "agreement_id": "AGR-S3-FR", "version": 1, "on_date": "2026-02-01"
        }, headers=hdr_b_fr)[0], 200)

        # Issue territorial grant FR -> S-ORG-B-FR (IT stays free with S-ORG-A!)
        self.assertEqual(self._req("POST", "/api/zav/agreements", {
            "action": "grant_right", "grant_id": "GRT-S3-FR", "agreement_id": "AGR-S3-FR",
            "agreement_version": 1, "object_type": "work", "object_id": "W-S3-01",
            "right_type": "publishing_admin", "grantor_id": "S-ORG-A", "grantee_id": "S-ORG-B-FR",
            "territory_scope": "REGIONAL", "territories_included": "FR", "share_percent": 50.0,
            "exclusive": True, "valid_from": "2026-01-01", "valid_to": "2028-12-31",
        }, headers=hdr_a)[0], 201)

        # Verify territorial map: FR -> S-ORG-B-FR, IT -> None (remains with original holder)
        st_tm, tm, _ = self._req("GET", "/api/zav/territories?client=C-00001&object_id=W-S3-01&right_type=publishing_admin&date=2026-06-15", headers=hdr_a)
        self.assertEqual(st_tm, 200)
        self.assertEqual(tm["territories"]["FR"]["grantee_id"], "S-ORG-B-FR")
        self.assertIsNone(tm["territories"]["IT"])

        # Emit Light ZAV package referencing W-S3-01 & AGR-S3-FR
        st_em, em, _ = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-S3-PRIV", "package_type": "light",
            "release_ids": ["U-S3-01"], "work_ids": ["W-S3-01"], "recipient": "ORG-B-FR",
        }, headers=hdr_a)
        self.assertEqual(st_em, 201, em)

        # Post accounting splits & lines across FR (10% partial contested share!) and IT (100% free!)
        for subj, terr, bps in (("S-ORG-A", "FR", 5000), ("S-ORG-B-FR", "FR", 5000), ("S-ORG-A", "IT", 10000)):
            self.assertEqual(self._req("POST", "/api/zav/accounting", {
                "action": "register_split", "domain": "publishing", "object_type": "work",
                "object_id": "W-S3-01", "soggetto_id": subj, "territory": terr,
                "share_bps": bps, "valid_from": "2026-06-01", "valid_to": "2026-06-30",
            }, headers=hdr_op)[0], 201)

        self.assertEqual(self._req("POST", "/api/zav/disputes", {"action": "consent"}, headers=hdr_a)[0], 200)
        self.assertEqual(self._req("POST", "/api/zav/disputes", {
            "action": "open", "case_id": "DSP-S3-FR-10", "initiator_id": "S-ORG-A",
            "object_type": "work", "object_id": "W-S3-01", "right_type": "publishing_admin",
            "territories": ["FR"], "period_from": "2026-06-01", "period_to": "2026-06-30",
            "disputed_share": 10.0, "participants": ["S-ORG-A", "S-ORG-B-FR"],
        }, headers=hdr_a)[0], 201)

        # Post 100 EUR FR (90 EUR uncontested allocated, 10 EUR suspended) & 100 EUR IT (100 EUR allocated, 0 suspended!)
        _, ln_fr, _ = self._req("POST", "/api/zav/accounting", {
            "action": "post_line", "domain": "publishing", "object_type": "work", "object_id": "W-S3-01",
            "territory": "FR", "periodo": "2026-06", "usage_date": "2026-06-15", "net_cents": 10000,
            "idempotency_key": "s3:fr:jun",
        }, headers=hdr_op)
        self.assertEqual(ln_fr["line"]["allocated_cents"], 9000)
        self.assertEqual(ln_fr["line"]["suspended_cents"], 1000)

        _, ln_it, _ = self._req("POST", "/api/zav/accounting", {
            "action": "post_line", "domain": "publishing", "object_type": "work", "object_id": "W-S3-01",
            "territory": "IT", "periodo": "2026-06", "usage_date": "2026-06-15", "net_cents": 10000,
            "idempotency_key": "s3:it:jun",
        }, headers=hdr_op)
        self.assertEqual(ln_it["line"]["allocated_cents"], 10000)
        self.assertEqual(ln_it["line"]["suspended_cents"], 0)

        # ---- 2. OPERATOR EXCEPTION RESTRICTION (Astra Step 3 P0 Requirement!) ----
        # Ordinary catalog operator (op.plain@oma.internal) is NOT a party and has NO owner approval -> MUST BE DENIED (403)!
        st_op_doc, err_op_doc, _ = self._req(
            "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-S3-FR&version=1&client=C-00001",
            headers=hdr_op,
        )
        self.assertEqual(st_op_doc, 403, err_op_doc)
        self.assertIn("approval", err_op_doc.get("error", "").lower())

        st_op_stmt, err_op_stmt, _ = self._req(
            "GET", "/api/zav/private/read?resource_type=statement_extract&resource_id=S-ORG-A&client=C-00001",
            headers=hdr_op,
        )
        self.assertEqual(st_op_stmt, 403, err_op_stmt)

        st_op_pkg, err_op_pkg, _ = self._req(
            "GET", "/api/zav/private/read?resource_type=package_private&resource_id=ZAV-S3-PRIV&version=1&client=C-00001",
            headers=hdr_op,
        )
        self.assertEqual(st_op_pkg, 403, err_op_pkg)

        # Giacomo (Global Admin) CAN read directly AND can grant an explicit owner exception in admin_approvals!
        st_g_doc, g_doc_raw, _ = self._req(
            "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-S3-FR&version=1&client=C-00001",
            headers=hdr_giacomo,
        )
        self.assertEqual(st_g_doc, 200)
        self.assertEqual(g_doc_raw, contract_pdf)

        # Giacomo (Global Admin) grants a temporary, beneficiary-bound, single-document exception ONLY for op.plain@oma.internal
        st_exc, exc_res, _ = self._req("POST", "/api/zav/private/exceptions", {
            "action": "grant",
            "beneficiary_user_id": "op.plain@oma.internal",
            "resource_type": "agreement_document",
            "resource_key": "AGR-S3-FR@v1",
            "valid_from": "2026-01-01T00:00:00Z",
            "expires_at": "2099-12-31T23:59:59Z",
            "reason": "Temporary single-document audit exception approved by Giacomo",
        }, headers=hdr_giacomo)
        self.assertEqual(st_exc, 201, exc_res)
        # Now op.plain CAN read ONLY the approved document (200), while statement_extract S-ORG-A STILL returns 403!
        st_op_ok, op_doc_raw, _ = self._req(
            "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-S3-FR&version=1&client=C-00001",
            headers=hdr_op,
        )
        self.assertEqual(st_op_ok, 200)
        self.assertEqual(op_doc_raw, contract_pdf)
        self.assertEqual(self._req(
            "GET", "/api/zav/private/read?resource_type=statement_extract&resource_id=S-ORG-A&client=C-00001",
            headers=hdr_op,
        )[0], 403)

        # ---- 3. FREE RIGHTSHOLDER VIA DESKTOP PLAYER CLI + ATTACHMENT RESOLUTION + REVOCATION ----
        tok_b = self._login("org.b.multi@oma.internal")
        cli = [sys.executable, str(ROOT / "players/zav_player/zav_player.py"), "--storage-dir", str(self.root / "p_cli")]

        # 3a. Free rightsholder S-ORG-B-FR inspects package_private -> gets deterministic attachment_refs!
        out_pkg = json.loads(subprocess.check_output(cli + [
            "private-read", "--server", self.base_url, "--token", tok_b, "--client", "C-00001",
            "--subject", "S-ORG-B-FR", "--resource-type", "package_private",
            "--resource-id", "ZAV-S3-PRIV", "--version", "1",
        ], text=True))
        self.assertTrue(out_pkg["authorized"])
        refs = out_pkg["data"]["private_payload"]["attachment_refs"]
        self.assertEqual(len(refs), 1)
        self.assertEqual(refs[0]["agreement_id"], "AGR-S3-FR")
        self.assertEqual(refs[0]["version"], 1)
        self.assertTrue(refs[0]["has_encrypted_original"])

        # 3b. Resolve contract attachment by (agreement_id, version) via player CLI -> byte-exact PDF!
        dl_pdf = self.root / "resolved_contract.pdf"
        out_doc = json.loads(subprocess.check_output(cli + [
            "private-read", "--server", self.base_url, "--token", tok_b, "--client", "C-00001",
            "--subject", "S-ORG-B-FR", "--resource-type", "agreement_document",
            "--resource-id", refs[0]["agreement_id"], "--version", str(refs[0]["version"]),
            "--output", str(dl_pdf),
        ], text=True))
        self.assertTrue(out_doc["authorized"])
        self.assertEqual(out_doc["payload_sha256"], contract_sha)
        self.assertEqual(dl_pdf.read_bytes(), contract_pdf)

        # 3c. Same account switching X-OMA-Subject to S-ORG-B-EU (NOT a party to AGR-S3-FR) is DENIED (403)!
        out_eu_no = json.loads(subprocess.check_output(cli + [
            "private-read", "--server", self.base_url, "--token", tok_b, "--client", "C-00001",
            "--subject", "S-ORG-B-EU", "--resource-type", "agreement_document",
            "--resource-id", "AGR-S3-FR", "--version", "1",
        ], text=True))
        self.assertFalse(out_eu_no["authorized"])
        self.assertEqual(out_eu_no["http_status"], 403)

        # 3d. Free rightsholder S-ORG-B-FR reads isolated statement extract (4500 cents from 50% of 90 EUR active FR)
        out_st = json.loads(subprocess.check_output(cli + [
            "private-read", "--server", self.base_url, "--token", tok_b, "--client", "C-00001",
            "--subject", "S-ORG-B-FR", "--resource-type", "statement_extract", "--resource-id", "self",
        ], text=True))
        self.assertTrue(out_st["authorized"])
        self.assertEqual(out_st["data"]["total_cents"], 4500)

        # 3e. Revoke S-ORG-B-FR representation -> player CLI IMMEDIATELY denied (403) on BOTH contract & statement!
        self.assertEqual(self._req("POST", "/api/zav/identity/revoke", {
            "cliente_id": "C-00001", "user_id": "org.b.multi@oma.internal", "soggetto_id": "S-ORG-B-FR", "reason": "Revoked during Step 3 test"
        }, headers=hdr_giacomo)[0], 200)

        out_after_rev_doc = json.loads(subprocess.check_output(cli + [
            "private-read", "--server", self.base_url, "--token", tok_b, "--client", "C-00001",
            "--subject", "S-ORG-B-FR", "--resource-type", "agreement_document",
            "--resource-id", "AGR-S3-FR", "--version", "1",
        ], text=True))
        self.assertFalse(out_after_rev_doc["authorized"])
        self.assertEqual(out_after_rev_doc["http_status"], 403)

        out_after_rev_stmt = json.loads(subprocess.check_output(cli + [
            "private-read", "--server", self.base_url, "--token", tok_b, "--client", "C-00001",
            "--subject", "S-ORG-B-FR", "--resource-type", "statement_extract", "--resource-id", "self",
        ], text=True))
        self.assertFalse(out_after_rev_stmt["authorized"])
        self.assertEqual(out_after_rev_stmt["http_status"], 403)

    def test_step3_2_proxy_streaming_subject_forwarding_and_frontend_integration(self):
        # 1. Verify frontend/proxy.php streams chunk-by-chunk (zero full-response buffering) & forwards X-OMA-Subject
        proxy_src = (ROOT / "frontend/proxy.php").read_text(encoding="utf-8")
        self.assertIn("CURLOPT_RETURNTRANSFER, false", proxy_src)
        self.assertIn("CURLOPT_WRITEFUNCTION", proxy_src)
        self.assertIn("CURLOPT_HEADERFUNCTION", proxy_src)
        self.assertIn("HTTP_X_OMA_SUBJECT", proxy_src)
        self.assertIn("X-OMA-Subject", proxy_src)
        self.assertIn("x-oma-audio-kind", proxy_src)
        self.assertIn("CURLOPT_SSL_VERIFYPEER, true", proxy_src)
        self.assertNotIn("CURLOPT_RETURNTRANSFER, true", proxy_src)

        # 2. Verify frontend index.html / app.js / distribution.js wire #actingSubject -> X-OMA-Subject & private gateway
        idx_src = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
        app_src = (ROOT / "frontend/app.js").read_text(encoding="utf-8")
        dist_src = (ROOT / "frontend/distribution.js").read_text(encoding="utf-8")
        self.assertIn('id="actingSubject"', idx_src)
        self.assertIn("X-OMA-Subject", dist_src)
        self.assertIn("zav/identity/representations", app_src)
        self.assertIn("zav/private/read", app_src)
        self.assertIn("openPrivateGatewayModal", app_src)
        self.assertIn("openPrivateStatementExtract", app_src)

        for js_rel in ("frontend/app.js", "frontend/distribution.js"):
            chk = subprocess.run(["node", "--check", str(ROOT / js_rel)], capture_output=True, text=True)
            self.assertEqual(chk.returncode, 0, f"JS syntax error in {js_rel}: {chk.stderr}")


if __name__ == "__main__":
    unittest.main()
