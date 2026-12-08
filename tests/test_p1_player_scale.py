"""
P1 Block 6 Acceptance, Rejection & Scale Benchmark Suite: Free Desktop Players & Chunked Streaming.
Verifies:
  1. Reproducible macOS (.app/.zip), Windows (.zip), and Linux (.tar.gz) free player bundles
     with public-only trusted_keys.json (refusing private key leakage) and SHA256SUMS.txt.
  2. Two clean isolated player environments against live loopback HTTP OMA backend:
     - Offline opening with installed trusted public keys -> online transition -> revision update hop.
     - Mid-transfer interruption + HTTP 206 Range resume on .part file + verified atomic swap.
     - Real read-only filesystem (0o555 dir / 0o444 file) automatic managed copy handling.
     - Mid-playback revocation & delegation expiry fail-closed halt + key cache purge.
  3. Realistic 10-track (~42 MB) 44.1 kHz 16-bit stereo WAV album scale test measuring
     elapsed time (ms), bounded Python heap (tracemalloc peak << album size) across chunked
     emit, verify, interrupted HTTP Range download+resume, and chunked master decryption.
"""
from datetime import date
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import tracemalloc
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "players"))

from auth import hash_password
from build_players import build_all_distributions
from migrate_catalog import migrate_copy
import server
from server import OMARequestHandler
from zav.decoder_workstation import ZavDecoderClient
from zav.http_resolver import HttpZavRevisionResolver, load_trusted_public_keys
from zav.packager import ZavKeyService, ZavPackager, hash_file_chunked


def _write_wav_16bit_file(path: Path, duration_sec: float = 0.2, seed_byte: int = 0x2A) -> int:
    """Writes a valid 44.1 kHz 16-bit stereo PCM WAV directly to disk in bounded chunks."""
    sr = 44100
    channels = 2
    bits = 16
    block_align = channels * (bits // 8)
    total_frames = int(sr * duration_sec)
    data_size = total_frames * block_align
    fmt_chunk = struct.pack("<HHIIHH", 1, channels, sr, sr * block_align, block_align, bits)
    riff_size = 4 + 8 + len(fmt_chunk) + 8 + data_size
    with Path(path).open("wb") as fh:
        fh.write(b"RIFF" + struct.pack("<I", riff_size) + b"WAVE")
        fh.write(b"fmt " + struct.pack("<I", len(fmt_chunk)) + fmt_chunk)
        fh.write(b"data" + struct.pack("<I", data_size))
        pattern = bytes([seed_byte & 0xFF, (seed_byte ^ 0x55) & 0xFF, 0x10, 0xEF]) * 16384  # 64 KiB
        rem = data_size
        while rem > 0:
            n = min(len(pattern), rem)
            fh.write(pattern[:n])
            rem -= n
    return Path(path).stat().st_size


class P1PlayerAndScaleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "p1_block6_v9.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {
            "admin@oma.internal": "AdminB6_!2026",
            "holder@oma.internal": "HolderB6_!2026",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        conn = sqlite3.connect(cls.db_path)
        conn.row_factory = sqlite3.Row
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES ('admin@oma.internal', 'test:p1b6', 'sub|admin', 1)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES ('holder@oma.internal', 'test:p1b6', 'sub|holder', 0)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'holder@oma.internal', 'catalog_manager')"
            )
            conn.execute(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES ('S-B6-HOLDER', 'C-00001', 'Block 6 Rightsholder', '00456789099', 'Produttore,Editore', 1)"
            )
            conn.execute(
                """INSERT INTO zav_account_representations (
                    rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                ) VALUES ('REP-B6-H', 'C-00001', 'holder@oma.internal', 'S-B6-HOLDER', 'operator', 1, 'active', ?, '2025-01-01', NULL)""",
                ("a" * 64,),
            )
            cls.u1_recs = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT registrazione_id FROM tracklist WHERE cliente_id='C-00001' AND uscita_id='U-00001' ORDER BY registrazione_id"
                ).fetchall()
            ]
            for rid in cls.u1_recs:
                conn.execute(
                    """INSERT OR IGNORE INTO zav_master_permissions (
                        cliente_id, soggetto_id, registrazione_id, territory, capability, valid_from, valid_to, evidence_sha256
                    ) VALUES ('C-00001', 'S-B6-HOLDER', ?, 'WORLDWIDE', 'deliver', '2025-01-01', NULL, ?)""",
                    (rid, "b" * 64),
                )
                conn.execute(
                    """INSERT OR IGNORE INTO zav_master_permissions (
                        cliente_id, soggetto_id, registrazione_id, territory, capability, valid_from, valid_to, evidence_sha256
                    ) VALUES ('C-00001', 'S-B6-HOLDER', ?, 'WORLDWIDE', 'download_original', '2025-01-01', NULL, ?)""",
                    (rid, "c" * 64),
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

    def _req(self, method, path, payload=None, headers=None, raw_bytes=None, content_type="application/json"):
        url = f"{self.base_url}{path}"
        data = raw_bytes if raw_bytes is not None else (json.dumps(payload).encode("utf-8") if payload is not None else None)
        req = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", content_type)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read().decode()
                return r.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"raw": raw}

    def test_p1_b6_1_cross_platform_player_bundles_and_two_clean_environments_lifecycle(self):
        tok_holder = self._login("holder@oma.internal")
        tok_admin = self._login("admin@oma.internal")
        hdr_h = {"Authorization": f"Bearer {tok_holder}", "X-OMA-Client": "C-00001"}
        hdr_a = {"Authorization": f"Bearer {tok_admin}", "X-OMA-Client": "C-00001"}

        # Upload real 44.1kHz WAV masters for every recording in U-00001
        wav_p = self.root / "r00001_master.wav"
        _write_wav_16bit_file(wav_p, duration_sec=0.3, seed_byte=0x33)
        wav_raw = wav_p.read_bytes()
        for rid in self.u1_recs:
            st_up, _ = self._req(
                "POST", f"/api/media?entity=recording&owner={rid}&kind=audio&name={rid}_master.wav",
                raw_bytes=wav_raw, content_type="audio/wav", headers=hdr_h,
            )
            self.assertEqual(st_up, 201)

        # Emit R1 (light), R2 (delta), and R3 (full) for ZAV-B6-FLOW
        st1, r1 = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-B6-FLOW", "package_type": "light",
            "release_ids": ["U-00001"], "work_ids": ["O-00001"], "recipient": "PLAYER-TEST",
        }, headers=hdr_h)
        self.assertEqual(st1, 201, r1)

        # 1. Fetch public keyring via HTTP (zero private keys!) and build macOS, Windows, Linux distributions
        st_k, pub_keyring = self._req("GET", "/api/zav/public/keys")
        self.assertEqual(st_k, 200)
        self.assertNotIn("private_raw_b64", json.dumps(pub_keyring))

        dist_dir = self.root / "player_dist"
        manifest = build_all_distributions(dist_dir, pub_keyring, default_server_url=self.base_url)
        self.assertEqual(set(manifest["artifacts"].keys()), {"macos", "windows", "linux"})
        self.assertTrue((dist_dir / "SHA256SUMS.txt").is_file())
        # Verify macOS .app structure, Windows scripts, Linux tarball & zero private key material
        with ZipFile(dist_dir / "ZAV-Player-macOS.zip", "r") as zmac:
            self.assertIn("ZAV Player.app/Contents/Info.plist", zmac.namelist())
            self.assertIn("ZAV Player.app/Contents/MacOS/zav-player", zmac.namelist())
            self.assertNotIn("private_raw_b64", zmac.read("ZAV Player.app/Contents/Resources/trusted_keys.json").decode())
        with ZipFile(dist_dir / "ZAV-Player-Windows.zip", "r") as zwin:
            self.assertIn("zav-player.bat", zwin.namelist())
            self.assertIn("install-windows.ps1", zwin.namelist())
            self.assertNotIn("private_raw_b64", zwin.read("trusted_keys.json").decode())
        with tarfile.open(dist_dir / "ZAV-Player-Linux.tar.gz", "r:gz") as tlin:
            names = tlin.getnames()
            self.assertIn("zav-player-linux/zav-player.sh", names)
            self.assertIn("zav-player-linux/zav-player.desktop", names)

        # REJECTION PROOF 1: Refuses bundling private keys into public player distribution
        with self.assertRaises(ValueError):
            build_all_distributions(self.root / "bad_dist", {"keys": {"k1": {"private_raw_b64": "LEAK", "public_key_b64": "A"}}})

        # Download R1 to clean Machine A and clean Machine B (read-only mount)
        conn = sqlite3.connect(self.db_path)
        r1_src = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-B6-FLOW' AND revision=1").fetchone()[0])
        conn.close()

        # Emit R2 (delta) and R3 (full) on server
        st2, r2 = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-B6-FLOW", "package_type": "delta",
            "release_ids": ["U-00001"], "work_ids": ["O-00001"], "recipient": "PLAYER-TEST",
        }, headers=hdr_h)
        self.assertEqual(st2, 201, r2)

        # MACHINE A (Clean Environment #1): offline -> online -> update hop R1->R2 -> interrupt & resume R2->R3 -> revocation & expiry mid-playback
        env_a = self.root / "clean_machine_a"
        env_a.mkdir()
        a_file = env_a / "ZAV-B6-FLOW.zavlight"
        a_file.write_bytes(r1_src.read_bytes())
        a_keys_file = env_a / "trusted_keys.json"

        res_a = HttpZavRevisionResolver(self.base_url, auth_token=tok_holder, client_id="C-00001", chunk_size=512)
        trusted_a = res_a.fetch_trusted_keys(save_path=a_keys_file)
        player_a = ZavDecoderClient(res_a, env_a / "storage", trusted_keys=trusted_a)

        # Step A1: Open offline -> public verified view at rev 1
        st_off = player_a.open_package(a_file, is_online=False, auth_user_id="holder@oma.internal")
        self.assertTrue(st_off.is_signature_valid)
        self.assertEqual(st_off.local_revision, 1)
        self.assertEqual(st_off.active_view, "public")
        self.assertEqual(st_off.display_status, "Offline · revision 1")

        # Step A2: Go online -> automatic update R1 -> R2 (delta)
        st_on = player_a.open_package(a_file, is_online=True, auth_user_id="holder@oma.internal")
        self.assertTrue(st_on.is_signature_valid)
        self.assertEqual(st_on.local_revision, 2)
        self.assertEqual(st_on.display_status, "Verified · revision 2")

        # Emit R3 (full, larger ~53 KB) to test mid-download interruption + HTTP 206 Range resume!
        st3, r3 = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-B6-FLOW", "package_type": "full",
            "release_ids": ["U-00001"], "work_ids": ["O-00001"], "recipient": "PLAYER-TEST",
        }, headers=hdr_h)
        self.assertEqual(st3, 201, r3)

        # REJECTION PROOF 2: Anonymous player attempting to pull FULL package from /api/zav/public/updates -> 403!
        st_pub_full, err_pub_full = self._req("GET", "/api/zav/public/updates/ZAV-B6-FLOW/3")
        self.assertEqual(st_pub_full, 403, err_pub_full)

        # REJECTION PROOF 3: Out-of-bounds Range on authenticated download -> 416!
        st_416, _ = self._req("GET", "/api/zav/packages/ZAV-B6-FLOW/3/download", headers={**hdr_h, "Range": "bytes=999999999-"})
        self.assertEqual(st_416, 416)

        # Step A3: Start R2->R3 download, INTERRUPT after 1024 bytes, verify .part exists, then RESUME via Range!
        with self.assertRaises(InterruptedError):
            player_a.perform_differential_update("ZAV-B6-FLOW", 2, 3, is_read_only=False, interrupt_after_bytes=1024)
        part_files = list((env_a / "storage" / "managed_copies").glob("*.part"))
        self.assertEqual(len(part_files), 1)
        self.assertEqual(part_files[0].stat().st_size, 1024)

        # Resume cleanly -> completes via HTTP 206 Range and swaps atomically!
        updated_path = player_a.perform_differential_update("ZAV-B6-FLOW", 2, 3, is_read_only=False)
        self.assertEqual(updated_path, a_file)
        st_r3 = player_a.open_package(a_file, is_online=True, auth_user_id="holder@oma.internal")
        self.assertEqual(st_r3.local_revision, 3)
        self.assertTrue(st_r3.is_signature_valid)

        # Step A4: Simulate active playback -> Delegation EXPIRY mid-playback halts playback & purges keys!
        player_a.state.audio_playing = True
        player_a.state.private_keys_cache["session"] = b"ephemeral"
        ok_exp, msg_exp = player_a.poll_playback_guard(expiry_date=date(2026, 6, 1), current_date=date(2026, 6, 2))
        self.assertFalse(ok_exp)
        self.assertFalse(player_a.state.audio_playing)
        self.assertEqual(player_a.state.private_keys_cache, {})
        self.assertIn("expired", msg_exp.lower())

        # Step A5: Revoke R3 on server mid-playback -> poll_playback_guard halts immediately & purges keys!
        player_a.state.audio_playing = True
        player_a.state.private_keys_cache["session"] = b"ephemeral2"
        st_rev, _ = self._req("POST", "/api/zav/packages/revoke", {
            "package_id": "ZAV-B6-FLOW", "revision": 3, "reason": "Mid-playback revocation drill"
        }, headers=hdr_a)
        self.assertEqual(st_rev, 200)
        ok_rev, msg_rev = player_a.poll_playback_guard()
        self.assertFalse(ok_rev)
        self.assertTrue(player_a.state.is_revoked)
        self.assertFalse(player_a.state.audio_playing)
        self.assertEqual(player_a.state.private_keys_cache, {})

        # MACHINE B (Clean Environment #2 — Real Read-Only Storage 0o555 dir + 0o444 file, Anonymous standalone CLI!)
        # Emit a fresh light package ZAV-B6-RO R1 -> R2 (delta) so anonymous player can update from read-only media
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-B6-RO", "package_type": "light",
            "release_ids": ["U-00001"], "work_ids": ["O-00001"], "recipient": "RO-TEST",
        }, headers=hdr_h)[0], 201)
        conn = sqlite3.connect(self.db_path)
        ro_r1_src = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-B6-RO' AND revision=1").fetchone()[0])
        conn.close()
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-B6-RO", "package_type": "delta",
            "release_ids": ["U-00001"], "work_ids": ["O-00001"], "recipient": "RO-TEST",
        }, headers=hdr_h)[0], 201)

        env_b = self.root / "clean_machine_b"
        ro_mount = env_b / "readonly_disc"
        ro_mount.mkdir(parents=True)
        ro_file = ro_mount / "ZAV-B6-RO.zavlight"
        ro_file.write_bytes(ro_r1_src.read_bytes())
        orig_ro_sha = hash_file_chunked(ro_file)
        # Lock BOTH file (0444) and directory (0555) read-only!
        os.chmod(ro_file, 0o444)
        os.chmod(ro_mount, 0o555)
        self.addCleanup(lambda: (os.chmod(ro_mount, 0o755), os.chmod(ro_file, 0o644)))

        # Execute the actual standalone player CLI (`players/zav_player/zav_player.py`) on Machine B!
        b_storage = env_b / "player_home"
        cli = [sys.executable, str(ROOT / "players/zav_player/zav_player.py"), "--storage-dir", str(b_storage)]
        out_k = json.loads(subprocess.check_output(cli + ["install-keys", "--server", self.base_url], text=True))
        self.assertGreaterEqual(out_k["trusted_key_count"], 1)

        out_off = json.loads(subprocess.check_output(cli + ["open", str(ro_file), "--offline"], text=True))
        self.assertEqual(out_off["revision"], 1)
        self.assertTrue(out_off["is_signature_valid"])

        out_on = json.loads(subprocess.check_output(cli + ["open", str(ro_file), "--server", self.base_url], text=True))
        self.assertEqual(out_on["revision"], 2)
        self.assertTrue(out_on["updated"])
        self.assertTrue(out_on["managed_copy_used"], "Read-only media MUST redirect update to managed_copies/")
        self.assertEqual(hash_file_chunked(ro_file), orig_ro_sha, "Read-only original file must remain untouched")

        # REJECTION PROOF 4: Tampered local archive rejected offline
        tampered = env_b / "tampered.zavlight"
        raw_t = bytearray(ro_r1_src.read_bytes())
        raw_t[len(raw_t) // 2] ^= 0xFF
        tampered.write_bytes(bytes(raw_t))
        out_bad = json.loads(subprocess.check_output(cli + ["open", str(tampered), "--offline"], text=True))
        self.assertFalse(out_bad["is_signature_valid"])

    def test_p1_b6_2_realistic_10_track_album_chunked_streaming_memory_and_range_benchmark(self):
        """Realistic 10-track (~42 MB) 44.1 kHz 16-bit stereo WAV album: verifies bounded memory
        (peak Python heap << 42 MB album size) for chunked emit, verify, interrupted Range
        download+resume, and chunked master decryption."""
        album_dir = self.root / "album_42mb"
        album_dir.mkdir()
        audio_paths = {}
        expected_track0_sha = None
        total_wav_bytes = 0
        # 10 tracks × ~24 seconds @ 176.4 KB/s = ~4.23 MB/track -> ~42.3 MB full album!
        for idx in range(1, 11):
            p = album_dir / f"track_{idx:02d}.wav"
            sz = _write_wav_16bit_file(p, duration_sec=24.0, seed_byte=0x10 + idx)
            total_wav_bytes += sz
            name = f"R-ALBUM-{idx:02d}.wav"
            audio_paths[name] = p
            if idx == 1:
                expected_track0_sha = hash_file_chunked(p)
        self.assertGreater(total_wav_bytes, 40 * 1024 * 1024, "Album must exceed 40 MiB for realistic scale test")

        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        ks = ZavKeyService(self.config_dir / "zav_issuer_keys.json")
        packager = ZavPackager(ks, conn)
        out_pkg = self.root / "realistic_10track_album.zav"

        # 1. Measure CHUNKED EMIT peak memory & time
        tracemalloc.start()
        t0 = time.perf_counter()
        emitted = packager.emit_package(
            package_id="ZAV-B6-ALBUM-42MB",
            revision=1,
            previous_revision=None,
            client_id="C-00001",
            package_type="full",
            public_manifest={
                "package_id": "ZAV-B6-ALBUM-42MB",
                "revision": 1,
                "profile": "zav-full",
                "releases": [{"uscita_id": "U-00001", "titolo": "Realistic 10-Track Album"}],
                "recordings": [{"registrazione_id": "R-00001", "titolo": "Track 01"}],
                "works": [{"opera_id": "O-00001", "titolo": "Work 01"}],
            },
            private_payload={"cliente_id": "C-00001", "album": "10-track-scale-drill"},
            audio_assets=audio_paths,
            output_path=out_pkg,
        )
        emit_ms = (time.perf_counter() - t0) * 1000.0
        _, emit_peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        # Register artifact in DB so live HTTP Range download can stream it!
        with conn:
            conn.execute(
                """INSERT INTO zav_package_artifacts (
                    package_id, revision, cliente_id, package_type, recipient,
                    release_ids_json, work_ids_json, public_manifest_json, receipts_json,
                    file_path, byte_size
                ) VALUES ('ZAV-B6-ALBUM-42MB', 1, 'C-00001', 'full', 'SCALE-BENCH', '["U-00001"]', '["O-00001"]', '{}', '[]', ?, ?)""",
                (str(out_pkg), emitted["byte_size"]),
            )

        # 2. Measure CHUNKED VERIFY peak memory & time
        tracemalloc.start()
        t0 = time.perf_counter()
        ver = packager.verify_package(out_pkg)
        verify_ms = (time.perf_counter() - t0) * 1000.0
        _, verify_peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        self.assertTrue(ver["is_valid"])

        # 3. Measure CHUNKED HTTP RANGE DOWNLOAD (interrupted at 10 MiB, then resumed via HTTP 206!)
        tok_holder = self._login("holder@oma.internal")
        resolver = HttpZavRevisionResolver(self.base_url, auth_token=tok_holder, client_id="C-00001")
        dl_part = self.root / "album_download.part"
        tracemalloc.start()
        t0 = time.perf_counter()
        with self.assertRaises(InterruptedError):
            resolver.download_update_resumable(
                "ZAV-B6-ALBUM-42MB", 1, 1, dl_part, interrupt_after_bytes=10 * 1024 * 1024
            )
        self.assertEqual(dl_part.stat().st_size, 10 * 1024 * 1024)
        dl_res = resolver.download_update_resumable("ZAV-B6-ALBUM-42MB", 1, 1, dl_part)
        dl_ms = (time.perf_counter() - t0) * 1000.0
        _, dl_peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        self.assertEqual(dl_res["http_status"], 206)
        self.assertEqual(dl_res["resumed_from_offset"], 10 * 1024 * 1024)
        self.assertEqual(dl_res["sha256"], emitted["package_sha256"])

        # 4. Measure CHUNKED STREAMING MASTER DECRYPTION peak memory & time
        dec_out = self.root / "decrypted_track01.wav"
        tracemalloc.start()
        t0 = time.perf_counter()
        with dec_out.open("wb") as out_fh:
            plain_len = packager.stream_authorized_master(
                out_pkg, "holder@oma.internal", "C-00001", "R-00001", "R-ALBUM-01.wav", out_fh
            )
        dec_ms = (time.perf_counter() - t0) * 1000.0
        _, dec_peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        conn.close()

        self.assertEqual(plain_len, audio_paths["R-ALBUM-01.wav"].stat().st_size)
        self.assertEqual(hash_file_chunked(dec_out), expected_track0_sha)

        # Assert bounded peak Python heap (ALL strictly << 42 MiB album size!)
        self.assertLess(emit_peak_bytes, 12 * 1024 * 1024, f"Emit peak heap too high: {emit_peak_bytes / 1048576:.2f} MiB")
        self.assertLess(verify_peak_bytes, 8 * 1024 * 1024, f"Verify peak heap too high: {verify_peak_bytes / 1048576:.2f} MiB")
        self.assertLess(dl_peak_bytes, 8 * 1024 * 1024, f"Range DL peak heap too high: {dl_peak_bytes / 1048576:.2f} MiB")
        self.assertLess(dec_peak_bytes, 8 * 1024 * 1024, f"Decrypt peak heap too high: {dec_peak_bytes / 1048576:.2f} MiB")

        print(
            f"\n[SCALE BENCHMARK · 10-TRACK ALBUM {emitted['byte_size'] / 1048576:.2f} MiB]\n"
            f"  Chunked Emit   : {emit_ms:7.1f} ms | peak heap {emit_peak_bytes / 1048576:.2f} MiB\n"
            f"  Chunked Verify : {verify_ms:7.1f} ms | peak heap {verify_peak_bytes / 1048576:.2f} MiB\n"
            f"  Range DL+Resume: {dl_ms:7.1f} ms | peak heap {dl_peak_bytes / 1048576:.2f} MiB (HTTP 206 @ 10.00 MiB)\n"
            f"  Chunked Decrypt: {dec_ms:7.1f} ms | peak heap {dec_peak_bytes / 1048576:.2f} MiB"
        )


if __name__ == "__main__":
    unittest.main()
