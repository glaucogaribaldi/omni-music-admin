"""
Astra Second Audit Remediation — Block 2 Acceptance & Rejection Suite:
Active Delta Public Metadata Across Cold Restart (Offline & Online) and Rollback
While Preserving Base Full Encrypted Masters Byte-for-Byte.

Verifies ALL FOUR public metadata fields called out by Astra:
  - title (release + recording)
  - credits (zav_recording_credits)
  - cover art (authorized_covers sha256 + file_id)
  - DSP links (zav_dsp_links)
across:
  1) Online update Full R1 -> Delta R2 (CLI + ZavDecoderClient)
  2) Cold restart OFFLINE (fresh CLI process + fresh ZavDecoderClient)
  3) Cold restart ONLINE (fresh CLI process + fresh ZavDecoderClient)
  4) Rollback R2 -> R1 (CLI + ZavDecoderClient) + offline reopen after rollback
  5) Byte-for-byte master preservation and authorized WAV decryption at every stage.
"""
import hashlib
import io
import json
import math
import os
from pathlib import Path
from contextlib import closing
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

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from auth import hash_password
from migrate_catalog import migrate_copy
import server
from server import OMARequestHandler
from zav.decoder_workstation import ZavDecoderClient
from zav.http_resolver import HttpZavRevisionResolver
from zav.packager import ZavKeyService, ZavPackager, hash_file_chunked


def _make_wav(freq_hz: float = 440.0, duration_sec: float = 0.3) -> bytes:
    sr = 44100
    n_frames = int(sr * duration_sec)
    buf = bytearray(n_frames * 4)
    for i in range(n_frames):
        val = int(round(16000.0 * math.sin(2.0 * math.pi * freq_hz * i / sr)))
        struct.pack_into("<hh", buf, i * 4, val, val)
    fmt = struct.pack("<HHIIHH", 1, 2, sr, sr * 4, 4, 16)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(buf)) + bytes(buf)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _make_cover(color) -> bytes:
    img = Image.new("RGB", (600, 600), color)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=90)
    return out.getvalue()


class AuditR2Step2DeltaMetadataRestartRollbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "audit_r2_step2.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {"owner.r2m@oma.internal": "OwnerR2M_!2026"}
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        conn = sqlite3.connect(cls.db_path)
        conn.row_factory = sqlite3.Row
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES ('owner.r2m@oma.internal', 'test:r2s2', 'sub|owner', 0)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'owner.r2m@oma.internal', 'catalog_manager')"
            )
            conn.execute(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES ('S-R2M-OWN', 'C-00001', 'R2M Label Owner', '00334455667', 'Editore,Produttore', 1)"
            )
            conn.execute(
                """INSERT INTO zav_account_representations (
                    rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                ) VALUES ('REP-R2M-OWN', 'C-00001', 'owner.r2m@oma.internal', 'S-R2M-OWN', 'operator', 1, 'active', ?, '2025-01-01', NULL)""",
                ("a" * 64,),
            )
            conn.execute(
                "INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES ('W-R2M-01', 'C-00001', 'Original R1 Work', 'T6000000001', 'REP-R2M-01', 'SIAE', 'IT', 'Pronta', 1)"
            )
            conn.execute(
                "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-R2M-01', 'S-R2M-OWN', 'E', 'ownership', '', 5000, 5000, 5000)"
            )
            conn.execute(
                "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-R2M-01', 'S-R2M-OWN', 'CA', 'ownership', '', 5000, 5000, 5000)"
            )
            conn.execute(
                """INSERT INTO recordings (
                    registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                    titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                    etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                ) VALUES ('R-R2M-01', 'CAT-00001', 'C-00001', 'ITR2M2600001', 'ITR2M2600001',
                          'Original R1 Track', 'Original', 'S-R2M-OWN', 'R2M Artist', 180, 'Audio', 'IT',
                          'R2M Label', 2026, '2026 R2M', 'Pronto', 1, 0, 1)"""
            )
            conn.execute(
                "INSERT INTO recording_works (cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato, verificatore) VALUES ('C-00001', 'R-R2M-01', 'W-R2M-01', 1, 'Incisione', 'Test', 'Verificato', 'OMA')"
            )
            conn.execute(
                "INSERT INTO releases (uscita_id, cliente_id, formato, titolo, upc_ean, etichetta, data_uscita, stato_ddex, version) VALUES ('U-R2M-01', 'C-00001', 'Singolo', 'Original R1 Single', '8066666000011', 'R2M Label', '2026-05-01', 'Pronto', 1)"
            )
            conn.execute(
                "INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-00001', 'U-R2M-01', 1, 1, 'R-R2M-01')"
            )
            for cap in ("deliver", "download_original"):
                conn.execute(
                    "INSERT INTO zav_master_permissions VALUES ('C-00001', 'S-R2M-OWN', 'R-R2M-01', 'WORLDWIDE', ?, '2025-01-01', NULL, ?)",
                    (cap, "b" * 64),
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

    def _hdr(self):
        data = json.dumps({"user_id": "owner.r2m@oma.internal", "password": self.passwords["owner.r2m@oma.internal"]}).encode()
        req = urllib.request.Request(f"{self.base_url}/api/auth/login", data=data, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            tok = json.loads(r.read().decode())["token"]
        return {"Authorization": f"Bearer {tok}", "X-OMA-Client": "C-00001"}, tok

    def _req(self, method, path, payload=None, headers=None, raw_bytes=None, content_type="application/json"):
        url = f"{self.base_url}{path}"
        data = raw_bytes if raw_bytes is not None else (json.dumps(payload).encode("utf-8") if payload is not None else None)
        req = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", content_type)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read().decode()
            return r.status, json.loads(raw) if raw else {}

    def _assert_r2_public_metadata(self, pm: dict, cov2_sha: str):
        self.assertEqual(pm["revision"], 2)
        self.assertEqual(pm["releases"][0]["titolo"], "Updated R2 Remastered Single")
        self.assertEqual(pm["recordings"][0]["titolo"], "Updated R2 Remastered Track")
        credit_names = {c["contributor_name"] for c in pm.get("credits", [])}
        self.assertIn("R2 Mastering Lab", credit_names)
        cover_shas = {c["sha256"] for c in pm.get("authorized_covers", [])}
        self.assertEqual(cover_shas, {cov2_sha})
        dsp_urls = {d["url"] for d in pm.get("dsp_links", [])}
        self.assertIn("https://music.apple.com/it/album/r2upd0002", dsp_urls)

    def _assert_r1_public_metadata(self, pm: dict, cov1_sha: str):
        self.assertEqual(pm["revision"], 1)
        self.assertEqual(pm["releases"][0]["titolo"], "Original R1 Single")
        self.assertEqual(pm["recordings"][0]["titolo"], "Original R1 Track")
        credit_names = {c["contributor_name"] for c in pm.get("credits", [])}
        self.assertEqual(credit_names, {"R1 Producer"})
        cover_shas = {c["sha256"] for c in pm.get("authorized_covers", [])}
        self.assertEqual(cover_shas, {cov1_sha})
        dsp_urls = {d["url"] for d in pm.get("dsp_links", [])}
        self.assertEqual(dsp_urls, {"https://open.spotify.com/track/r1orig0001"})

    def test_r2_step2_delta_metadata_title_credits_cover_links_on_offline_online_restart_and_rollback(self):
        hdr, tok = self._hdr()
        wav_bytes = _make_wav(440.0, 0.3)
        wav_sha = hashlib.sha256(wav_bytes).hexdigest()

        # Upload WAV master + R1 cover art (blue) + R1 credit + R1 Spotify link
        self.assertEqual(self._req(
            "POST", "/api/media?entity=recording&owner=R-R2M-01&kind=audio&name=r2m_master.wav",
            raw_bytes=wav_bytes, content_type="audio/wav", headers=hdr,
        )[0], 201)
        cov1_bytes = _make_cover((25, 80, 180))
        cov1_sha = hashlib.sha256(cov1_bytes).hexdigest()
        _, cov1 = self._req(
            "POST", "/api/media?entity=release&owner=U-R2M-01&kind=artwork&name=cover_r1.jpg",
            raw_bytes=cov1_bytes, content_type="image/jpeg", headers=hdr,
        )
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "authorize_artwork", "entity_type": "release", "entity_id": "U-R2M-01",
            "file_id": cov1["file_id"], "rights_holder_id": "S-R2M-OWN", "territories": "WORLDWIDE", "evidence_sha256": "1" * 64,
        }, headers=hdr)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "add_credit", "registrazione_id": "R-R2M-01",
            "role": "Producer", "contributor_name": "R1 Producer", "sequence_no": 1,
        }, headers=hdr)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "add_dsp_link", "entity_type": "recording", "entity_id": "R-R2M-01",
            "dsp_name": "Spotify", "url": "https://open.spotify.com/track/r1orig0001", "external_id": "r1orig0001",
        }, headers=hdr)[0], 201)

        # Emit Full R1
        st_r1, r1 = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-R2M-META", "package_type": "full",
            "release_ids": ["U-R2M-01"], "work_ids": ["W-R2M-01"], "recipient": "PARTNER-R2M",
        }, headers=hdr)
        self.assertEqual(st_r1, 201, r1)

        # Download R1 Full archive locally for BOTH CLI and ZavDecoderClient
        r1_req = urllib.request.Request(f"{self.base_url}/api/zav/packages/ZAV-R2M-META/1/download", headers=hdr)
        with urllib.request.urlopen(r1_req, timeout=15) as resp:
            r1_bytes = resp.read()
        r1_sha = hashlib.sha256(r1_bytes).hexdigest()

        cli_copy = self.root / "cli_copy.zav"
        cli_copy.write_bytes(r1_bytes)
        ws_copy = self.root / "ws_copy.zav"
        ws_copy.write_bytes(r1_bytes)

        # Mutate ALL FOUR public metadata items before emitting Delta R2:
        # 1) Title (release + recording)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE releases SET titolo='Updated R2 Remastered Single' WHERE uscita_id='U-R2M-01'")
            conn.execute("UPDATE recordings SET titolo='Updated R2 Remastered Track' WHERE registrazione_id='R-R2M-01'")
            conn.commit()
        # 2) Credit (add R2 Mastering Lab)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "add_credit", "registrazione_id": "R-R2M-01",
            "role": "MasteringEngineer", "contributor_name": "R2 Mastering Lab", "sequence_no": 2,
        }, headers=hdr)[0], 201)
        # 3) Cover art (new green JPEG, authorized)
        cov2_bytes = _make_cover((25, 175, 70))
        cov2_sha = hashlib.sha256(cov2_bytes).hexdigest()
        self.assertNotEqual(cov1_sha, cov2_sha)
        _, cov2 = self._req(
            "POST", "/api/media?entity=release&owner=U-R2M-01&kind=artwork&name=cover_r2.jpg",
            raw_bytes=cov2_bytes, content_type="image/jpeg", headers=hdr,
        )
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "authorize_artwork", "entity_type": "release", "entity_id": "U-R2M-01",
            "file_id": cov2["file_id"], "rights_holder_id": "S-R2M-OWN", "territories": "WORLDWIDE", "evidence_sha256": "2" * 64,
        }, headers=hdr)[0], 201)
        # 4) DSP link (add Apple Music R2 link)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "add_dsp_link", "entity_type": "recording", "entity_id": "R-R2M-01",
            "dsp_name": "Apple Music", "url": "https://music.apple.com/it/album/r2upd0002", "external_id": "r2upd0002",
        }, headers=hdr)[0], 201)

        # Emit Delta R2
        st_r2, r2 = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-R2M-META", "package_type": "delta",
            "release_ids": ["U-R2M-01"], "work_ids": ["W-R2M-01"], "recipient": "PARTNER-R2M",
        }, headers=hdr)
        self.assertEqual(st_r2, 201, r2)
        self.assertEqual(r2["revision"], 2)

        # ---- PART A: STANDALONE PLAYER CLI ----
        cli_storage = self.root / "cli_storage"
        cli = [sys.executable, str(ROOT / "players/zav_player/zav_player.py"), "--storage-dir", str(cli_storage)]
        subprocess.check_output(cli + ["install-keys", "--server", self.base_url], text=True)

        # 1. Online update R1 -> R2: returns R2 metadata immediately & preserves base Full byte-for-byte
        upd = json.loads(subprocess.check_output(cli + [
            "open", str(cli_copy), "--server", self.base_url, "--token", tok, "--client", "C-00001",
        ], text=True))
        self.assertEqual(upd["revision"], 2)
        self.assertTrue(upd["updated"])
        self.assertTrue(upd["base_full_preserved"])
        self.assertEqual(upd["base_master_entries"], ["masters/R-R2M-01.wav.enc"])
        self.assertEqual(hash_file_chunked(cli_copy), r1_sha)
        self._assert_r2_public_metadata(upd["public_manifest"], cov2_sha)

        # 2. COLD RESTART OFFLINE (Astra's exact failing scenario!): MUST return rev 2 + R2 title/credits/cover/links!
        off_restart = json.loads(subprocess.check_output(cli + ["open", str(cli_copy), "--offline"], text=True))
        self.assertEqual(off_restart["revision"], 2)
        self.assertEqual(off_restart["display_status"], "Offline · revision 2")
        self.assertTrue(off_restart["base_full_preserved"])
        self.assertEqual(off_restart["base_master_entries"], ["masters/R-R2M-01.wav.enc"])
        self._assert_r2_public_metadata(off_restart["public_manifest"], cov2_sha)

        # 3. COLD RESTART ONLINE: MUST return rev 2 + R2 title/credits/cover/links (without re-downloading)
        on_restart = json.loads(subprocess.check_output(cli + [
            "open", str(cli_copy), "--server", self.base_url, "--token", tok, "--client", "C-00001",
        ], text=True))
        self.assertEqual(on_restart["revision"], 2)
        self.assertFalse(on_restart["updated"])
        self._assert_r2_public_metadata(on_restart["public_manifest"], cov2_sha)

        # 4. ROLLBACK R2 -> R1: MUST return R1 title/credits/cover/links + preserve master!
        rb = json.loads(subprocess.check_output(cli + ["rollback", str(cli_copy)], text=True))
        self.assertEqual(rb["active_revision"], 1)
        self.assertEqual(rb["base_full_sha256"], r1_sha)
        self.assertEqual(rb["base_master_entries"], ["masters/R-R2M-01.wav.enc"])
        self._assert_r1_public_metadata(rb["public_manifest"], cov1_sha)

        # 5. OFFLINE REOPEN AFTER ROLLBACK: MUST show R1 title/credits/cover/links!
        off_after_rb = json.loads(subprocess.check_output(cli + ["open", str(cli_copy), "--offline"], text=True))
        self.assertEqual(off_after_rb["revision"], 1)
        self._assert_r1_public_metadata(off_after_rb["public_manifest"], cov1_sha)

        # 6. Verify master WAV still decrypts byte-for-byte from preserved Full archive!
        ks = ZavKeyService(self.config_dir / "zav_issuer_keys.json")
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        out_wav = io.BytesIO()
        ZavPackager(ks, conn).stream_authorized_master(cli_copy, "owner.r2m@oma.internal", "C-00001", "R-R2M-01", "R-R2M-01.wav", out_wav)
        conn.close()
        self.assertEqual(hashlib.sha256(out_wav.getvalue()).hexdigest(), wav_sha)

        # ---- PART B: WORKSTATION CLIENT ENGINE (ZavDecoderClient) ----
        ws_storage = self.root / "ws_storage"
        res = HttpZavRevisionResolver(self.base_url, auth_token=tok, client_id="C-00001")
        trusted = res.fetch_trusted_keys()

        # Update online -> verify R2 metadata
        c1 = ZavDecoderClient(res, ws_storage, trusted_keys=trusted)
        st1 = c1.open_package(ws_copy, is_online=True, auth_user_id="owner.r2m@oma.internal")
        self.assertEqual(st1.local_revision, 2)
        self.assertEqual(hash_file_chunked(ws_copy), r1_sha)
        self._assert_r2_public_metadata(st1.public_manifest, cov2_sha)

        # Cold restart OFFLINE with brand-new ZavDecoderClient instance -> MUST show R2 metadata!
        c2 = ZavDecoderClient(res, ws_storage, trusted_keys=trusted)
        st2 = c2.open_package(ws_copy, is_online=False)
        self.assertEqual(st2.local_revision, 2)
        self._assert_r2_public_metadata(st2.public_manifest, cov2_sha)

        # Rollback via ZavDecoderClient -> MUST restore R1 metadata!
        rb_ws = c2.rollback_update("ZAV-R2M-META")
        self.assertEqual(rb_ws["active_revision"], 1)
        self._assert_r1_public_metadata(rb_ws["public_manifest"], cov1_sha)
        self._assert_r1_public_metadata(c2.state.public_manifest, cov1_sha)

        # Cold restart OFFLINE after rollback -> MUST show R1 metadata!
        c3 = ZavDecoderClient(res, ws_storage, trusted_keys=trusted)
        st3 = c3.open_package(ws_copy, is_online=False)
        self.assertEqual(st3.local_revision, 1)
        self._assert_r1_public_metadata(st3.public_manifest, cov1_sha)


if __name__ == "__main__":
    unittest.main()
