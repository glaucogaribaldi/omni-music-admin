"""
Astra Second Audit Remediation — Block 3 Acceptance & Rejection Suite:
  1. Strict Destination Identity Binding in `external_verified`:
     - Request-level DPID/IPI/legal_name overrides CANNOT supersede configured identities in
       `zav_partner_identities` (HTTP 422 IDENTITY_OVERRIDE_FORBIDDEN).
     - Emitted manifest + ERN 4.3.2 XML + CWR v2.2 messages bind strictly to configured values.
  2. External Delivery Boundary Profile Requirement:
     - Unknown recipient without explicit delivery_profile defaults to `staging_internal` (201).
     - Attempting to import/deliver a `staging_internal` package across an external partner
       boundary into recipient tenant C-00007 is REJECTED (HTTP 403 EXTERNAL_VERIFIED_PROFILE_REQUIRED).
     - Importing an `external_verified` package into C-00007 SUCCEEDS (200) with distinct
       XSD=PASS, CWR=PASS, partner_acceptance=pending.
  3. Commercial Threshold Aligned to "dalle 13 in su" (Schema v13, default free ceiling = 12):
     - Default free tenant (no explicit plan row) allows 11 & 12 managed catalog tracks (200/201),
       blocks the 13th track at POST /api/recordings (403 PLAN_TRACK_LIMIT_EXCEEDED), and blocks
       even a 1-track partial package emit when catalog reaches 13 tracks (403), unlocking on Pro.
"""
import io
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
from zipfile import ZipFile

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from auth import hash_password
from migrate_catalog import migrate_copy
import server
from server import OMARequestHandler


def _make_cover() -> bytes:
    img = Image.new("RGB", (600, 600), (80, 120, 200))
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=90)
    return out.getvalue()


class AuditR2Step3DestinationIdentityAndPlan13Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "audit_r2_step3_v13.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {
            "sender.r2s3@oma.internal": "SenderR2S3_!2026",
            "partner.r2s3@oma.internal": "PartnerR2S3_!2026",
            "free12.r2s3@oma.internal": "Free12R2S3_!2026",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        conn = sqlite3.connect(cls.db_path)
        conn.row_factory = sqlite3.Row
        with conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] >= 13
            for uid in cls.passwords:
                conn.execute(
                    "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:r2s3', ?, 0)",
                    (uid, f"sub|{uid}"),
                )
            conn.execute("INSERT OR IGNORE INTO clients (cliente_id, nome, gsheet_id, stato, version) VALUES ('C-00007', 'Dischi Sotterranei Srl', 'GS-C7', 'Attivo', 1)")
            conn.execute("INSERT OR REPLACE INTO zav_client_plans (cliente_id, plan_tier, max_tracks) VALUES ('C-00007', 'pro', 12)")
            conn.execute("INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'sender.r2s3@oma.internal', 'catalog_manager')")
            conn.execute("INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00007', 'partner.r2s3@oma.internal', 'catalog_manager')")
            conn.execute(
                """INSERT OR REPLACE INTO zav_tenant_identities (
                    binding_id, cliente_id, organization_code, legal_name, dpid, ipi_name_number, active, attested_by_user_id
                ) VALUES ('TBND-R2S3-DS', 'C-00007', 'DISCHI-SOTTERRANEI', 'Dischi Sotterranei Srl', 'PADPIDA2026050202B', '00987654321', 1, 'sender.r2s3@oma.internal')"""
            )

            conn.execute("INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES ('S-R2S3-SND', 'C-00001', 'PianoDivino Srl', '00456789012', 'Editore,Produttore', 1)")
            conn.execute(
                """INSERT INTO zav_account_representations (
                    rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                ) VALUES ('REP-R2S3-SND', 'C-00001', 'sender.r2s3@oma.internal', 'S-R2S3-SND', 'operator', 1, 'active', ?, '2025-01-01', NULL)""",
                ("1" * 64,),
            )
            conn.execute("INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES ('W-R2S3-01', 'C-00001', 'Bound Identity Work', 'T7000000001', 'SIAE-R2S3-01', 'SIAE', 'IT', 'Pronta', 1)")
            conn.execute("INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-R2S3-01', 'S-R2S3-SND', 'E', 'ownership', '', 5000, 5000, 5000)")
            conn.execute("INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-R2S3-01', 'S-R2S3-SND', 'CA', 'ownership', '', 5000, 5000, 5000)")
            conn.execute(
                """INSERT INTO recordings (
                    registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                    titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                    etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                ) VALUES ('R-R2S3-01', 'CAT-00001', 'C-00001', 'ITR302600001', 'ITR302600001',
                          'Bound Identity Track', 'Original', 'S-R2S3-SND', 'Bound Artist', 180, 'Audio', 'IT',
                          'PianoDivino Records', 2026, '2026 PianoDivino', 'Pronto', 1, 0, 1)"""
            )
            conn.execute("INSERT INTO recording_works (cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato, verificatore) VALUES ('C-00001', 'R-R2S3-01', 'W-R2S3-01', 1, 'Incisione', 'Test', 'Verificato', 'OMA')")
            conn.execute("INSERT INTO releases (uscita_id, cliente_id, formato, titolo, upc_ean, etichetta, data_uscita, stato_ddex, version) VALUES ('U-R2S3-01', 'C-00001', 'Singolo', 'Bound Identity Single', '8070000000011', 'PianoDivino Records', '2026-06-01', 'Pronto', 1)")
            conn.execute("INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-00001', 'U-R2S3-01', 1, 1, 'R-R2S3-01')")

            # Clean default-free tenant (ZERO explicit row in zav_client_plans -> tests default max_tracks=12 / paid from 13!)
            conn.execute("INSERT INTO clients (cliente_id, nome, gsheet_id, stato, version) VALUES ('C-FREE-DEF', 'Default Free Tenant', 'GS-FDEF', 'Attivo', 1)")
            conn.execute("INSERT INTO catalogs (catalogo_id, cliente_id, cliente_fittizio, rapporto_amministrazione, valido_dal, version) VALUES ('CAT-FDEF', 'C-FREE-DEF', 'Default Free Cat', 'Diretto', '2026-01-01', 1)")
            conn.execute("INSERT INTO client_access (cliente_id, user_id, role) VALUES ('C-FREE-DEF', 'free12.r2s3@oma.internal', 'catalog_manager')")
            conn.execute("INSERT INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES ('S-FDEF-OWN', 'C-FREE-DEF', 'Default Free Owner', '00887766554', 'Produttore,Editore', 1)")
            conn.execute(
                """INSERT INTO zav_account_representations (
                    rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                ) VALUES ('REP-FDEF-OWN', 'C-FREE-DEF', 'free12.r2s3@oma.internal', 'S-FDEF-OWN', 'operator', 1, 'active', ?, '2025-01-01', NULL)""",
                ("2" * 64,),
            )
            conn.execute("INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES ('W-FDEF-01', 'C-FREE-DEF', 'Free Default Work', 'T7100000001', 'REP-FDEF-01', 'SIAE', 'IT', 'Pronta', 1)")
            conn.execute("INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-FREE-DEF', 'W-FDEF-01', 'S-FDEF-OWN', 'E', 'ownership', '', 5000, 5000, 5000)")
            conn.execute("INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-FREE-DEF', 'W-FDEF-01', 'S-FDEF-OWN', 'CA', 'ownership', '', 5000, 5000, 5000)")
            conn.execute("INSERT INTO releases (uscita_id, cliente_id, formato, titolo, upc_ean, etichetta, data_uscita, stato_ddex, version) VALUES ('U-FDEF-1TRK', 'C-FREE-DEF', 'Singolo', 'Single 1-Track', '8071000000011', 'Free Label', '2026-06-01', 'Pronto', 1)")
            for idx in range(1, 12):
                rid = f"R-FDEF-{idx:02d}"
                isrc = f"ITFD026{idx:05d}"
                conn.execute(
                    """INSERT INTO recordings (
                        registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                        titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                        etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                    ) VALUES (?, 'CAT-FDEF', 'C-FREE-DEF', ?, ?, ?, 'Original', 'S-FDEF-OWN', 'Free Artist', 180, 'Audio', 'IT', 'Free Label', 2026, '2026 Free', 'Pronto', 1, 0, 1)""",
                    (rid, isrc, isrc, f"Default Track {idx:02d}"),
                )
                conn.execute("INSERT INTO recording_works (cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato, verificatore) VALUES ('C-FREE-DEF', ?, 'W-FDEF-01', 1, 'Incisione', 'Test', 'Verificato', 'OMA')", (rid,))
            conn.execute("INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-FREE-DEF', 'U-FDEF-1TRK', 1, 1, 'R-FDEF-01')")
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

    def _hdr(self, uid, client):
        data = json.dumps({"user_id": uid, "password": self.passwords[uid]}).encode()
        req = urllib.request.Request(f"{self.base_url}/api/auth/login", data=data, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            tok = json.loads(r.read().decode())["token"]
        return {"Authorization": f"Bearer {tok}", "X-OMA-Client": client}

    def _req(self, method, path, payload=None, headers=None, raw_bytes=None, content_type="application/json"):
        url = f"{self.base_url}{path}"
        data = raw_bytes if raw_bytes is not None else (json.dumps(payload).encode("utf-8") if payload is not None else None)
        req = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", content_type)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                raw = r.read().decode()
                return r.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"raw": raw}

    def test_r2_step3_1_destination_identity_override_rejected_and_delivery_boundary_requires_external_verified(self):
        hdr_snd = self._hdr("sender.r2s3@oma.internal", "C-00001")
        hdr_ds = self._hdr("partner.r2s3@oma.internal", "C-00007")

        # Configure real sender + SIAE + DISCHI-SOTTERRANEI partner + authorized cover art
        for body in (
            {"action": "configure_identity", "role": "sender", "code": "PIANODIVINO", "legal_name": "PianoDivino Srl", "dpid": "PADPIDA2026050101A", "ipi_name_number": "00456789012"},
            {"action": "configure_identity", "role": "society", "code": "SIAE", "legal_name": "SIAE", "cisac_society_code": "044"},
            {"action": "configure_identity", "role": "partner", "code": "DISCHI-SOTTERRANEI", "legal_name": "Dischi Sotterranei Srl", "dpid": "PADPIDA2026050202B", "ipi_name_number": "00987654321"},
        ):
            self.assertEqual(self._req("POST", "/api/zav/destinations", body, headers=hdr_snd)[0], 201)

        _, cov = self._req(
            "POST", "/api/media?entity=release&owner=U-R2S3-01&kind=artwork&name=bound_cov.jpg",
            raw_bytes=_make_cover(), content_type="image/jpeg", headers=hdr_snd,
        )
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "authorize_artwork", "entity_type": "release", "entity_id": "U-R2S3-01",
            "file_id": cov["file_id"], "rights_holder_id": "S-R2S3-SND", "territories": "WORLDWIDE", "evidence_sha256": "c" * 64,
        }, headers=hdr_snd)[0], 201)

        # ---- REJECTIONS: DPID / IPI / Name overrides MUST NOT supersede configured identities in external_verified! ----
        for bad_override in (
            {"sender_dpid": "PADPIDA2026999999Z"},
            {"recipient_dpid": "PADPIDA2026888888Y"},
            {"sender_ipi": "00999888777"},
            {"sender_name": "Forged Sender Srl"},
        ):
            payload = {
                "package_id": f"ZAV-R2S3-OVR-{uuid.uuid4().hex[:6]}", "package_type": "light",
                "release_ids": ["U-R2S3-01"], "work_ids": ["W-R2S3-01"],
                "recipient": "DISCHI-SOTTERRANEI", "recipient_society": "SIAE",
                **bad_override,
            }
            st, err = self._req("POST", "/api/zav/packages/emit", payload, headers=hdr_snd)
            self.assertEqual(st, 422, (bad_override, err))
            self.assertIn("identity_override_forbidden", err.get("error", "").lower())

        # ---- UNKNOWN RECIPIENT DEFAULTS TO staging_internal, BUT IS REJECTED AT EXTERNAL DELIVERY BOUNDARY! ----
        st_stg, stg = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-R2S3-STAGING", "package_type": "light",
            "release_ids": ["U-R2S3-01"], "work_ids": ["W-R2S3-01"],
            "recipient": "UNKNOWN-INTERNAL-RECIPIENT",
        }, headers=hdr_snd)
        self.assertEqual(st_stg, 201, stg)
        self.assertEqual(stg["delivery_profile"], "staging_internal")

        # Attempting to deliver/import that staging_internal package to external tenant C-00007 -> 403 BLOCKED!
        st_blk, err_blk = self._req("POST", "/api/zav/packages/import", {
            "package_id": "ZAV-R2S3-STAGING", "revision": 1,
            "recipient": "DISCHI-SOTTERRANEI", "expected_source_client": "C-00001",
        }, headers=hdr_ds)
        self.assertEqual(st_blk, 403, err_blk)
        self.assertIn("external_verified_profile_required", err_blk.get("error", "").lower())

        # ---- CLEAN external_verified EMIT BINDS TO CONFIGURED IDENTITIES & PASSES EXTERNAL DELIVERY BOUNDARY ----
        st_ext, ext = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-R2S3-VERIFIED", "package_type": "light",
            "release_ids": ["U-R2S3-01"], "work_ids": ["W-R2S3-01"],
            "recipient": "DISCHI-SOTTERRANEI", "recipient_society": "SIAE",
        }, headers=hdr_snd)
        self.assertEqual(st_ext, 201, ext)
        self.assertEqual(ext["delivery_profile"], "external_verified")

        with closing(sqlite3.connect(self.db_path)) as conn:
            art_path = Path(conn.execute(
                "SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-R2S3-VERIFIED' AND revision=1"
            ).fetchone()[0])
        with ZipFile(art_path, "r") as zf:
            man = json.loads(zf.read("manifest.json"))
        self.assertEqual(man["delivery_profile"], "external_verified")
        self.assertEqual(man["identities"]["sender_dpid"], "PADPIDA2026050101A")
        self.assertEqual(man["identities"]["recipient_dpid"], "PADPIDA2026050202B")
        self.assertEqual(man["identities"]["sender_ipi"], "00456789012")

        # Import across external delivery boundary into C-00007 -> 200 ALLOWED!
        st_imp, imp = self._req("POST", "/api/zav/packages/import", {
            "package_id": "ZAV-R2S3-VERIFIED", "revision": 1,
            "recipient": "DISCHI-SOTTERRANEI", "expected_source_client": "C-00001",
        }, headers=hdr_ds)
        self.assertEqual(st_imp, 200, imp)
        self.assertEqual(imp["delivery_profile"], "external_verified")
        self.assertEqual(imp["outcomes"]["xsd"]["status"], "PASS")
        self.assertEqual(imp["outcomes"]["cwr"]["status"], "PASS")
        self.assertEqual(imp["outcomes"]["partner_acceptance"]["status"], "pending")

    def test_r2_step3_2_default_free_plan_blocks_from_13th_track_upward(self):
        hdr_f = self._hdr("free12.r2s3@oma.internal", "C-FREE-DEF")

        # 11 tracks -> default free plan (max_tracks=12, paid_from_tracks=13) -> ALLOWED
        st11, p11 = self._req("POST", "/api/zav/catalog/plan-check", {"track_count": 1}, headers=hdr_f)
        self.assertEqual(st11, 200, p11)
        self.assertEqual(p11["managed_catalog_tracks"], 11)
        self.assertEqual(p11["max_tracks"], 12)
        self.assertEqual(p11["paid_from_tracks"], 13)

        # Adding 12th track -> ALLOWED (201)
        st12, _ = self._req("POST", "/api/recordings", {
            "recording_id": str(uuid.uuid4()), "catalog_id": "CAT-FDEF", "artist_id": "S-FDEF-OWN",
            "title": "Track 12 Free Max", "isrc": "ITFD02600012", "duration": 180, "work_ids": ["W-FDEF-01"],
        }, headers=hdr_f)
        self.assertEqual(st12, 201)

        # 12 tracks -> emit partial package ALLOWED (201)
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-FDEF-12", "package_type": "light",
            "release_ids": ["U-FDEF-1TRK"], "work_ids": ["W-FDEF-01"], "territory": "IT",
        }, headers=hdr_f)[0], 201)

        # Adding 13th track ("dalle 13 in su") -> BLOCKED 403 PLAN_TRACK_LIMIT_EXCEEDED!
        st13, err13 = self._req("POST", "/api/recordings", {
            "recording_id": str(uuid.uuid4()), "catalog_id": "CAT-FDEF", "artist_id": "S-FDEF-OWN",
            "title": "Track 13 Paid Required", "isrc": "ITFD02600013", "duration": 180, "work_ids": ["W-FDEF-01"],
        }, headers=hdr_f)
        self.assertEqual(st13, 403, err13)
        self.assertEqual(err13["code"], "PLAN_TRACK_LIMIT_EXCEEDED")
        self.assertEqual(err13["managed_catalog_tracks"], 12)
        self.assertEqual(err13["projected_catalog_tracks"], 13)
        self.assertEqual(err13["paid_from_tracks"], 13)

        # With 13 tracks present in catalog -> even 1-track partial package emit BLOCKED 403!
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """INSERT INTO recordings (
                    registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                    titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                    etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                ) VALUES ('R-FDEF-13', 'CAT-FDEF', 'C-FREE-DEF', 'ITFD02600013', 'ITFD02600013',
                          'Track 13 Direct', 'Original', 'S-FDEF-OWN', 'Free Artist', 180, 'Audio', 'IT', 'Free Label', 2026, '2026 Free', 'Pronto', 1, 0, 1)"""
            )
            conn.commit()
        st_em13, em13 = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-FDEF-12", "package_type": "delta",
            "release_ids": ["U-FDEF-1TRK"], "work_ids": ["W-FDEF-01"], "territory": "IT",
        }, headers=hdr_f)
        self.assertEqual(st_em13, 403, em13)
        self.assertEqual(em13["code"], "PLAN_TRACK_LIMIT_EXCEEDED")

        # Upgrade to Pro -> 13-track catalog emit & 14th track ingestion both SUCCEED (201)!
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("INSERT OR REPLACE INTO zav_client_plans (cliente_id, plan_tier, max_tracks) VALUES ('C-FREE-DEF', 'pro', 12)")
            conn.commit()
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-FDEF-12", "package_type": "delta",
            "release_ids": ["U-FDEF-1TRK"], "work_ids": ["W-FDEF-01"], "territory": "IT",
        }, headers=hdr_f)[0], 201)
        self.assertEqual(self._req("POST", "/api/recordings", {
            "recording_id": str(uuid.uuid4()), "catalog_id": "CAT-FDEF", "artist_id": "S-FDEF-OWN",
            "title": "Track 14 Pro", "isrc": "ITFD02600014", "duration": 180, "work_ids": ["W-FDEF-01"],
        }, headers=hdr_f)[0], 201)


if __name__ == "__main__":
    unittest.main()
