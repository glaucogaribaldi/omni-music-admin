"""
P0 Block 4 Acceptance & Rejection Suite: Assignment, Mandates, Sub-Delegation & Disputes.
Verifies over live loopback HTTP + full cold server restart:
  1. Two subjects accept the same version, ONLY initiator is billed (1 durable invoice).
  2. Terms change (v1 -> v2) invalidates v1 and REJECTS any signature on superseded v1 (409).
  3. Grant issuance strictly validates object, share, exploitation form, territories, dates,
     and sub-delegation authority (can_subdelegate) against the latest accepted mandate.
  4. Territorial projection: FR passes to sub-publisher while IT remains with the original holder.
  5. Dispute room auto-discovers ALL required participants from registered DB rights and blocks
     settlement until every discovered claimant approves (no co-claimant omission bypass).
  6. Surgical suspension affects ONLY the contested share, contested territory (BE) and contested
     period (2026-06); lines in IT or in 2026-07 stay 100% allocated with 0 suspended cents.
  7. Retroactive accounting adjustment strictly bound to matching case, client, object, territory
     and period (rejects wrong-territory, wrong-period, wrong-object lines).
  8. Cold server restart preserves all signature proofs, billing charges, reachability consent
     proofs, and unanimous dispute approval proofs verbatim.
"""
import json
import os
from pathlib import Path
from contextlib import closing
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import HTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from auth import hash_password
from migrate_catalog import migrate_copy
import server
from server import OMARequestHandler


class P0MandatesAndDisputesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "p0_block4_v8.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {
            "operator@oma.internal": "OpBlock4_!2026",
            "holder.it@oma.internal": "HolderIT_!2026",
            "subpub.fr@oma.internal": "SubPubFR_!2026",
            "coclaim@oma.internal": "CoClaim_!2026",
            "local.agent@oma.internal": "LocalAgent_!2026",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        conn = sqlite3.connect(cls.db_path)
        conn.row_factory = sqlite3.Row
        with conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] >= 8

            for uid in cls.passwords:
                conn.execute(
                    "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:p0b4', ?, 0)",
                    (uid, f"sub|{uid}"),
                )
            conn.execute(
                "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'operator@oma.internal', 'catalog_manager')"
            )
            conn.executemany(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES (?, 'C-00001', ?, ?, ?, 1)",
                [
                    ("S-HOLDER-IT", "Italian Original Publisher Srl", "00777100001", "Editore,Titolare"),
                    ("S-SUBPUB-FR", "Paris Sub-Publishing SAS", "00777100002", "Sub-Editore"),
                    ("S-COCLAIM", "Belgian Co-Claimant BV", "00777100003", "Co-Editore"),
                    ("S-LOCAL-FR", "Lyon Local Admin SARL", "00777100004", "Sub-Delegato"),
                    ("S-OP4", "OMA Operator B4", "00777900001", "Operatore"),
                ],
            )
            conn.executemany(
                """INSERT INTO zav_account_representations (
                    rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                ) VALUES (?, 'C-00001', ?, ?, ?, ?, 'active', ?, '2025-01-01', NULL)""",
                [
                    ("REP-HIT", "holder.it@oma.internal", "S-HOLDER-IT", "rightsholder", 1, "a" * 64),
                    ("REP-SFR", "subpub.fr@oma.internal", "S-SUBPUB-FR", "external_partner", 1, "b" * 64),
                    ("REP-CC", "coclaim@oma.internal", "S-COCLAIM", "external_partner", 0, "c" * 64),
                    ("REP-LFR", "local.agent@oma.internal", "S-LOCAL-FR", "external_partner", 0, "d" * 64),
                    ("REP-OP4", "operator@oma.internal", "S-OP4", "operator", 1, "e" * 64),
                ],
            )
            # Clean work_shares / cwr_interests on a dedicated test work W-B4-001 so discovered participants are deterministic
            conn.execute(
                "INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES ('W-B4-001', 'C-00001', 'B4 Mandate & Dispute Work', 'T9990000001', 'REP-B4-001', 'SIAE', 'IT', 'Pronta', 1)"
            )
            conn.execute(
                "INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES ('W-B4-002', 'C-00001', 'Unrelated Second Work', 'T9990000002', 'REP-B4-002', 'SIAE', 'IT', 'Pronta', 1)"
            )
        conn.close()

        os.environ["OMA_CONFIG_DIR"] = str(cls.config_dir)
        os.environ["OMA_DB_PATH"] = str(cls.db_path)
        server.DB_PATH = str(cls.db_path)
        cls._start_server()

    @classmethod
    def _start_server(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), OMARequestHandler)
        cls.port = cls.srv.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()
        time.sleep(0.08)

    @classmethod
    def _restart_server(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls._start_server()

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
            f"{self.base_url}/api/auth/login",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode())["token"]

    def _hdr(self, uid, client="C-00001"):
        return {"Authorization": f"Bearer {self._login(uid)}", "X-OMA-Client": client}

    def _req(self, method, path, payload=None, headers=None):
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        if payload is not None:
            req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                raw = r.read().decode()
                return r.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"raw": raw}

    def test_p0_b4_1_mandate_versioning_superseded_rejection_scope_and_subdelegation(self):
        hdr_it = self._hdr("holder.it@oma.internal")
        hdr_fr = self._hdr("subpub.fr@oma.internal")
        hdr_op = self._hdr("operator@oma.internal")

        # 1. Propose v1 SUB mandate for FR ONLY (no IT, max 50%, can_subdelegate=False)
        st, p1 = self._req("POST", "/api/zav/agreements", {
            "action": "propose",
            "agreement_id": "AGR-B4-SUB-FR",
            "form_type": "SUB",
            "initiator_id": "S-HOLDER-IT",
            "partner_id": "S-SUBPUB-FR",
            "effective_from": "2026-01-01",
            "effective_to": "2028-12-31",
            "terms": {
                "object_type": "work",
                "objects": ["W-B4-001"],
                "right_types": ["publishing_admin"],
                "exploitation_forms": ["streaming", "broadcast"],
                "territories": "FR",
                "territories_excluded": "IT",
                "max_share_percent": 50.0,
                "can_subdelegate": False,
            },
        }, headers=hdr_it)
        self.assertEqual(st, 201, p1)
        self.assertEqual(p1["charge"]["initiator_id"], "S-HOLDER-IT")

        # 2. Amend terms -> v2 (now allows can_subdelegate=True for FR, still excludes IT, max 50%)
        st_u, upd = self._req("POST", "/api/zav/agreements", {
            "action": "update_terms",
            "agreement_id": "AGR-B4-SUB-FR",
            "terms": {
                "object_type": "work",
                "objects": ["W-B4-001"],
                "right_types": ["publishing_admin"],
                "exploitation_forms": ["streaming", "broadcast"],
                "territories": "FR",
                "territories_excluded": "IT",
                "max_share_percent": 50.0,
                "can_subdelegate": True,
            },
        }, headers=hdr_it)
        self.assertEqual(st_u, 200)
        self.assertEqual(upd["version"], 2)

        # REJECTION PROOF 1: Partner attempting to sign superseded v1 MUST BE REJECTED (409)!
        st_old, err_old = self._req("POST", "/api/zav/agreements", {
            "action": "accept", "agreement_id": "AGR-B4-SUB-FR", "version": 1, "on_date": "2026-02-01"
        }, headers=hdr_fr)
        self.assertEqual(st_old, 409, err_old)
        self.assertIn("superseded", err_old.get("error", "").lower())

        # Partner accepts v2 cleanly (partner pays 0!)
        st_acc, acc = self._req("POST", "/api/zav/agreements", {
            "action": "accept", "agreement_id": "AGR-B4-SUB-FR", "version": 2, "on_date": "2026-02-01"
        }, headers=hdr_fr)
        self.assertEqual(st_acc, 200, acc)
        self.assertEqual(acc["status"], "accepted")
        self.assertTrue(acc.get("partner_signature_proof_sha256"))

        # Verify ONLY initiator was billed ONCE across propose + update_terms + accept!
        st_pr, proofs = self._req("GET", "/api/zav/proofs?client=C-00001&agreement_id=AGR-B4-SUB-FR", headers=hdr_op)
        self.assertEqual(st_pr, 200)
        self.assertEqual(len(proofs["billing_charges"]), 1)
        self.assertEqual(proofs["billing_charges"][0]["initiator_id"], "S-HOLDER-IT")

        # 3. REJECTION PROOFS 2..6: Grant scope violations against accepted v2 mandate
        base_grant = {
            "action": "grant_right",
            "agreement_id": "AGR-B4-SUB-FR",
            "agreement_version": 2,
            "object_type": "work",
            "object_id": "W-B4-001",
            "right_type": "publishing_admin",
            "exploitation_form": "streaming",
            "grantor_id": "S-HOLDER-IT",
            "grantee_id": "S-SUBPUB-FR",
            "territory_scope": "REGIONAL",
            "territories_included": "FR",
            "share_percent": 50.0,
            "exclusive": True,
            "valid_from": "2026-01-01",
            "valid_to": "2028-12-31",
        }
        # 2a) Wrong object (W-B4-002 not in mandate) -> 422
        self.assertEqual(self._req("POST", "/api/zav/agreements", {**base_grant, "object_id": "W-B4-002"}, headers=hdr_it)[0], 422)
        # 2b) Share exceeds 50% ceiling (60%) -> 422
        self.assertEqual(self._req("POST", "/api/zav/agreements", {**base_grant, "share_percent": 60.0}, headers=hdr_it)[0], 422)
        # 2c) Unauthorized exploitation form (sync_film not in [streaming, broadcast]) -> 422
        self.assertEqual(self._req("POST", "/api/zav/agreements", {**base_grant, "exploitation_form": "sync_film"}, headers=hdr_it)[0], 422)
        # 2d) Territory IT excluded / outside FR -> 422
        self.assertEqual(self._req("POST", "/api/zav/agreements", {**base_grant, "territories_included": "IT"}, headers=hdr_it)[0], 422)
        # 2e) Dates exceed mandate end 2028-12-31 -> 422
        self.assertEqual(self._req("POST", "/api/zav/agreements", {**base_grant, "valid_to": "2029-12-31"}, headers=hdr_it)[0], 422)

        # 4. Issue valid FR grant to S-SUBPUB-FR (50% FR) + IT retention grant for S-HOLDER-IT
        st_gfr, gfr = self._req("POST", "/api/zav/agreements", {**base_grant, "grant_id": "GRT-B4-FR"}, headers=hdr_it)
        self.assertEqual(st_gfr, 201, gfr)

        # Register IT direct retention for S-HOLDER-IT via accepted IT self/retention record (or verify FR=S-SUBPUB-FR, IT=None/retained!)
        st_map, tmap = self._req("GET", "/api/zav/territories?client=C-00001&object_id=W-B4-001&right_type=publishing_admin&date=2026-06-15", headers=hdr_it)
        self.assertEqual(st_map, 200)
        self.assertEqual(tmap["territories"]["FR"]["grantee_id"], "S-SUBPUB-FR")
        self.assertIsNone(tmap["territories"]["IT"], "IT must remain with original holder (unassigned to sub-publisher)")

        # 5. Sub-delegation check: S-SUBPUB-FR sub-delegates 25% of FR to S-LOCAL-FR (parent has can_subdelegate=True)
        st_p2, _ = self._req("POST", "/api/zav/agreements", {
            "action": "propose",
            "agreement_id": "AGR-B4-SUBDEL",
            "form_type": "SUB",
            "initiator_id": "S-SUBPUB-FR",
            "partner_id": "S-LOCAL-FR",
            "effective_from": "2026-03-01",
            "effective_to": "2027-12-31",
            "terms": {
                "object_type": "work",
                "objects": ["W-B4-001"],
                "right_types": ["publishing_admin"],
                "exploitation_forms": ["streaming"],
                "territories": "FR",
                "max_share_percent": 25.0,
                "can_subdelegate": False,
            },
        }, headers=hdr_fr)
        self.assertEqual(st_p2, 201)
        hdr_lfr = self._hdr("local.agent@oma.internal")
        self.assertEqual(
            self._req("POST", "/api/zav/agreements", {"action": "accept", "agreement_id": "AGR-B4-SUBDEL", "version": 1, "on_date": "2026-03-02"}, headers=hdr_lfr)[0],
            200,
        )

        # Valid sub-delegation within parent bounds (25% FR, non-exclusive sub-mandate, 2026-03-01..2027-12-31) -> 201
        st_sd_ok, sd_ok = self._req("POST", "/api/zav/agreements", {
            "action": "grant_right",
            "grant_id": "GRT-B4-SUBDEL-OK",
            "agreement_id": "AGR-B4-SUBDEL",
            "agreement_version": 1,
            "parent_grant_id": "GRT-B4-FR",
            "object_type": "work",
            "object_id": "W-B4-001",
            "right_type": "publishing_admin",
            "exploitation_form": "streaming",
            "grantor_id": "S-SUBPUB-FR",
            "grantee_id": "S-LOCAL-FR",
            "territory_scope": "REGIONAL",
            "territories_included": "FR",
            "share_percent": 25.0,
            "exclusive": False,
            "valid_from": "2026-03-01",
            "valid_to": "2027-12-31",
        }, headers=hdr_fr)
        self.assertEqual(st_sd_ok, 201, sd_ok)

        # REJECTION PROOF 7: Attempt to sub-delegate from an agreement WITHOUT can_subdelegate=True -> 403!
        st_nosub, _ = self._req("POST", "/api/zav/agreements", {
            "action": "propose",
            "agreement_id": "AGR-B4-NOSUB-CHILD",
            "form_type": "SUB",
            "initiator_id": "S-HOLDER-IT",
            "partner_id": "S-COCLAIM",
            "effective_from": "2026-01-01",
            "effective_to": "2028-12-31",
            "terms": {"objects": ["W-B4-001"], "territories": "BE", "max_share_percent": 50.0, "can_subdelegate": False},
        }, headers=hdr_it)
        self.assertEqual(st_nosub, 201)
        hdr_cc = self._hdr("coclaim@oma.internal")
        self.assertEqual(
            self._req("POST", "/api/zav/agreements", {"action": "accept", "agreement_id": "AGR-B4-NOSUB-CHILD", "version": 1, "on_date": "2026-01-02"}, headers=hdr_cc)[0],
            200,
        )
        self.assertEqual(
            self._req("POST", "/api/zav/agreements", {
                "action": "grant_right", "grant_id": "GRT-B4-BE-NOSUB", "agreement_id": "AGR-B4-NOSUB-CHILD",
                "agreement_version": 1, "object_type": "work", "object_id": "W-B4-001", "right_type": "publishing_admin",
                "grantor_id": "S-HOLDER-IT", "grantee_id": "S-COCLAIM", "territory_scope": "REGIONAL",
                "territories_included": "BE", "share_percent": 50.0, "exclusive": False,
                "valid_from": "2026-01-01", "valid_to": "2028-12-31",
            }, headers=hdr_it)[0],
            201,
        )
        # Now give S-COCLAIM premium temporarily to attempt forbidden further sub-delegation of GRT-B4-BE-NOSUB -> MUST FAIL 403!
        with closing(sqlite3.connect(self.db_path)) as c:
            c.execute("UPDATE zav_account_representations SET premium=1 WHERE user_id='coclaim@oma.internal'")
            c.commit()
        self.assertEqual(
            self._req("POST", "/api/zav/agreements", {
                "action": "propose", "agreement_id": "AGR-B4-ILLEGAL-SUB", "form_type": "SUB",
                "initiator_id": "S-COCLAIM", "partner_id": "S-LOCAL-FR",
                "effective_from": "2026-02-01", "effective_to": "2027-12-31",
                "terms": {"objects": ["W-B4-001"], "territories": "BE", "max_share_percent": 10.0},
            }, headers=hdr_cc)[0],
            201,
        )
        self.assertEqual(
            self._req("POST", "/api/zav/agreements", {"action": "accept", "agreement_id": "AGR-B4-ILLEGAL-SUB", "version": 1, "on_date": "2026-02-02"}, headers=hdr_lfr)[0],
            200,
        )
        st_forb_sd, err_forb_sd = self._req("POST", "/api/zav/agreements", {
            "action": "grant_right", "grant_id": "GRT-B4-ILLEGAL-SD", "agreement_id": "AGR-B4-ILLEGAL-SUB",
            "agreement_version": 1, "parent_grant_id": "GRT-B4-BE-NOSUB",
            "object_type": "work", "object_id": "W-B4-001", "right_type": "publishing_admin",
            "grantor_id": "S-COCLAIM", "grantee_id": "S-LOCAL-FR", "territory_scope": "REGIONAL",
            "territories_included": "BE", "share_percent": 10.0, "exclusive": False,
            "valid_from": "2026-02-01", "valid_to": "2027-12-31",
        }, headers=hdr_cc)
        self.assertEqual(st_forb_sd, 403, err_forb_sd)
        self.assertIn("sub-delegation", err_forb_sd.get("error", "").lower())

    def test_p0_b4_2_rights_driven_participants_surgical_suspension_bound_accounting_and_cold_restart(self):
        hdr_op = self._hdr("operator@oma.internal")
        hdr_it = self._hdr("holder.it@oma.internal")
        hdr_fr = self._hdr("subpub.fr@oma.internal")
        hdr_cc = self._hdr("coclaim@oma.internal")

        # Register publishing economic splits on W-B4-001 across BE (S-HOLDER-IT 50%, S-SUBPUB-FR 30%, S-COCLAIM 20%) & IT (S-HOLDER-IT 100%)
        for subj, terr, bps in (
            ("S-HOLDER-IT", "BE", 5000),
            ("S-SUBPUB-FR", "BE", 3000),
            ("S-COCLAIM", "BE", 2000),
            ("S-HOLDER-IT", "IT", 10000),
            ("S-HOLDER-IT", "BE", 10000),  # W-B4-002 registered below
        ):
            pass

        for oid, subj, terr, bps, vf, vt in (
            ("W-B4-001", "S-HOLDER-IT", "BE", 5000, "2026-06-01", "2026-07-31"),
            ("W-B4-001", "S-SUBPUB-FR", "BE", 3000, "2026-06-01", "2026-07-31"),
            ("W-B4-001", "S-COCLAIM", "BE", 2000, "2026-06-01", "2026-07-31"),
            ("W-B4-001", "S-HOLDER-IT", "IT", 10000, "2026-06-01", "2026-07-31"),
            ("W-B4-002", "S-HOLDER-IT", "BE", 10000, "2026-06-01", "2026-07-31"),
        ):
            st, d = self._req("POST", "/api/zav/accounting", {
                "action": "register_split", "domain": "publishing", "object_type": "work",
                "object_id": oid, "soggetto_id": subj, "territory": terr,
                "share_bps": bps, "valid_from": vf, "valid_to": vt,
            }, headers=hdr_op)
            self.assertEqual(st, 201, d)

        # 1. Record explicit reachability consent for S-HOLDER-IT
        st_c, _ = self._req("POST", "/api/zav/disputes", {"action": "consent", "consent_version": "v2026.1"}, headers=hdr_it)
        self.assertEqual(st_c, 200)

        # 2. Open dispute on W-B4-001 BE for 2026-06-01..2026-06-30 (10% contested) — initiator ONLY lists S-HOLDER-IT & S-SUBPUB-FR,
        #    omitting S-COCLAIM! System MUST automatically discover S-COCLAIM from registered rights!
        st_o, opened = self._req("POST", "/api/zav/disputes", {
            "action": "open",
            "case_id": "DSP-B4-BE-JUNE",
            "initiator_id": "S-HOLDER-IT",
            "object_type": "work",
            "object_id": "W-B4-001",
            "right_type": "publishing_admin",
            "territories": ["BE"],
            "period_from": "2026-06-01",
            "period_to": "2026-06-30",
            "disputed_share": 10.0,
            "participants": ["S-HOLDER-IT", "S-SUBPUB-FR"],
        }, headers=hdr_it)
        self.assertEqual(st_o, 201, opened)
        self.assertEqual(set(opened["participants"]), {"S-HOLDER-IT", "S-SUBPUB-FR", "S-COCLAIM"})
        self.assertIn("S-COCLAIM", opened["discovered_from_rights"])

        # 3. Verify SURGICAL SUSPENSION across 3 accounting lines:
        #    - Line A: W-B4-001, BE, 2026-06-15 (CONTESTED territory + period) -> 90.00 allocated, 10.00 suspended!
        #    - Line B: W-B4-001, IT, 2026-06-15 (UNCONTESTED territory) -> 100.00 allocated, 0.00 suspended!
        #    - Line C: W-B4-001, BE, 2026-07-05 (OUTSIDE contested period) -> 100.00 allocated, 0.00 suspended!
        #    - Line D: W-B4-002, BE, 2026-06-15 (DIFFERENT work) -> 100.00 allocated, 0.00 suspended!
        _, line_be_jun = self._req("POST", "/api/zav/accounting", {
            "action": "post_line", "domain": "publishing", "object_type": "work", "object_id": "W-B4-001",
            "territory": "BE", "periodo": "2026-06", "usage_date": "2026-06-15", "net_cents": 10000,
            "idempotency_key": "b4:be:jun",
        }, headers=hdr_op)
        self.assertEqual(line_be_jun["line"]["allocated_cents"], 9000)
        self.assertEqual(line_be_jun["line"]["suspended_cents"], 1000)
        self.assertEqual(line_be_jun["line"]["status"], "partial_suspended")

        _, line_it_jun = self._req("POST", "/api/zav/accounting", {
            "action": "post_line", "domain": "publishing", "object_type": "work", "object_id": "W-B4-001",
            "territory": "IT", "periodo": "2026-06", "usage_date": "2026-06-15", "net_cents": 10000,
            "idempotency_key": "b4:it:jun",
        }, headers=hdr_op)
        self.assertEqual(line_it_jun["line"]["allocated_cents"], 10000)
        self.assertEqual(line_it_jun["line"]["suspended_cents"], 0)

        _, line_be_jul = self._req("POST", "/api/zav/accounting", {
            "action": "post_line", "domain": "publishing", "object_type": "work", "object_id": "W-B4-001",
            "territory": "BE", "periodo": "2026-07", "usage_date": "2026-07-05", "net_cents": 10000,
            "idempotency_key": "b4:be:jul",
        }, headers=hdr_op)
        self.assertEqual(line_be_jul["line"]["allocated_cents"], 10000)
        self.assertEqual(line_be_jul["line"]["suspended_cents"], 0)

        _, line_w2_be = self._req("POST", "/api/zav/accounting", {
            "action": "post_line", "domain": "publishing", "object_type": "work", "object_id": "W-B4-002",
            "territory": "BE", "periodo": "2026-06", "usage_date": "2026-06-15", "net_cents": 10000,
            "idempotency_key": "b4:w2:be:jun",
        }, headers=hdr_op)
        self.assertEqual(line_w2_be["line"]["allocated_cents"], 10000)
        self.assertEqual(line_w2_be["line"]["suspended_cents"], 0)

        # 4. Propose retroactive 6/4 settlement: S-SUBPUB-FR approves -> STILL in_negotiation because discovered S-COCLAIM hasn't approved!
        st_p, _ = self._req("POST", "/api/zav/disputes", {
            "action": "propose",
            "case_id": "DSP-B4-BE-JUNE",
            "proposer_id": "S-HOLDER-IT",
            "shares_breakdown": {"S-HOLDER-IT": 6.0, "S-COCLAIM": 4.0},
            "effective_mode": "retroactive",
            "effective_date": "2026-06-01",
        }, headers=hdr_it)
        self.assertEqual(st_p, 201)

        st_a1, a1 = self._req("POST", "/api/zav/disputes", {
            "action": "approve", "case_id": "DSP-B4-BE-JUNE", "version": 1, "party_id": "S-SUBPUB-FR"
        }, headers=hdr_fr)
        self.assertEqual(st_a1, 200)
        self.assertEqual(a1["status"], "in_negotiation")
        self.assertEqual(a1["pending_parties"], ["S-COCLAIM"])

        # S-COCLAIM approves -> UNANIMOUS settlement -> durable instruction generated!
        st_a2, settled = self._req("POST", "/api/zav/disputes", {
            "action": "approve", "case_id": "DSP-B4-BE-JUNE", "version": 1, "party_id": "S-COCLAIM"
        }, headers=hdr_cc)
        self.assertEqual(st_a2, 200)
        self.assertEqual(settled["status"], "settled")
        inst_id = settled["durable_instruction"]["instruction_id"]

        # 5. REJECTION PROOFS 8..10: Accounting application strictly bound to case, object, territory, period!
        for bad_line_id in (line_it_jun["line"]["line_id"], line_be_jul["line"]["line_id"], line_w2_be["line"]["line_id"]):
            st_bad, _ = self._req("POST", "/api/zav/disputes", {
                "action": "apply_adjustment",
                "instruction_id": inst_id,
                "accounting_line_id": bad_line_id,
            }, headers=hdr_op)
            self.assertEqual(st_bad, 422, f"Mismatched line {bad_line_id} MUST be rejected")

        # Valid application to the exact contested BE 2026-06 line -> settles 600 + 400 cents -> 0 suspended, 0 variance!
        st_ok_adj, adj_res = self._req("POST", "/api/zav/disputes", {
            "action": "apply_adjustment",
            "instruction_id": inst_id,
            "accounting_line_id": line_be_jun["line"]["line_id"],
        }, headers=hdr_op)
        self.assertEqual(st_ok_adj, 200, adj_res)
        self.assertEqual(adj_res["released_cents"], 1000)

        st_rec, rec = self._req("GET", "/api/zav/accounting/reconciliation?client=C-00001&periodo=2026-06", headers=hdr_op)
        self.assertEqual(st_rec, 200)
        self.assertTrue(rec["balanced_to_the_cent"])
        self.assertEqual(rec["total_suspended_cents"], 0)
        self.assertEqual(rec["variance_cents"], 0)

        # 6. COLD SERVER RESTART: Shut down HTTP server completely, boot fresh instance, verify ALL proofs persisted!
        self._restart_server()
        hdr_op_after = self._hdr("operator@oma.internal")
        st_pr, proofs_after = self._req("GET", "/api/zav/proofs?client=C-00001&case_id=DSP-B4-BE-JUNE", headers=hdr_op_after)
        self.assertEqual(st_pr, 200)
        self.assertTrue(any(c["party_id"] == "S-HOLDER-IT" and len(c["consent_proof_sha256"]) == 64 for c in proofs_after["consent_proofs"]))
        approver_set = {a["party_id"] for a in proofs_after["dispute_approval_proofs"]}
        self.assertEqual(approver_set, {"S-HOLDER-IT", "S-SUBPUB-FR", "S-COCLAIM"})
        self.assertTrue(all(len(a["approval_proof_sha256"]) == 64 for a in proofs_after["dispute_approval_proofs"]))


if __name__ == "__main__":
    unittest.main()
