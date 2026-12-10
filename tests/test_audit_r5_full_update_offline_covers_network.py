"""
Astra Round-5 Remediation Acceptance & Rejection Suite (PR #4 #issuecomment-7581192635):
  1. Next revision is a Full package (R1 Full -> R2 Delta -> R3 Full):
     - Anonymous visitor respects public_update_url=None / latest_package_type='full',
       does NOT hit /api/zav/public/updates/.../3, exits 0 with zero traceback, keeps
       verified R2 public copy + base Full R1 intact, distinguishes local vs latest rev,
       and refreshes last_open_result.json.
     - Server still enforces HTTP 403 on GET /api/zav/public/updates/<pkg>/3.
     - Authenticated user WITHOUT permission gets controlled HTTP 403 handling (exit 0,
       zero traceback, update_status='authorization_denied', local R2 copy preserved).
     - Authorized rightsholder upgrades cleanly to Full R3 and decrypts updated R3 WAV
       master byte-for-byte.
  2. Offline Verified Public Cover Art embedded in Ed25519-signed archive inventory:
     - Full R1 (.zav), Light R1 (.zavlight), and Delta R2 (.zavdelta) embed authorized
       public cover JPEG bytes under public/covers/<release_id>.jpg.
     - Clean offline player (zero network, zero catalog access) verifies hash, decodes
       pixel data, and switches cover R1 (blue) -> R2 (green) -> Rollback R1 (blue).
     - Unauthorized cover is NEVER embedded or extracted; tampered cover byte inside
       archive fails closed (is_signature_valid=False, zero extraction); legacy archive
       without embedded cover opens cleanly with available_offline=False.
  3. Controlled network error handling on all 4 `private-read` resource types:
     - Distinct `status='service_unreachable'` (http_status=None, is_online=False,
       empty stderr, zero traceback) vs `status='access_denied'` (http_status=403).
     - Verifies zero tokens and zero private payloads stored anywhere in player storage.
"""
import base64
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
from zav.packager import ZavKeyService, ZavPackager


def _make_cover(rgb) -> bytes:
    img = Image.new("RGB", (600, 600), rgb)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=92)
    return out.getvalue()


class AuditR5FullUpdateCoversAndNetworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "audit_r5.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        cls.recorded_requests = []

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {
            "op.r5@oma.internal": "OpR5_!2026",
            "rh.r5@oma.internal": "RhR5_!2026",
            "other.r5@oma.internal": "OtherR5_!2026",
            "norights.r5@oma.internal": "NoRightsR5_!2026",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        with closing(sqlite3.connect(cls.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                for uid in cls.passwords:
                    conn.execute(
                        "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:r5', ?, 0)",
                        (uid, f"sub|{uid}"),
                    )
                conn.execute("INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'op.r5@oma.internal', 'catalog_manager')")
                conn.executemany(
                    "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES (?, 'C-00001', ?, ?, ?, 1)",
                    [
                        ("S-R5-OP", "R5 Label Owner", "00551122331", "Produttore,Editore"),
                        ("S-R5-RH", "R5 Authorized Rightsholder", "00551122332", "Autore,Produttore"),
                        ("S-R5-OTHER", "R5 Unrelated Subject", "00551122333", "Autore"),
                    ],
                )
                conn.executemany(
                    """INSERT INTO zav_account_representations (
                        rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                    ) VALUES (?, 'C-00001', ?, ?, ?, 1, 'active', ?, '2025-01-01', NULL)""",
                    [
                        ("REP-R5-OP", "op.r5@oma.internal", "S-R5-OP", "operator", "1" * 64),
                        ("REP-R5-RH", "rh.r5@oma.internal", "S-R5-RH", "rightsholder", "2" * 64),
                        ("REP-R5-OT", "other.r5@oma.internal", "S-R5-OTHER", "rightsholder", "3" * 64),
                    ],
                )
                conn.execute("INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES ('W-R5-01', 'C-00001', 'R5 Public Work', 'T8950000001', 'SIAE-R5-01', 'SIAE', 'IT', 'Pronta', 1)")
                conn.execute("INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-R5-01', 'S-R5-OP', 'E', 'ownership', '', 5000, 5000, 5000)")
                conn.execute("INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-R5-01', 'S-R5-RH', 'CA', 'ownership', '', 5000, 5000, 5000)")
                conn.execute(
                    """INSERT INTO recordings (
                        registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                        titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                        etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                    ) VALUES ('R-R5-01', 'CAT-00001', 'C-00001', 'ITR502600001', 'ITR502600001',
                              'R5 Track R1', 'Original', 'S-R5-RH', 'R5 Artist', 180, 'Audio', 'IT',
                              'R5 Label', 2026, '2026 R5 Label', 'Pronto', 1, 0, 1)"""
                )
                conn.execute("INSERT INTO recording_works (cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato, verificatore) VALUES ('C-00001', 'R-R5-01', 'W-R5-01', 1, 'Incisione', 'Test', 'Verificato', 'OMA')")
                conn.executemany(
                    "INSERT INTO releases (uscita_id, cliente_id, formato, titolo, upc_ean, etichetta, data_uscita, stato_ddex, version) VALUES (?, 'C-00001', 'Singolo', ?, ?, 'R5 Label', '2026-06-01', 'Pronto', 1)",
                    [
                        ("U-R5-01", "R5 Single R1", "8089500000011"),
                        ("U-R5-UNAUTH", "R5 Unauth Cover Single", "8089500000028"),
                    ],
                )
                conn.executemany(
                    "INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-00001', ?, 1, 1, 'R-R5-01')",
                    [("U-R5-01",), ("U-R5-UNAUTH",)],
                )
                for sid in ("S-R5-OP", "S-R5-RH"):
                    for cap in ("deliver", "download_original"):
                        conn.execute(
                            "INSERT INTO zav_master_permissions VALUES ('C-00001', ?, 'R-R5-01', 'WORLDWIDE', ?, '2025-01-01', NULL, ?)",
                            (sid, cap, "4" * 64),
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

    def _login(self, uid):
        data = json.dumps({"user_id": uid, "password": self.passwords[uid]}).encode()
        req = urllib.request.Request(f"{self.base_url}/api/auth/login", data=data, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode())["token"]

    def _hdr(self, uid, subject=None):
        h = {"Authorization": f"Bearer {self._login(uid)}", "X-OMA-Client": "C-00001"}
        if subject:
            h["X-OMA-Subject"] = subject
        return h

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
            raw = e.read().decode("utf-8", errors="replace")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"raw": raw}

    def test_r5_full_update_handling_offline_verified_covers_and_private_read_network_errors(self):
        hdr_op = self._hdr("op.r5@oma.internal", subject="S-R5-OP")
        hdr_rh = self._hdr("rh.r5@oma.internal", subject="S-R5-RH")
        tok_rh = self._login("rh.r5@oma.internal")
        tok_other = self._login("other.r5@oma.internal")
        tok_norights = self._login("norights.r5@oma.internal")

        # 1. Upload master WAV R1, blue authorized cover cov1, unauthorized cover on U-R5-UNAUTH, contract PDF & accounting
        wav_r1 = make_wav_pcm(duration_samples=4410)
        wav_r1_sha = hashlib.sha256(wav_r1).hexdigest()
        self.assertEqual(self._req("POST", "/api/media?entity=recording&owner=R-R5-01&kind=audio&name=r5_m1.wav", raw_bytes=wav_r1, content_type="audio/wav", headers=hdr_op)[0], 201)

        cov1 = _make_cover((25, 65, 190))  # blue
        cov1_sha = hashlib.sha256(cov1).hexdigest()
        _, c1 = self._req("POST", "/api/media?entity=release&owner=U-R5-01&kind=artwork&name=r5_cov1.jpg", raw_bytes=cov1, content_type="image/jpeg", headers=hdr_op)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "authorize_artwork", "entity_type": "release", "entity_id": "U-R5-01",
            "file_id": c1["file_id"], "rights_holder_id": "S-R5-OP", "territories": "WORLDWIDE", "evidence_sha256": "a" * 64,
        }, headers=hdr_op)[0], 201)

        # Upload artwork on U-R5-UNAUTH WITHOUT authorizing it -> MUST NEVER be embedded!
        cov_unauth = _make_cover((220, 40, 40))
        self.assertEqual(self._req("POST", "/api/media?entity=release&owner=U-R5-UNAUTH&kind=artwork&name=unauth.jpg", raw_bytes=cov_unauth, content_type="image/jpeg", headers=hdr_op)[0], 201)

        pdf_secret = b"%PDF-1.7 R5 CONFIDENTIAL CONTRACT BYTES"
        pdf_sha = hashlib.sha256(pdf_secret).hexdigest()
        self.assertEqual(self._req("POST", "/api/zav/agreements", {
            "action": "propose", "agreement_id": "AGR-R5-01", "form_type": "ROY",
            "initiator_id": "S-R5-OP", "partner_id": "S-R5-RH",
            "effective_from": "2026-01-01", "effective_to": "2028-12-31",
            "terms": {"object_type": "work", "objects": ["W-R5-01"], "right_types": ["publishing_admin"], "territories": "WORLDWIDE"},
            "document_b64": base64.b64encode(pdf_secret).decode("ascii"), "filename": "r5_contract.pdf",
        }, headers=hdr_op)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/agreements", {"action": "accept", "agreement_id": "AGR-R5-01", "version": 1, "on_date": "2026-01-10"}, headers=hdr_rh)[0], 200)
        self.assertEqual(self._req("POST", "/api/zav/agreements", {
            "action": "grant_right", "grant_id": "GRT-R5-01", "agreement_id": "AGR-R5-01", "agreement_version": 1,
            "object_type": "work", "object_id": "W-R5-01", "right_type": "publishing_admin",
            "grantor_id": "S-R5-OP", "grantee_id": "S-R5-RH",
            "territory_scope": "WORLDWIDE", "territories_included": "WORLDWIDE",
            "share_percent": 50.0, "exclusive": False, "valid_from": "2026-01-01", "valid_to": "2028-12-31",
        }, headers=hdr_op)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/accounting", {"action": "register_split", "domain": "publishing", "object_type": "work", "object_id": "W-R5-01", "soggetto_id": "S-R5-RH", "territory": "IT", "share_bps": 10000, "valid_from": "2026-01-01", "valid_to": "2026-12-31"}, headers=hdr_op)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/accounting", {"action": "post_line", "domain": "publishing", "object_type": "work", "object_id": "W-R5-01", "territory": "IT", "periodo": "2026-06", "usage_date": "2026-06-15", "net_cents": 5100, "idempotency_key": "r5:stmt:1"}, headers=hdr_op)[0], 201)

        # Emit Full R1, Light R1, and Unauth-cover Light
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {"package_id": "ZAV-R5-MAIN", "package_type": "full", "release_ids": ["U-R5-01"], "work_ids": ["W-R5-01"], "territory": "IT"}, headers=hdr_op)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {"package_id": "ZAV-R5-LIGHT", "package_type": "light", "release_ids": ["U-R5-01"], "work_ids": ["W-R5-01"], "territory": "IT"}, headers=hdr_op)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {"package_id": "ZAV-R5-UNAUTH", "package_type": "light", "release_ids": ["U-R5-UNAUTH"], "work_ids": ["W-R5-01"], "territory": "IT"}, headers=hdr_op)[0], 201)

        # Mutate title + green authorized cover cov2, emit Delta R2
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE releases SET titolo='R5 Single R2 Delta' WHERE uscita_id='U-R5-01'")
            conn.commit()
        cov2 = _make_cover((30, 185, 90))  # green
        cov2_sha = hashlib.sha256(cov2).hexdigest()
        _, c2 = self._req("POST", "/api/media?entity=release&owner=U-R5-01&kind=artwork&name=r5_cov2.jpg", raw_bytes=cov2, content_type="image/jpeg", headers=hdr_op)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "authorize_artwork", "entity_type": "release", "entity_id": "U-R5-01",
            "file_id": c2["file_id"], "rights_holder_id": "S-R5-OP", "territories": "WORLDWIDE", "evidence_sha256": "b" * 64,
        }, headers=hdr_op)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {"package_id": "ZAV-R5-MAIN", "package_type": "delta", "release_ids": ["U-R5-01"], "work_ids": ["W-R5-01"], "territory": "IT"}, headers=hdr_op)[0], 201)

        # Verify embedded signed cover entries exist inside Full R1, Light R1, Delta R2, and NOT in Unauth Light!
        with closing(sqlite3.connect(self.db_path)) as conn:
            p_r1 = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-R5-MAIN' AND revision=1").fetchone()[0])
            p_r2 = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-R5-MAIN' AND revision=2").fetchone()[0])
            p_lt = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-R5-LIGHT' AND revision=1").fetchone()[0])
            p_un = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-R5-UNAUTH' AND revision=1").fetchone()[0])

        for path_arc, exp_sha in ((p_r1, cov1_sha), (p_lt, cov1_sha), (p_r2, cov2_sha)):
            with ZipFile(path_arc, "r") as zf:
                self.assertIn("public/covers/U-R5-01.jpg", zf.namelist())
                man = json.loads(zf.read("manifest.json"))
                self.assertEqual(man["archive_integrity"]["entries"]["public/covers/U-R5-01.jpg"], exp_sha)
                self.assertEqual(hashlib.sha256(zf.read("public/covers/U-R5-01.jpg")).hexdigest(), exp_sha)
        with ZipFile(p_un, "r") as zf:
            self.assertEqual([n for n in zf.namelist() if n.startswith("public/covers/")], [])

        # Build REAL Windows ZIP artifact and extract to clean machine folder (completely separate from catalog!)
        _, pub_keys = self._req("GET", "/api/zav/public/keys")
        dist_dir = self.root / "dist_r5"
        build_all_distributions(dist_dir, pub_keys, default_server_url=self.base_url)
        installed_dir = self.root / "clean_player"
        installed_dir.mkdir(parents=True, exist_ok=True)
        with ZipFile(dist_dir / "ZAV-Player-Windows.zip", "r") as zf:
            for fname in ("zav_player.py", "trusted_keys.json", "player_config.json"):
                (installed_dir / fname).write_bytes(zf.read(fname))

        storage_dir = self.root / "player_state"
        user_dir = self.root / "recipient_files"
        user_dir.mkdir(parents=True, exist_ok=True)
        full_copy = user_dir / "r5_full.zav"
        light_copy = user_dir / "r5_light.zavlight"
        unauth_copy = user_dir / "r5_unauth.zavlight"
        full_copy.write_bytes(p_r1.read_bytes())
        light_copy.write_bytes(p_lt.read_bytes())
        unauth_copy.write_bytes(p_un.read_bytes())
        full_r1_sha = hashlib.sha256(full_copy.read_bytes()).hexdigest()

        base_cli = [
            sys.executable, str(installed_dir / "zav_player.py"),
            "--storage-dir", str(storage_dir),
            "--keys", str(installed_dir / "trusted_keys.json"),
            "--config", str(installed_dir / "player_config.json"),
        ]

        # ---- PART A: OFFLINE COVER VERIFICATION (R1 -> R2 -> ROLLBACK R1 + UNAUTH + TAMPERED + LEGACY) ----
        # 1) Offline open Full R1 & Light R1 -> decodes BLUE cover (25, 65, 190) without network or catalog!
        p_off1 = subprocess.run(base_cli + ["open", str(full_copy), "--offline"], cwd=str(user_dir), capture_output=True, text=True, check=True)
        self.assertEqual(p_off1.stderr, "")
        r_off1 = json.loads(p_off1.stdout)
        self.assertEqual(len(r_off1["active_covers"]), 1)
        c_off1 = r_off1["active_covers"][0]
        self.assertTrue(c_off1["available_offline"] and c_off1["verified_offline"])
        self.assertEqual(c_off1["release_id"], "U-R5-01")
        self.assertEqual(c_off1["sha256"], cov1_sha)
        self.assertEqual((c_off1["width"], c_off1["height"]), (600, 600))
        with Image.open(c_off1["extracted_path"]) as im1:
            px1 = im1.getpixel((300, 300))
            self.assertGreater(px1[2], 150)  # blue channel dominant

        p_lt_off = subprocess.run(base_cli + ["open", str(light_copy), "--offline"], cwd=str(user_dir), capture_output=True, text=True, check=True)
        r_lt_off = json.loads(p_lt_off.stdout)
        self.assertTrue(r_lt_off["active_covers"][0]["verified_offline"])
        self.assertEqual(r_lt_off["active_covers"][0]["sha256"], cov1_sha)

        # Unauthorized cover light archive -> available_offline=False, zero extracted cover file!
        p_un_off = subprocess.run(base_cli + ["open", str(unauth_copy), "--offline"], cwd=str(user_dir), capture_output=True, text=True, check=True)
        r_un_off = json.loads(p_un_off.stdout)
        self.assertFalse(r_un_off["active_covers"][0]["authorized"])
        self.assertFalse(r_un_off["active_covers"][0]["available_offline"])
        self.assertIsNone(r_un_off["active_covers"][0]["extracted_path"])

        # 2) Online open Full R1 without --server -> updates to Delta R2 -> GREEN cover extracted & decoded offline!
        p_upd2 = subprocess.run(base_cli + ["open", str(full_copy)], cwd=str(user_dir), capture_output=True, text=True, check=True)
        self.assertEqual(p_upd2.stderr, "")
        r_upd2 = json.loads(p_upd2.stdout)
        self.assertEqual(r_upd2["revision"], 2)
        self.assertTrue(r_upd2["updated"])
        self.assertEqual(r_upd2["active_covers"][0]["sha256"], cov2_sha)
        with Image.open(r_upd2["active_covers"][0]["extracted_path"]) as im2:
            px2 = im2.getpixel((300, 300))
            self.assertGreater(px2[1], 150)  # green channel dominant!

        # 3) Rollback R2 -> R1 -> extracted cover IMMEDIATELY reverts to BLUE cov1 on disk!
        p_rb = subprocess.run(base_cli + ["rollback", str(full_copy)], cwd=str(user_dir), capture_output=True, text=True, check=True)
        r_rb = json.loads(p_rb.stdout)
        self.assertEqual(r_rb["active_revision"], 1)
        self.assertEqual(r_rb["active_covers"][0]["sha256"], cov1_sha)
        with Image.open(r_rb["active_covers"][0]["extracted_path"]) as im_rb:
            px_rb = im_rb.getpixel((300, 300))
            self.assertGreater(px_rb[2], 150)  # back to blue!

        # Re-apply R2 online so state is back at R2 for Part B
        p_re2 = subprocess.run(base_cli + ["open", str(full_copy)], cwd=str(user_dir), capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(p_re2.stdout)["revision"], 2)

        # 4) Tampered cover byte inside archive -> fail-closed (is_signature_valid=False), ZERO extraction!
        tampered = user_dir / "r5_tampered_cover.zav"
        with ZipFile(full_copy, "r") as zin, ZipFile(tampered, "w") as zout:
            for item in zin.infolist():
                raw_entry = zin.read(item.filename)
                if item.filename == "public/covers/U-R5-01.jpg":
                    raw_entry = raw_entry[:-4] + bytes([raw_entry[-4] ^ 0xFF]) + raw_entry[-3:]
                zout.writestr(item, raw_entry)
        tamp_storage = self.root / "tampered_state"
        p_tamp = subprocess.run(
            [sys.executable, str(installed_dir / "zav_player.py"), "--storage-dir", str(tamp_storage), "--keys", str(installed_dir / "trusted_keys.json"), "open", str(tampered), "--offline"],
            capture_output=True, text=True, check=True,
        )
        r_tamp = json.loads(p_tamp.stdout)
        self.assertFalse(r_tamp["is_signature_valid"])
        self.assertEqual(list(tamp_storage.rglob("*.jpg")), [])

        # 5) Legacy v2 archive WITHOUT embedded cover bytes -> opens cleanly, available_offline=False
        legacy_pkg = user_dir / "legacy_ref_only.zavlight"
        ks = ZavKeyService(storage_path=self.config_dir / "zav_issuer_keys.json")
        with closing(sqlite3.connect(self.db_path)) as conn:
            ZavPackager(ks, conn).emit_package(
                package_id="ZAV-R5-LEGACY-COVER", revision=1, previous_revision=None, client_id="C-00001",
                package_type="light",
                public_manifest={
                    "package_id": "ZAV-R5-LEGACY-COVER", "revision": 1, "profile": "zav-light",
                    "releases": [{"uscita_id": "U-R5-01", "titolo": "Legacy Release"}],
                    "authorized_covers": [{"entity_type": "release", "entity_id": "U-R5-01", "sha256": cov1_sha, "authorized": True}],
                },
                private_payload={"cliente_id": "C-00001"}, audio_assets={}, output_path=legacy_pkg,
            )
        p_leg = subprocess.run(base_cli + ["open", str(legacy_pkg), "--offline"], cwd=str(user_dir), capture_output=True, text=True, check=True)
        r_leg = json.loads(p_leg.stdout)
        self.assertTrue(r_leg["is_signature_valid"])
        self.assertFalse(r_leg["active_covers"][0]["available_offline"])

        # ---- PART B: NEXT REVISION IS FULL (R3 FULL) — VISITOR vs NO-RIGHTS vs AUTHORIZED RIGHTSHOLDER ----
        wav_r3 = make_wav_pcm(duration_samples=6615)
        wav_r3_sha = hashlib.sha256(wav_r3).hexdigest()
        self.assertNotEqual(wav_r1_sha, wav_r3_sha)
        self.assertEqual(self._req("POST", "/api/media?entity=recording&owner=R-R5-01&kind=audio&name=r5_m3.wav", raw_bytes=wav_r3, content_type="audio/wav", headers=hdr_op)[0], 201)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE releases SET titolo='R5 Single R3 Full Remaster' WHERE uscita_id='U-R5-01'")
            conn.commit()
        st_r3, r3_em = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-R5-MAIN", "package_type": "full",
            "release_ids": ["U-R5-01"], "work_ids": ["W-R5-01"], "territory": "IT",
        }, headers=hdr_op)
        self.assertEqual(st_r3, 201, r3_em)
        self.assertEqual(r3_em["revision"], 3)

        # Server still denies direct anonymous download of Full R3 with HTTP 403!
        st_pub3, _ = self._req("GET", "/api/zav/public/updates/ZAV-R5-MAIN/3")
        self.assertEqual(st_pub3, 403)

        # B1. VISITOR (anonymous, no token): reopens Full R1 from same state dir without --server -> exit 0, ZERO traceback, NO call to /public/updates/.../3!
        self.recorded_requests.clear()
        p_vis = subprocess.run(base_cli + ["open", str(full_copy)], cwd=str(user_dir), capture_output=True, text=True)
        self.assertEqual(p_vis.returncode, 0, p_vis.stderr)
        self.assertEqual(p_vis.stderr, "")
        self.assertFalse(any("/api/zav/public/updates/ZAV-R5-MAIN/3" in p for _, p in self.recorded_requests), self.recorded_requests)
        r_vis = json.loads(p_vis.stdout)
        self.assertTrue(r_vis["is_online"] and r_vis["is_signature_valid"] and r_vis["is_verified_online"])
        self.assertEqual(r_vis["revision"], 2)
        self.assertEqual(r_vis["latest_available_revision"], 3)
        self.assertEqual(r_vis["latest_package_type"], "full")
        self.assertTrue(r_vis["has_update"])
        self.assertFalse(r_vis["updated"])
        self.assertTrue(r_vis["update_requires_auth"])
        self.assertEqual(r_vis["update_status"], "auth_required")
        self.assertEqual(r_vis["public_manifest"]["releases"][0]["titolo"], "R5 Single R2 Delta")
        self.assertEqual(hashlib.sha256(full_copy.read_bytes()).hexdigest(), full_r1_sha)
        # last_open_result.json MUST be refreshed (not stale "Verified · revision 2"!)
        last_vis = json.loads((storage_dir / "last_open_result.json").read_text(encoding="utf-8"))
        self.assertEqual(last_vis["update_status"], "auth_required")
        self.assertEqual(last_vis["latest_available_revision"], 3)

        # B2. AUTHENTICATED USER WITHOUT PERMISSION: receives HTTP 403 cleanly, exit 0, zero traceback, local R2 copy preserved!
        p_no = subprocess.run(
            base_cli + ["open", str(full_copy), "--token", tok_norights, "--client", "C-00001"],
            cwd=str(user_dir), capture_output=True, text=True,
        )
        self.assertEqual(p_no.returncode, 0, p_no.stderr)
        self.assertEqual(p_no.stderr, "")
        r_no = json.loads(p_no.stdout)
        self.assertEqual(r_no["revision"], 2)
        self.assertEqual(r_no["latest_available_revision"], 3)
        self.assertFalse(r_no["updated"])
        self.assertTrue(r_no["update_requires_auth"])
        self.assertEqual(r_no["update_status"], "authorization_denied")
        self.assertEqual(r_no["update_http_status"], 403)
        self.assertEqual(hashlib.sha256(full_copy.read_bytes()).hexdigest(), full_r1_sha)

        # B3. AUTHORIZED RIGHTSHOLDER: upgrades cleanly to Full R3 & decrypts exact R3 WAV master!
        p_auth = subprocess.run(
            base_cli + ["open", str(full_copy), "--token", tok_rh, "--client", "C-00001"],
            cwd=str(user_dir), capture_output=True, text=True,
        )
        self.assertEqual(p_auth.returncode, 0, p_auth.stderr)
        self.assertEqual(p_auth.stderr, "")
        r_auth = json.loads(p_auth.stdout)
        self.assertEqual(r_auth["revision"], 3)
        self.assertEqual(r_auth["latest_available_revision"], 3)
        self.assertTrue(r_auth["updated"])
        self.assertEqual(r_auth["update_status"], "updated")
        self.assertEqual(r_auth["public_manifest"]["releases"][0]["titolo"], "R5 Single R3 Full Remaster")
        self.assertTrue(r_auth["base_full_preserved"])

        # Decrypt master directly from upgraded Full R3 archive on disk -> MUST match wav_r3 byte-for-byte!
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            out_buf = io.BytesIO()
            ZavPackager(ks, conn).stream_authorized_master(
                Path(r_auth["file_path"]), "rh.r5@oma.internal", "C-00001", "R-R5-01",
                r_auth["base_master_entries"][0], out_buf, territory="WORLDWIDE",
            )
            self.assertEqual(hashlib.sha256(out_buf.getvalue()).hexdigest(), wav_r3_sha)

        # ---- PART C: CONTROLLED NETWORK ERRORS ON ALL 4 `private-read` RESOURCE TYPES + ZERO LEAKS ----
        # Online authorized checks first (all 4 resource types)
        for rtype, rid, extra in (
            ("agreement_document", "AGR-R5-01", ["--version", "1"]),
            ("statement_extract", "S-R5-RH", ["--periodo", "2026-06"]),
            ("master_original", "R-R5-01", ["--territory", "WORLDWIDE"]),
            ("package_private", "ZAV-R5-MAIN", ["--version", "3"]),
        ):
            p_ok = subprocess.run(
                base_cli + ["private-read", "--token", tok_rh, "--client", "C-00001", "--subject", "S-R5-RH", "--resource-type", rtype, "--resource-id", rid] + extra,
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(p_ok.stderr, "")
            d_ok = json.loads(p_ok.stdout)
            self.assertTrue(d_ok["authorized"], d_ok)
            self.assertEqual(d_ok["status"], "authorized")
            if rtype == "agreement_document":
                self.assertEqual(d_ok["payload_sha256"], pdf_sha)
            elif rtype == "master_original":
                self.assertEqual(d_ok["payload_sha256"], wav_r3_sha)

        # Online HTTP 403 access_denied (distinct from service_unreachable!)
        p_403 = subprocess.run(
            base_cli + ["private-read", "--token", tok_other, "--client", "C-00001", "--subject", "S-R5-OTHER", "--resource-type", "agreement_document", "--resource-id", "AGR-R5-01", "--version", "1"],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(p_403.stderr, "")
        d_403 = json.loads(p_403.stdout)
        self.assertFalse(d_403["authorized"])
        self.assertEqual(d_403["status"], "access_denied")
        self.assertEqual(d_403["http_status"], 403)
        self.assertTrue(d_403["is_online"])

        # Unreachable server -> ALL 4 `private-read` commands exit 0, EMPTY stderr (zero traceback!), status='service_unreachable', http_status=None!
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            dead_port = s.getsockname()[1]
        dead_url = f"http://127.0.0.1:{dead_port}"
        out_probe = self.root / "should_not_exist.bin"

        for rtype, rid, extra in (
            ("agreement_document", "AGR-R5-01", ["--version", "1", "--output", str(out_probe)]),
            ("statement_extract", "S-R5-RH", ["--periodo", "2026-06"]),
            ("master_original", "R-R5-01", ["--territory", "WORLDWIDE", "--output", str(out_probe)]),
            ("package_private", "ZAV-R5-MAIN", ["--version", "3"]),
        ):
            p_unreach = subprocess.run(
                base_cli + ["private-read", "--server", dead_url, "--token", tok_rh, "--client", "C-00001", "--subject", "S-R5-RH", "--resource-type", rtype, "--resource-id", rid] + extra,
                capture_output=True, text=True,
            )
            self.assertEqual(p_unreach.returncode, 0, p_unreach.stderr)
            self.assertEqual(p_unreach.stderr, "")  # ZERO URLError traceback!
            d_un = json.loads(p_unreach.stdout)
            self.assertFalse(d_un["authorized"])
            self.assertEqual(d_un["status"], "service_unreachable")
            self.assertEqual(d_un["code"], "SERVICE_UNREACHABLE")
            self.assertFalse(d_un["is_online"])
            self.assertIsNone(d_un["http_status"])
            self.assertFalse(out_probe.exists())

        # ZERO private contents and ZERO auth tokens persisted anywhere inside storage_dir!
        for f in storage_dir.rglob("*"):
            if f.is_file():
                blob = f.read_bytes()
                self.assertNotIn(tok_rh.encode(), blob, f"Token leaked in {f}")
                self.assertNotIn(tok_norights.encode(), blob, f"Token leaked in {f}")
                self.assertNotIn(b"CONFIDENTIAL CONTRACT BYTES", blob, f"Private contract leaked in {f}")
                self.assertNotIn(b"5100", blob if f.suffix == ".json" else b"", f"Private statement leaked in {f}")


if __name__ == "__main__":
    unittest.main()
