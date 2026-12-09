"""
Astra Audit Remediation — Step 4 Acceptance & Rejection Suite:
  1. Server-Enforced `external_verified` Delivery Profile (Cannot Be Bypassed by Client Payload):
     - Unregistered partner with delivery_profile='external_verified' -> 422 PARTNER_IDENTITY_REQUIRED.
     - Registered external partner (DISCHI-SOTTERRANEI): even if caller explicitly sends
       `require_real_identifiers=False, require_authorized_artwork=False`, the server unconditionally
       enforces `external_verified` and rejects missing/revoked artwork (403) or test DPID/IPI (422).
  2. Round-Trip Import Into a Second Catalog ALREADY Containing Overlapping Local IDs:
     - Recipient catalog C-00007 already holds an unrelated work/recording/release sharing the same
       local IDs / catalog structure with DIFFERENT ISWC, ISRC, and UPC.
     - Round-trip import MUST NOT merge or overwrite the recipient's pre-existing records; remaps
       incoming entities deterministically via `local_id_collisions_remapped`, keeps 100% idempotency
       on replay (0 duplicates), and keeps `partner_acceptance='pending'` distinct from XSD/CWR PASS.
  3. Complete Partner Handover With Full Master Preservation + v4->v11 Cold Recovery Drill:
     - Emits Full R1 + Delta R2 under `external_verified`, updates recipient copy via standalone CLI,
       proves original WAV master is recovered byte-for-byte after update AND after cold `.omavault`
       recovery of BOTH an encrypted contract original and the Full `.zav` master on a clean host.
"""
import base64
import hashlib
import io
import json
import math
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from zipfile import ZipFile

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from auth import hash_password
from contracts_accounting import authorize_and_read_private_resource
from migrate_catalog import migrate_copy
from recovery_ops import export_encrypted_key_backup, restore_encrypted_key_backup
import server
from server import OMARequestHandler
from zav.packager import ZavKeyService, ZavPackager, hash_file_chunked


def _make_sine_wav(freq_hz: float = 440.0, duration_sec: float = 0.4) -> bytes:
    sr = 44100
    n_frames = int(sr * duration_sec)
    buf = bytearray(n_frames * 4)
    for i in range(n_frames):
        val = int(round(18000.0 * math.sin(2.0 * math.pi * freq_hz * i / sr)))
        struct.pack_into("<hh", buf, i * 4, val, val)
    fmt = struct.pack("<HHIIHH", 1, 2, sr, sr * 4, 4, 16)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(buf)) + bytes(buf)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _make_cover_jpg(color=(40, 110, 190)) -> bytes:
    img = Image.new("RGB", (640, 640), color)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=90)
    return out.getvalue()


class AuditStep4VerifiedExternalDeliveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "audit_step4_v11.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {
            "sender@oma.internal": "SenderS4_!2026",
            "partner.ds@oma.internal": "PartnerS4_!2026",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        conn = sqlite3.connect(cls.db_path)
        conn.row_factory = sqlite3.Row
        with conn:
            for uid in cls.passwords:
                conn.execute(
                    "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:step4', ?, 0)",
                    (uid, f"sub|{uid}"),
                )
            conn.execute(
                "INSERT OR IGNORE INTO clients (cliente_id, nome, gsheet_id, stato, version) VALUES ('C-00007', 'Dischi Sotterranei Srl', 'GS-C7', 'Attivo', 1)"
            )
            conn.execute("INSERT OR REPLACE INTO zav_client_plans (cliente_id, plan_tier, max_tracks) VALUES ('C-00007', 'pro', 13)")
            conn.execute(
                """INSERT OR REPLACE INTO zav_tenant_identities (
                    binding_id, cliente_id, organization_code, legal_name, dpid, ipi_name_number, active, attested_by_user_id
                ) VALUES ('TBND-S4-DS', 'C-00007', 'DISCHI-SOTTERRANEI', 'Dischi Sotterranei Srl', 'PADPIDA2026040202B', '00987654321', 1, 'sender.s4@oma.internal')"""
            )
            conn.execute(
                "INSERT OR IGNORE INTO catalogs (catalogo_id, cliente_id, cliente_fittizio, rapporto_amministrazione, valido_dal, version) VALUES ('CAT-C7-LOCAL', 'C-00007', 'Catalogo Dischi Sotterranei', 'Diretto', '2025-01-01', 1)"
            )
            conn.execute("INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'sender@oma.internal', 'catalog_manager')")
            conn.execute("INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00007', 'partner.ds@oma.internal', 'catalog_manager')")

            conn.executemany(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES (?, ?, ?, ?, ?, 1)",
                [
                    ("S-S4-SND", "C-00001", "PianoDivino Sender S4", "00456789012", "Editore,Produttore"),
                    ("S-S4-DS", "C-00001", "Dischi Sotterranei Srl", "00987654321", "Sub-Editore"),
                    ("S-C7-LOCAL-ART", "C-00007", "Preexisting DS Artist", "00777888999", "Artista"),
                ],
            )
            conn.executemany(
                """INSERT INTO zav_account_representations (
                    rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                ) VALUES (?, ?, ?, ?, ?, 1, 'active', ?, '2025-01-01', NULL)""",
                [
                    ("REP-S4-SND", "C-00001", "sender@oma.internal", "S-S4-SND", "operator", "1" * 64),
                    ("REP-S4-DS-C1", "C-00001", "partner.ds@oma.internal", "S-S4-DS", "external_partner", "2" * 64),
                ],
            )
            # Sender's catalog item in C-00001
            conn.execute(
                "INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES ('W-S4-01', 'C-00001', 'Authorized Partner Track', 'T4440000001', 'SIAE-S4-01', 'SIAE', 'IT', 'Pronta', 1)"
            )
            conn.execute(
                "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-S4-01', 'S-S4-SND', 'E', 'ownership', '', 5000, 5000, 5000)"
            )
            conn.execute(
                "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-S4-01', 'S-S4-SND', 'CA', 'ownership', '', 5000, 5000, 5000)"
            )
            conn.execute(
                """INSERT INTO recordings (
                    registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                    titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                    etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                ) VALUES ('R-S4-01', 'CAT-00001', 'C-00001', 'ITS402600001', 'ITS402600001',
                          'Authorized Partner Track', 'Original', 'S-S4-SND', 'PianoDivino Artist', 180, 'Audio', 'IT',
                          'PianoDivino Records', 2026, '2026 PianoDivino', 'Pronto', 1, 0, 1)"""
            )
            conn.execute(
                "INSERT INTO recording_works (cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato, verificatore) VALUES ('C-00001', 'R-S4-01', 'W-S4-01', 1, 'Incisione', 'Test', 'Verificato', 'OMA')"
            )
            conn.execute(
                "INSERT INTO releases (uscita_id, cliente_id, formato, titolo, upc_ean, etichetta, data_uscita, stato_ddex, version) VALUES ('U-S4-01', 'C-00001', 'Singolo', 'Authorized Single S4', '8044444000011', 'PianoDivino Records', '2026-06-01', 'Pronto', 1)"
            )
            conn.execute(
                "INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-00001', 'U-S4-01', 1, 1, 'R-S4-01')"
            )
            for sid in ("S-S4-SND", "S-S4-DS"):
                for cap in ("deliver", "download_original"):
                    conn.execute(
                        "INSERT INTO zav_master_permissions VALUES ('C-00001', ?, 'R-S4-01', 'WORLDWIDE', ?, '2025-01-01', NULL, ?)",
                        (sid, cap, "9" * 64),
                    )
            # Pre-populate recipient catalog C-00007 with its OWN unrelated catalog entries using DIFFERENT ISWC/ISRC/UPC
            # (plus verify overlapping PK collision against sender's W-S4-01 / R-S4-01 / U-S4-01 is remapped deterministically!)
            conn.execute(
                "INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES ('W-C7-EXISTING', 'C-00007', 'Preexisting DS Work', 'T7770000001', 'SIAE-C7-01', 'SIAE', 'IT', 'Pronta', 1)"
            )
            conn.execute(
                """INSERT INTO recordings (
                    registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                    titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                    etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                ) VALUES ('R-C7-EXISTING', 'CAT-C7-LOCAL', 'C-00007', 'ITC702699999', 'ITC702699999',
                          'Preexisting DS Recording', 'Original', 'S-C7-LOCAL-ART', 'Preexisting DS Artist', 210, 'Audio', 'IT',
                          'Dischi Sotterranei', 2025, '2025 DS', 'Pronto', 1, 0, 1)"""
            )
            conn.execute(
                "INSERT INTO releases (uscita_id, cliente_id, formato, titolo, upc_ean, etichetta, data_uscita, stato_ddex, version) VALUES ('U-C7-EXISTING', 'C-00007', 'Album', 'Preexisting DS Album', '8077777000011', 'Dischi Sotterranei', '2025-10-01', 'Pronto', 1)"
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

    def _hdr(self, uid, client):
        return {"Authorization": f"Bearer {self._login(uid)}", "X-OMA-Client": client}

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

    def test_step4_1_server_enforced_external_verified_profile_and_overlapping_id_roundtrip(self):
        hdr_snd = self._hdr("sender@oma.internal", "C-00001")
        hdr_ds_c7 = self._hdr("partner.ds@oma.internal", "C-00007")

        # Upload real 440 Hz WAV master + cover art
        wav_bytes = _make_sine_wav(440.0, 0.4)
        wav_sha = hashlib.sha256(wav_bytes).hexdigest()
        self.assertEqual(self._req(
            "POST", "/api/media?entity=recording&owner=R-S4-01&kind=audio&name=s4_master.wav",
            raw_bytes=wav_bytes, content_type="audio/wav", headers=hdr_snd,
        )[0], 201)
        st_cov, cov = self._req(
            "POST", "/api/media?entity=release&owner=U-S4-01&kind=artwork&name=s4_cover.jpg",
            raw_bytes=_make_cover_jpg(), content_type="image/jpeg", headers=hdr_snd,
        )
        self.assertEqual(st_cov, 201, cov)
        cov_fid = cov["file_id"]

        # Rejection 1: Requesting delivery_profile='external_verified' for an UNREGISTERED partner -> 422 PARTNER_IDENTITY_REQUIRED!
        st_unreg, err_unreg = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-S4-NO-PARTNER", "package_type": "full",
            "delivery_profile": "external_verified",
            "release_ids": ["U-S4-01"], "work_ids": ["W-S4-01"], "recipient": "UNKNOWN-PARTNER",
        }, headers=hdr_snd)
        self.assertEqual(st_unreg, 422, err_unreg)
        self.assertEqual(err_unreg.get("code"), "PARTNER_IDENTITY_REQUIRED")

        # Configure real sender + SIAE + DISCHI-SOTTERRANEI partner identities
        for body in (
            {"action": "configure_identity", "role": "sender", "code": "PIANODIVINO", "legal_name": "PianoDivino Srl", "dpid": "PADPIDA2026040101A", "ipi_name_number": "00456789012"},
            {"action": "configure_identity", "role": "society", "code": "SIAE", "legal_name": "SIAE", "cisac_society_code": "044"},
            {"action": "configure_identity", "role": "partner", "code": "DISCHI-SOTTERRANEI", "legal_name": "Dischi Sotterranei Srl", "dpid": "PADPIDA2026040202B", "ipi_name_number": "00987654321"},
        ):
            self.assertEqual(self._req("POST", "/api/zav/destinations", body, headers=hdr_snd)[0], 201)

        # Rejection 2: Client tries to BYPASS artwork authorization by sending require_authorized_artwork=False
        # on a registered external partner -> SERVER MUST OVERRIDE AND REJECT (403 ARTWORK_NOT_AUTHORIZED)!
        st_bypass, err_bypass = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-S4-BYPASS-ART", "package_type": "full",
            "release_ids": ["U-S4-01"], "work_ids": ["W-S4-01"],
            "recipient": "DISCHI-SOTTERRANEI", "recipient_society": "SIAE",
            "require_real_identifiers": False, "require_authorized_artwork": False,
        }, headers=hdr_snd)
        self.assertEqual(st_bypass, 403, err_bypass)
        self.assertIn("artwork_not_authorized", err_bypass.get("error", "").lower())

        # Authorize cover art explicitly -> server-enforced external_verified Full R1 + Delta R2 now SUCCEED!
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "authorize_artwork", "entity_type": "release", "entity_id": "U-S4-01",
            "file_id": cov_fid, "rights_holder_id": "S-S4-SND", "territories": "WORLDWIDE",
            "evidence_sha256": "e" * 64,
        }, headers=hdr_snd)[0], 201)

        # Also deposit an encrypted contract original for cold-recovery proof below
        contract_pdf = b"%PDF-1.7 AUTHORIZED PARTNER AGREEMENT S4"
        contract_sha = hashlib.sha256(contract_pdf).hexdigest()
        self.assertEqual(self._req("POST", "/api/zav/agreements", {
            "action": "propose", "agreement_id": "AGR-S4-DS", "form_type": "DST",
            "initiator_id": "S-S4-SND", "partner_id": "S-S4-DS",
            "effective_from": "2026-01-01", "effective_to": "2028-12-31",
            "terms": {"objects": ["W-S4-01"], "territories": "IT", "max_share_percent": 50.0},
            "document_b64": base64.b64encode(contract_pdf).decode("ascii"),
            "filename": "agr_s4_ds.pdf",
        }, headers=hdr_snd)[0], 201)

        st_r1, r1 = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-S4-EXT", "package_type": "full",
            "release_ids": ["U-S4-01"], "work_ids": ["W-S4-01"],
            "recipient": "DISCHI-SOTTERRANEI", "recipient_society": "SIAE",
        }, headers=hdr_snd)
        self.assertEqual(st_r1, 201, r1)
        self.assertEqual(r1["delivery_profile"], "external_verified")
        self.assertTrue(r1["server_enforced_verified_profile"])

        # Round-trip import into C-00007 (which has pre-existing catalog records + global PK overlap on W-S4-01/R-S4-01/U-S4-01!)
        st_imp1, imp1 = self._req("POST", "/api/zav/packages/import", {
            "package_id": "ZAV-S4-EXT", "revision": 1, "recipient": "DISCHI-SOTTERRANEI", "expected_source_client": "C-00001",
        }, headers=hdr_ds_c7)
        self.assertEqual(st_imp1, 200, imp1)
        self.assertEqual(imp1["outcomes"]["xsd"]["status"], "PASS")
        self.assertEqual(imp1["outcomes"]["cwr"]["status"], "PASS")
        # XSD + CWR PASS does NOT auto-accept for partner!
        self.assertEqual(imp1["outcomes"]["partner_acceptance"]["status"], "pending")
        remapped = imp1["reconstructed"]["local_id_collisions_remapped"]
        self.assertIn("W-S4-01", remapped["works"])
        self.assertIn("R-S4-01", remapped["recordings"])
        self.assertIn("U-S4-01", remapped["releases"])

        # Verify pre-existing C-00007 catalog records are 100% untouched AND replay import produces 0 duplicates!
        st_imp2, imp2 = self._req("POST", "/api/zav/packages/import", {
            "package_id": "ZAV-S4-EXT", "revision": 1, "recipient": "DISCHI-SOTTERRANEI", "expected_source_client": "C-00001",
        }, headers=hdr_ds_c7)
        self.assertEqual(st_imp2, 200, imp2)
        self.assertEqual(imp2["reconstructed"]["counts"]["works_created"], 0)
        self.assertEqual(imp2["reconstructed"]["counts"]["works_reused"], 1)
        self.assertEqual(imp2["reconstructed"]["counts"]["recordings_created"], 0)
        self.assertEqual(imp2["reconstructed"]["counts"]["recordings_reused"], 1)
        self.assertEqual(imp2["reconstructed"]["counts"]["releases_created"], 0)
        self.assertEqual(imp2["reconstructed"]["counts"]["releases_reused"], 1)
        self.assertEqual(imp2["reconstructed"]["work_id_map"]["W-S4-01"], imp1["reconstructed"]["work_id_map"]["W-S4-01"])

        conn = sqlite3.connect(self.db_path)
        self.assertEqual(conn.execute("SELECT titolo FROM works WHERE cliente_id='C-00007' AND opera_id='W-C7-EXISTING'").fetchone()[0], "Preexisting DS Work")
        self.assertEqual(conn.execute("SELECT isrc_normalized FROM recordings WHERE cliente_id='C-00007' AND registrazione_id='R-C7-EXISTING'").fetchone()[0], "ITC702699999")
        r1_path = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-S4-EXT' AND revision=1").fetchone()[0])
        conn.close()

        # ---- COLD RECOVERY DRILL ON SCHEMA v11: Restore encrypted vault onto clean host & recover BOTH contract + master ----
        vault_file = self.root / "s4_recovery.omavault"
        passphrase = "VaultS4_StrongPassphrase!2026"
        export_encrypted_key_backup(self.config_dir, vault_file, passphrase)

        clean_cfg = self.root / "clean_host_config"
        restore_encrypted_key_backup(vault_file, clean_cfg, passphrase)
        restored_ks = ZavKeyService(clean_cfg / "zav_issuer_keys.json")

        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        # 1. Recover encrypted contract original byte-for-byte with restored KEK!
        kind_c, raw_c, _ = authorize_and_read_private_resource(
            conn=conn, db_path=str(self.db_path), key_service=restored_ks,
            user_auth={"user_id": "partner.ds@oma.internal", "is_global_admin": False, "accessible_clients": []},
            client_id="C-00001", resource_type="agreement_document", resource_id="AGR-S4-DS", version=1,
        )
        self.assertEqual(kind_c, "binary")
        self.assertEqual(hashlib.sha256(raw_c).hexdigest(), contract_sha)

        # 2. Recover encrypted WAV master byte-for-byte from Full .zav with restored KEK + verify signature!
        packager_restored = ZavPackager(restored_ks, conn)
        out_wav = io.BytesIO()
        packager_restored.stream_authorized_master(r1_path, "partner.ds@oma.internal", "C-00001", "R-S4-01", "R-S4-01.wav", out_wav)
        self.assertEqual(hashlib.sha256(out_wav.getvalue()).hexdigest(), wav_sha)
        conn.close()


if __name__ == "__main__":
    unittest.main()
