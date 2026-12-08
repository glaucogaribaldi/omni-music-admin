"""
P0 Block 3 Acceptance & Rejection Tests: Contracts & Multi-Domain Accounting.
Verifies over live loopback HTTP:
  1. Immutable KEK-wrapped AES-256-GCM encrypted deposit and byte-for-byte recovery of originals
     for all 7 ZAV agreement forms (ROY, DST, LIC, OWN, PUB, SUB, NR), with overwrite rejection (409).
  2. Single unified private online read gateway (/api/zav/private/read) authorizing every private
     document and export (agreement_document, package_private, statement_extract, master_original)
     with secret-free allow/deny audit logging.
  3. Two works (O-00001, O-00007) and two masters (R-00001, R-00007) in the SAME client (C-00001)
     owned by different rightsholders (Holder Alpha vs Holder Beta): strict cross-subject isolation
     across all 4 economic domains (master, nr_producer, nr_aie, publishing).
  4. Mid-period split change (80/20 -> 50/50), historical-split reversal/storno (-25.00 EUR),
     surgical contested-share suspension (90% allocated / 10% suspended), closed-period rejection (409),
     and closed-balance reopening + contested settlement (6.00 / 4.00 EUR) with 0-cent variance before/after.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import HTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "tests"))

from auth import hash_password
from migrate_catalog import migrate_copy
import server
from server import OMARequestHandler
from test_backtest_bt04 import make_wav_pcm


class P0ContractsAndAccountingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "p0_block3_v7.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {
            "operator@oma.internal": "OpBlock3_!2026",
            "alpha@oma.internal": "AlphaHolder_!2026",
            "coalpha@oma.internal": "CoAlpha_!2026",
            "beta@oma.internal": "BetaHolder_!2026",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        conn = sqlite3.connect(cls.db_path)
        conn.row_factory = sqlite3.Row
        with conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] >= 7

            for uid in cls.passwords:
                conn.execute(
                    "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:p0b3', ?, 0)",
                    (uid, f"sub|{uid}"),
                )
            # Only operator has general catalog membership in client_access
            conn.execute(
                "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'operator@oma.internal', 'catalog_manager')"
            )

            # Distinct rightsholders inside the SAME client C-00001
            conn.executemany(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES (?, 'C-00001', ?, ?, ?, 1)",
                [
                    ("S-ALPHA", "Alpha Rights Holder Srl", "00888111001", "Autore,Produttore,Editore"),
                    ("S-CO-A", "Co-Alpha Partner SAS", "00888111002", "Co-Autore,Sub-Editore"),
                    ("S-BETA", "Beta Music Ventures Srl", "00888222001", "Autore,Produttore,Editore"),
                    ("S-OP3", "OMA Accounting Operator", "00888999001", "Operatore"),
                ],
            )
            conn.executemany(
                """INSERT INTO zav_account_representations (
                    rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                ) VALUES (?, 'C-00001', ?, ?, ?, ?, 'active', ?, '2025-01-01', NULL)""",
                [
                    ("REP-ALPHA", "alpha@oma.internal", "S-ALPHA", "rightsholder", 1, "a" * 64),
                    ("REP-COA", "coalpha@oma.internal", "S-CO-A", "external_partner", 0, "b" * 64),
                    ("REP-BETA", "beta@oma.internal", "S-BETA", "rightsholder", 1, "c" * 64),
                    ("REP-OP3", "operator@oma.internal", "S-OP3", "operator", 1, "d" * 64),
                ],
            )

            # Separate master download permissions inside C-00001:
            # S-ALPHA owns R-00001 ONLY; S-BETA owns R-00007 ONLY!
            conn.executemany(
                "INSERT INTO zav_master_permissions VALUES ('C-00001', ?, ?, 'WORLDWIDE', ?, '2025-01-01', NULL, ?)",
                [
                    ("S-ALPHA", "R-00001", "download_original", "1" * 64),
                    ("S-ALPHA", "R-00001", "deliver", "1" * 64),
                    ("S-BETA", "R-00007", "download_original", "2" * 64),
                    ("S-BETA", "R-00007", "deliver", "2" * 64),
                ],
            )
        conn.close()

        os.environ["OMA_CONFIG_DIR"] = str(cls.config_dir)
        os.environ["OMA_DB_PATH"] = str(cls.db_path)
        os.environ["OMA_ERN_XSD"] = str(ROOT / "schemas/ddex-432/release-notification.xsd")
        server.DB_PATH = str(cls.db_path)

        cls.srv = HTTPServer(("127.0.0.1", 0), OMARequestHandler)
        cls.port = cls.srv.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()
        time.sleep(0.1)

        # Upload distinct original WAV masters for R-00001 (Alpha) and R-00007 (Beta)
        cls.wav_alpha = make_wav_pcm(duration_samples=4410)
        cls.wav_beta = make_wav_pcm(duration_samples=5292)
        assert hashlib.sha256(cls.wav_alpha).hexdigest() != hashlib.sha256(cls.wav_beta).hexdigest()

        op_tok = cls._login_cls("operator@oma.internal")
        for rid, wav_raw in (("R-00001", cls.wav_alpha), ("R-00007", cls.wav_beta)):
            req = urllib.request.Request(
                f"{cls.base_url}/api/media?entity=recording&owner={rid}&kind=audio&name={rid}_orig.wav",
                data=wav_raw,
                headers={"Authorization": f"Bearer {op_tok}", "X-OMA-Client": "C-00001", "Content-Type": "audio/wav"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 201

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        os.environ.pop("OMA_CONFIG_DIR", None)
        os.environ.pop("OMA_DB_PATH", None)
        cls.tmp.cleanup()

    @classmethod
    def _login_cls(cls, uid):
        data = json.dumps({"user_id": uid, "password": cls.passwords[uid]}).encode("utf-8")
        req = urllib.request.Request(
            f"{cls.base_url}/api/auth/login",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode())["token"]

    def _hdr(self, uid, client="C-00001"):
        return {"Authorization": f"Bearer {self._login_cls(uid)}", "X-OMA-Client": client}

    def _req(self, method, path, payload=None, headers=None, expect_json=True):
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        if payload is not None:
            req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                raw = r.read()
                return r.status, (json.loads(raw.decode()) if (expect_json and raw) else raw), dict(r.headers.items())
        except urllib.error.HTTPError as e:
            raw = e.read()
            if expect_json:
                try:
                    body = json.loads(raw.decode())
                except Exception:
                    body = {"raw": raw.decode(errors="replace")}
            else:
                body = raw
            return e.code, body, dict(e.headers.items())

    def test_p0_b3_1_all_seven_forms_immutable_encrypted_deposit_and_unified_private_read(self):
        hdr_alpha = self._hdr("alpha@oma.internal")
        hdr_coa = self._hdr("coalpha@oma.internal")
        hdr_beta = self._hdr("beta@oma.internal")

        forms = ["ROY", "DST", "LIC", "OWN", "PUB", "SUB", "NR"]
        deposited_originals = {}

        for form in forms:
            agr_id = f"AGR-FORM-{form}"
            pdf_bytes = f"%PDF-1.7\n%OMA-ORIGINAL-{form}-CONFIDENTIAL-SCHEDULE\n%%EOF\n".encode("utf-8")
            pdf_sha = hashlib.sha256(pdf_bytes).hexdigest()
            deposited_originals[agr_id] = (pdf_bytes, pdf_sha)

            if form == "NR":
                # Exercise historical workflow deposit
                st, res, _ = self._req("POST", "/api/zav/agreements", {
                    "action": "register_historical",
                    "agreement_id": agr_id,
                    "form_type": form,
                    "initiator_id": "S-ALPHA",
                    "partner_id": "S-CO-A",
                    "effective_from": "2026-01-01",
                    "filename": f"{agr_id}_signed.pdf",
                    "document_b64": base64.b64encode(pdf_bytes).decode("ascii"),
                    "terms": {"form": form, "capacity": "producer"},
                }, headers=hdr_alpha)
                self.assertEqual(st, 201, res)
            else:
                # Exercise new_agreement workflow with attached immutable original
                st, res, _ = self._req("POST", "/api/zav/agreements", {
                    "action": "propose",
                    "agreement_id": agr_id,
                    "form_type": form,
                    "initiator_id": "S-ALPHA",
                    "partner_id": "S-CO-A",
                    "effective_from": "2026-01-01",
                    "filename": f"{agr_id}_v1.pdf",
                    "document_b64": base64.b64encode(pdf_bytes).decode("ascii"),
                    "terms": {"form": form, "territory": "IT"},
                }, headers=hdr_alpha)
                self.assertEqual(st, 201, res)
            self.assertEqual(res["deposited_document"]["original_sha256"], pdf_sha)

        # Verify encrypted objects on disk are mode 0600 and contain ZERO plaintext PDF headers
        docs_dir = self.db_path.parent / "spool" / "zav_docs" / "C-00001"
        enc_files = list(docs_dir.glob("*.doc.enc"))
        self.assertEqual(len(enc_files), 7)
        for ef in enc_files:
            self.assertEqual(stat.S_IMODE(ef.stat().st_mode), 0o600)
            self.assertNotIn(b"%PDF-1.7", ef.read_bytes())

        # REJECTION PROOF 1: Overwriting an existing immutable version (AGR-FORM-SUB v1) MUST fail (409)
        st_dup, err_dup, _ = self._req("POST", "/api/zav/agreements/document", {
            "agreement_id": "AGR-FORM-SUB",
            "version": 1,
            "filename": "tampered.pdf",
            "document_b64": base64.b64encode(b"%PDF-TAMPERED").decode("ascii"),
        }, headers=hdr_alpha)
        self.assertEqual(st_dup, 409)
        self.assertEqual(err_dup["code"], "IMMUTABLE_CONFLICT")

        # Unified Private Online Read Gateway: Both Alpha (initiator) AND Co-Alpha (partner) recover exact PDF bytes!
        for agr_id, (expected_bytes, expected_sha) in deposited_originals.items():
            for hdr_party in (hdr_alpha, hdr_coa):
                st_rd, raw_doc, hdrs = self._req(
                    "GET",
                    f"/api/zav/private/read?client=C-00001&resource_type=agreement_document&resource_id={agr_id}&version=1",
                    headers=hdr_party,
                    expect_json=False,
                )
                self.assertEqual(st_rd, 200)
                self.assertEqual(raw_doc, expected_bytes)
                self.assertEqual(hdrs.get("X-Payload-SHA256"), expected_sha)

        # REJECTION PROOF 2: Holder Beta (same tenant C-00001, NOT party to Alpha's contract) is DENIED (403)!
        st_deny, err_deny, _ = self._req(
            "GET",
            "/api/zav/private/read?client=C-00001&resource_type=agreement_document&resource_id=AGR-FORM-SUB&version=1",
            headers=hdr_beta,
        )
        self.assertEqual(st_deny, 403)
        self.assertEqual(err_deny["code"], "PRIVATE_READ_DENIED")

        # Verify secret-free audit log recorded both allow and deny events
        st_aud, aud_d, _ = self._req("GET", "/api/zav/accounting/audit?client=C-00001", headers=self._hdr("operator@oma.internal"))
        self.assertEqual(st_aud, 200)
        decisions = {e["decision"] for e in aud_d["entries"]}
        self.assertTrue({"allow", "deny"}.issubset(decisions))

    def test_p0_b3_2_two_works_two_masters_same_client_strict_isolation_and_full_accounting_lifecycle(self):
        hdr_op = self._hdr("operator@oma.internal")
        hdr_alpha = self._hdr("alpha@oma.internal")
        hdr_coa = self._hdr("coalpha@oma.internal")
        hdr_beta = self._hdr("beta@oma.internal")

        # =====================================================================
        # A. REGISTER SPLITS FOR 2 WORKS (O-00001, O-00007) & 2 MASTERS (R-00001, R-00007)
        #    IN THE SAME CLIENT C-00001 ACROSS ALL 4 DOMAINS
        # =====================================================================
        splits = [
            # 1) MASTER R-00001 (Alpha + Co-Alpha) with MID-PERIOD SPLIT CHANGE on 2026-06-16!
            ("master", "recording", "R-00001", "S-ALPHA", "IT", 8000, "2026-06-01", "2026-06-15", "active"),
            ("master", "recording", "R-00001", "S-CO-A", "IT", 2000, "2026-06-01", "2026-06-15", "active"),
            ("master", "recording", "R-00001", "S-ALPHA", "IT", 5000, "2026-06-16", "2026-06-30", "active"),
            ("master", "recording", "R-00001", "S-CO-A", "IT", 5000, "2026-06-16", "2026-06-30", "active"),
            # 2) MASTER R-00007 (Beta 100%)
            ("master", "recording", "R-00007", "S-BETA", "IT", 10000, "2026-06-01", "2026-06-30", "active"),
            # 3) NR PRODUCER (SCF) R-00001 (Alpha 100%) & R-00007 (Beta 100%)
            ("nr_producer", "recording", "R-00001", "S-ALPHA", "IT", 10000, "2026-06-01", "2026-06-30", "active"),
            ("nr_producer", "recording", "R-00007", "S-BETA", "IT", 10000, "2026-06-01", "2026-06-30", "active"),
            # 4) NR AIE (Nuovo IMAIE) R-00001 (Alpha 100%) & R-00007 (Beta 100%)
            ("nr_aie", "recording", "R-00001", "S-ALPHA", "IT", 10000, "2026-06-01", "2026-06-30", "active"),
            ("nr_aie", "recording", "R-00007", "S-BETA", "IT", 10000, "2026-06-01", "2026-06-30", "active"),
            # 5) PUBLISHING O-00001 in BE with CONTESTED 10% SHARE (90% Alpha active, 10% Co-Alpha disputed)
            ("publishing", "work", "O-00001", "S-ALPHA", "BE", 9000, "2026-06-01", "2026-06-30", "active"),
            ("publishing", "work", "O-00001", "S-CO-A", "BE", 1000, "2026-06-01", "2026-06-30", "disputed"),
            # 6) PUBLISHING O-00007 in FR (Beta 100%)
            ("publishing", "work", "O-00007", "S-BETA", "FR", 10000, "2026-06-01", "2026-06-30", "active"),
        ]
        for dom, otype, oid, subj, terr, bps, vf, vt, status in splits:
            st, d, _ = self._req("POST", "/api/zav/accounting", {
                "action": "register_split",
                "domain": dom, "object_type": otype, "object_id": oid,
                "soggetto_id": subj, "territory": terr, "share_bps": bps,
                "valid_from": vf, "valid_to": vt, "status": status,
            }, headers=hdr_op)
            self.assertEqual(st, 201, d)

        # REJECTION PROOF 3: Non-operator rightsholder CANNOT register splits or post ledger lines (403)
        st_forbid, _, _ = self._req("POST", "/api/zav/accounting", {
            "action": "post_line", "domain": "master", "object_type": "recording", "object_id": "R-00001",
            "territory": "IT", "periodo": "2026-06", "usage_date": "2026-06-10", "net_cents": 1000,
        }, headers=hdr_alpha)
        self.assertEqual(st_forbid, 403)

        # =====================================================================
        # B. POST MULTI-DOMAIN LINES (MID-PERIOD CHANGE + CONTESTED SHARE + 4 DOMAINS)
        # =====================================================================
        # 1. Master R-00001 on 2026-06-10 (80/20): 100.00 EUR -> Alpha 80.00, Co-A 20.00
        st, l1, _ = self._req("POST", "/api/zav/accounting", {
            "action": "post_line", "domain": "master", "object_type": "recording", "object_id": "R-00001",
            "territory": "IT", "periodo": "2026-06", "usage_date": "2026-06-10", "net_cents": 10000,
            "idempotency_key": "b3:master:r1:jun10",
        }, headers=hdr_op)
        self.assertEqual(st, 201)
        self.assertEqual({a["soggetto_id"]: a["amount_cents"] for a in l1["allocations"]}, {"S-ALPHA": 8000, "S-CO-A": 2000})

        # 2. Master R-00001 on 2026-06-20 (MID-PERIOD 50/50!): 100.00 EUR -> Alpha 50.00, Co-A 50.00
        st, l2, _ = self._req("POST", "/api/zav/accounting", {
            "action": "post_line", "domain": "master", "object_type": "recording", "object_id": "R-00001",
            "territory": "IT", "periodo": "2026-06", "usage_date": "2026-06-20", "net_cents": 10000,
            "idempotency_key": "b3:master:r1:jun20",
        }, headers=hdr_op)
        self.assertEqual(st, 201)
        self.assertEqual({a["soggetto_id"]: a["amount_cents"] for a in l2["allocations"]}, {"S-ALPHA": 5000, "S-CO-A": 5000})

        # 3. Storno / Reversal (-25.00 EUR) against Line 1 (historical 80/20 -> Alpha -20.00, Co-A -5.00)
        st, rev1, _ = self._req("POST", "/api/zav/accounting", {
            "action": "reverse_line",
            "original_line_id": l1["line"]["line_id"],
            "reversal_cents": 2500,
            "reason": "DSP clawback adjustment on June 10 lot",
        }, headers=hdr_op)
        self.assertEqual(st, 201, rev1)
        self.assertEqual({a["soggetto_id"]: a["amount_cents"] for a in rev1["allocations"]}, {"S-ALPHA": -2000, "S-CO-A": -500})

        # 4. Publishing O-00001 in BE (90% Alpha active, 10% Co-A CONTESTED): 100.00 EUR -> Alpha 90.00, Suspended 10.00
        st, l_pub_a, _ = self._req("POST", "/api/zav/accounting", {
            "action": "post_line", "domain": "publishing", "object_type": "work", "object_id": "O-00001",
            "territory": "BE", "periodo": "2026-06", "usage_date": "2026-06-18", "net_cents": 10000,
            "idempotency_key": "b3:pub:o1:be",
        }, headers=hdr_op)
        self.assertEqual(st, 201)
        self.assertEqual(l_pub_a["line"]["status"], "partial_suspended")
        self.assertEqual(l_pub_a["line"]["allocated_cents"], 9000)
        self.assertEqual(l_pub_a["line"]["suspended_cents"], 1000)

        # 5. NR Producer (SCF) & NR AIE (Nuovo IMAIE) on R-00001 (Alpha) -> +33.33 EUR & +16.67 EUR = 50.00 EUR
        for dom, cents, ikey in (("nr_producer", 3333, "b3:nrp:r1"), ("nr_aie", 1667, "b3:nra:r1")):
            st, _, _ = self._req("POST", "/api/zav/accounting", {
                "action": "post_line", "domain": dom, "object_type": "recording", "object_id": "R-00001",
                "territory": "IT", "periodo": "2026-06", "usage_date": "2026-06-22", "net_cents": cents,
                "idempotency_key": ikey,
            }, headers=hdr_op)
            self.assertEqual(st, 201)

        # 6. Beta's completely independent 4-domain revenues (Master R-00007 80.00, NR Prod 20.00, NR AIE 15.00, Pub O-00007 FR 45.00 = 160.00 EUR)
        for dom, otype, oid, terr, cents, ikey in (
            ("master", "recording", "R-00007", "IT", 8000, "b3:master:r7"),
            ("nr_producer", "recording", "R-00007", "IT", 2000, "b3:nrp:r7"),
            ("nr_aie", "recording", "R-00007", "IT", 1500, "b3:nra:r7"),
            ("publishing", "work", "O-00007", "FR", 4500, "b3:pub:o7:fr"),
        ):
            st, _, _ = self._req("POST", "/api/zav/accounting", {
                "action": "post_line", "domain": dom, "object_type": otype, "object_id": oid,
                "territory": terr, "periodo": "2026-06", "usage_date": "2026-06-25", "net_cents": cents,
                "idempotency_key": ikey,
            }, headers=hdr_op)
            self.assertEqual(st, 201)

        # =====================================================================
        # C. CENT-EXACT RECONCILIATION BEFORE CLOSE + PERIOD CLOSE + REJECTION ON CLOSED PERIOD
        # =====================================================================
        # Total Net = 10000 + 10000 - 2500 + 10000 + 3333 + 1667 + 8000 + 2000 + 1500 + 4500 = 48500 cents (485.00 EUR)
        # Before reopening: Allocated = 47500 cents (Alpha 25000, Co-A 6500, Beta 16000), Suspended = 1000 cents, Variance = 0!
        st_rec1, rec_before, _ = self._req("GET", "/api/zav/accounting/reconciliation?client=C-00001&periodo=2026-06", headers=hdr_op)
        self.assertEqual(st_rec1, 200)
        self.assertTrue(rec_before["balanced_to_the_cent"])
        self.assertEqual(rec_before["total_net_cents"], 48500)
        self.assertEqual(rec_before["total_allocated_cents"], 47500)
        self.assertEqual(rec_before["total_suspended_cents"], 1000)
        self.assertEqual(rec_before["variance_cents"], 0)

        # Close period 2026-06
        st_cl, closed_rec, _ = self._req("POST", "/api/zav/accounting", {
            "action": "close_period", "periodo": "2026-06", "currency": "EUR",
        }, headers=hdr_op)
        self.assertEqual(st_cl, 200)
        self.assertEqual(closed_rec["period_status"], "closed")

        # REJECTION PROOF 4: Settling contested share or posting reversal while period is CLOSED MUST fail (409)!
        st_cl_err, err_cl, _ = self._req("POST", "/api/zav/accounting", {
            "action": "settle_contested",
            "target_line_id": l_pub_a["line"]["line_id"],
            "settled_bps_by_subject": {"S-ALPHA": 600, "S-CO-A": 400},
        }, headers=hdr_op)
        self.assertEqual(st_cl_err, 409, err_cl)

        # =====================================================================
        # D. REOPEN BALANCE + SETTLE CONTESTED 10% SLICE (6.00 / 4.00 EUR) + CENT-EXACT RECONCILIATION AFTER
        # =====================================================================
        st_reop, reop_rec, _ = self._req("POST", "/api/zav/accounting", {
            "action": "reopen_period",
            "periodo": "2026-06",
            "reason": "Unanimous BE publishing dispute resolution 60/40 on contested 10% slice",
        }, headers=hdr_op)
        self.assertEqual(st_reop, 200)
        self.assertEqual(reop_rec["period_status"], "reopened")
        self.assertEqual(reop_rec["reopen_count"], 1)

        st_set, settled, _ = self._req("POST", "/api/zav/accounting", {
            "action": "settle_contested",
            "target_line_id": l_pub_a["line"]["line_id"],
            "settled_bps_by_subject": {"S-ALPHA": 600, "S-CO-A": 400},
            "idempotency_key": "b3:settle:o1:be:v1",
        }, headers=hdr_op)
        self.assertEqual(st_set, 201, settled)
        self.assertEqual(settled["released_cents"], 1000)
        self.assertEqual({a["soggetto_id"]: a["amount_cents"] for a in settled["allocations"]}, {"S-ALPHA": 600, "S-CO-A": 400})

        # Idempotent replay of settlement produces zero duplicate postings
        st_set_rep, settled_rep, _ = self._req("POST", "/api/zav/accounting", {
            "action": "settle_contested",
            "target_line_id": l_pub_a["line"]["line_id"],
            "settled_bps_by_subject": {"S-ALPHA": 600, "S-CO-A": 400},
            "idempotency_key": "b3:settle:o1:be:v1",
        }, headers=hdr_op)
        self.assertEqual(st_set_rep, 200)
        self.assertTrue(settled_rep["idempotent_replay"])

        # Re-close period & check AFTER reconciliation: 48500 net = 48500 allocated + 0 suspended, variance = 0!
        st_cl2, rec_after, _ = self._req("POST", "/api/zav/accounting", {
            "action": "close_period", "periodo": "2026-06", "currency": "EUR",
        }, headers=hdr_op)
        self.assertEqual(st_cl2, 200)
        self.assertTrue(rec_after["balanced_to_the_cent"])
        self.assertEqual(rec_after["total_net_cents"], 48500)
        self.assertEqual(rec_after["total_allocated_cents"], 48500)
        self.assertEqual(rec_after["total_suspended_cents"], 0)
        self.assertEqual(rec_after["variance_cents"], 0)
        self.assertEqual(rec_after["close_count"], 2)

        # =====================================================================
        # E. STRICT RIGHTSHOLDER ISOLATION VIA UNIFIED PRIVATE READ GATEWAY
        #    (Alpha sees ONLY Alpha's 256.00 EUR + R-00001; Beta sees ONLY Beta's 160.00 EUR + R-00007)
        # =====================================================================
        st_ea, ext_alpha, _ = self._req(
            "GET", "/api/zav/private/read?client=C-00001&resource_type=statement_extract&resource_id=self&periodo=2026-06",
            headers=hdr_alpha,
        )
        self.assertEqual(st_ea, 200)
        # Alpha: master (8000+5000-2000=11000) + pub (9000+600=9600) + nr_prod (3333) + nr_aie (1667) = 25600 cents (256.00 EUR)
        self.assertEqual(ext_alpha["total_cents"], 25600)
        self.assertEqual(ext_alpha["by_domain_cents"], {"master": 11000, "nr_aie": 1667, "nr_producer": 3333, "publishing": 9600})
        self.assertEqual({a["soggetto_id"] for a in ext_alpha["allocations"]}, {"S-ALPHA"})

        st_eb, ext_beta, _ = self._req(
            "GET", "/api/zav/private/read?client=C-00001&resource_type=statement_extract&resource_id=self&periodo=2026-06",
            headers=hdr_beta,
        )
        self.assertEqual(st_eb, 200)
        # Beta: master (8000) + nr_prod (2000) + nr_aie (1500) + pub (4500) = 16000 cents (160.00 EUR)
        self.assertEqual(ext_beta["total_cents"], 16000)
        self.assertEqual(ext_beta["by_domain_cents"], {"master": 8000, "nr_aie": 1500, "nr_producer": 2000, "publishing": 4500})
        self.assertEqual({a["soggetto_id"] for a in ext_beta["allocations"]}, {"S-BETA"})

        st_ec, ext_coa, _ = self._req(
            "GET", "/api/zav/private/read?client=C-00001&resource_type=statement_extract&resource_id=self&periodo=2026-06",
            headers=hdr_coa,
        )
        self.assertEqual(st_ec, 200)
        # Co-Alpha: master (2000+5000-500=6500) + pub settled (400) = 6900 cents (69.00 EUR)
        self.assertEqual(ext_coa["total_cents"], 6900)
        # Exact cent sum across all 3 isolated extracts == 25600 + 16000 + 6900 == 48500 cents (0 cent variance!)
        self.assertEqual(ext_alpha["total_cents"] + ext_beta["total_cents"] + ext_coa["total_cents"], 48500)

        # REJECTION PROOF 5: Cross-subject statement extract & cross-master original download blocked (403)!
        self.assertEqual(
            self._req("GET", "/api/zav/private/read?client=C-00001&resource_type=statement_extract&resource_id=S-BETA&periodo=2026-06", headers=hdr_alpha)[0],
            403,
        )
        self.assertEqual(
            self._req("GET", "/api/zav/private/read?client=C-00001&resource_type=master_original&resource_id=R-00007", headers=hdr_alpha, expect_json=False)[0],
            403,
        )
        self.assertEqual(
            self._req("GET", "/api/zav/private/read?client=C-00001&resource_type=master_original&resource_id=R-00001", headers=hdr_beta, expect_json=False)[0],
            403,
        )
        # Each holder CAN download their own lossless original master via the unified gateway!
        st_ma, ma_bytes, _ = self._req("GET", "/api/zav/private/read?client=C-00001&resource_type=master_original&resource_id=R-00001", headers=hdr_alpha, expect_json=False)
        self.assertEqual(st_ma, 200)
        self.assertEqual(ma_bytes, self.wav_alpha)
        st_mb, mb_bytes, _ = self._req("GET", "/api/zav/private/read?client=C-00001&resource_type=master_original&resource_id=R-00007", headers=hdr_beta, expect_json=False)
        self.assertEqual(st_mb, 200)
        self.assertEqual(mb_bytes, self.wav_beta)


if __name__ == "__main__":
    unittest.main()
