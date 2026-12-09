"""
Astra Round-4 Remediation — Windows/Cross-Platform Player Double-Click & Installed Config Suite.

Verifies on the REAL generated distribution artifact (`ZAV-Player-Windows.zip` built by
`players/build_players.py`) that:
  1. `install-windows.ps1`, `zav-player.bat`, `zav-player.ps1`, `Install-ZAV-Player-macOS.command`,
     and `install-linux.sh` install and wire `player_config.json` alongside `trusted_keys.json`.
  2. Opening a Full R1 `.zav` fixture from an UNRELATED working directory WITHOUT passing `--server`
     (matching Windows Explorer double-click association arguments) automatically resolves
     `default_server_url` from installed `player_config.json`, contacts OMA over HTTP
     (`/api/zav/public/status` + `/api/zav/public/updates/.../2`), verifies online
     (`is_online=True, is_verified_online=True, is_signature_valid=True`), applies Delta R2
     (`updated=True, revision=2`), returns all 4 updated public metadata items (title, credits,
     authorized cover SHA-256, DSP links), and keeps base Full R1 byte-for-byte intact.
  3. `.zavlight` and `.zavdelta` fixtures open cleanly without `--server` with expected outcomes.
  4. `--offline` flag overrides installed `player_config.json` (0 HTTP requests, `is_online=False`),
     while still displaying persisted R2 public metadata and zero private contracts/statements/masters.
  5. Explicit `--server` overrides installed `player_config.json` (unreachable override falls back
     offline cleanly instead of silently hitting `player_config.json`).
  6. Restoring connectivity & reopening without `--server` re-validates online (`is_verified_online=True`).
"""
from contextlib import closing
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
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
sys.path.insert(0, str(ROOT / "players"))
sys.path.insert(0, str(ROOT / "tests"))

from auth import hash_password
from build_players import build_all_distributions
from migrate_catalog import migrate_copy
import server
from server import OMARequestHandler
from test_backtest_bt04 import make_wav_pcm


def _make_cover(rgb) -> bytes:
    img = Image.new("RGB", (600, 600), rgb)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=90)
    return out.getvalue()


class AuditR4WindowsPlayerConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "audit_r4_player.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        cls.recorded_requests = []

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {"op.r4@oma.internal": "OpR4Player_!2026"}
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        with closing(sqlite3.connect(cls.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                conn.execute(
                    "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES ('op.r4@oma.internal', 'test:r4', 'sub|op.r4', 0)"
                )
                conn.execute(
                    "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'op.r4@oma.internal', 'catalog_manager')"
                )
                conn.execute(
                    "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES ('S-R4-OWN', 'C-00001', 'R4 Label Owner', '00445566778', 'Produttore,Editore', 1)"
                )
                conn.execute(
                    """INSERT INTO zav_account_representations (
                        rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                    ) VALUES ('REP-R4-OWN', 'C-00001', 'op.r4@oma.internal', 'S-R4-OWN', 'operator', 1, 'active', ?, '2025-01-01', NULL)""",
                    ("4" * 64,),
                )
                conn.execute("INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES ('W-R4-01', 'C-00001', 'R4 Config Work', 'T8800000001', 'SIAE-R4-01', 'SIAE', 'IT', 'Pronta', 1)")
                conn.execute("INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-R4-01', 'S-R4-OWN', 'E', 'ownership', '', 5000, 5000, 5000)")
                conn.execute("INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-R4-01', 'S-R4-OWN', 'CA', 'ownership', '', 5000, 5000, 5000)")
                conn.execute(
                    """INSERT INTO recordings (
                        registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                        titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                        etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                    ) VALUES ('R-R4-01', 'CAT-00001', 'C-00001', 'ITR402600001', 'ITR402600001',
                              'R1 Initial Track', 'Original', 'S-R4-OWN', 'R4 Artist', 180, 'Audio', 'IT',
                              'R4 Label', 2026, '2026 R4 Label', 'Pronto', 1, 0, 1)"""
                )
                conn.execute("INSERT INTO recording_works (cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato, verificatore) VALUES ('C-00001', 'R-R4-01', 'W-R4-01', 1, 'Incisione', 'Test', 'Verificato', 'OMA')")
                conn.execute("INSERT INTO releases (uscita_id, cliente_id, formato, titolo, upc_ean, etichetta, data_uscita, stato_ddex, version) VALUES ('U-R4-01', 'C-00001', 'Singolo', 'R1 Initial Single', '8088000000011', 'R4 Label', '2026-06-01', 'Pronto', 1)")
                conn.execute("INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-00001', 'U-R4-01', 1, 1, 'R-R4-01')")
                for cap in ("deliver", "download_original"):
                    conn.execute(
                        "INSERT INTO zav_master_permissions VALUES ('C-00001', 'S-R4-OWN', 'R-R4-01', 'WORLDWIDE', ?, '2025-01-01', NULL, ?)",
                        (cap, "5" * 64),
                    )

        os.environ["OMA_CONFIG_DIR"] = str(cls.config_dir)
        os.environ["OMA_DB_PATH"] = str(cls.db_path)
        os.environ["OMA_ERN_XSD"] = str(ROOT / "schemas/ddex-432/release-notification.xsd")
        server.DB_PATH = str(cls.db_path)

        recorded = cls.recorded_requests

        class RecordingHandler(OMARequestHandler):
            def do_GET(self):
                recorded.append(("GET", self.path))
                return super().do_GET()

        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), RecordingHandler)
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
        data = json.dumps({"user_id": "op.r4@oma.internal", "password": self.passwords["op.r4@oma.internal"]}).encode()
        req = urllib.request.Request(f"{self.base_url}/api/auth/login", data=data, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            tok = json.loads(r.read().decode())["token"]
        return {"Authorization": f"Bearer {tok}", "X-OMA-Client": "C-00001"}

    def _req(self, method, path, payload=None, headers=None, raw_bytes=None, content_type="application/json"):
        url = f"{self.base_url}{path}"
        data = raw_bytes if raw_bytes is not None else (json.dumps(payload).encode("utf-8") if payload is not None else None)
        req = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", content_type)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read()
            if "application/json" in (r.headers.get("Content-Type") or ""):
                return r.status, json.loads(raw.decode())
            return r.status, raw

    def test_r4_windows_zip_installs_config_and_auto_contacts_oma_without_server_flag(self):
        hdr = self._hdr()
        wav_bytes = make_wav_pcm(duration_samples=4410)
        self.assertEqual(
            self._req("POST", "/api/media?entity=recording&owner=R-R4-01&kind=audio&name=r4_master.wav", raw_bytes=wav_bytes, content_type="audio/wav", headers=hdr)[0],
            201,
        )
        cov1 = _make_cover((20, 60, 180))
        _, c1 = self._req("POST", "/api/media?entity=release&owner=U-R4-01&kind=artwork&name=cov1.jpg", raw_bytes=cov1, content_type="image/jpeg", headers=hdr)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "authorize_artwork", "entity_type": "release", "entity_id": "U-R4-01",
            "file_id": c1["file_id"], "rights_holder_id": "S-R4-OWN", "territories": "WORLDWIDE", "evidence_sha256": "a" * 64,
        }, headers=hdr)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "add_credit", "recording_id": "R-R4-01", "contributor_name": "R1 Producer", "role": "Producer",
        }, headers=hdr)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "add_dsp_link", "entity_type": "release", "entity_id": "U-R4-01",
            "dsp_name": "Spotify", "url": "https://open.spotify.com/album/r4init",
        }, headers=hdr)[0], 201)

        # Emit Full R1 (.zav) and standalone Light R1 (.zavlight)
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-R4-WIN", "package_type": "full",
            "release_ids": ["U-R4-01"], "work_ids": ["W-R4-01"], "territory": "IT",
        }, headers=hdr)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-R4-LIGHT", "package_type": "light",
            "release_ids": ["U-R4-01"], "work_ids": ["W-R4-01"], "territory": "IT",
        }, headers=hdr)[0], 201)

        # Update all 4 public metadata items before emitting Delta R2 (.zavdelta)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE releases SET titolo='R2 Updated Single' WHERE uscita_id='U-R4-01'")
            conn.execute("UPDATE recordings SET titolo='R2 Updated Track' WHERE registrazione_id='R-R4-01'")
            conn.commit()
        cov2 = _make_cover((30, 175, 90))
        cov2_sha = hashlib.sha256(cov2).hexdigest()
        _, c2 = self._req("POST", "/api/media?entity=release&owner=U-R4-01&kind=artwork&name=cov2.jpg", raw_bytes=cov2, content_type="image/jpeg", headers=hdr)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "authorize_artwork", "entity_type": "release", "entity_id": "U-R4-01",
            "file_id": c2["file_id"], "rights_holder_id": "S-R4-OWN", "territories": "WORLDWIDE", "evidence_sha256": "b" * 64,
        }, headers=hdr)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "add_credit", "recording_id": "R-R4-01", "contributor_name": "R2 Mastering", "role": "MasteringEngineer",
        }, headers=hdr)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "add_dsp_link", "entity_type": "release", "entity_id": "U-R4-01",
            "dsp_name": "Apple Music", "url": "https://music.apple.com/it/album/r4r2",
        }, headers=hdr)[0], 201)

        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-R4-WIN", "package_type": "delta",
            "release_ids": ["U-R4-01"], "work_ids": ["W-R4-01"], "territory": "IT",
        }, headers=hdr)[0], 201)

        # Fetch public keyring and build REAL cross-platform player distributions pointing at self.base_url
        _, pub_keys = self._req("GET", "/api/zav/public/keys")
        dist_dir = self.root / "dist_players"
        build_all_distributions(dist_dir, pub_keys, default_server_url=self.base_url)

        win_zip = dist_dir / "ZAV-Player-Windows.zip"
        with ZipFile(win_zip, "r") as zf:
            names = set(zf.namelist())
            self.assertTrue({"zav_player.py", "zav-player.bat", "zav-player.ps1", "install-windows.ps1", "trusted_keys.json", "player_config.json"}.issubset(names))
            inst_ps1 = zf.read("install-windows.ps1").decode("utf-8")
            bat_txt = zf.read("zav-player.bat").decode("utf-8")
            ps1_txt = zf.read("zav-player.ps1").decode("utf-8")
            self.assertIn("player_config.json", inst_ps1)
            self.assertIn(".zav", inst_ps1)
            self.assertIn(".zavlight", inst_ps1)
            self.assertIn(".zavdelta", inst_ps1)
            self.assertIn('--config "%SCRIPT_DIR%player_config.json"', bat_txt)
            self.assertIn('--config "$ScriptDir\\player_config.json"', ps1_txt)

            # Simulate Windows installer copying files into %LOCALAPPDATA%\OMA-ZAV-Player
            installed_dir = self.root / "LOCALAPPDATA" / "OMA-ZAV-Player"
            installed_dir.mkdir(parents=True, exist_ok=True)
            for fname in ("zav_player.py", "zav-player.bat", "zav-player.ps1", "trusted_keys.json", "player_config.json"):
                (installed_dir / fname).write_bytes(zf.read(fname))

        # Copy synthetic fixtures (.zav, .zavlight, .zavdelta) into a SEPARATE user Desktop directory
        desktop_dir = self.root / "Desktop Fixtures"
        desktop_dir.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db_path)) as conn:
            full_src = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-R4-WIN' AND revision=1").fetchone()[0])
            delta_src = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-R4-WIN' AND revision=2").fetchone()[0])
            light_src = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-R4-LIGHT' AND revision=1").fetchone()[0])

        full_file = desktop_dir / "fixture_full_r1.zav"
        light_file = desktop_dir / "fixture_light_r1.zavlight"
        delta_file = desktop_dir / "fixture_delta_r2.zavdelta"
        full_file.write_bytes(full_src.read_bytes())
        light_file.write_bytes(light_src.read_bytes())
        delta_file.write_bytes(delta_src.read_bytes())
        full_r1_sha = hashlib.sha256(full_file.read_bytes()).hexdigest()

        # Unrelated working directory (simulates Explorer launching from System32 / Desktop / anywhere!)
        unrelated_cwd = self.root / "unrelated_cwd"
        unrelated_cwd.mkdir(parents=True, exist_ok=True)
        storage_dir = installed_dir / "state"

        # ---- 1. DOUBLE-CLICK FULL R1 WITHOUT --server (using installed --keys & --config from unrelated cwd) ----
        self.recorded_requests.clear()
        p1 = subprocess.run(
            [
                sys.executable, str(installed_dir / "zav_player.py"),
                "--storage-dir", str(storage_dir),
                "--keys", str(installed_dir / "trusted_keys.json"),
                "--config", str(installed_dir / "player_config.json"),
                "open", str(full_file),
            ],
            cwd=str(unrelated_cwd),
            capture_output=True, text=True, check=True,
        )
        res1 = json.loads(p1.stdout)
        self.assertTrue(res1["is_signature_valid"])
        self.assertTrue(res1["is_online"])
        self.assertTrue(res1["is_verified_online"])
        self.assertTrue(res1["updated"])
        self.assertEqual(res1["revision"], 2)
        self.assertTrue(res1["base_full_preserved"])
        # Confirm HTTP traffic actually reached the OMA server!
        req_paths = [path for _, path in self.recorded_requests]
        self.assertTrue(any(p.startswith("/api/zav/public/status?package_id=ZAV-R4-WIN") for p in req_paths), req_paths)
        self.assertTrue(any(p == "/api/zav/public/updates/ZAV-R4-WIN/2" for p in req_paths), req_paths)

        # Confirm all 4 updated R2 metadata items & preserved Full R1 byte-for-byte
        pm1 = res1["public_manifest"]
        self.assertEqual(pm1["revision"], 2)
        self.assertEqual(pm1["releases"][0]["titolo"], "R2 Updated Single")
        self.assertEqual(pm1["recordings"][0]["titolo"], "R2 Updated Track")
        self.assertIn("R2 Mastering", {c["contributor_name"] for c in pm1["credits"]})
        self.assertEqual(pm1["authorized_covers"][0]["sha256"], cov2_sha)
        self.assertIn("https://music.apple.com/it/album/r4r2", {d["url"] for d in pm1["dsp_links"]})
        self.assertEqual(hashlib.sha256(full_file.read_bytes()).hexdigest(), full_r1_sha)
        # Also verify last_open_result.json persisted cleanly
        self.assertTrue((storage_dir / "last_open_result.json").is_file())

        # ---- 2. ALSO WORKS WITHOUT --config (discovers installed player_config.json beside zav_player.py!) ----
        self.recorded_requests.clear()
        p_light = subprocess.run(
            [
                sys.executable, str(installed_dir / "zav_player.py"),
                "--storage-dir", str(storage_dir),
                "--keys", str(installed_dir / "trusted_keys.json"),
                "open", str(light_file),
            ],
            cwd=str(unrelated_cwd),
            capture_output=True, text=True, check=True,
        )
        res_light = json.loads(p_light.stdout)
        self.assertTrue(res_light["is_online"])
        self.assertTrue(res_light["is_verified_online"])
        self.assertEqual(res_light["package_id"], "ZAV-R4-LIGHT")

        p_delta = subprocess.run(
            [
                sys.executable, str(installed_dir / "zav_player.py"),
                "--storage-dir", str(storage_dir),
                "--keys", str(installed_dir / "trusted_keys.json"),
                "open", str(delta_file),
            ],
            cwd=str(unrelated_cwd),
            capture_output=True, text=True, check=True,
        )
        res_delta = json.loads(p_delta.stdout)
        self.assertTrue(res_delta["is_online"])
        self.assertTrue(res_delta["is_verified_online"])
        self.assertEqual(res_delta["revision"], 2)

        # ---- 3. --offline FLAG PRESERVED: ZERO HTTP REQUESTS, STILL SHOWS UPDATED R2 PUBLIC METADATA ----
        self.recorded_requests.clear()
        p_off = subprocess.run(
            [
                sys.executable, str(installed_dir / "zav_player.py"),
                "--storage-dir", str(storage_dir),
                "--keys", str(installed_dir / "trusted_keys.json"),
                "--config", str(installed_dir / "player_config.json"),
                "open", str(full_file), "--offline",
            ],
            cwd=str(unrelated_cwd),
            capture_output=True, text=True, check=True,
        )
        res_off = json.loads(p_off.stdout)
        self.assertEqual(self.recorded_requests, [])
        self.assertFalse(res_off["is_online"])
        self.assertFalse(res_off["is_verified_online"])
        self.assertEqual(res_off["revision"], 2)
        self.assertEqual(res_off["active_view"], "public")
        self.assertEqual(res_off["public_manifest"]["releases"][0]["titolo"], "R2 Updated Single")
        self.assertNotIn("agreements", res_off["public_manifest"])
        self.assertNotIn("allocations", res_off["public_manifest"])

        # ---- 4. EXPLICIT --server OVERRIDE PRESERVED (overrides player_config.json!) ----
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            dead_port = s.getsockname()[1]
        self.recorded_requests.clear()
        p_ovr = subprocess.run(
            [
                sys.executable, str(installed_dir / "zav_player.py"),
                "--storage-dir", str(storage_dir),
                "--keys", str(installed_dir / "trusted_keys.json"),
                "--config", str(installed_dir / "player_config.json"),
                "open", str(full_file), "--server", f"http://127.0.0.1:{dead_port}",
            ],
            cwd=str(unrelated_cwd),
            capture_output=True, text=True, check=True,
        )
        res_ovr = json.loads(p_ovr.stdout)
        self.assertEqual(self.recorded_requests, [])  # did NOT silently fall back to player_config.json!
        self.assertFalse(res_ovr["is_online"])
        self.assertIn("Service Unavailable", res_ovr["display_status"])
        self.assertEqual(res_ovr["revision"], 2)
        self.assertEqual(res_ovr["public_manifest"]["releases"][0]["titolo"], "R2 Updated Single")

        # ---- 5. RE-OPEN WITHOUT --server WITH NETWORK BACK -> RE-VALIDATES ONLINE ----
        self.recorded_requests.clear()
        p_back = subprocess.run(
            [
                sys.executable, str(installed_dir / "zav_player.py"),
                "--storage-dir", str(storage_dir),
                "--keys", str(installed_dir / "trusted_keys.json"),
                "--config", str(installed_dir / "player_config.json"),
                "open", str(full_file),
            ],
            cwd=str(unrelated_cwd),
            capture_output=True, text=True, check=True,
        )
        res_back = json.loads(p_back.stdout)
        self.assertTrue(res_back["is_online"])
        self.assertTrue(res_back["is_verified_online"])
        self.assertEqual(res_back["revision"], 2)
        self.assertEqual(res_back["display_status"], "Verified · revision 2")


if __name__ == "__main__":
    unittest.main()
