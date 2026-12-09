"""
Astra Audit Remediation — Step 1 Acceptance & Rejection Suite:
  1. Independent-Decision Four-Stage Identity Lifecycle:
       Stage 1: Free Application (submitted, 0 EUR, zero rights granted)
       Stage 2: Independent Istruttoria (under_review, self-review forbidden)
       Stage 3: Independent Decision (approved / rejected, requires istruttoria & complete checklist)
       Stage 4: Separate Rights Enablement (rights_enabled -> activates zav_account_representations)
     Covers: ID document + IPI exact match, legal representation proof, 5 distinct works,
     100% coherent splits involving the company/rep, and cascading revocation on legal rep.
  2. Formalized Commercial 13-Track Threshold on Managed Catalog:
     Tests 12 / 13 / 14 managed tracks on a clean 'free' tenant INCLUDING partial 1-track packages
     and POST /api/recordings ingestion, proving representation premium=1 never bypasses a 'free'
     client's 13-track managed catalog cap until upgraded to 'pro'.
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
import uuid
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from auth import hash_password
from migrate_catalog import migrate_copy
import server
from server import OMARequestHandler


def _five_distinct_valid_works(company_sid: str):
    return [
        {"title": "Notte sul Mare", "iswc": "T1000000001", "splits": {company_sid: 50.0, "S-CO-WRITER": 50.0}},
        {"title": "Vento d'Ottobre", "iswc": "T1000000002", "splits": {company_sid: 40.0, "S-CO-WRITER": 60.0}},
        {"title": "Luci di Milano", "iswc": "T1000000003", "splits": {company_sid: 100.0}},
        {"title": "Piazza Vuota", "iswc": "T1000000004", "splits": {company_sid: 25.0, "S-CO-WRITER": 75.0}},
        {"title": "Alba Elettrica", "iswc": "T1000000005", "splits": {company_sid: 60.0, "S-CO-WRITER": 40.0}},
    ]


class AuditStep1IdentityAndPlan13Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "audit_step1_v11.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {
            "reviewer@oma.internal": "RevStep1_!2026",
            "applicant.ind@oma.internal": "AppInd1_!2026",
            "applicant.rej@oma.internal": "AppRej1_!2026",
            "applicant.co@oma.internal": "AppCo1_!2026",
            "free.owner@oma.internal": "FreeOwn1_!2026",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        conn = sqlite3.connect(cls.db_path)
        conn.row_factory = sqlite3.Row
        with conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] >= 11

            for uid in cls.passwords:
                conn.execute(
                    "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:step1', ?, 0)",
                    (uid, f"sub|{uid}"),
                )
            # Independent reviewer is catalog_manager on C-00001 (NOT global admin, proving role separation too)
            conn.execute(
                "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'reviewer@oma.internal', 'catalog_manager')"
            )
            # Subjects for identity workflow in C-00001
            conn.executemany(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES (?, 'C-00001', ?, ?, ?, 1)",
                [
                    ("S-S1-IND", "Giulia Verdi", "00441122334", "Autore,Compositore"),
                    ("S-S1-REJ", "Luca Neri", "00441122335", "Autore"),
                    ("S-S1-CO", "Edizioni Indipendenti Srl", "00441122336", "Editore"),
                    ("S-S1-REV", "Revisore Indipendente", "00441122337", "Operatore"),
                ],
            )

            # Dedicated clean tenant C-FREE-13 for exact 11 / 12 / 13 ("dalle 13 in su") managed catalog tests
            conn.execute(
                "INSERT INTO clients (cliente_id, nome, gsheet_id, stato, version) VALUES ('C-FREE-13', 'Catalogo Free 12', 'GS-FREE-13', 'Attivo', 1)"
            )
            conn.execute(
                "INSERT INTO zav_client_plans (cliente_id, plan_tier, max_tracks) VALUES ('C-FREE-13', 'free', 12)"
            )
            conn.execute(
                "INSERT INTO catalogs (catalogo_id, cliente_id, cliente_fittizio, rapporto_amministrazione, valido_dal, version) VALUES ('CAT-FREE-13', 'C-FREE-13', 'Catalogo Free 12', 'Diretto', '2026-01-01', 1)"
            )
            conn.execute(
                "INSERT INTO client_access (cliente_id, user_id, role) VALUES ('C-FREE-13', 'free.owner@oma.internal', 'catalog_manager')"
            )
            conn.execute(
                "INSERT INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES ('S-FREE-OWN', 'C-FREE-13', 'Free Label Owner', '00881122334', 'Produttore,Editore', 1)"
            )
            # Notice: user representation has premium=1 to PROVE representation premium NEVER bypasses 'free' client's managed catalog limit!
            conn.execute(
                """INSERT INTO zav_account_representations (
                    rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                ) VALUES ('REP-FREE-OWN', 'C-FREE-13', 'free.owner@oma.internal', 'S-FREE-OWN', 'operator', 1, 'active', ?, '2025-01-01', NULL)""",
                ("a" * 64,),
            )
            # 1 work + 11 initial unique recordings + 1 partial 1-track release + 1 release ready to hold 12 tracks
            conn.execute(
                "INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES ('W-F13-01', 'C-FREE-13', 'Opera Free 12', 'T2000000001', 'REP-F13-01', 'SIAE', 'IT', 'Pronta', 1)"
            )
            conn.execute(
                "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-FREE-13', 'W-F13-01', 'S-FREE-OWN', 'E', 'ownership', '', 5000, 5000, 5000)"
            )
            conn.execute(
                "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-FREE-13', 'W-F13-01', 'S-FREE-OWN', 'CA', 'ownership', '', 5000, 5000, 5000)"
            )
            conn.execute(
                "INSERT INTO releases (uscita_id, cliente_id, formato, titolo, upc_ean, etichetta, data_uscita, stato_ddex, version) VALUES ('U-F13-PARTIAL', 'C-FREE-13', 'Singolo', 'Partial Single 1-Track', '8011111000011', 'Free Label', '2026-05-01', 'Pronto', 1)"
            )
            conn.execute(
                "INSERT INTO releases (uscita_id, cliente_id, formato, titolo, upc_ean, etichetta, data_uscita, stato_ddex, version) VALUES ('U-F13-ALBUM', 'C-FREE-13', 'Album', 'Full 12-Track Album', '8011111000028', 'Free Label', '2026-06-01', 'Pronto', 1)"
            )
            for idx in range(1, 12):
                rid = f"R-F13-{idx:02d}"
                isrc = f"ITF1326{idx:05d}"
                conn.execute(
                    """INSERT INTO recordings (
                        registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                        titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                        etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                    ) VALUES (?, 'CAT-FREE-13', 'C-FREE-13', ?, ?, ?, 'Original', 'S-FREE-OWN', 'Free Artist', 180, 'Audio', 'IT', 'Free Label', 2026, '2026 Free Label', 'Pronto', 1, 0, 1)""",
                    (rid, isrc, isrc, f"Track {idx:02d}"),
                )
                conn.execute(
                    "INSERT INTO recording_works (cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato, verificatore) VALUES ('C-FREE-13', ?, 'W-F13-01', 1, 'Incisione', 'Test', 'Verificato', 'OMA')",
                    (rid,),
                )
                conn.execute(
                    "INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-FREE-13', 'U-F13-ALBUM', 1, ?, ?)",
                    (idx, rid),
                )
            # Partial release carries ONLY 1 track (R-F13-01)
            conn.execute(
                "INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-FREE-13', 'U-F13-PARTIAL', 1, 1, 'R-F13-01')"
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

    def _hdr(self, uid, client="C-00001"):
        return {"Authorization": f"Bearer {self._login(uid)}", "X-OMA-Client": client}

    def _req(self, method, path, payload=None, headers=None):
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read().decode()
                return r.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"raw": raw}

    def test_step1_1_individual_four_stage_independent_decision_and_self_approval_block(self):
        hdr_app = self._hdr("applicant.ind@oma.internal")
        hdr_rev = self._hdr("reviewer@oma.internal")

        # Rejection 1: Mismatched IPI against registered subject S-S1-IND (00441122334) -> 422
        st_bad_ipi, err_ipi = self._req("POST", "/api/zav/identity/applications", {
            "cliente_id": "C-00001", "soggetto_id": "S-S1-IND", "subject_type": "individual",
            "full_name": "Giulia Verdi", "ipi_code": "00999888777",
            "document_type": "passport", "document_number": "YA1234567", "document_sha256": "1" * 64,
        }, headers=hdr_app)
        self.assertEqual(st_bad_ipi, 422, err_ipi)

        # Rejection 2: Zero digest / missing document_number -> 422
        st_zero, _ = self._req("POST", "/api/zav/identity/applications", {
            "cliente_id": "C-00001", "soggetto_id": "S-S1-IND", "subject_type": "individual",
            "full_name": "Giulia Verdi", "ipi_code": "00441122334",
            "document_type": "passport", "document_number": "YA1234567", "document_sha256": "0" * 64,
        }, headers=hdr_app)
        self.assertEqual(st_zero, 422)

        # STAGE 1: Submit valid free application (0 EUR) -> status='submitted', ZERO rights!
        st_sub, app = self._req("POST", "/api/zav/identity/applications", {
            "cliente_id": "C-00001", "soggetto_id": "S-S1-IND", "subject_type": "individual",
            "full_name": "Giulia Verdi", "ipi_code": "00441122334",
            "document_type": "passport", "document_number": "YA1234567", "document_sha256": "a" * 64,
            "access_scope": "rightsholder",
        }, headers=hdr_app)
        self.assertEqual(st_sub, 201, app)
        self.assertEqual(app["status"], "submitted")
        self.assertEqual(app["verification_status"], "pending")
        self.assertFalse(app["rights_enabled"])
        self.assertEqual(app["free_tier_cost_eur"], 0.0)
        app_id = app["application_id"]

        # Applicant STILL has ZERO rights while submitted!
        self.assertEqual(self._req("GET", "/api/zav/agreements?client=C-00001", headers=hdr_app)[0], 403)
        self.assertEqual(self._req("GET", "/api/royalties?client=C-00001", headers=hdr_app)[0], 403)

        # Rejection 3: Cannot jump straight from submitted -> approved without istruttoria (409)
        st_jump, err_jump = self._req("POST", "/api/zav/identity/decision", {
            "application_id": app_id, "decision": "approved", "reason": "Try skip review"
        }, headers=hdr_rev)
        self.assertEqual(st_jump, 409, err_jump)

        # Rejection 4: Cannot enable rights before approval (409)
        st_prem_en, _ = self._req("POST", "/api/zav/identity/enable-rights", {"application_id": app_id}, headers=hdr_rev)
        self.assertEqual(st_prem_en, 409)

        # STAGE 2: Independent reviewer runs istruttoria -> under_review (still ZERO rights!)
        st_r, rev_res = self._req("POST", "/api/zav/identity/review", {
            "application_id": app_id,
            "checklist": {"document_checked": True, "ipi_checked": True},
            "notes": "Passport YA1234567 and CISAC IPI 00441122334 verified independently",
        }, headers=hdr_rev)
        self.assertEqual(st_r, 200, rev_res)
        self.assertEqual(rev_res["status"], "under_review")
        self.assertFalse(rev_res["rights_enabled"])
        self.assertEqual(self._req("GET", "/api/zav/agreements?client=C-00001", headers=hdr_app)[0], 403)

        # STAGE 3: Independent decision -> approved (verification_status='verified', STILL ZERO active rights until Stage 4!)
        st_d, dec_res = self._req("POST", "/api/zav/identity/decision", {
            "application_id": app_id, "decision": "approved", "reason": "Identity dossier complete"
        }, headers=hdr_rev)
        self.assertEqual(st_d, 200, dec_res)
        self.assertEqual(dec_res["status"], "approved")
        self.assertEqual(dec_res["verification_status"], "verified")
        self.assertFalse(dec_res["rights_enabled"])
        self.assertEqual(len(dec_res["decision_proof_sha256"]), 64)
        self.assertEqual(self._req("GET", "/api/zav/agreements?client=C-00001", headers=hdr_app)[0], 403)

        # STAGE 4: Separate rights enablement -> rights_enabled -> applicant NOW accesses own scoped endpoints!
        st_e, en_res = self._req("POST", "/api/zav/identity/enable-rights", {
            "application_id": app_id, "access_scope": "rightsholder", "premium": False
        }, headers=hdr_rev)
        self.assertEqual(st_e, 200, en_res)
        self.assertEqual(en_res["status"], "rights_enabled")
        self.assertTrue(en_res["rights_enabled"])
        self.assertEqual(self._req("GET", "/api/zav/agreements?client=C-00001", headers=hdr_app)[0], 200)

        # Rejection 5: Self-review / self-approval strictly forbidden even for an operator applying for themselves!
        st_self_sub, self_app = self._req("POST", "/api/zav/identity/applications", {
            "cliente_id": "C-00001", "soggetto_id": "S-S1-REV", "subject_type": "individual",
            "full_name": "Revisore Indipendente", "ipi_code": "00441122337",
            "document_type": "national_id", "document_number": "CA98765AA", "document_sha256": "b" * 64,
        }, headers=hdr_rev)
        self.assertEqual(st_self_sub, 201)
        st_self_rev, err_self_rev = self._req("POST", "/api/zav/identity/review", {
            "application_id": self_app["application_id"],
            "checklist": {"document_checked": True, "ipi_checked": True},
        }, headers=hdr_rev)
        self.assertEqual(st_self_rev, 403, err_self_rev)
        self.assertIn("self_review_forbidden", err_self_rev.get("error", "").lower())

        # Rejection 6: Formal rejection path (rejected application can NEVER have rights enabled)
        hdr_rej = self._hdr("applicant.rej@oma.internal")
        st_rs, rej_app = self._req("POST", "/api/zav/identity/applications", {
            "cliente_id": "C-00001", "soggetto_id": "S-S1-REJ", "subject_type": "individual",
            "full_name": "Luca Neri", "ipi_code": "00441122335",
            "document_type": "national_id", "document_number": "CA11111BB", "document_sha256": "c" * 64,
        }, headers=hdr_rej)
        self.assertEqual(st_rs, 201)
        self.assertEqual(self._req("POST", "/api/zav/identity/review", {
            "application_id": rej_app["application_id"], "checklist": {"document_checked": False, "ipi_checked": False}, "notes": "Blurry ID"
        }, headers=hdr_rev)[0], 200)
        st_rd, rd = self._req("POST", "/api/zav/identity/decision", {
            "application_id": rej_app["application_id"], "decision": "rejected", "reason": "Document unreadable"
        }, headers=hdr_rev)
        self.assertEqual(st_rd, 200)
        self.assertEqual(rd["status"], "rejected")
        self.assertEqual(self._req("POST", "/api/zav/identity/enable-rights", {"application_id": rej_app["application_id"]}, headers=hdr_rev)[0], 409)
        self.assertEqual(self._req("GET", "/api/zav/agreements?client=C-00001", headers=hdr_rej)[0], 403)

    def test_step1_2_company_legal_rep_five_distinct_works_coherent_splits_and_cascade_revocation(self):
        hdr_co = self._hdr("applicant.co@oma.internal")
        hdr_rev = self._hdr("reviewer@oma.internal")

        base_co = {
            "cliente_id": "C-00001",
            "soggetto_id": "S-S1-CO",
            "subject_type": "company",
            "full_name": "Edizioni Indipendenti Srl",
            "ipi_code": "00441122336",
            "document_type": "tax_id_certificate",
            "document_number": "IT01234567890",
            "document_sha256": "d" * 64,
            "representative_soggetto_id": "S-S1-IND",  # Verified in test_step1_1
            "company_registration_number": "REA-MI-2026999",
            "legal_rep_proof_type": "visura_camerale",
            "legal_rep_proof_sha256": "e" * 64,
            "sample_titles": _five_distinct_valid_works("S-S1-CO"),
        }

        # Rejection 1: Unverified representative (S-S1-REJ was rejected) -> 403
        self.assertEqual(
            self._req("POST", "/api/zav/identity/applications", {**base_co, "representative_soggetto_id": "S-S1-REJ"}, headers=hdr_co)[0],
            403,
        )

        # Rejection 2: 5 DUPLICATE work titles -> 422
        dup_works = [{"title": "Same Song", "splits": {"S-S1-CO": 100.0}} for _ in range(5)]
        st_dup, err_dup = self._req("POST", "/api/zav/identity/applications", {**base_co, "sample_titles": dup_works}, headers=hdr_co)
        self.assertEqual(st_dup, 422, err_dup)
        self.assertIn("duplicate", err_dup.get("error", "").lower())

        # Rejection 3: Incoherent splits (sum = 90% != 100%) -> 422
        bad_split_works = _five_distinct_valid_works("S-S1-CO")
        bad_split_works[2]["splits"] = {"S-S1-CO": 40.0, "S-CO-WRITER": 50.0}
        st_sp, err_sp = self._req("POST", "/api/zav/identity/applications", {**base_co, "sample_titles": bad_split_works}, headers=hdr_co)
        self.assertEqual(st_sp, 422, err_sp)
        self.assertIn("100.00%", err_sp.get("error", ""))

        # Rejection 4: Splits not involving the applying company or legal rep -> 422
        alien_works = _five_distinct_valid_works("S-S1-CO")
        alien_works[0]["splits"] = {"S-STRANGER-1": 50.0, "S-STRANGER-2": 50.0}
        self.assertEqual(
            self._req("POST", "/api/zav/identity/applications", {**base_co, "sample_titles": alien_works}, headers=hdr_co)[0],
            422,
        )

        # Rejection 5: Missing legal representation proof -> 422
        self.assertEqual(
            self._req("POST", "/api/zav/identity/applications", {**base_co, "legal_rep_proof_sha256": ""}, headers=hdr_co)[0],
            422,
        )

        # Valid Company Application -> Stage 1..4 full lifecycle!
        st_c1, co_app = self._req("POST", "/api/zav/identity/applications", base_co, headers=hdr_co)
        self.assertEqual(st_c1, 201, co_app)
        self.assertEqual(co_app["status"], "submitted")
        self.assertEqual(co_app["sample_works_count"], 5)
        co_app_id = co_app["application_id"]

        # Incomplete istruttoria checklist (missing splits_coherent_checked) -> approve MUST fail 422!
        self.assertEqual(self._req("POST", "/api/zav/identity/review", {
            "application_id": co_app_id,
            "checklist": {"document_checked": True, "ipi_checked": True, "legal_rep_checked": True, "five_works_checked": True, "splits_coherent_checked": False},
        }, headers=hdr_rev)[0], 200)
        st_inc, _ = self._req("POST", "/api/zav/identity/decision", {"application_id": co_app_id, "decision": "approved"}, headers=hdr_rev)
        self.assertEqual(st_inc, 422)

        # Fresh valid company application with COMPLETE 5-point istruttoria checklist -> approved -> rights_enabled!
        st_c2, co_app2 = self._req("POST", "/api/zav/identity/applications", base_co, headers=hdr_co)
        self.assertEqual(st_c2, 201)
        co_app2_id = co_app2["application_id"]
        self.assertEqual(self._req("POST", "/api/zav/identity/review", {
            "application_id": co_app2_id,
            "checklist": {
                "document_checked": True, "ipi_checked": True,
                "legal_rep_checked": True, "five_works_checked": True, "splits_coherent_checked": True,
            },
            "notes": "Visura camerale REA-MI-2026999 + 5 distinct works + 100% splits verified",
        }, headers=hdr_rev)[0], 200)
        self.assertEqual(self._req("POST", "/api/zav/identity/decision", {
            "application_id": co_app2_id, "decision": "approved", "reason": "Company verified"
        }, headers=hdr_rev)[0], 200)
        self.assertEqual(self._req("POST", "/api/zav/identity/enable-rights", {
            "application_id": co_app2_id, "access_scope": "rightsholder", "premium": False
        }, headers=hdr_rev)[0], 200)
        self.assertEqual(self._req("GET", "/api/zav/agreements?client=C-00001", headers=hdr_co)[0], 200)

        # CASCADING REVOCATION: Revoking the individual legal rep (S-S1-IND) immediately revokes dependent company S-S1-CO!
        st_crev, crev = self._req("POST", "/api/zav/identity/revoke", {
            "cliente_id": "C-00001", "soggetto_id": "S-S1-IND", "reason": "Legal representative ceased mandate"
        }, headers=hdr_rev)
        self.assertEqual(st_crev, 200, crev)
        self.assertIn("S-S1-CO", crev["cascaded_company_subjects"])
        self.assertEqual(self._req("GET", "/api/zav/agreements?client=C-00001", headers=hdr_co)[0], 403)
        self.assertEqual(self._req("GET", "/api/zav/agreements?client=C-00001", headers=self._hdr("applicant.ind@oma.internal"))[0], 403)

    def test_step1_3_managed_catalog_12_13_14_threshold_including_partial_packages(self):
        hdr_free = self._hdr("free.owner@oma.internal", client="C-FREE-13")

        # ---- 11 MANAGED TRACKS (free plan) ----
        st_p11, p11 = self._req("POST", "/api/zav/catalog/plan-check", {"track_count": 1}, headers=hdr_free)
        self.assertEqual(st_p11, 200, p11)
        self.assertEqual(p11["managed_catalog_tracks"], 11)
        self.assertEqual(p11["max_tracks"], 12)
        self.assertEqual(p11["paid_from_tracks"], 13)
        self.assertTrue(p11["allowed"])

        # Partial 1-track package at 11 managed tracks -> ALLOWED (201)
        st_em11, em11 = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-F13-PARTIAL", "package_type": "light",
            "release_ids": ["U-F13-PARTIAL"], "work_ids": ["W-F13-01"], "territory": "IT",
        }, headers=hdr_free)
        self.assertEqual(st_em11, 201, em11)

        # Add 12th managed track via POST /api/recordings -> ALLOWED (201) (max free = 12)
        rec12_id = str(uuid.uuid4())
        st_r12, r12 = self._req("POST", "/api/recordings", {
            "recording_id": rec12_id, "catalog_id": "CAT-FREE-13", "artist_id": "S-FREE-OWN",
            "title": "Track 12 Free Ceiling", "isrc": "ITF132600012", "duration": 185, "work_ids": ["W-F13-01"],
        }, headers=hdr_free)
        self.assertEqual(st_r12, 201, r12)

        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                "INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-FREE-13', 'U-F13-ALBUM', 1, 12, ?)",
                (rec12_id,),
            )
            conn.commit()

        # ---- 12 MANAGED TRACKS (exact free ceiling; paid starts at 13) ----
        st_p12, p12 = self._req("POST", "/api/zav/catalog/plan-check", {"track_count": 1}, headers=hdr_free)
        self.assertEqual(st_p12, 200, p12)
        self.assertEqual(p12["managed_catalog_tracks"], 12)
        self.assertTrue(p12["allowed"])

        # Partial 1-track package (rev 2) AND full 12-track album emit -> BOTH ALLOWED (201)
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-F13-PARTIAL", "package_type": "delta",
            "release_ids": ["U-F13-PARTIAL"], "work_ids": ["W-F13-01"], "territory": "IT",
        }, headers=hdr_free)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-F13-FULL12", "package_type": "light",
            "release_ids": ["U-F13-ALBUM"], "work_ids": ["W-F13-01"], "territory": "IT",
        }, headers=hdr_free)[0], 201)

        # ---- 13th TRACK ("dalle 13 in su") BLOCKED AT INGESTION ON FREE PLAN ----
        rec13_id = str(uuid.uuid4())
        st_r13, err_r13 = self._req("POST", "/api/recordings", {
            "recording_id": rec13_id, "catalog_id": "CAT-FREE-13", "artist_id": "S-FREE-OWN",
            "title": "Track 13 Requires Pro Plan", "isrc": "ITF132600013", "duration": 190, "work_ids": ["W-F13-01"],
        }, headers=hdr_free)
        self.assertEqual(st_r13, 403, err_r13)
        self.assertEqual(err_r13["code"], "PLAN_TRACK_LIMIT_EXCEEDED")
        self.assertEqual(err_r13["managed_catalog_tracks"], 12)
        self.assertEqual(err_r13["projected_catalog_tracks"], 13)

        # ---- 13 MANAGED TRACKS IN CATALOG: EVEN A 1-TRACK PARTIAL PACKAGE MUST BE BLOCKED ON FREE! ----
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """INSERT INTO recordings (
                    registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                    titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                    etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                ) VALUES ('R-F13-13', 'CAT-FREE-13', 'C-FREE-13', 'ITF132600013', 'ITF132600013',
                          'Track 13 Imported', 'Original', 'S-FREE-OWN', 'Free Artist', 190, 'Audio', 'IT',
                          'Free Label', 2026, '2026 Free Label', 'Pronto', 1, 0, 1)"""
            )
            conn.commit()

        # plan-check with track_count=1 STILL fails (403) because managed_catalog_tracks == 13!
        st_p13, p13 = self._req("POST", "/api/zav/catalog/plan-check", {"track_count": 1}, headers=hdr_free)
        self.assertEqual(st_p13, 403, p13)
        self.assertEqual(p13["code"], "PLAN_TRACK_LIMIT_EXCEEDED")
        self.assertEqual(p13["managed_catalog_tracks"], 13)

        # Partial 1-track package emit (U-F13-PARTIAL has ONLY 1 track!) MUST FAIL 403 on free!
        st_em13_part, em13_part = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-F13-PARTIAL", "package_type": "delta",
            "release_ids": ["U-F13-PARTIAL"], "work_ids": ["W-F13-01"], "territory": "IT",
        }, headers=hdr_free)
        self.assertEqual(st_em13_part, 403, em13_part)
        self.assertEqual(em13_part["code"], "PLAN_TRACK_LIMIT_EXCEEDED")
        self.assertEqual(em13_part["managed_catalog_tracks"], 13)
        self.assertEqual(em13_part["package_track_count"], 1)

        # ---- UPGRADE TO PRO: PARTIAL EMIT + NEW TRACK INGESTION BOTH SUCCEED ----
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE zav_client_plans SET plan_tier='pro' WHERE cliente_id='C-FREE-13'")
            conn.commit()

        st_em13_pro, em13_pro = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-F13-PARTIAL", "package_type": "delta",
            "release_ids": ["U-F13-PARTIAL"], "work_ids": ["W-F13-01"], "territory": "IT",
        }, headers=hdr_free)
        self.assertEqual(st_em13_pro, 201, em13_pro)

        st_r14_pro, _ = self._req("POST", "/api/recordings", {
            "recording_id": str(uuid.uuid4()), "catalog_id": "CAT-FREE-13", "artist_id": "S-FREE-OWN",
            "title": "Track 14 Pro Plan", "isrc": "ITF132600014", "duration": 200, "work_ids": ["W-F13-01"],
        }, headers=hdr_free)
        self.assertEqual(st_r14_pro, 201)


if __name__ == "__main__":
    unittest.main()
