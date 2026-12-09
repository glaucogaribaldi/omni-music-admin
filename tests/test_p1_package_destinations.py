"""
P1 Block 5 Acceptance & Rejection Suite: Package & Destinations.
Verifies over live loopback HTTP:
  1. Real DPID / 11-digit IPI / CISAC society configuration (rejecting TEST/placeholder identifiers).
  2. Recording credits, DSP links, and explicitly authorized cover art (rejecting unauthorized/revoked artwork).
  3. One ISRC shared across Single + Album -> auto-discovery emits 2 XSD-valid DDEX ERN 4.3.2 XMLs
     (preserving 2 distinct UPCs) + 1 CISAC CWR v2.2 batch + EXACTLY 1 single master audio file.
  4. Round-trip import into clean recipient tenant (C-00007 Dischi Sotterranei) reconstructs all
     associations (1 work, 1 recording, 2 releases/UPCs, credits, DSP links, rights) with ZERO
     duplication across initial and repeated imports.
  5. Distinct outcomes tracked independently for XSD, CWR, and partner acceptance — including
     rejection of partner acceptance when XSD fails while CWR passes.
"""
import base64
import io
import json
import os
from pathlib import Path
import sqlite3
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import HTTPServer
from zipfile import ZipFile

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from auth import hash_password
from migrate_catalog import migrate_copy
import server
from server import OMARequestHandler
from zav.packager import ZavKeyService, ZavPackager


def _make_wav_16bit(duration_samples=4410) -> bytes:
    pcm = b"\x11\x02\xee\xfd" * (duration_samples // 2)
    fmt_chunk = struct.pack("<HHIIHH", 1, 2, 44100, 44100 * 4, 4, 16)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt_chunk)) + fmt_chunk + b"data" + struct.pack("<I", len(pcm)) + pcm
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _make_jpeg_cover(color=(24, 92, 168)) -> bytes:
    img = Image.new("RGB", (640, 640), color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


class P1PackageDestinationsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "p1_block5_v9.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {
            "sender.op@oma.internal": "SenderOp5_!2026",
            "partner.ds@oma.internal": "PartnerDS5_!2026",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        conn = sqlite3.connect(cls.db_path)
        conn.row_factory = sqlite3.Row
        with conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] >= 9

            for uid in cls.passwords:
                conn.execute(
                    "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:p1b5', ?, 0)",
                    (uid, f"sub|{uid}"),
                )
            conn.execute(
                "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'sender.op@oma.internal', 'catalog_manager')"
            )
            conn.execute(
                "INSERT OR IGNORE INTO clients (cliente_id, nome, gsheet_id, stato, version) VALUES ('C-00007', 'Dischi Sotterranei Srl', 'GSHEET-PRIV-C-00007', 'Attivo', 1)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00007', 'partner.ds@oma.internal', 'catalog_manager')"
            )
            conn.execute(
                """INSERT OR REPLACE INTO zav_tenant_identities (
                    binding_id, cliente_id, organization_code, legal_name, dpid, ipi_name_number, active, attested_by_user_id
                ) VALUES ('TBND-B5-DS', 'C-00007', 'DISCHI-SOTTERRANEI', 'Dischi Sotterranei Srl', 'PADPIDA2026040202B', '00987654321', 1, 'sender.op@oma.internal')"""
            )
            conn.execute(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES ('S-B5-SENDER', 'C-00001', 'Giacomo Zavattoni Publishing', '00456789012', 'Editore,Autore,Produttore', 1)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES ('S-B5-PARTNER', 'C-00001', 'Dischi Sotterranei Partner', '00987654321', 'Sub-Editore', 1)"
            )
            conn.executemany(
                """INSERT INTO zav_account_representations (
                    rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                ) VALUES (?, ?, ?, ?, ?, 1, 'active', ?, '2025-01-01', NULL)""",
                [
                    ("REP-B5-SND", "C-00001", "sender.op@oma.internal", "S-B5-SENDER", "operator", "a" * 64),
                    ("REP-B5-DS", "C-00007", "partner.ds@oma.internal", "S-B5-PARTNER", "operator", "b" * 64),
                ],
            )
            # 1 Work + 1 Shared Recording (ISRC ITB502600001) placed on BOTH Single (UPC 1) and Album (UPC 2)!
            conn.execute(
                "INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES ('W-B5-001', 'C-00001', 'Notte Elettrica', 'T9876543210', 'SIAE-B5-001', 'SIAE', 'IT', 'Pronta', 1)"
            )
            conn.execute(
                """INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr)
                   VALUES ('C-00001', 'W-B5-001', 'S-B5-SENDER', 'CA', 'ownership', '', 5000, 5000, 5000)"""
            )
            conn.execute(
                """INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr)
                   VALUES ('C-00001', 'W-B5-001', 'S-B5-SENDER', 'E', 'ownership', '', 5000, 5000, 5000)"""
            )
            conn.execute(
                """INSERT INTO recordings (
                    registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                    titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                    etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                ) VALUES (
                    'R-B5-SHARED', 'CAT-00001', 'C-00001', 'IT-B50-26-00001', 'ITB502600001',
                    'Notte Elettrica', 'Original', 'S-B5-SENDER', 'Giacomo Zavattoni', 214, 'Audio', 'IT',
                    'PianoDivino Records', 2026, '2026 PianoDivino Records', 'Pronto', 1, 0, 1
                )"""
            )
            conn.execute(
                """INSERT INTO recording_works (
                    cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato, verificatore
                ) VALUES ('C-00001', 'R-B5-SHARED', 'W-B5-001', 1, 'Incisione', 'Test B5', 'Verificato', 'OMA Test')"""
            )
            # Single release (UPC 8055555000011)
            conn.execute(
                "INSERT INTO releases (uscita_id, cliente_id, titolo, formato, upc_ean, data_uscita, etichetta, stato_ddex, version) VALUES ('U-B5-SINGLE', 'C-00001', 'Notte Elettrica (Single)', 'Singolo', '8055555000011', '2026-05-01', 'PianoDivino Records', 'Pronto', 1)"
            )
            conn.execute(
                "INSERT INTO release_distribution (cliente_id, uscita_id, artist, genre) VALUES ('C-00001', 'U-B5-SINGLE', 'Giacomo Zavattoni', 'Electronic')"
            )
            conn.execute(
                "INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-00001', 'U-B5-SINGLE', 1, 1, 'R-B5-SHARED')"
            )
            # Album release (UPC 8055555000028) sharing the EXACT SAME ISRC / Master R-B5-SHARED!
            conn.execute(
                "INSERT INTO releases (uscita_id, cliente_id, titolo, formato, upc_ean, data_uscita, etichetta, stato_ddex, version) VALUES ('U-B5-ALBUM', 'C-00001', 'Notte Elettrica LP', 'Album', '8055555000028', '2026-06-01', 'PianoDivino Records', 'Pronto', 1)"
            )
            conn.execute(
                "INSERT INTO release_distribution (cliente_id, uscita_id, artist, genre) VALUES ('C-00001', 'U-B5-ALBUM', 'Giacomo Zavattoni', 'Electronic')"
            )
            conn.execute(
                "INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-00001', 'U-B5-ALBUM', 1, 1, 'R-B5-SHARED')"
            )
            # Grant delivery authority for R-B5-SHARED & accepted agreement + territorial right grant
            conn.execute(
                """INSERT INTO zav_master_permissions (
                    cliente_id, soggetto_id, registrazione_id, territory, capability, valid_from, valid_to, evidence_sha256
                ) VALUES ('C-00001', 'S-B5-SENDER', 'R-B5-SHARED', 'WORLDWIDE', 'deliver', '2025-01-01', NULL, ?)""",
                ("e" * 64,),
            )
            conn.execute(
                """INSERT INTO agreements (
                    agreement_id, cliente_id, version, agreement_type, initiator_id, partner_id,
                    document_sha256, status, effective_from, effective_to, terms_json
                ) VALUES ('AGR-B5-DST', 'C-00001', 1, 'DST', 'S-B5-SENDER', 'S-B5-PARTNER', ?, 'accepted', '2026-01-01', '2028-12-31', '{}')""",
                ("1" * 64,),
            )
            conn.execute(
                """INSERT INTO right_grants (
                    grant_id, cliente_id, agreement_id, agreement_version, object_type, object_id,
                    right_type, grantor_id, grantee_id, exclusive, territory_scope, territories_included,
                    territories_excluded, share_percent, right_status, valid_from, valid_to
                ) VALUES (
                    'GRT-B5-IT', 'C-00001', 'AGR-B5-DST', 1, 'work', 'W-B5-001',
                    'publishing_admin', 'S-B5-SENDER', 'S-B5-PARTNER', 1, 'REGIONAL', 'IT', '',
                    50.0, 'confirmed', '2026-01-01', '2028-12-31'
                )"""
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
        if raw_bytes is not None:
            data = raw_bytes
        elif payload is not None:
            data = json.dumps(payload).encode("utf-8")
        else:
            data = None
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

    def test_p1_b5_full_destinations_shared_isrc_two_upcs_one_master_and_zero_dup_roundtrip(self):
        hdr_snd = self._hdr("sender.op@oma.internal", "C-00001")
        hdr_ds = self._hdr("partner.ds@oma.internal", "C-00007")

        # 1. REJECTION PROOF 1: Placeholder DPID / IPI MUST BE REJECTED when real identifiers required (422)
        st_bad_id, err_bad_id = self._req("POST", "/api/zav/destinations", {
            "action": "configure_identity",
            "role": "sender",
            "code": "OMA-SENDER",
            "legal_name": "Test Sender",
            "dpid": "PADPIDAOMATEST",
            "ipi_name_number": "00123456789",
            "require_real": True,
        }, headers=hdr_snd)
        self.assertEqual(st_bad_id, 422, err_bad_id)

        # Configure REAL DPID / IPI / CISAC society identities for sender, society, and partner
        for body in (
            {
                "action": "configure_identity", "role": "sender", "code": "PIANODIVINO",
                "legal_name": "PianoDivino Edizioni Musicali Srl",
                "dpid": "PADPIDA2026040101A", "ipi_name_number": "00456789012",
                "isni": "0000000123456789", "require_real": True,
            },
            {
                "action": "configure_identity", "role": "society", "code": "SIAE",
                "legal_name": "Societa Italiana degli Autori ed Editori",
                "cisac_society_code": "044", "require_real": True,
            },
            {
                "action": "configure_identity", "role": "partner", "code": "DISCHI-SOTTERRANEI",
                "legal_name": "Dischi Sotterranei Srl",
                "dpid": "PADPIDA2026040202B", "ipi_name_number": "00987654321",
                "require_real": True,
            },
        ):
            st, res = self._req("POST", "/api/zav/destinations", body, headers=hdr_snd)
            self.assertEqual(st, 201, res)

        # 2. Upload real 16-bit 44.1kHz WAV master + 2 distinct JPEG cover arts (Single + Album)
        wav_bytes = _make_wav_16bit(4410)
        st_w, up_w = self._req(
            "POST", "/api/media?entity=recording&owner=R-B5-SHARED&kind=audio&name=notte_elettrica_master.wav",
            raw_bytes=wav_bytes, content_type="audio/wav",
            headers=hdr_snd,
        )
        self.assertEqual(st_w, 201, up_w)

        st_c1, up_c1 = self._req(
            "POST", "/api/media?entity=release&owner=U-B5-SINGLE&kind=artwork&name=single_cover.jpg",
            raw_bytes=_make_jpeg_cover((20, 40, 140)), content_type="image/jpeg",
            headers=hdr_snd,
        )
        self.assertEqual(st_c1, 201, up_c1)
        single_cover_fid = up_c1["file_id"]

        st_c2, up_c2 = self._req(
            "POST", "/api/media?entity=release&owner=U-B5-ALBUM&kind=artwork&name=album_cover.jpg",
            raw_bytes=_make_jpeg_cover((160, 40, 60)), content_type="image/jpeg",
            headers=hdr_snd,
        )
        self.assertEqual(st_c2, 201, up_c2)
        album_cover_fid = up_c2["file_id"]

        # 3. Register Recording Credits (Composer, MixingEngineer, Producer) & DSP Links (Spotify, AppleMusic, YouTubeMusic)
        for cred in (
            {"action": "add_credit", "registrazione_id": "R-B5-SHARED", "contributor_name": "Giacomo Zavattoni", "role": "Composer", "ipi_code": "00456789012", "sequence_no": 1},
            {"action": "add_credit", "registrazione_id": "R-B5-SHARED", "contributor_name": "Elena Bianchi", "role": "MixingEngineer", "ipi_code": "00555666777", "sequence_no": 2},
            {"action": "add_credit", "registrazione_id": "R-B5-SHARED", "contributor_name": "Marco Rossi", "role": "Producer", "ipi_code": "00666777888", "sequence_no": 3},
        ):
            st, r = self._req("POST", "/api/zav/destinations", cred, headers=hdr_snd)
            self.assertEqual(st, 201, r)

        for link in (
            {"action": "add_dsp_link", "entity_type": "release", "entity_id": "U-B5-SINGLE", "dsp_name": "Spotify", "url": "https://open.spotify.com/album/singleB5", "external_id": "singleB5"},
            {"action": "add_dsp_link", "entity_type": "release", "entity_id": "U-B5-ALBUM", "dsp_name": "AppleMusic", "url": "https://music.apple.com/it/album/albumB5", "external_id": "albumB5"},
            {"action": "add_dsp_link", "entity_type": "recording", "entity_id": "R-B5-SHARED", "dsp_name": "YouTubeMusic", "url": "https://music.youtube.com/watch?v=trackB5", "external_id": "trackB5"},
        ):
            st, r = self._req("POST", "/api/zav/destinations", link, headers=hdr_snd)
            self.assertEqual(st, 201, r)

        # 4. REJECTION PROOF 2: Emitting with require_authorized_artwork=True BEFORE authorizing covers MUST FAIL (403)!
        st_unauth_art, err_unauth_art = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-B5-SHARED-ISRC",
            "package_type": "full",
            "release_ids": ["U-B5-SINGLE"],
            "include_all_master_releases": True,
            "recipient": "DISCHI-SOTTERRANEI",
            "recipient_society": "SIAE",
            "territory": "IT",
            "require_real_identifiers": True,
            "require_authorized_artwork": True,
        }, headers=hdr_snd)
        self.assertEqual(st_unauth_art, 403, err_unauth_art)
        self.assertIn("artwork_not_authorized", err_unauth_art.get("error", "").lower())

        # Authorize BOTH covers explicitly
        for eid, fid in (("U-B5-SINGLE", single_cover_fid), ("U-B5-ALBUM", album_cover_fid)):
            st_a, _ = self._req("POST", "/api/zav/destinations", {
                "action": "authorize_artwork", "entity_type": "release", "entity_id": eid,
                "file_id": fid, "rights_holder_id": "S-B5-SENDER", "territories": "WORLDWIDE",
                "evidence_sha256": "f" * 64,
            }, headers=hdr_snd)
            self.assertEqual(st_a, 201)

        # 5. Emit FULL .zav package starting ONLY from U-B5-SINGLE with include_all_master_releases=True!
        st_em, emitted = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-B5-SHARED-ISRC",
            "package_type": "full",
            "release_ids": ["U-B5-SINGLE"],
            "include_all_master_releases": True,
            "recipient": "DISCHI-SOTTERRANEI",
            "recipient_society": "SIAE",
            "territory": "IT",
            "require_real_identifiers": True,
            "require_authorized_artwork": True,
        }, headers=hdr_snd)
        self.assertEqual(st_em, 201, emitted)
        self.assertEqual(set(emitted["release_ids"]), {"U-B5-SINGLE", "U-B5-ALBUM"})
        # 2 ERN receipts (Single + Album) + 1 CWR receipt = 3 PASS receipts!
        self.assertEqual(len(emitted["receipts"]), 3)
        self.assertTrue(all(r["is_valid"] for r in emitted["receipts"]))

        # Verify emitted ERN XMLs carry REAL DPIDs, real IPIs, credits, DSP links, and 2 distinct UPCs
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        art_path = Path(conn.execute(
            "SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-B5-SHARED-ISRC' AND revision=1"
        ).fetchone()["file_path"])
        conn.close()

        ks = ZavKeyService(self.config_dir / "zav_issuer_keys.json")
        with ZipFile(art_path, "r") as zf:
            masters = [n for n in zf.namelist() if n.startswith("masters/") and n.endswith(".enc")]
            self.assertEqual(len(masters), 1, f"Shared ISRC on Single+Album MUST store exactly 1 master, got {masters}")
            wrapped = zf.read("private/wrapped-key.bin")
            dk = ks.decrypt_private_payload(ks._wrapping_key, wrapped[:12], wrapped[12:])
            priv = json.loads(ks.decrypt_private_payload(dk, zf.read("private/nonce.bin"), zf.read("private/payload.bin")).decode())
            ern_single = base64.b64decode(priv["partner_messages_b64"]["ERN-U-B5-SINGLE"]).decode("utf-8")
            ern_album = base64.b64decode(priv["partner_messages_b64"]["ERN-U-B5-ALBUM"]).decode("utf-8")
            cwr_text = base64.b64decode(priv["partner_messages_b64"]["CWR-ZAV-B5-SHARED-ISRC-R1"]).decode("latin-1")

            self.assertIn("PADPIDA2026040101A", ern_single)
            self.assertIn("PADPIDA2026040202B", ern_single)
            self.assertIn("8055555000011", ern_single)
            self.assertIn("8055555000028", ern_album)
            self.assertIn("00456789012", ern_single)
            self.assertIn("T9876543210", ern_single)
            self.assertIn("MixingEngineer", ern_single)
            self.assertIn("https://open.spotify.com/album/singleB5", ern_single)
            self.assertIn("https://music.apple.com/it/album/albumB5", ern_album)
            self.assertIn("https://music.youtube.com/watch?v=trackB5", ern_single)
            self.assertIn("456789012", cwr_text.splitlines()[0])  # real sender IPI in CWR HDR

        # 6. ROUND-TRIP IMPORT #1 into clean partner tenant C-00007 (Dischi Sotterranei)
        st_imp1, imp1 = self._req("POST", "/api/zav/packages/import", {
            "package_id": "ZAV-B5-SHARED-ISRC",
            "revision": 1,
            "recipient": "DISCHI-SOTTERRANEI",
            "expected_source_client": "C-00001",
        }, headers=hdr_ds)
        self.assertEqual(st_imp1, 200, imp1)
        # Distinct outcomes verified!
        self.assertEqual(imp1["outcomes"]["xsd"]["status"], "PASS")
        self.assertEqual(imp1["outcomes"]["cwr"]["status"], "PASS")
        self.assertEqual(imp1["outcomes"]["partner_acceptance"]["status"], "pending")
        self.assertEqual(imp1["reconstructed"]["distinct_upcs"], ["8055555000011", "8055555000028"])
        self.assertEqual(imp1["reconstructed"]["distinct_isrcs"], ["ITB502600001"])
        self.assertEqual(imp1["reconstructed"]["unique_master_count"], 1)
        self.assertEqual(imp1["reconstructed"]["counts"]["works_created"], 1)
        self.assertEqual(imp1["reconstructed"]["counts"]["recordings_created"], 1)
        self.assertEqual(imp1["reconstructed"]["counts"]["releases_created"], 2)
        self.assertEqual(imp1["reconstructed"]["counts"]["grants_created"], 1)

        # Verify in SQLite for C-00007: 1 recording, 2 releases (2 UPCs) linked to that EXACT 1 recording, 1 work!
        conn = sqlite3.connect(self.db_path)
        rec_c7 = conn.execute("SELECT registrazione_id FROM recordings WHERE cliente_id='C-00007' AND isrc_normalized='ITB502600001'").fetchall()
        self.assertEqual(len(rec_c7), 1)
        rels_c7 = conn.execute(
            """SELECT r.upc_ean, tl.registrazione_id FROM releases r
               JOIN tracklist tl USING(cliente_id, uscita_id)
               WHERE r.cliente_id='C-00007' ORDER BY r.upc_ean"""
        ).fetchall()
        self.assertEqual(len(rels_c7), 2)
        self.assertEqual([r[0] for r in rels_c7], ["8055555000011", "8055555000028"])
        self.assertEqual({r[1] for r in rels_c7}, {rec_c7[0][0]})
        conn.close()

        # 7. ROUND-TRIP IMPORT #2 (REPLAY): ZERO duplicated works, recordings, releases, or rights!
        st_imp2, imp2 = self._req("POST", "/api/zav/packages/import", {
            "package_id": "ZAV-B5-SHARED-ISRC",
            "revision": 1,
            "recipient": "DISCHI-SOTTERRANEI",
            "expected_source_client": "C-00001",
        }, headers=hdr_ds)
        self.assertEqual(st_imp2, 200, imp2)
        c2 = imp2["reconstructed"]["counts"]
        self.assertEqual(c2["works_created"], 0)
        self.assertEqual(c2["works_reused"], 1)
        self.assertEqual(c2["recordings_created"], 0)
        self.assertEqual(c2["recordings_reused"], 1)
        self.assertEqual(c2["releases_created"], 0)
        self.assertEqual(c2["releases_reused"], 2)
        self.assertEqual(c2["grants_created"], 0)
        self.assertEqual(c2["grants_reused"], 1)

        # 8. Partner acceptance is DISTINCT from XSD/CWR: partner can reject even when XSD=PASS & CWR=PASS, then accept!
        delivery_id = imp1["delivery_id"]
        st_rej, rej = self._req("POST", "/api/zav/packages/partner-outcome", {
            "delivery_id": delivery_id, "decision": "rejected", "diagnostics": "Awaiting release date confirmation"
        }, headers=hdr_ds)
        self.assertEqual(st_rej, 200)
        self.assertEqual(rej["outcomes"]["xsd"]["status"], "PASS")
        self.assertEqual(rej["outcomes"]["cwr"]["status"], "PASS")
        self.assertEqual(rej["outcomes"]["partner_acceptance"]["status"], "rejected")

        st_acc, acc = self._req("POST", "/api/zav/packages/partner-outcome", {
            "delivery_id": delivery_id, "decision": "accepted", "diagnostics": "Dischi Sotterranei confirmed ingestion"
        }, headers=hdr_ds)
        self.assertEqual(st_acc, 200)
        self.assertEqual(acc["outcomes"]["partner_acceptance"]["status"], "accepted")

        # 9. REJECTION PROOF 3: Package with broken ERN XSD + valid CWR -> distinct XSD=FAIL, CWR=PASS,
        #    and partner CANNOT mark it accepted (HTTP 409)!
        bad_zip_path = self.root / "bad_ern_package.zavlight"
        conn = sqlite3.connect(self.db_path)
        packager = ZavPackager(ks, conn)
        packager.emit_package(
            package_id="ZAV-B5-BAD-XSD",
            revision=1,
            previous_revision=None,
            client_id="C-00001",
            package_type="light",
            public_manifest={
                "package_id": "ZAV-B5-BAD-XSD",
                "revision": 1,
                "delivery_profile": "external_verified",
                "identities": {"recipient_dpid": "PADPIDA2026040202B"},
                "releases": [],
                "recordings": [],
                "works": [],
            },
            private_payload={
                "cliente_id": "C-00001",
                "partner_messages_b64": {
                    "ERN-U-BROKEN": base64.b64encode(b"<ern:NewReleaseMessage xmlns:ern='http://ddex.net/xml/ern/432'><Broken/></ern:NewReleaseMessage>").decode(),
                    "CWR-VALID": priv["partner_messages_b64"]["CWR-ZAV-B5-SHARED-ISRC-R1"],
                },
            },
            audio_assets={},
            output_path=bad_zip_path,
        )
        conn.close()

        st_bad_imp, bad_imp = self._req("POST", "/api/zav/packages/import", {
            "archive_b64": base64.b64encode(bad_zip_path.read_bytes()).decode("ascii"),
            "recipient": "DISCHI-SOTTERRANEI",
        }, headers=hdr_ds)
        self.assertEqual(st_bad_imp, 200, bad_imp)
        self.assertEqual(bad_imp["outcomes"]["xsd"]["status"], "FAIL")
        self.assertEqual(bad_imp["outcomes"]["cwr"]["status"], "PASS")
        self.assertEqual(bad_imp["outcomes"]["partner_acceptance"]["status"], "pending")
        self.assertTrue(bad_imp["reconstructed"].get("skipped_due_to_validation_failure"))

        st_forb_acc, err_forb_acc = self._req("POST", "/api/zav/packages/partner-outcome", {
            "delivery_id": bad_imp["delivery_id"], "decision": "accepted", "diagnostics": "Try to accept broken XSD"
        }, headers=hdr_ds)
        self.assertEqual(st_forb_acc, 409, err_forb_acc)


if __name__ == "__main__":
    unittest.main()
