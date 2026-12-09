"""
Astra Audit Remediation — Step 2 Acceptance & Rejection Suite:
  1. P0 Master Preservation Across Delta Revisions, Cold Restart & Rollback:
     - Full R1 (.zav with encrypted WAV master) updated with Delta R2 (0 masters) via BOTH
       standalone CLI (`players/zav_player/zav_player.py`) and `ZavDecoderClient`.
     - Base Full .zav stays byte-for-byte untouched on disk (same size, same SHA-256, same
       `masters/*.enc`), while Delta R2 is persisted separately in `package_state/<hash>/deltas/`.
     - Reopening after cold server/client restart keeps revision=2 AND authorized decryption
       recovers the EXACT original WAV master byte-for-byte.
     - Rollback (`zav_player.py rollback` & `ZavDecoderClient.rollback_update`) returns to rev 1
       while the original WAV master remains 100% recoverable byte-for-byte.
  2. Strict Pre-Swap Identity/Revision/Digest Checks & Unknown-Package Fail-Closed:
     - `status="unknown_package"` is NEVER presented as Verified (`is_signature_valid=False`,
       `is_verified_online=False`, `display_status="Unknown package"`).
     - Mismatched `package_id`, `revision`, or `expected_sha256` fails closed BEFORE swap/install.
  3. Genuine Transcoded Audio Excerpt Preview (Not Hash Noise):
     - Master 440 Hz tone -> preview WAV (8 kHz 8-bit mono) has real 440 Hz spectral peak!
     - Master 1000 Hz tone -> preview WAV has real 1000 Hz spectral peak!
     - Preview SHA-256 != original master SHA-256 (never leaks lossless bytes).
"""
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "players" / "zav_player"))

from access_control import build_distinct_audio_preview
from auth import hash_password
from migrate_catalog import migrate_copy
import server
from server import OMARequestHandler
from zav.decoder_workstation import ZavDecoderClient
from zav.http_resolver import HttpZavRevisionResolver
from zav.packager import ZavKeyService, ZavPackager, hash_file_chunked
import zav_player


def _make_sine_wav_44100_16bit(freq_hz: float, duration_sec: float = 0.6) -> bytes:
    """Generates a genuine 44.1 kHz 16-bit stereo PCM WAV containing a pure sine tone at freq_hz."""
    sr = 44100
    n_frames = int(sr * duration_sec)
    buf = bytearray(n_frames * 4)
    for i in range(n_frames):
        val = int(round(20000.0 * math.sin(2.0 * math.pi * freq_hz * i / sr)))
        struct.pack_into("<hh", buf, i * 4, val, val)
    fmt = struct.pack("<HHIIHH", 1, 2, sr, sr * 4, 4, 16)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(buf)) + bytes(buf)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _goertzel_magnitude(samples_norm, sr: float, target_hz: float) -> float:
    """Computes DFT magnitude at target_hz over normalized [-1, 1] samples."""
    omega = 2.0 * math.pi * target_hz / sr
    coeff = 2.0 * math.cos(omega)
    s_prev = 0.0
    s_prev2 = 0.0
    for x in samples_norm:
        s = x + coeff * s_prev - s_prev2
        s_prev2 = s_prev
        s_prev = s
    power = s_prev2 * s_prev2 + s_prev * s_prev - coeff * s_prev * s_prev2
    return math.sqrt(max(0.0, power))


def _extract_wav_u8_samples(wav_bytes: bytes):
    assert wav_bytes.startswith(b"RIFF") and wav_bytes[8:12] == b"WAVE"
    idx = 12
    sr = None
    bits = None
    data = None
    while idx + 8 <= len(wav_bytes):
        cid = wav_bytes[idx:idx + 4]
        csz = struct.unpack("<I", wav_bytes[idx + 4:idx + 8])[0]
        cstart = idx + 8
        cend = min(len(wav_bytes), cstart + csz)
        if cid == b"fmt ":
            _, ch, sr, _, _, bits = struct.unpack("<HHIIHH", wav_bytes[cstart:cstart + 16])
            assert ch == 1 and bits == 8 and sr == 8000
        elif cid == b"data":
            data = wav_bytes[cstart:cend]
        idx = cstart + csz + (csz % 2)
    assert data is not None and len(data) > 500
    return sr, [(b - 128.0) / 128.0 for b in data]


class AuditStep2MasterPreservationAndPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "audit_step2_v11.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {
            "owner@oma.internal": "OwnerS2_!2026",
            "partner@oma.internal": "PartnerS2_!2026",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        conn = sqlite3.connect(cls.db_path)
        conn.row_factory = sqlite3.Row
        with conn:
            for uid in cls.passwords:
                conn.execute(
                    "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:step2', ?, 0)",
                    (uid, f"sub|{uid}"),
                )
            conn.execute(
                "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'owner@oma.internal', 'catalog_manager')"
            )
            conn.executemany(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES (?, 'C-00001', ?, ?, ?, 1)",
                [
                    ("S-S2-OWN", "Step2 Master Owner", "00551122334", "Produttore,Editore"),
                    ("S-S2-PART", "Step2 External Partner", "00551122335", "Sub-Editore"),
                ],
            )
            conn.executemany(
                """INSERT INTO zav_account_representations (
                    rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                ) VALUES (?, 'C-00001', ?, ?, ?, 1, 'active', ?, '2025-01-01', NULL)""",
                [
                    ("REP-S2-O", "owner@oma.internal", "S-S2-OWN", "operator", "a" * 64),
                    ("REP-S2-P", "partner@oma.internal", "S-S2-PART", "external_partner", "b" * 64),
                ],
            )
            # Dedicated single-track release U-S2-01 + recording R-S2-01 + work O-00001
            conn.execute(
                """INSERT INTO recordings (
                    registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                    titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                    etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                ) VALUES (
                    'R-S2-01', 'CAT-00001', 'C-00001', 'ITS202600001', 'ITS202600001',
                    'Tone 440Hz Master', 'Original', 'S-S2-OWN', 'Step2 Artist', 1, 'Audio', 'IT',
                    'Step2 Label', 2026, '2026 Step2 Label', 'Pronto', 1, 0, 1
                )"""
            )
            conn.execute(
                "INSERT INTO recording_works (cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato, verificatore) VALUES ('C-00001', 'R-S2-01', 'O-00001', 1, 'Incisione', 'Test', 'Verificato', 'OMA')"
            )
            conn.execute(
                "INSERT INTO releases (uscita_id, cliente_id, formato, titolo, upc_ean, etichetta, data_uscita, stato_ddex, version) VALUES ('U-S2-01', 'C-00001', 'Singolo', 'Step2 Single', '8022222000011', 'Step2 Label', '2026-05-01', 'Pronto', 1)"
            )
            conn.execute(
                "INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-00001', 'U-S2-01', 1, 1, 'R-S2-01')"
            )
            for sid in ("S-S2-OWN", "S-S2-PART"):
                for cap in ("deliver", "download_original"):
                    conn.execute(
                        "INSERT INTO zav_master_permissions VALUES ('C-00001', ?, 'R-S2-01', 'WORLDWIDE', ?, '2025-01-01', NULL, ?)",
                        (sid, cap, "c" * 64),
                    )
        conn.close()

        os.environ["OMA_CONFIG_DIR"] = str(cls.config_dir)
        os.environ["OMA_DB_PATH"] = str(cls.db_path)
        os.environ["OMA_ERN_XSD"] = str(ROOT / "schemas/ddex-432/release-notification.xsd")
        server.DB_PATH = str(cls.db_path)
        cls._start_server()

    @classmethod
    def _start_server(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), OMARequestHandler)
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
            f"{self.base_url}/api/auth/login", data=data,
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode())["token"]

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

    def test_step2_1_full_master_preserved_across_delta_update_restart_and_rollback(self):
        tok_own = self._login("owner@oma.internal")
        tok_part = self._login("partner@oma.internal")
        hdr_o = {"Authorization": f"Bearer {tok_own}", "X-OMA-Client": "C-00001"}

        # Upload real 440 Hz WAV master
        wav_440 = _make_sine_wav_44100_16bit(440.0, duration_sec=0.5)
        orig_wav_sha = hashlib.sha256(wav_440).hexdigest()
        st_up, up = self._req(
            "POST", "/api/media?entity=recording&owner=R-S2-01&kind=audio&name=tone440.wav",
            raw_bytes=wav_440, content_type="audio/wav", headers=hdr_o,
        )
        self.assertEqual(st_up, 201, up)

        # Emit R1 Full (.zav with encrypted master) and R2 Delta (new mandate, 0 masters)
        st_r1, r1 = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-S2-MASTER-KEEP", "package_type": "full",
            "release_ids": ["U-S2-01"], "work_ids": ["O-00001"], "recipient": "PARTNER-S2",
        }, headers=hdr_o)
        self.assertEqual(st_r1, 201, r1)

        conn = sqlite3.connect(self.db_path)
        r1_spool = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-S2-MASTER-KEEP' AND revision=1").fetchone()[0])
        conn.close()

        st_r2, r2 = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-S2-MASTER-KEEP", "package_type": "delta",
            "release_ids": ["U-S2-01"], "work_ids": ["O-00001"], "recipient": "PARTNER-S2",
        }, headers=hdr_o)
        self.assertEqual(st_r2, 201, r2)

        # ---- PART A: Standalone CLI Player (`players/zav_player/zav_player.py`) ----
        cli_env = self.root / "cli_master_keep"
        cli_env.mkdir()
        local_full = cli_env / "ZAV-S2-MASTER-KEEP.zav"
        local_full.write_bytes(r1_spool.read_bytes())
        r1_size = local_full.stat().st_size
        r1_sha = hash_file_chunked(local_full)

        cli = [sys.executable, str(ROOT / "players/zav_player/zav_player.py"), "--storage-dir", str(cli_env / "home")]
        subprocess.check_output(cli + ["install-keys", "--server", self.base_url], text=True)

        # Apply R1 -> R2 delta update on writable Full file
        out_upd = json.loads(subprocess.check_output(
            cli + ["open", str(local_full), "--server", self.base_url, "--token", tok_part, "--client", "C-00001"],
            text=True,
        ))
        self.assertTrue(out_upd["is_signature_valid"])
        self.assertTrue(out_upd["is_verified_online"])
        self.assertTrue(out_upd["updated"])
        self.assertEqual(out_upd["revision"], 2)
        self.assertTrue(out_upd["base_full_preserved"])
        self.assertEqual(out_upd["base_master_entries"], ["masters/R-S2-01.wav.enc"])
        self.assertTrue(Path(out_upd["delta_path"]).is_file())

        # CRITICAL ASSERTION: Full .zav file on disk is STILL 100% intact (same size, same SHA, master present!)
        self.assertEqual(local_full.stat().st_size, r1_size)
        self.assertEqual(hash_file_chunked(local_full), r1_sha)
        with ZipFile(local_full, "r") as zf:
            self.assertIn("masters/R-S2-01.wav.enc", zf.namelist())

        # COLD SERVER RESTART + reopen -> still revision 2 AND authorized master decrypt matches exact WAV SHA-256!
        self._restart_server()
        tok_part_2 = self._login("partner@oma.internal")
        out_reopen = json.loads(subprocess.check_output(
            cli + ["open", str(local_full), "--server", self.base_url, "--token", tok_part_2, "--client", "C-00001"],
            text=True,
        ))
        self.assertEqual(out_reopen["revision"], 2)
        self.assertFalse(out_reopen["updated"])
        self.assertEqual(out_reopen["base_master_entries"], ["masters/R-S2-01.wav.enc"])

        ks = ZavKeyService(self.config_dir / "zav_issuer_keys.json")
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        packager = ZavPackager(ks, conn)
        dec_after_upd = io.BytesIO()
        packager.stream_authorized_master(local_full, "partner@oma.internal", "C-00001", "R-S2-01", "R-S2-01.wav", dec_after_upd)
        self.assertEqual(hashlib.sha256(dec_after_upd.getvalue()).hexdigest(), orig_wav_sha)

        # ROLLBACK via CLI -> reverts to rev 1 while base Full master stays 100% decryptable byte-for-byte!
        out_rb = json.loads(subprocess.check_output(cli + ["rollback", str(local_full)], text=True))
        self.assertEqual(out_rb["rolled_back_from"], 2)
        self.assertEqual(out_rb["active_revision"], 1)
        self.assertEqual(out_rb["base_full_sha256"], r1_sha)
        self.assertEqual(out_rb["base_master_entries"], ["masters/R-S2-01.wav.enc"])

        out_off_rb = json.loads(subprocess.check_output(cli + ["open", str(local_full), "--offline"], text=True))
        self.assertEqual(out_off_rb["revision"], 1)

        dec_after_rb = io.BytesIO()
        packager.stream_authorized_master(local_full, "partner@oma.internal", "C-00001", "R-S2-01", "R-S2-01.wav", dec_after_rb)
        self.assertEqual(hashlib.sha256(dec_after_rb.getvalue()).hexdigest(), orig_wav_sha)

        # ---- PART B: ZavDecoderClient Python API preserves Full + supports restart & rollback too ----
        dec_env = self.root / "decoder_master_keep"
        dec_env.mkdir()
        dec_full = dec_env / "ZAV-S2-MASTER-KEEP.zav"
        dec_full.write_bytes(r1_spool.read_bytes())
        res_http = HttpZavRevisionResolver(self.base_url, auth_token=tok_part_2, client_id="C-00001")
        trusted = res_http.fetch_trusted_keys()
        client1 = ZavDecoderClient(res_http, dec_env / "store", trusted_keys=trusted)
        st1 = client1.open_package(dec_full, is_online=True, auth_user_id="partner@oma.internal")
        self.assertEqual(st1.local_revision, 2)
        self.assertEqual(hash_file_chunked(dec_full), r1_sha)
        # Fresh ZavDecoderClient instance (cold client restart) reloads rev 2 cleanly
        client2 = ZavDecoderClient(res_http, dec_env / "store", trusted_keys=trusted)
        st2 = client2.open_package(dec_full, is_online=False, auth_user_id="partner@oma.internal")
        self.assertEqual(st2.local_revision, 2)
        rb_info = client2.rollback_update("ZAV-S2-MASTER-KEEP")
        self.assertEqual(rb_info["active_revision"], 1)
        self.assertEqual(hash_file_chunked(dec_full), r1_sha)
        conn.close()

    def test_step2_2_unknown_package_not_verified_and_preswap_digest_identity_rejections(self):
        # 1. Craft a validly signed local archive whose package_id is NOT registered on the OMA server!
        ks = ZavKeyService(self.config_dir / "zav_issuer_keys.json")
        tmp_db = sqlite3.connect(":memory:")
        tmp_db.execute("""CREATE TABLE package_snapshots (
            package_id TEXT, cliente_id TEXT, revision INTEGER, previous_revision INTEGER,
            profile TEXT, manifest_sha256 TEXT, package_sha256 TEXT, key_identifier TEXT, state TEXT
        )""")
        unknown_pkg = self.root / "unregistered_pkg.zavlight"
        ZavPackager(ks, tmp_db).emit_package(
            package_id="ZAV-UNKNOWN-999", revision=1, previous_revision=None, client_id="C-00001",
            package_type="light", public_manifest={"releases": [], "recordings": [], "works": []},
            private_payload={"x": 1}, audio_assets={}, output_path=unknown_pkg,
        )
        tmp_db.close()

        unk_env = self.root / "unknown_pkg_env"
        unk_env.mkdir()
        cli = [sys.executable, str(ROOT / "players/zav_player/zav_player.py"), "--storage-dir", str(unk_env / "home")]
        subprocess.check_output(cli + ["install-keys", "--server", self.base_url], text=True)

        # Online open against real OMA server returns status='unknown_package' -> MUST NOT be Verified!
        out_unk = json.loads(subprocess.check_output(
            cli + ["open", str(unknown_pkg), "--server", self.base_url], text=True
        ))
        self.assertFalse(out_unk["is_signature_valid"])
        self.assertFalse(out_unk["is_verified_online"])
        self.assertEqual(out_unk["display_status"], "Unknown package")
        self.assertNotIn("Verified", out_unk["display_status"])

        # 2. Malicious/misconfigured server returning WRONG package_id or WRONG SHA-256 digest on update -> REJECTED before swap!
        bad_payload = unknown_pkg.read_bytes()
        wrong_sha = "f" * 64

        class RogueUpdateHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path.startswith("/api/zav/public/status"):
                    body = json.dumps({
                        "package_id": "ZAV-S2-MASTER-KEEP",
                        "client_revision": 1,
                        "latest_revision": 2,
                        "latest_package_sha256": wrong_sha,
                        "has_update": True,
                        "is_revoked": False,
                        "status": "update_available",
                    }).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path.startswith("/api/zav/public/updates/"):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(len(bad_payload)))
                    self.end_headers()
                    self.wfile.write(bad_payload)

        rogue = ThreadingHTTPServer(("127.0.0.1", 0), RogueUpdateHandler)
        rogue_url = f"http://127.0.0.1:{rogue.server_address[1]}"
        threading.Thread(target=rogue.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (rogue.shutdown(), rogue.server_close()))

        # Use the legitimate R1 Full from test_step2_1 (or emit a clean R1)
        conn = sqlite3.connect(self.db_path)
        row_r1 = conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-S2-MASTER-KEEP' AND revision=1").fetchone()
        conn.close()
        if row_r1:
            victim = unk_env / "victim_full.zav"
            victim.write_bytes(Path(row_r1[0]).read_bytes())
            victim_sha_before = hash_file_chunked(victim)
            keys_file = unk_env / "home" / "trusted_keys.json"
            with self.assertRaises(ValueError) as ctx:
                zav_player.open_or_update_package(victim, keys_file, unk_env / "home", server_url=rogue_url)
            self.assertIn("mismatch", str(ctx.exception).lower())
            # Victim Full archive remains 100% untouched!
            self.assertEqual(hash_file_chunked(victim), victim_sha_before)

    def test_step2_3_genuine_audio_excerpt_preview_matches_track_spectrum(self):
        """Proves preview audio is a genuine low-fi transcoded excerpt of the actual song
        (440 Hz master -> 440 Hz preview; 1000 Hz master -> 1000 Hz preview), NOT hash noise."""
        wav_440 = _make_sine_wav_44100_16bit(440.0, duration_sec=0.6)
        wav_1000 = _make_sine_wav_44100_16bit(1000.0, duration_sec=0.6)

        prev_440 = build_distinct_audio_preview(wav_440, "R-TONE-440", "FR")
        prev_1000 = build_distinct_audio_preview(wav_1000, "R-TONE-1000", "FR")

        # Distinct SHA-256 & much smaller than lossless original
        self.assertNotEqual(hashlib.sha256(prev_440).hexdigest(), hashlib.sha256(wav_440).hexdigest())
        self.assertLess(len(prev_440), len(wav_440) // 4)

        sr1, s1 = _extract_wav_u8_samples(prev_440)
        m1_440 = _goertzel_magnitude(s1, sr1, 440.0)
        m1_1000 = _goertzel_magnitude(s1, sr1, 1000.0)
        self.assertGreater(m1_440, m1_1000 * 10.0, f"440 Hz preview must have dominant 440 Hz energy ({m1_440:.1f} vs {m1_1000:.1f})")

        sr2, s2 = _extract_wav_u8_samples(prev_1000)
        m2_1000 = _goertzel_magnitude(s2, sr2, 1000.0)
        m2_440 = _goertzel_magnitude(s2, sr2, 440.0)
        self.assertGreater(m2_1000, m2_440 * 10.0, f"1000 Hz preview must have dominant 1000 Hz energy ({m2_1000:.1f} vs {m2_440:.1f})")


if __name__ == "__main__":
    unittest.main()
