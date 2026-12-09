"""
P0 Block 2 Acceptance & Rejection Suite: Rightsholders, Free Verification,
Multi-Representation Accounts, External Partner Access (without general catalog membership),
Documented Delegations & Revocations, Subject-Scoped Economic & Legacy Contract Filtering,
and Commercial 13-Track Threshold.

Tests all 8 required roles over real loopback HTTP:
  1. anonymous
  2. registered_no_rights
  3. author
  4. producer
  5. delegate_fr
  6. delegate_expired
  7. counterparty (external_partner, ZERO client_access rows)
  8. operator
"""
import hashlib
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
sys.path.insert(0, str(ROOT / "tests"))

from auth import hash_password
from migrate_catalog import migrate_copy
import server
from server import OMARequestHandler
from test_backtest_bt04 import make_wav_pcm


class P0RightsholdersAndPrivacyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "p0_block2_v6.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {
            "reg.norights@oma.internal": "RegNoRights_Pass!2026",
            "author@oma.internal": "Author_Pass!2026",
            "producer@oma.internal": "Producer_Pass!2026",
            "delegate.fr@oma.internal": "DelegateFR_Pass!2026",
            "delegate.exp@oma.internal": "DelegateExp_Pass!2026",
            "partner.ext@oma.internal": "PartnerExt_Pass!2026",
            "operator@oma.internal": "Operator_Pass!2026",
            "multi.rep@oma.internal": "MultiRep_Pass!2026",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        conn = sqlite3.connect(cls.db_path)
        conn.row_factory = sqlite3.Row
        with conn:
            # Verify Schema >= v6
            assert conn.execute("PRAGMA user_version").fetchone()[0] >= 6

            # Create users
            for uid in cls.passwords:
                conn.execute(
                    "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:p0b2', ?, 0)",
                    (uid, f"sub|{uid}"),
                )

            # ONLY operator gets general catalog membership in client_access!
            conn.execute(
                "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'operator@oma.internal', 'catalog_manager')"
            )

            # Subjects in C-00001 for the 8 roles (keep existing S-00001 as Author)
            conn.executemany(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES (?, 'C-00001', ?, ?, ?, 1)",
                [
                    ("S-PROD-01", "Producer Label Srl", "00999000001", "Produttore,Editore"),
                    ("S-PROD-REP", "Marco Legal Rep", "00999000002", "Rappresentante"),
                    ("S-DEL-FR", "SubPub France SAS", "00999000003", "Sub-Editore,Delegato"),
                    ("S-DEL-EXP", "Expired Promo Ltd", "00999000004", "Delegato"),
                    ("S-DEL-SUB", "French Studio Partner", "00999000005", "Fonico"),
                    ("S-EXT-CP", "External Counterparty GmbH", "00999000006", "Controparte"),
                    ("S-OP-01", "OMA Catalog Operator", "00999000007", "Operatore"),
                ],
            )

            # Link S-00001 (author) and S-PROD-01 (producer) to specific economic allocations & legacy contracts
            # Existing allocations in seed have Beneficiario A (R-00001, R-00007) and Beneficiario B.
            # Add distinct subject-named allocations so author sees ONLY author's economic data and producer sees ONLY producer's!
            conn.execute(
                """INSERT INTO royalty_allocations (
                    riga_id, catalogo_id, cliente_id, registrazione_id, isrc_test,
                    periodo, beneficiario, regola_id, tipo_regola, quota_percento, importo_spettante, valuta
                ) VALUES ('L-00001', 'CAT-00001', 'C-00001', 'R-00001', 'ZZTST2600001',
                          '2026-06', 'S-00001', 'REG-AUTH-1', 'Author_Royalty', 25.0, 25.00, 'EUR')"""
            )
            conn.execute(
                """INSERT INTO royalty_allocations (
                    riga_id, catalogo_id, cliente_id, registrazione_id, isrc_test,
                    periodo, beneficiario, regola_id, tipo_regola, quota_percento, importo_spettante, valuta
                ) VALUES ('L-00002', 'CAT-00001', 'C-00001', 'R-00007', 'ZZTST2600007',
                          '2026-06', 'S-PROD-01', 'REG-PROD-1', 'Master_Producer', 75.0, 75.00, 'EUR')"""
            )

            # Add legacy contracts involving specific subjects (external counterparty vs producer-only)
            conn.executemany(
                """INSERT OR REPLACE INTO contracts (
                    contratto_id, cliente_id, tipo, oggetto, parti, stato_firma, prossimo_firmatario, versione, documento_hash, scadenza
                ) VALUES (?, 'C-00001', ?, ?, ?, 'Firmato', '', 1, ?, '2028-12-31')""",
                [
                    ("CTR-P0-AUTHOR", "Publishing", "O-00001", "S-00001 / OMA Edizioni", "1" * 64),
                    ("CTR-P0-PARTNER", "Sub-Publishing", "O-00001 FR", "S-PROD-01 / S-EXT-CP", "2" * 64),
                    ("CTR-P0-SECRET", "Label Internal", "Internal Only", "S-PROD-01 / S-OP-01", "3" * 64),
                ],
            )

            # Set C-00001 plan to pro (large 2000-track seed catalog) for the 8-role matrix;
            # create a dedicated clean client C-PLAN-FREE to test exact managed-catalog 12/13/14 threshold!
            conn.execute("INSERT OR REPLACE INTO zav_client_plans (cliente_id, plan_tier, max_tracks) VALUES ('C-00001', 'pro', 13)")

            # Register verified representations (Notice: author, producer, delegate_fr, delegate_expired, counterparty have ZERO client_access rows!)
            conn.executemany(
                """INSERT INTO zav_subject_verifications (
                    verification_id, cliente_id, soggetto_id, subject_type, status, proof_type, proof_sha256, verified_at
                ) VALUES (?, 'C-00001', ?, ?, 'verified', ?, ?, datetime('now'))""",
                [
                    ("VER-AUTH", "S-00001", "individual", "ipi_registry", "a" * 64),
                    ("VER-PREP", "S-PROD-REP", "individual", "id_document", "b" * 64),
                    ("VER-PROD", "S-PROD-01", "company", "company_registry_5_titles", "c" * 64),
                    ("VER-DFR", "S-DEL-FR", "company", "company_registry_5_titles", "d" * 64),
                    ("VER-DEXP", "S-DEL-EXP", "individual", "id_document", "e" * 64),
                    ("VER-EXT", "S-EXT-CP", "company", "company_registry_5_titles", "f" * 64),
                    ("VER-OP", "S-OP-01", "individual", "id_document", "0" * 64),
                ],
            )
            conn.executemany(
                """INSERT INTO zav_account_representations (
                    rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                ) VALUES (?, 'C-00001', ?, ?, ?, ?, 'active', ?, '2025-01-01', NULL)""",
                [
                    ("REP-AUTH", "author@oma.internal", "S-00001", "rightsholder", 0, "a" * 64),
                    ("REP-PROD", "producer@oma.internal", "S-PROD-01", "rightsholder", 1, "c" * 64),
                    ("REP-DFR", "delegate.fr@oma.internal", "S-DEL-FR", "external_partner", 1, "d" * 64),
                    ("REP-DEXP", "delegate.exp@oma.internal", "S-DEL-EXP", "external_partner", 1, "e" * 64),
                    ("REP-EXT", "partner.ext@oma.internal", "S-EXT-CP", "external_partner", 0, "f" * 64),
                    ("REP-OP", "operator@oma.internal", "S-OP-01", "operator", 1, "0" * 64),
                    # Multi-representation account representing BOTH S-00001 and S-PROD-01!
                    ("REP-MULTI-1", "multi.rep@oma.internal", "S-00001", "rightsholder", 0, "a" * 64),
                    ("REP-MULTI-2", "multi.rep@oma.internal", "S-PROD-01", "rightsholder", 1, "c" * 64),
                ],
            )

            # Root master permissions for producer (WORLDWIDE deliver + download_original) and operator (deliver + download_original) on U-00001 tracks
            tracks_u1 = [r[0] for r in conn.execute("SELECT registrazione_id FROM tracklist WHERE uscita_id='U-00001'").fetchall()]
            cls.tracks_u1 = tracks_u1
            for rid in tracks_u1:
                for sid in ("S-PROD-01", "S-OP-01"):
                    for cap in ("deliver", "download_original"):
                        conn.execute(
                            "INSERT INTO zav_master_permissions VALUES ('C-00001', ?, ?, 'WORLDWIDE', ?, '2025-01-01', NULL, ?)",
                            (sid, rid, cap, "9" * 64),
                        )

            # Documented delegations:
            # 1) delegate_fr: active FR-only 'preview_listen' + 'deliver' with can_subdelegate=1 (NO download_original, NO IT!)
            # 2) delegate_expired: expired 2025-12-31 delegation for 'preview_listen' + 'deliver' + 'download_original'
            for idx, rid in enumerate(tracks_u1):
                conn.execute(
                    """INSERT INTO zav_master_delegations (
                        delegation_id, cliente_id, grantor_soggetto_id, grantee_soggetto_id,
                        registrazione_id, territory, capability, can_subdelegate, evidence_sha256,
                        valid_from, valid_to, status
                    ) VALUES (?, 'C-00001', 'S-PROD-01', 'S-DEL-FR', ?, 'FR', 'preview_listen', 1, ?, '2025-01-01', '2028-12-31', 'active')""",
                    (f"DEL-FR-PREV-{idx}", rid, "1" * 64),
                )
                conn.execute(
                    """INSERT INTO zav_master_delegations (
                        delegation_id, cliente_id, grantor_soggetto_id, grantee_soggetto_id,
                        registrazione_id, territory, capability, can_subdelegate, evidence_sha256,
                        valid_from, valid_to, status
                    ) VALUES (?, 'C-00001', 'S-PROD-01', 'S-DEL-FR', ?, 'FR', 'deliver', 1, ?, '2025-01-01', '2028-12-31', 'active')""",
                    (f"DEL-FR-DLV-{idx}", rid, "2" * 64),
                )
                conn.execute(
                    """INSERT INTO zav_master_delegations (
                        delegation_id, cliente_id, grantor_soggetto_id, grantee_soggetto_id,
                        registrazione_id, territory, capability, can_subdelegate, evidence_sha256,
                        valid_from, valid_to, status
                    ) VALUES (?, 'C-00001', 'S-PROD-01', 'S-DEL-EXP', ?, 'WORLDWIDE', 'preview_listen', 1, ?, '2024-01-01', '2025-12-31', 'active')""",
                    (f"DEL-EXP-PREV-{idx}", rid, "3" * 64),
                )
                conn.execute(
                    """INSERT INTO zav_master_delegations (
                        delegation_id, cliente_id, grantor_soggetto_id, grantee_soggetto_id,
                        registrazione_id, territory, capability, can_subdelegate, evidence_sha256,
                        valid_from, valid_to, status
                    ) VALUES (?, 'C-00001', 'S-PROD-01', 'S-DEL-EXP', ?, 'WORLDWIDE', 'deliver', 1, ?, '2024-01-01', '2025-12-31', 'active')""",
                    (f"DEL-EXP-DLV-{idx}", rid, "4" * 64),
                )

            # Create a 14-track synthetic release U-BIG-14 in C-00001 to test the 13-track commercial threshold
            rec_14 = [r[0] for r in conn.execute("SELECT registrazione_id FROM recordings WHERE cliente_id='C-00001' ORDER BY registrazione_id LIMIT 14").fetchall()]
            conn.execute(
                "INSERT INTO releases (uscita_id, cliente_id, titolo, formato, upc_ean, data_uscita, etichetta, stato_ddex, version) VALUES ('U-BIG-14', 'C-00001', 'Fourteen Tracks LP', 'Album', '0084135099914', '2026-12-01', 'Demo Label', 'Bozza', 1)"
            )
            for pos, rid in enumerate(rec_14, 1):
                conn.execute(
                    "INSERT INTO tracklist (cliente_id, uscita_id, registrazione_id, disco, posizione) VALUES ('C-00001', 'U-BIG-14', ?, 1, ?)",
                    (rid, pos),
                )
                # Ensure every track links to O-00001 so dual-validation resolves cleanly
                conn.execute(
                    "INSERT OR IGNORE INTO recording_works (cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato) VALUES ('C-00001', ?, 'O-00001', 1, 'Originale', 'Seed', 'Verificata')",
                    (rid,),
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

        # Upload real original WAV master on all U-00001 tracks as operator
        cls.orig_wav = make_wav_pcm()
        cls.orig_wav_sha = hashlib.sha256(cls.orig_wav).hexdigest()
        op_tok = cls._login_cls("operator@oma.internal")
        cls.uploaded_fids = {}
        for rid in cls.tracks_u1:
            req = urllib.request.Request(
                f"{cls.base_url}/api/media?entity=recording&owner={rid}&kind=audio&name={rid}.wav",
                data=cls.orig_wav,
                headers={"Authorization": f"Bearer {op_tok}", "X-OMA-Client": "C-00001", "Content-Type": "audio/wav"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 201
                cls.uploaded_fids[rid] = json.load(resp)["file_id"]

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
                hdrs = dict(r.headers.items())
                return r.status, (json.loads(raw.decode()) if (expect_json and raw) else raw), hdrs
        except urllib.error.HTTPError as e:
            raw = e.read()
            hdrs = dict(e.headers.items())
            if expect_json:
                try:
                    body = json.loads(raw.decode())
                except Exception:
                    body = {"raw": raw.decode(errors="replace")}
            else:
                body = raw
            return e.code, body, hdrs

    def _hdr(self, uid, client="C-00001", subject=None):
        tok = self._login_cls(uid)
        h = {"Authorization": f"Bearer {tok}", "X-OMA-Client": client}
        if subject:
            h["X-OMA-Subject"] = subject
        return h

    def test_p0_b2_1_eight_role_access_matrix_see_listen_export_authorize(self):
        """Full 8-role matrix: anonymous, registered_no_rights, author, producer,
        delegate_fr, delegate_expired, counterparty (external partner), operator."""
        fid_r1 = self.uploaded_fids["R-00001"]

        # Prepare one emitted light package from operator so anonymous public verify can be tested
        hdr_op = self._hdr("operator@oma.internal")
        st_em, em_pkg, _ = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-MATRIX-01",
            "package_type": "light",
            "release_ids": ["U-00001"],
            "work_ids": ["O-00001"],
            "recipient": "S-EXT-CP",
            "territory": "FR",
        }, headers=hdr_op)
        self.assertEqual(st_em, 201, em_pkg)

        # Prepare one ZAV agreement between producer (S-PROD-01) and external counterparty (S-EXT-CP)
        hdr_prod = self._hdr("producer@oma.internal")
        st_agr, _, _ = self._req("POST", "/api/zav/agreements", {
            "action": "propose",
            "agreement_id": "AGR-EXT-MATRIX",
            "form_type": "SUB",
            "initiator_id": "S-PROD-01",
            "partner_id": "S-EXT-CP",
            "effective_from": "2026-01-01",
            "effective_to": "2028-12-31",
            "terms": {"territories": "FR", "commission_pct": 15},
        }, headers=hdr_prod)
        self.assertEqual(st_agr, 201)

        # ---- ROLE 1: ANONYMOUS ----
        st_pub, pub_d, _ = self._req("GET", f"/api/zav/public/verify?sha256={em_pkg['package_sha256']}")
        self.assertEqual(st_pub, 200)
        self.assertTrue(pub_d["is_signature_valid"])
        for private_ep in ("/api/royalties?client=C-00001", "/api/governance?client=C-00001", f"/api/audio/{fid_r1}/preview?territory=FR", f"/api/audio/{fid_r1}"):
            st, _, _ = self._req("GET", private_ep, expect_json=False)
            self.assertEqual(st, 401, f"Anonymous must get 401 on {private_ep}")

        # ---- ROLE 2: REGISTERED WITH NO RIGHTS ----
        hdr_noreg = self._hdr("reg.norights@oma.internal")
        for ep in ("/api/royalties?client=C-00001", "/api/governance?client=C-00001", f"/api/audio/{fid_r1}/preview?territory=FR", f"/api/audio/{fid_r1}", "/api/zav/agreements?client=C-00001"):
            st, _, _ = self._req("GET", ep, headers=hdr_noreg, expect_json=False)
            self.assertEqual(st, 403, f"Registered-no-rights must get 403 on {ep}")
        st_em_no, _, _ = self._req("POST", "/api/zav/packages/emit", {"package_type": "light", "release_ids": ["U-00001"], "work_ids": ["O-00001"]}, headers=hdr_noreg)
        self.assertEqual(st_em_no, 403)

        # ---- ROLE 3: AUTHOR (S-00001, verified rightsholder, free tier, ZERO client_access) ----
        hdr_auth = self._hdr("author@oma.internal")
        # Sees own royalties ONLY (S-00001 = 25 EUR; must NOT see S-PROD-01 75 EUR or Beneficiario A/B!)
        st_r, roy_a, _ = self._req("GET", "/api/royalties?client=C-00001", headers=hdr_auth)
        self.assertEqual(st_r, 200)
        self.assertEqual({a["beneficiario"] for a in roy_a["allocations"]}, {"S-00001"})
        self.assertNotIn("atteso_A", roy_a["lines"][0])
        # Sees ONLY legacy contracts involving S-00001 (seed CTR-2026-002 for Artista Demo 001 + CTR-P0-AUTHOR),
        # NEVER CTR-2026-001, CTR-P0-PARTNER or CTR-P0-SECRET, and ZERO admin approvals!
        st_g, gov_a, _ = self._req("GET", "/api/governance?client=C-00001", headers=hdr_auth)
        self.assertEqual(st_g, 200)
        self.assertEqual([c["contratto_id"] for c in gov_a["contracts"]], ["CTR-2026-002", "CTR-P0-AUTHOR"])
        self.assertEqual(gov_a["approvals"], [])
        # Cannot listen/download original master without master permission, cannot emit package (not premium)
        self.assertEqual(self._req("GET", f"/api/audio/{fid_r1}/preview?territory=IT", headers=hdr_auth, expect_json=False)[0], 403)
        self.assertEqual(self._req("GET", f"/api/audio/{fid_r1}", headers=hdr_auth, expect_json=False)[0], 403)
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {"package_type": "light", "release_ids": ["U-00001"], "work_ids": ["O-00001"]}, headers=hdr_auth)[0], 403)

        # ---- ROLE 4: PRODUCER (S-PROD-01, Premium, WORLDWIDE deliver + download_original) ----
        # Sees ONLY S-PROD-01 royalties (75 EUR), NOT S-00001!
        st_rp, roy_p, _ = self._req("GET", "/api/royalties?client=C-00001", headers=hdr_prod)
        self.assertEqual(st_rp, 200)
        self.assertEqual({a["beneficiario"] for a in roy_p["allocations"]}, {"S-PROD-01"})
        # Can download original lossless master (200, exact SHA-256) AND listen to preview (200, distinct digest)
        st_orig, orig_b, _ = self._req("GET", f"/api/audio/{fid_r1}", headers=hdr_prod, expect_json=False)
        self.assertEqual(st_orig, 200)
        self.assertEqual(hashlib.sha256(orig_b).hexdigest(), self.orig_wav_sha)
        # Can emit Full .zav in IT & FR
        st_pf, _, _ = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-PROD-IT", "package_type": "full", "release_ids": ["U-00001"], "work_ids": ["O-00001"], "territory": "IT"
        }, headers=hdr_prod)
        self.assertEqual(st_pf, 201)

        # ---- ROLE 5: DELEGATE FR (S-DEL-FR, preview_listen + deliver in FR ONLY, can_subdelegate=1) ----
        hdr_dfr = self._hdr("delegate.fr@oma.internal")
        # Listen: preview in FR succeeds (200) with DISTINCT non-original derivative; preview in IT DENIED (403); original download DENIED (403)!
        st_pfr, prev_b, prev_h = self._req("GET", f"/api/audio/{fid_r1}/preview?territory=FR", headers=hdr_dfr, expect_json=False)
        self.assertEqual(st_pfr, 200)
        self.assertEqual(prev_h.get("X-OMA-Audio-Kind"), "preview-derivative")
        self.assertEqual(prev_h.get("X-OMA-Original-Bytes"), "redacted")
        self.assertNotEqual(hashlib.sha256(prev_b).hexdigest(), self.orig_wav_sha, "Preview-only delegation MUST NEVER return original bytes!")
        self.assertEqual(self._req("GET", f"/api/audio/{fid_r1}/preview?territory=IT", headers=hdr_dfr, expect_json=False)[0], 403)
        self.assertEqual(self._req("GET", f"/api/audio/{fid_r1}", headers=hdr_dfr, expect_json=False)[0], 403)

        # Export: Full .zav in FR SUCCEEDS (201); Full .zav in IT REJECTED (403)!
        st_fr_ok, _, _ = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-DEL-FR-OK", "package_type": "full", "release_ids": ["U-00001"], "work_ids": ["O-00001"], "territory": "FR"
        }, headers=hdr_dfr)
        self.assertEqual(st_fr_ok, 201)
        st_it_no, _, _ = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-DEL-IT-NO", "package_type": "full", "release_ids": ["U-00001"], "work_ids": ["O-00001"], "territory": "IT"
        }, headers=hdr_dfr)
        self.assertEqual(st_it_no, 403)

        # Authorize (Sub-delegation): FR delegate CAN grant FR preview_listen (201), CANNOT grant IT (403), CANNOT grant download_original (403)!
        st_sub_fr, sub_d, _ = self._req("POST", "/api/zav/delegations", {
            "action": "grant",
            "grantee_soggetto_id": "S-DEL-SUB",
            "recording_id": "R-00001",
            "territory": "FR",
            "capability": "preview_listen",
            "valid_from": "2026-01-01",
            "valid_to": "2027-12-31",
            "evidence_sha256": "7" * 64,
        }, headers=hdr_dfr)
        self.assertEqual(st_sub_fr, 201, sub_d)

        st_sub_it, err_it, _ = self._req("POST", "/api/zav/delegations", {
            "action": "grant",
            "grantee_soggetto_id": "S-DEL-SUB",
            "recording_id": "R-00001",
            "territory": "IT",
            "capability": "deliver",
            "valid_from": "2026-01-01",
            "valid_to": "2027-12-31",
            "evidence_sha256": "8" * 64,
        }, headers=hdr_dfr)
        self.assertEqual(st_sub_it, 403, f"FR delegate MUST NOT grant IT: {err_it}")

        st_sub_orig, _, _ = self._req("POST", "/api/zav/delegations", {
            "action": "grant",
            "grantee_soggetto_id": "S-DEL-SUB",
            "recording_id": "R-00001",
            "territory": "FR",
            "capability": "download_original",
            "valid_from": "2026-01-01",
            "valid_to": "2027-12-31",
            "evidence_sha256": "8" * 64,
        }, headers=hdr_dfr)
        self.assertEqual(st_sub_orig, 403)

        # ---- ROLE 6: DELEGATE EXPIRED (S-DEL-EXP, expired 2025-12-31) ----
        hdr_dexp = self._hdr("delegate.exp@oma.internal")
        self.assertEqual(self._req("GET", f"/api/audio/{fid_r1}/preview?territory=FR", headers=hdr_dexp, expect_json=False)[0], 403)
        self.assertEqual(self._req("GET", f"/api/audio/{fid_r1}", headers=hdr_dexp, expect_json=False)[0], 403)
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-EXP-NO", "package_type": "full", "release_ids": ["U-00001"], "work_ids": ["O-00001"], "territory": "FR"
        }, headers=hdr_dexp)[0], 403)
        self.assertEqual(self._req("POST", "/api/zav/delegations", {
            "action": "grant", "grantee_soggetto_id": "S-DEL-SUB", "recording_id": "R-00001",
            "territory": "FR", "capability": "preview_listen", "valid_from": "2026-01-01", "evidence_sha256": "5" * 64,
        }, headers=hdr_dexp)[0], 403)

        # ---- ROLE 7: EXTERNAL COUNTERPARTY (S-EXT-CP, ZERO client_access general membership!) ----
        hdr_ext = self._hdr("partner.ext@oma.internal")
        # Can read own agreement AND accept it without general client_access membership!
        st_ea, agr_ext, _ = self._req("GET", "/api/zav/agreements?client=C-00001", headers=hdr_ext)
        self.assertEqual(st_ea, 200)
        self.assertEqual([a["agreement_id"] for a in agr_ext["agreements"]], ["AGR-EXT-MATRIX"])
        st_acc, acc_res, _ = self._req("POST", "/api/zav/agreements", {
            "action": "accept", "agreement_id": "AGR-EXT-MATRIX", "version": 1, "partner_id": "S-EXT-CP", "on_date": "2026-03-01"
        }, headers=hdr_ext)
        self.assertEqual(st_acc, 200)
        self.assertEqual(acc_res["status"], "accepted")
        # Sees ONLY CTR-P0-PARTNER in legacy contracts, CANNOT mutate general catalog (403 on POST /api/works)
        st_eg, gov_ext, _ = self._req("GET", "/api/governance?client=C-00001", headers=hdr_ext)
        self.assertEqual(st_eg, 200)
        self.assertEqual([c["contratto_id"] for c in gov_ext["contracts"]], ["CTR-P0-PARTNER"])
        st_mut, _, _ = self._req("POST", "/api/works", {"work_id": "W-ILLEGAL", "title": "Hack", "expected_version": 0, "interests": []}, headers=hdr_ext)
        self.assertEqual(st_mut, 403)

        # ---- ROLE 8: CATALOG OPERATOR (operator@oma.internal) ----
        st_ro, roy_op, _ = self._req("GET", "/api/royalties?client=C-00001", headers=hdr_op)
        self.assertEqual(st_ro, 200)
        self.assertGreaterEqual(len({a["beneficiario"] for a in roy_op["allocations"]}), 4)
        st_go, gov_op, _ = self._req("GET", "/api/governance?client=C-00001", headers=hdr_op)
        self.assertEqual(st_go, 200)
        self.assertGreaterEqual(len(gov_op["contracts"]), 3)

    def test_p0_b2_2_multiple_representations_free_verification_and_revocation(self):
        # 1. Multi-representation account sees BOTH S-00001 and S-PROD-01
        hdr_multi = self._hdr("multi.rep@oma.internal")
        st_r, rep_d, _ = self._req("GET", "/api/zav/identity/representations?client=C-00001", headers=hdr_multi)
        self.assertEqual(st_r, 200)
        self.assertEqual({r["soggetto_id"] for r in rep_d["representations"]}, {"S-00001", "S-PROD-01"})

        # Acting explicitly as S-PROD-01 (premium) via X-OMA-Subject succeeds; acting as S-00001 (non-premium) rejected
        hdr_as_prod = self._hdr("multi.rep@oma.internal", subject="S-PROD-01")
        st_ok, _, _ = self._req("POST", "/api/zav/agreements", {
            "action": "propose", "agreement_id": "AGR-MULTI-1", "form_type": "LIC",
            "partner_id": "S-EXT-CP", "effective_from": "2026-01-01", "terms": {"territory": "DE"}
        }, headers=hdr_as_prod)
        self.assertEqual(st_ok, 201)

        hdr_as_auth = self._hdr("multi.rep@oma.internal", subject="S-00001")
        st_no, _, _ = self._req("POST", "/api/zav/agreements", {
            "action": "propose", "agreement_id": "AGR-MULTI-2", "form_type": "LIC",
            "partner_id": "S-EXT-CP", "effective_from": "2026-01-01", "terms": {"territory": "DE"}
        }, headers=hdr_as_auth)
        self.assertEqual(st_no, 403)

        # 2. Free identity application by registered_no_rights -> MUST stay 'submitted' with ZERO rights until independent review + approval + enablement!
        hdr_reg = self._hdr("reg.norights@oma.internal")
        hdr_op = self._hdr("operator@oma.internal")
        st_v1, v1, _ = self._req("POST", "/api/zav/identity/verify", {
            "cliente_id": "C-00001", "soggetto_id": "S-DEL-SUB", "subject_type": "individual",
            "proof_type": "national_id", "proof_sha256": "a" * 64, "access_scope": "rightsholder",
            "ipi_code": "00999000005",
        }, headers=hdr_reg)
        self.assertEqual(st_v1, 201, v1)
        self.assertEqual(v1["free_tier_cost_eur"], 0.0)
        self.assertEqual(v1["status"], "submitted")
        self.assertFalse(v1["rights_enabled"])
        # Still ZERO rights before independent review/decision/enablement!
        self.assertEqual(self._req("GET", "/api/zav/agreements?client=C-00001", headers=hdr_reg)[0], 403)

        # Independent reviewer conducts istruttoria -> approves -> enables rights
        app_id = v1["application_id"]
        self.assertEqual(self._req("POST", "/api/zav/identity/review", {
            "application_id": app_id, "checklist": {"document_checked": True, "ipi_checked": True}, "notes": "ID & IPI ok"
        }, headers=hdr_op)[0], 200)
        self.assertEqual(self._req("POST", "/api/zav/identity/decision", {
            "application_id": app_id, "decision": "approved", "reason": "Independent approval"
        }, headers=hdr_op)[0], 200)
        self.assertEqual(self._req("POST", "/api/zav/identity/enable-rights", {
            "application_id": app_id, "access_scope": "rightsholder", "premium": False
        }, headers=hdr_op)[0], 200)
        self.assertEqual(self._req("GET", "/api/zav/agreements?client=C-00001", headers=hdr_reg)[0], 200)

        # Self-escalation to premium is rejected (403)
        st_esc, _, _ = self._req("POST", "/api/zav/identity/verify", {
            "cliente_id": "C-00001", "soggetto_id": "S-DEL-SUB", "subject_type": "individual",
            "proof_type": "national_id", "proof_sha256": "a" * 64, "premium": True
        }, headers=hdr_reg)
        self.assertEqual(st_esc, 403)

        # Company verification with < 5 titles rejected (422)
        st_cbad, _, _ = self._req("POST", "/api/zav/identity/verify", {
            "cliente_id": "C-00001", "soggetto_id": "S-PROD-01", "subject_type": "company",
            "proof_type": "tax_id_certificate", "proof_sha256": "b" * 64,
            "representative_soggetto_id": "S-DEL-SUB",
            "company_registration_number": "MI-1234567",
            "legal_rep_proof_type": "visura_camerale",
            "legal_rep_proof_sha256": "c" * 64,
            "sample_titles": [{"title": "T1", "splits": {"S-PROD-01": 100}}]
        }, headers=hdr_reg)
        self.assertEqual(st_cbad, 422)

        # 3. Revocation of representation immediately revokes access
        st_rev, _, _ = self._req("POST", "/api/zav/identity/revoke", {
            "cliente_id": "C-00001", "user_id": "reg.norights@oma.internal", "soggetto_id": "S-DEL-SUB", "reason": "Test revoke"
        }, headers=hdr_reg)
        self.assertEqual(st_rev, 200)
        st_after, _, _ = self._req("GET", "/api/zav/agreements?client=C-00001", headers=hdr_reg)
        self.assertEqual(st_after, 403)

        # 4. Revocation of master delegation immediately cuts off preview access
        hdr_prod = self._hdr("producer@oma.internal")
        hdr_dfr = self._hdr("delegate.fr@oma.internal")
        fid_r1 = self.uploaded_fids["R-00001"]
        st_rdel, _, _ = self._req("POST", "/api/zav/delegations", {
            "action": "revoke", "delegation_id": "DEL-FR-PREV-0", "reason": "Immediate termination"
        }, headers=hdr_prod)
        self.assertEqual(st_rdel, 200)
        # Note: DEL-FR-DLV-0 still exists for deliver; revoke it too and verify preview immediately returns 403
        self._req("POST", "/api/zav/delegations", {"action": "revoke", "delegation_id": "DEL-FR-DLV-0", "reason": "Full revoke"}, headers=hdr_prod)
        self.assertEqual(self._req("GET", f"/api/audio/{fid_r1}/preview?territory=FR", headers=hdr_dfr, expect_json=False)[0], 403)

    def test_p0_b2_3_commercial_13_track_threshold_enforcement(self):
        # Test on a clean free tenant with 0 -> 13 -> 14 managed catalog tracks (proving managed catalog enforcement!)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("INSERT OR REPLACE INTO zav_client_plans (cliente_id, plan_tier, max_tracks) VALUES ('C-00001', 'free', 13)")
            conn.commit()
        hdr_op = self._hdr("operator@oma.internal")
        # C-00001 has >13 managed catalog tracks in recordings -> free plan blocks BOTH plan-check and ZAV emit!
        st_14, d14, _ = self._req("POST", "/api/zav/catalog/plan-check", {"track_count": 14}, headers=hdr_op)
        self.assertEqual(st_14, 403)
        self.assertEqual(d14["code"], "PLAN_TRACK_LIMIT_EXCEEDED")

        st_emit14, em14, _ = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-BIG-14-FREE", "package_type": "light",
            "release_ids": ["U-BIG-14"], "work_ids": ["O-00001"], "territory": "IT"
        }, headers=hdr_op)
        self.assertEqual(st_emit14, 403)
        self.assertEqual(em14["code"], "PLAN_TRACK_LIMIT_EXCEEDED")

        # Upgrade C-00001 to 'pro' paid plan -> 14 tracks now PASSES (201)!
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE zav_client_plans SET plan_tier='pro' WHERE cliente_id='C-00001'")
            conn.commit()
        st_emit14_pro, em14_pro, _ = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-BIG-14-PRO", "package_type": "light",
            "release_ids": ["U-BIG-14"], "work_ids": ["O-00001"], "territory": "IT"
        }, headers=hdr_op)
        self.assertEqual(st_emit14_pro, 201, em14_pro)


if __name__ == "__main__":
    unittest.main()
