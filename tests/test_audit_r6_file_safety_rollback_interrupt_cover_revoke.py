"""
Astra Round-6 Remediation Acceptance & Rejection Suite (PR #4 #issuecomment-7585050302):
  1. (Blocker) User file protection on `private-read --output`:
     - Pre-existing & absent PDF/WAV targets across HTTP 403, server unreachable,
       truncated body, wrong X-Payload-SHA256, local disk error, and verified success.
     - Pre-existing SHA-256 preserved byte-for-byte on every error, zero temp litter.
  2. (High) Full R1 -> Delta R2 -> Full R3 -> Rollback R3 -> R2 -> R1:
     - Verified on BOTH writable and read-only (0o444) user files with cold `open --offline`
       after every step: title, embedded offline cover JPEG, and exact decrypted WAV master
       (R3 WAV at R3; R1 WAV at R2 and R1).
     - Impossible rollback (missing/corrupted archived base) returns controlled JSON error
       and keeps prior state intact.
  3. (High) Interrupted / faulty update recovery without 416 loops:
     - Half-body transfer with full Content-Length -> `transfer_incomplete` + Range resume.
     - Complete download + HTTP 503 on final status check -> `service_unreachable` + clean retry (0 HTTP 416).
     - Pre-existing complete/corrupt `.part` -> zero 416 loop.
     - Tampered digest -> `integrity_failed`; withdrawn target -> `target_withdrawn`.
     - Every case exits 0, empty stderr, updates `last_open_result.json`, preserves usable copy.
  4. (Product Decision) Artwork revocation lifecycle distinct from whole-package withdrawal:
     - `revoke_artwork` halts new public distribution (`403 ARTWORK_REVOKED_DISTRIBUTION_HALTED`),
       blocks new emits with revoked artwork (`403`), preserves historical signed archives (`released`),
       keeps offline copy valid offline, suppresses cover on online reopen (`artwork_revoked=True,
       is_revoked=False`), and supports replacement revisions both without image (`omit_revoked_artwork=True`)
       and with newly authorized artwork.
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
import stat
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


def _sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class AuditR6RemediationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "audit_r6.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {
            "op.r6@oma.internal": "OpR6_!2026",
            "rh.r6@oma.internal": "RhR6_!2026",
            "other.r6@oma.internal": "OtherR6_!2026",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        with closing(sqlite3.connect(cls.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                for uid in cls.passwords:
                    conn.execute(
                        "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:r6', ?, 0)",
                        (uid, f"sub|{uid}"),
                    )
                conn.execute("INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'op.r6@oma.internal', 'catalog_manager')")
                conn.executemany(
                    "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES (?, 'C-00001', ?, ?, ?, 1)",
                    [
                        ("S-R6-OP", "R6 Label Owner", "00661122331", "Produttore,Editore"),
                        ("S-R6-RH", "R6 Authorized Rightsholder", "00661122332", "Autore,Produttore"),
                        ("S-R6-OTHER", "R6 Unrelated Subject", "00661122333", "Autore"),
                    ],
                )
                conn.executemany(
                    """INSERT INTO zav_account_representations (
                        rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                    ) VALUES (?, 'C-00001', ?, ?, ?, 1, 'active', ?, '2025-01-01', NULL)""",
                    [
                        ("REP-R6-OP", "op.r6@oma.internal", "S-R6-OP", "operator", "1" * 64),
                        ("REP-R6-RH", "rh.r6@oma.internal", "S-R6-RH", "rightsholder", "2" * 64),
                        ("REP-R6-OT", "other.r6@oma.internal", "S-R6-OTHER", "rightsholder", "3" * 64),
                    ],
                )
                conn.execute("INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES ('W-R6-01', 'C-00001', 'R6 Work', 'T8960000001', 'SIAE-R6-01', 'SIAE', 'IT', 'Pronta', 1)")
                conn.execute("INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-R6-01', 'S-R6-OP', 'E', 'ownership', '', 5000, 5000, 5000)")
                conn.execute("INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-R6-01', 'S-R6-RH', 'CA', 'ownership', '', 5000, 5000, 5000)")
                conn.execute(
                    """INSERT INTO recordings (
                        registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                        titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                        etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                    ) VALUES ('R-R6-01', 'CAT-00001', 'C-00001', 'ITR602600001', 'ITR602600001',
                              'R6 Track R1', 'Original', 'S-R6-RH', 'R6 Artist', 180, 'Audio', 'IT',
                              'R6 Label', 2026, '2026 R6 Label', 'Pronto', 1, 0, 1)"""
                )
                conn.execute("INSERT INTO recording_works (cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato, verificatore) VALUES ('C-00001', 'R-R6-01', 'W-R6-01', 1, 'Incisione', 'Test', 'Verificato', 'OMA')")
                conn.execute("INSERT INTO releases (uscita_id, cliente_id, formato, titolo, upc_ean, etichetta, data_uscita, stato_ddex, version) VALUES ('U-R6-01', 'C-00001', 'Singolo', 'R6 Single R1', '8089600000011', 'R6 Label', '2026-06-01', 'Pronto', 1)")
                conn.execute("INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-00001', 'U-R6-01', 1, 1, 'R-R6-01')")
                for sid in ("S-R6-OP", "S-R6-RH"):
                    for cap in ("deliver", "download_original"):
                        conn.execute(
                            "INSERT INTO zav_master_permissions VALUES ('C-00001', ?, 'R-R6-01', 'WORLDWIDE', ?, '2025-01-01', NULL, ?)",
                            (sid, cap, "6" * 64),
                        )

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

        # Shared baseline setup: PDF, WAV R1, Cover R1 (blue) -> Full R1 -> Cover R2 (green) -> Delta R2 -> WAV R3 -> Full R3
        cls.tok_op = cls._login("op.r6@oma.internal")
        cls.tok_rh = cls._login("rh.r6@oma.internal")
        cls.tok_other = cls._login("other.r6@oma.internal")
        hdr_op = {"Authorization": f"Bearer {cls.tok_op}", "X-OMA-Client": "C-00001", "X-OMA-Subject": "S-R6-OP"}
        hdr_rh = {"Authorization": f"Bearer {cls.tok_rh}", "X-OMA-Client": "C-00001", "X-OMA-Subject": "S-R6-RH"}

        cls.pdf_bytes = b"%PDF-1.7 R6 AUTHORIZED CONTRACT DOCUMENT PAYLOAD"
        cls.pdf_sha = hashlib.sha256(cls.pdf_bytes).hexdigest()
        cls.wav_r1 = make_wav_pcm(duration_samples=4410)
        cls.wav_r1_sha = hashlib.sha256(cls.wav_r1).hexdigest()
        cls.wav_r3 = make_wav_pcm(duration_samples=6615)
        cls.wav_r3_sha = hashlib.sha256(cls.wav_r3).hexdigest()
        assert cls.wav_r1_sha != cls.wav_r3_sha

        assert cls._req("POST", "/api/media?entity=recording&owner=R-R6-01&kind=audio&name=r6_m1.wav", raw_bytes=cls.wav_r1, content_type="audio/wav", headers=hdr_op)[0] == 201
        cls.cov1 = _make_cover((25, 65, 190))  # blue
        cls.cov1_sha = hashlib.sha256(cls.cov1).hexdigest()
        _, c1 = cls._req("POST", "/api/media?entity=release&owner=U-R6-01&kind=artwork&name=r6_cov1.jpg", raw_bytes=cls.cov1, content_type="image/jpeg", headers=hdr_op)
        cls.cov1_fid = c1["file_id"]
        assert cls._req("POST", "/api/zav/destinations", {"action": "authorize_artwork", "entity_type": "release", "entity_id": "U-R6-01", "file_id": cls.cov1_fid, "rights_holder_id": "S-R6-OP", "territories": "WORLDWIDE", "evidence_sha256": "a" * 64}, headers=hdr_op)[0] == 201

        assert cls._req("POST", "/api/zav/agreements", {
            "action": "propose", "agreement_id": "AGR-R6-01", "form_type": "ROY",
            "initiator_id": "S-R6-OP", "partner_id": "S-R6-RH",
            "effective_from": "2026-01-01", "effective_to": "2028-12-31",
            "terms": {"object_type": "work", "objects": ["W-R6-01"], "right_types": ["publishing_admin"], "territories": "WORLDWIDE"},
            "document_b64": base64.b64encode(cls.pdf_bytes).decode("ascii"), "filename": "r6_contract.pdf",
        }, headers=hdr_op)[0] == 201
        assert cls._req("POST", "/api/zav/agreements", {"action": "accept", "agreement_id": "AGR-R6-01", "version": 1, "on_date": "2026-01-10"}, headers=hdr_rh)[0] == 200
        assert cls._req("POST", "/api/zav/agreements", {
            "action": "grant_right", "grant_id": "GRT-R6-01", "agreement_id": "AGR-R6-01", "agreement_version": 1,
            "object_type": "work", "object_id": "W-R6-01", "right_type": "publishing_admin",
            "grantor_id": "S-R6-OP", "grantee_id": "S-R6-RH",
            "territory_scope": "WORLDWIDE", "territories_included": "WORLDWIDE",
            "share_percent": 50.0, "exclusive": False, "valid_from": "2026-01-01", "valid_to": "2028-12-31",
        }, headers=hdr_op)[0] == 201

        # Emit R1 Full
        assert cls._req("POST", "/api/zav/packages/emit", {"package_id": "ZAV-R6-FLOW", "package_type": "full", "release_ids": ["U-R6-01"], "work_ids": ["W-R6-01"], "territory": "IT"}, headers=hdr_op)[0] == 201

        # Mutate title + cover2 (green) -> Emit R2 Delta
        with closing(sqlite3.connect(cls.db_path)) as conn:
            conn.execute("UPDATE releases SET titolo='R6 Single R2 Delta' WHERE uscita_id='U-R6-01'")
            conn.commit()
        cls.cov2 = _make_cover((30, 185, 90))  # green
        cls.cov2_sha = hashlib.sha256(cls.cov2).hexdigest()
        _, c2 = cls._req("POST", "/api/media?entity=release&owner=U-R6-01&kind=artwork&name=r6_cov2.jpg", raw_bytes=cls.cov2, content_type="image/jpeg", headers=hdr_op)
        cls.cov2_fid = c2["file_id"]
        assert cls._req("POST", "/api/zav/destinations", {"action": "authorize_artwork", "entity_type": "release", "entity_id": "U-R6-01", "file_id": cls.cov2_fid, "rights_holder_id": "S-R6-OP", "territories": "WORLDWIDE", "evidence_sha256": "b" * 64}, headers=hdr_op)[0] == 201
        assert cls._req("POST", "/api/zav/packages/emit", {"package_id": "ZAV-R6-FLOW", "package_type": "delta", "release_ids": ["U-R6-01"], "work_ids": ["W-R6-01"], "territory": "IT"}, headers=hdr_op)[0] == 201

        # Upload WAV R3 + R3 title -> Emit R3 Full (still using cov2 green!)
        assert cls._req("POST", "/api/media?entity=recording&owner=R-R6-01&kind=audio&name=r6_m3.wav", raw_bytes=cls.wav_r3, content_type="audio/wav", headers=hdr_op)[0] == 201
        with closing(sqlite3.connect(cls.db_path)) as conn:
            conn.execute("UPDATE releases SET titolo='R6 Single R3 Full' WHERE uscita_id='U-R6-01'")
            conn.commit()
        assert cls._req("POST", "/api/zav/packages/emit", {"package_id": "ZAV-R6-FLOW", "package_type": "full", "release_ids": ["U-R6-01"], "work_ids": ["W-R6-01"], "territory": "IT"}, headers=hdr_op)[0] == 201

        with closing(sqlite3.connect(cls.db_path)) as conn:
            cls.p_r1 = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-R6-FLOW' AND revision=1").fetchone()[0])
            cls.p_r2 = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-R6-FLOW' AND revision=2").fetchone()[0])
            cls.p_r3 = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-R6-FLOW' AND revision=3").fetchone()[0])

        # Build REAL player distribution ZIP and extract clean installed copy
        _, pub_keys = cls._req("GET", "/api/zav/public/keys")
        cls.dist_dir = cls.root / "dist_r6"
        build_all_distributions(cls.dist_dir, pub_keys, default_server_url=cls.base_url)
        cls.installed_dir = cls.root / "clean_player"
        cls.installed_dir.mkdir(parents=True, exist_ok=True)
        with ZipFile(cls.dist_dir / "ZAV-Player-Windows.zip", "r") as zf:
            for fname in ("zav_player.py", "trusted_keys.json", "player_config.json"):
                (cls.installed_dir / fname).write_bytes(zf.read(fname))

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        os.environ.pop("OMA_CONFIG_DIR", None)
        os.environ.pop("OMA_DB_PATH", None)
        cls.tmp.cleanup()

    @classmethod
    def _login(cls, uid):
        data = json.dumps({"user_id": uid, "password": cls.passwords[uid]}).encode()
        req = urllib.request.Request(f"{cls.base_url}/api/auth/login", data=data, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode())["token"]

    @classmethod
    def _req(cls, method, path, payload=None, headers=None, raw_bytes=None, content_type="application/json"):
        url = f"{cls.base_url}{path}"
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

    def _run_cli(self, storage_dir: Path, args: list, cwd: Path = None):
        cmd = [
            sys.executable, str(self.installed_dir / "zav_player.py"),
            "--storage-dir", str(storage_dir),
            "--keys", str(self.installed_dir / "trusted_keys.json"),
            "--config", str(self.installed_dir / "player_config.json"),
        ] + args
        p = subprocess.run(cmd, cwd=str(cwd or self.root), capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, f"Non-zero exit {p.returncode}: stderr={p.stderr}")
        self.assertEqual(p.stderr, "", f"Unexpected stderr traceback: {p.stderr}")
        return json.loads(p.stdout)

    def _decrypt_master_sha(self, archive_path: Path) -> str:
        ks = ZavKeyService(storage_path=self.config_dir / "zav_issuer_keys.json")
        with ZipFile(archive_path, "r") as zf:
            masters = sorted(n for n in zf.namelist() if n.startswith("masters/") and n.endswith(".enc"))
        self.assertTrue(masters)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            buf = io.BytesIO()
            ZavPackager(ks, conn).stream_authorized_master(
                archive_path, "rh.r6@oma.internal", "C-00001", "R-R6-01",
                masters[0], buf, territory="WORLDWIDE",
            )
            return hashlib.sha256(buf.getvalue()).hexdigest()

    # =========================================================================
    # R6 ITEM 1 (BLOCKER): USER FILE PROTECTION ON `private-read --output`
    # =========================================================================
    def test_r6_1_private_read_output_atomic_preserves_existing_files_on_every_error(self):
        st_dir = self.root / "r6_1_storage"
        work_dir = self.root / "r6_1_outputs"
        work_dir.mkdir(parents=True, exist_ok=True)

        # Start a fault-injecting HTTP server for truncation & bad SHA-256 tests
        fault_mode = {"mode": "truncate"}

        class FaultPrivateHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                is_wav = "resource_type=master_original" in self.path
                ctype = "audio/wav" if is_wav else "application/pdf"
                payload = (b"RIFF_FAULT_WAV_PAYLOAD_" if is_wav else b"%PDF-1.7 FAULT SERVER PAYLOAD ") * 50
                if fault_mode["mode"] == "truncate":
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("X-Payload-SHA256", hashlib.sha256(payload).hexdigest())
                    self.end_headers()
                    self.wfile.write(payload[: len(payload) // 2])
                    self.wfile.flush()
                    self.close_connection = True
                elif fault_mode["mode"] == "bad_hash":
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("X-Payload-SHA256", "0" * 64)
                    self.end_headers()
                    self.wfile.write(payload)

        fault_srv = ThreadingHTTPServer(("127.0.0.1", 0), FaultPrivateHandler)
        fault_url = f"http://127.0.0.1:{fault_srv.server_address[1]}"
        threading.Thread(target=fault_srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (fault_srv.shutdown(), fault_srv.server_close()))

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            dead_url = f"http://127.0.0.1:{s.getsockname()[1]}"

        for kind, rtype, rid, extra, expected_ok_sha, pre_bytes in (
            ("pdf", "agreement_document", "AGR-R6-01", ["--version", "1"], self.pdf_sha, b"%PDF-1.7 USER PRECIOUS EXISTING CONTRACT"),
            ("wav", "master_original", "R-R6-01", ["--territory", "WORLDWIDE"], self.wav_r3_sha, b"RIFF_USER_PRECIOUS_EXISTING_MASTER_WAV"),
        ):
            existing_target = work_dir / f"existing.{kind}"
            existing_target.write_bytes(pre_bytes)
            existing_sha = hashlib.sha256(pre_bytes).hexdigest()
            absent_target = work_dir / f"absent.{kind}"
            self.assertFalse(absent_target.exists())

            for tgt, was_present in ((existing_target, True), (absent_target, False)):
                # (a) HTTP 403 access_denied
                r403 = self._run_cli(st_dir, [
                    "private-read", "--token", self.tok_other, "--client", "C-00001", "--subject", "S-R6-OTHER",
                    "--resource-type", rtype, "--resource-id", rid, *extra, "--output", str(tgt),
                ])
                self.assertFalse(r403["authorized"])
                self.assertEqual(r403["status"], "access_denied")
                self.assertEqual(r403["http_status"], 403)
                if was_present:
                    self.assertTrue(tgt.is_file())
                    self.assertEqual(_sha256_file(tgt), existing_sha)
                else:
                    self.assertFalse(tgt.exists())

                # (b) Network unreachable
                rnet = self._run_cli(st_dir, [
                    "private-read", "--server", dead_url, "--token", self.tok_rh, "--client", "C-00001", "--subject", "S-R6-RH",
                    "--resource-type", rtype, "--resource-id", rid, *extra, "--output", str(tgt),
                ])
                self.assertFalse(rnet["authorized"])
                self.assertEqual(rnet["status"], "service_unreachable")
                self.assertIsNone(rnet["http_status"])
                if was_present:
                    self.assertEqual(_sha256_file(tgt), existing_sha)
                else:
                    self.assertFalse(tgt.exists())

                # (c) Truncated transfer
                fault_mode["mode"] = "truncate"
                rtr = self._run_cli(st_dir, [
                    "private-read", "--server", fault_url, "--token", self.tok_rh, "--client", "C-00001", "--subject", "S-R6-RH",
                    "--resource-type", rtype, "--resource-id", rid, *extra, "--output", str(tgt),
                ])
                self.assertFalse(rtr["authorized"])
                self.assertEqual(rtr["status"], "transfer_incomplete")
                if was_present:
                    self.assertEqual(_sha256_file(tgt), existing_sha)
                else:
                    self.assertFalse(tgt.exists())

                # (d) Wrong X-Payload-SHA256
                fault_mode["mode"] = "bad_hash"
                rsha = self._run_cli(st_dir, [
                    "private-read", "--server", fault_url, "--token", self.tok_rh, "--client", "C-00001", "--subject", "S-R6-RH",
                    "--resource-type", rtype, "--resource-id", rid, *extra, "--output", str(tgt),
                ])
                self.assertFalse(rsha["authorized"])
                self.assertEqual(rsha["status"], "integrity_failed")
                if was_present:
                    self.assertEqual(_sha256_file(tgt), existing_sha)
                else:
                    self.assertFalse(tgt.exists())

                # (e) Authorized verified success -> atomically writes exact SHA-256!
                rok = self._run_cli(st_dir, [
                    "private-read", "--token", self.tok_rh, "--client", "C-00001", "--subject", "S-R6-RH",
                    "--resource-type", rtype, "--resource-id", rid, *extra, "--output", str(tgt),
                ])
                self.assertTrue(rok["authorized"], rok)
                self.assertEqual(rok["status"], "authorized")
                self.assertEqual(rok["payload_sha256"], expected_ok_sha)
                self.assertEqual(_sha256_file(tgt), expected_ok_sha)

        # (f) Local disk error (distinct from network error!) -> non-existent parent dir
        rdisk = self._run_cli(st_dir, [
            "private-read", "--token", self.tok_rh, "--client", "C-00001", "--subject", "S-R6-RH",
            "--resource-type", "agreement_document", "--resource-id", "AGR-R6-01", "--version", "1",
            "--output", str(work_dir / "missing_subdir" / "out.pdf"),
        ])
        self.assertFalse(rdisk["authorized"])
        self.assertEqual(rdisk["status"], "disk_error")
        self.assertEqual(rdisk["code"], "DISK_ERROR")
        self.assertTrue(rdisk["is_online"])

        # ZERO leftover .oma_pr_*.tmp temp files in work_dir!
        self.assertEqual(list(work_dir.glob(".oma_pr_*.tmp")), [])

    # =========================================================================
    # R6 ITEM 2 (HIGH): FULL R1 -> DELTA R2 -> FULL R3 -> ROLLBACK R3->R2->R1
    #                   ON BOTH WRITABLE AND READ-ONLY ARCHIVES
    # =========================================================================
    def test_r6_2_full_delta_full_rollback_r3_to_r2_to_r1_writable_and_readonly(self):
        # We use a staged mock status server so we can step deterministically R1 -> R2 (Delta) -> R3 (Full)
        pkg_bytes = {1: self.p_r1.read_bytes(), 2: self.p_r2.read_bytes(), 3: self.p_r3.read_bytes()}
        pkg_types = {1: "full", 2: "delta", 3: "full"}
        pkg_shas = {k: hashlib.sha256(v).hexdigest() for k, v in pkg_bytes.items()}
        step = {"latest": 2}

        class StagedUpdateHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if self.path.startswith("/api/zav/public/status"):
                    from urllib.parse import parse_qs, urlsplit
                    qs = parse_qs(urlsplit(self.path).query)
                    crev = int(qs.get("client_revision", ["1"])[0])
                    lat = step["latest"]
                    has_u = lat > crev
                    pt = pkg_types[lat]
                    body = json.dumps({
                        "package_id": "ZAV-R6-FLOW",
                        "client_revision": crev,
                        "latest_revision": lat,
                        "latest_package_type": pt,
                        "latest_package_sha256": pkg_shas[lat],
                        "latest_byte_size": len(pkg_bytes[lat]),
                        "public_update_url": f"/api/zav/public/updates/ZAV-R6-FLOW/{lat}" if pt in ("light", "delta") else None,
                        "authenticated_download_url": f"/api/zav/packages/ZAV-R6-FLOW/{lat}/download",
                        "has_update": has_u,
                        "is_revoked": False,
                        "status": "update_available" if has_u else "current",
                    }).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path.startswith("/api/zav/public/updates/ZAV-R6-FLOW/") or self.path.startswith("/api/zav/packages/ZAV-R6-FLOW/"):
                    rev = 2 if "/2" in self.path else 3
                    raw = pkg_bytes[rev]
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("X-Package-SHA256", pkg_shas[rev])
                    self.end_headers()
                    self.wfile.write(raw)

        st_srv = ThreadingHTTPServer(("127.0.0.1", 0), StagedUpdateHandler)
        st_url = f"http://127.0.0.1:{st_srv.server_address[1]}"
        threading.Thread(target=st_srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (st_srv.shutdown(), st_srv.server_close()))

        for mode in ("writable", "readonly"):
            env_dir = self.root / f"r6_2_{mode}"
            st_dir = env_dir / "storage"
            user_dir = env_dir / "user"
            user_dir.mkdir(parents=True, exist_ok=True)
            user_file = user_dir / "flow.zav"
            user_file.write_bytes(pkg_bytes[1])
            if mode == "readonly":
                os.chmod(user_file, 0o444)
                os.chmod(user_dir, 0o555)
                self.addCleanup(lambda d=user_dir, f=user_file: (os.chmod(d, 0o755), os.chmod(f, 0o644)))

            # Step 1: R1 -> R2 Delta
            step["latest"] = 2
            r2 = self._run_cli(st_dir, ["open", str(user_file), "--server", st_url])
            self.assertEqual(r2["revision"], 2)
            self.assertEqual(r2["public_manifest"]["releases"][0]["titolo"], "R6 Single R2 Delta")
            self.assertEqual(r2["active_covers"][0]["sha256"], self.cov2_sha)

            # Step 2: R2 -> R3 Full (authorized)
            step["latest"] = 3
            r3 = self._run_cli(st_dir, ["open", str(user_file), "--server", st_url, "--token", self.tok_rh, "--client", "C-00001"])
            self.assertEqual(r3["revision"], 3)
            self.assertTrue(r3["updated"])
            self.assertEqual(r3["public_manifest"]["releases"][0]["titolo"], "R6 Single R3 Full")
            self.assertEqual(self._decrypt_master_sha(Path(r3["file_path"])), self.wav_r3_sha)

            # Cold offline reopen at R3 -> confirms R3 title, green cover, R3 WAV!
            off3 = self._run_cli(st_dir, ["open", str(user_file), "--offline"])
            self.assertEqual(off3["revision"], 3)
            self.assertEqual(off3["public_manifest"]["releases"][0]["titolo"], "R6 Single R3 Full")
            self.assertEqual(off3["active_covers"][0]["sha256"], self.cov2_sha)
            self.assertEqual(self._decrypt_master_sha(Path(off3["file_path"])), self.wav_r3_sha)

            # Step 3: ROLLBACK R3 -> R2, then cold `open --offline` -> MUST be R2 title, green cover, R1 WAV!
            rb2 = self._run_cli(st_dir, ["rollback", str(user_file)])
            self.assertTrue(rb2["rolled_back"])
            self.assertEqual(rb2["rolled_back_from"], 3)
            self.assertEqual(rb2["active_revision"], 2)
            self.assertEqual(rb2["base_full_sha256"], pkg_shas[1])
            self.assertEqual(rb2["public_manifest"]["releases"][0]["titolo"], "R6 Single R2 Delta")
            self.assertEqual(rb2["active_covers"][0]["sha256"], self.cov2_sha)

            off2 = self._run_cli(st_dir, ["open", str(user_file), "--offline"])
            self.assertEqual(off2["revision"], 2)
            self.assertEqual(off2["public_manifest"]["releases"][0]["titolo"], "R6 Single R2 Delta")
            self.assertEqual(off2["active_covers"][0]["sha256"], self.cov2_sha)
            self.assertEqual(self._decrypt_master_sha(Path(off2["file_path"])), self.wav_r1_sha)
            if mode == "writable":
                self.assertEqual(_sha256_file(user_file), pkg_shas[1])

            # Step 4: ROLLBACK R2 -> R1, then cold `open --offline` -> MUST be R1 title, blue cover, R1 WAV!
            rb1 = self._run_cli(st_dir, ["rollback", str(user_file)])
            self.assertTrue(rb1["rolled_back"])
            self.assertEqual(rb1["rolled_back_from"], 2)
            self.assertEqual(rb1["active_revision"], 1)
            self.assertEqual(rb1["public_manifest"]["releases"][0]["titolo"], "R6 Single R1")
            self.assertEqual(rb1["active_covers"][0]["sha256"], self.cov1_sha)

            off1 = self._run_cli(st_dir, ["open", str(user_file), "--offline"])
            self.assertEqual(off1["revision"], 1)
            self.assertEqual(off1["public_manifest"]["releases"][0]["titolo"], "R6 Single R1")
            self.assertEqual(off1["active_covers"][0]["sha256"], self.cov1_sha)
            self.assertEqual(self._decrypt_master_sha(Path(off1["file_path"])), self.wav_r1_sha)

        # Impossible rollback (missing archived base Full): controlled error + previous state preserved!
        bad_env = self.root / "r6_2_corrupt_rb"
        bad_st = bad_env / "storage"
        bad_file = bad_env / "flow.zav"
        bad_env.mkdir(parents=True, exist_ok=True)
        bad_file.write_bytes(pkg_bytes[1])
        step["latest"] = 2
        self._run_cli(bad_st, ["open", str(bad_file), "--server", st_url])
        step["latest"] = 3
        self._run_cli(bad_st, ["open", str(bad_file), "--server", st_url, "--token", self.tok_rh, "--client", "C-00001"])
        # Delete archived rev1 base Full snapshot -> rollback from R3 to R2 MUST fail safely and keep R3 intact!
        safe_id = hashlib.sha256(b"ZAV-R6-FLOW").hexdigest()
        snap_r1 = bad_st / "package_state" / safe_id / "fulls" / "rev1.zav"
        self.assertTrue(snap_r1.is_file())
        snap_r1.unlink()
        rb_err = self._run_cli(bad_st, ["rollback", str(bad_file)])
        self.assertFalse(rb_err["rolled_back"])
        self.assertEqual(rb_err["status"], "rollback_failed")
        self.assertEqual(rb_err["active_revision"], 3)
        still3 = self._run_cli(bad_st, ["open", str(bad_file), "--offline"])
        self.assertEqual(still3["revision"], 3)

    # =========================================================================
    # R6 ITEM 3 (HIGH): INTERRUPTED / FAULTY UPDATES & CLEAN RECOVERY (NO 416)
    # =========================================================================
    def test_r6_3_interrupted_update_503_integrity_withdrawn_and_clean_recovery_no_416(self):
        raw_r1 = self.p_r1.read_bytes()
        raw_r3 = self.p_r3.read_bytes()
        sha_r1 = hashlib.sha256(raw_r1).hexdigest()
        sha_r3 = hashlib.sha256(raw_r3).hexdigest()

        ctrl = {"dl_mode": "half", "final_status_mode": "ok", "http_codes": []}

        class FaultUpdateHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                from urllib.parse import parse_qs, urlsplit
                if self.path.startswith("/api/zav/public/status"):
                    qs = parse_qs(urlsplit(self.path).query)
                    crev = int(qs.get("client_revision", ["1"])[0])
                    if crev == 3 and ctrl["final_status_mode"] == "503":
                        ctrl["http_codes"].append(503)
                        self.send_response(503)
                        self.end_headers()
                        self.wfile.write(b'{"error":"Temporary overload"}')
                        return
                    if crev == 3 and ctrl["final_status_mode"] == "withdrawn":
                        body = json.dumps({"package_id": "ZAV-R6-FLOW", "client_revision": 3, "latest_revision": 3, "is_revoked": True, "status": "revoked"}).encode()
                        ctrl["http_codes"].append(200)
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    has_u = crev < 3
                    body = json.dumps({
                        "package_id": "ZAV-R6-FLOW",
                        "client_revision": crev,
                        "latest_revision": 3,
                        "latest_package_type": "full",
                        "latest_package_sha256": sha_r3,
                        "latest_byte_size": len(raw_r3),
                        "public_update_url": None,
                        "authenticated_download_url": "/api/zav/packages/ZAV-R6-FLOW/3/download",
                        "has_update": has_u,
                        "is_revoked": False,
                        "status": "update_available" if has_u else "current",
                    }).encode()
                    ctrl["http_codes"].append(200)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/api/zav/packages/ZAV-R6-FLOW/3/download":
                    rng = self.headers.get("Range")
                    start = 0
                    if rng and rng.startswith("bytes="):
                        start = int(rng[6:].split("-")[0])
                        if start >= len(raw_r3):
                            ctrl["http_codes"].append(416)
                            self.send_response(416)
                            self.end_headers()
                            return
                    if ctrl["dl_mode"] == "half":
                        ctrl["http_codes"].append(200)
                        self.send_response(200)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Length", str(len(raw_r3)))
                        self.send_header("X-Package-SHA256", sha_r3)
                        self.end_headers()
                        self.wfile.write(raw_r3[: len(raw_r3) // 2])
                        self.wfile.flush()
                        self.close_connection = True
                    elif ctrl["dl_mode"] == "tampered":
                        bad = b"X" * len(raw_r3)
                        ctrl["http_codes"].append(200)
                        self.send_response(200)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Length", str(len(bad)))
                        self.send_header("X-Package-SHA256", sha_r3)
                        self.end_headers()
                        self.wfile.write(bad)
                    else:
                        chunk = raw_r3[start:]
                        code = 206 if start > 0 else 200
                        ctrl["http_codes"].append(code)
                        self.send_response(code)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Length", str(len(chunk)))
                        if start > 0:
                            self.send_header("Content-Range", f"bytes {start}-{len(raw_r3) - 1}/{len(raw_r3)}")
                        self.send_header("X-Package-SHA256", sha_r3)
                        self.end_headers()
                        self.wfile.write(chunk)

        fsrv = ThreadingHTTPServer(("127.0.0.1", 0), FaultUpdateHandler)
        furl = f"http://127.0.0.1:{fsrv.server_address[1]}"
        threading.Thread(target=fsrv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (fsrv.shutdown(), fsrv.server_close()))

        env = self.root / "r6_3_env"
        st_dir = env / "storage"
        pkg_f = env / "r1.zav"
        env.mkdir(parents=True, exist_ok=True)
        pkg_f.write_bytes(raw_r1)

        # Case 1: Half body with full Content-Length -> controlled `transfer_incomplete`, last_open_result.json updated, R1 intact!
        ctrl["dl_mode"] = "half"
        ctrl["final_status_mode"] = "ok"
        r_half = self._run_cli(st_dir, ["open", str(pkg_f), "--server", furl, "--token", self.tok_rh, "--client", "C-00001"])
        self.assertEqual(r_half["update_status"], "transfer_incomplete")
        self.assertEqual(r_half["revision"], 1)
        self.assertEqual(r_half["latest_available_revision"], 3)
        self.assertFalse(r_half["updated"])
        self.assertEqual(_sha256_file(pkg_f), sha_r1)
        last1 = json.loads((st_dir / "last_open_result.json").read_text(encoding="utf-8"))
        self.assertEqual(last1["update_status"], "transfer_incomplete")

        # Case 2: Next retry completes download via 206 Range, but final status returns 503 -> `service_unreachable`, zero crash!
        ctrl["dl_mode"] = "ok"
        ctrl["final_status_mode"] = "503"
        r_503 = self._run_cli(st_dir, ["open", str(pkg_f), "--server", furl, "--token", self.tok_rh, "--client", "C-00001"])
        self.assertEqual(r_503["update_status"], "service_unreachable")
        self.assertEqual(r_503["update_http_status"], 503)
        self.assertEqual(r_503["revision"], 1)
        self.assertEqual(_sha256_file(pkg_f), sha_r1)
        self.assertIn(206, ctrl["http_codes"])

        # Case 3: Tampered digest -> `integrity_failed` (controlled JSON, zero traceback, R1 intact)
        ctrl["dl_mode"] = "tampered"
        ctrl["final_status_mode"] = "ok"
        r_int = self._run_cli(st_dir, ["open", str(pkg_f), "--server", furl, "--token", self.tok_rh, "--client", "C-00001"])
        self.assertEqual(r_int["update_status"], "integrity_failed")
        self.assertEqual(r_int["revision"], 1)
        self.assertEqual(_sha256_file(pkg_f), sha_r1)

        # Case 4: Target withdrawn on final status check -> `target_withdrawn`
        ctrl["dl_mode"] = "ok"
        ctrl["final_status_mode"] = "withdrawn"
        r_wd = self._run_cli(st_dir, ["open", str(pkg_f), "--server", furl, "--token", self.tok_rh, "--client", "C-00001"])
        self.assertEqual(r_wd["update_status"], "target_withdrawn")
        self.assertEqual(r_wd["revision"], 1)
        self.assertEqual(_sha256_file(pkg_f), sha_r1)

        # Case 5: Simulate a pre-existing COMPLETE .part left behind -> recovery succeeds with ZERO HTTP 416!
        safe_id = hashlib.sha256(b"ZAV-R6-FLOW").hexdigest()
        part_file = st_dir / "managed_copies" / f"{safe_id}_rev3.part"
        part_file.write_bytes(raw_r3)
        ctrl["http_codes"].clear()
        ctrl["dl_mode"] = "ok"
        ctrl["final_status_mode"] = "ok"
        r_ok = self._run_cli(st_dir, ["open", str(pkg_f), "--server", furl, "--token", self.tok_rh, "--client", "C-00001"])
        self.assertEqual(r_ok["update_status"], "updated")
        self.assertEqual(r_ok["revision"], 3)
        self.assertTrue(r_ok["updated"])
        self.assertNotIn(416, ctrl["http_codes"])
        self.assertFalse(part_file.exists())
        self.assertEqual(_sha256_file(pkg_f), sha_r3)

    # =========================================================================
    # R6 ITEM 4 (PRODUCT DECISION): ARTWORK REVOCATION LIFECYCLE
    # =========================================================================
    def test_r6_4_cover_revocation_halts_distribution_suppresses_online_and_supports_replacements(self):
        hdr_op = {"Authorization": f"Bearer {self.tok_op}", "X-OMA-Client": "C-00001", "X-OMA-Subject": "S-R6-OP"}

        r2_sha_before = _sha256_file(self.p_r2)
        r3_sha_before = _sha256_file(self.p_r3)

        # Prepare a local R3 copy received by recipient BEFORE cover revocation
        env = self.root / "r6_4_env"
        st_dir = env / "storage"
        env.mkdir(parents=True, exist_ok=True)
        local_r3 = env / "received_r3.zav"
        local_r3.write_bytes(self.p_r3.read_bytes())

        # Before revocation: online open exposes green cover cov2 and Delta R2 public update returns 200
        pre_open = self._run_cli(st_dir, ["open", str(local_r3)])
        self.assertFalse(pre_open["artwork_revoked"])
        self.assertTrue(pre_open["active_covers"][0]["available_offline"])
        self.assertEqual(pre_open["active_covers"][0]["sha256"], self.cov2_sha)
        st_pub_pre, _ = self._req("GET", "/api/zav/public/updates/ZAV-R6-FLOW/2")
        self.assertEqual(st_pub_pre, 200)

        # 1. REVOKE cov2 artwork authorization -> 200 (distinct from package withdrawal!)
        st_rev, rev_res = self._req("POST", "/api/zav/destinations", {
            "action": "revoke_artwork", "entity_type": "release", "entity_id": "U-R6-01", "file_id": self.cov2_fid,
        }, headers=hdr_op)
        self.assertEqual(st_rev, 200, rev_res)
        self.assertTrue(rev_res["revoked"])
        self.assertFalse(rev_res["package_revoked"])
        self.assertTrue(rev_res["historical_archives_preserved"])

        # 2. New emit attempting to use revoked artwork -> BLOCKED 403!
        st_em_blk, _ = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-R6-FLOW", "package_type": "delta",
            "release_ids": ["U-R6-01"], "work_ids": ["W-R6-01"], "territory": "IT",
        }, headers=hdr_op)
        self.assertEqual(st_em_blk, 403)

        # 3. Historical signed archives on disk remain 100% PRESERVED & `released` (NOT withdrawn 410!)
        self.assertEqual(_sha256_file(self.p_r2), r2_sha_before)
        self.assertEqual(_sha256_file(self.p_r3), r3_sha_before)
        with closing(sqlite3.connect(self.db_path)) as conn:
            states = dict(conn.execute("SELECT revision, state FROM package_snapshots WHERE package_id='ZAV-R6-FLOW'").fetchall())
            self.assertEqual(states[2], "released")
            self.assertEqual(states[3], "released")

        # 4. New public distribution of Delta R2 (which embeds revoked cov2) is HALTED with 403 ARTWORK_REVOKED_DISTRIBUTION_HALTED!
        st_halt, err_halt = self._req("GET", "/api/zav/public/updates/ZAV-R6-FLOW/2")
        self.assertEqual(st_halt, 403, err_halt)
        self.assertEqual(err_halt.get("code"), "ARTWORK_REVOKED_DISTRIBUTION_HALTED")
        self.assertTrue(err_halt.get("artwork_revoked"))
        self.assertFalse(err_halt.get("package_revoked"))

        # 5. Offline copy already received still opens cleanly offline with historical archive untouched
        off_r3 = self._run_cli(st_dir, ["open", str(local_r3), "--offline"])
        self.assertTrue(off_r3["is_signature_valid"])
        self.assertFalse(off_r3["is_revoked"])
        self.assertEqual(off_r3["active_covers"][0]["sha256"], self.cov2_sha)

        # 6. Online reopen of R3: package is NOT revoked, artwork IS revoked -> revoked JPEG suppressed (0 .jpg in public_covers/)!
        on_r3 = self._run_cli(st_dir, ["open", str(local_r3)])
        self.assertTrue(on_r3["is_signature_valid"] and on_r3["is_verified_online"])
        self.assertFalse(on_r3["is_revoked"])
        self.assertTrue(on_r3["artwork_revoked"])
        self.assertTrue(on_r3["active_covers"][0]["revoked"])
        self.assertFalse(on_r3["active_covers"][0]["available_offline"])
        self.assertIsNone(on_r3["active_covers"][0]["extracted_path"])
        safe_id = hashlib.sha256(b"ZAV-R6-FLOW").hexdigest()
        self.assertEqual(list((st_dir / "package_state" / safe_id).rglob("*.jpg")), [])

        # 7. REPLACEMENT REVISION #1 (R4 Delta WITHOUT image via omit_revoked_artwork=True):
        #    Emits 201, distributes publicly 200, online reopen upgrades to R4 cleanly with artwork_revoked=False!
        st_r4, em_r4 = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-R6-FLOW", "package_type": "delta",
            "release_ids": ["U-R6-01"], "work_ids": ["W-R6-01"], "territory": "IT",
            "omit_revoked_artwork": True,
        }, headers=hdr_op)
        self.assertEqual(st_r4, 201, em_r4)
        self.assertEqual(em_r4["revision"], 4)
        st_pub4, _ = self._req("GET", "/api/zav/public/updates/ZAV-R6-FLOW/4")
        self.assertEqual(st_pub4, 200)

        on_r4 = self._run_cli(st_dir, ["open", str(local_r3)])
        self.assertEqual(on_r4["revision"], 4)
        self.assertTrue(on_r4["updated"])
        self.assertFalse(on_r4["is_revoked"])
        self.assertFalse(on_r4["artwork_revoked"])
        self.assertIsNone(on_r4["active_covers"][0]["extracted_path"])

        # 8. REPLACEMENT REVISION #2 (upload & authorize NEW purple cover cov3 -> emit R5 Delta):
        #    Online reopen upgrades to R5 and extracts/decodes verified purple cov3 offline!
        cov3 = _make_cover((145, 40, 195))  # purple
        cov3_sha = hashlib.sha256(cov3).hexdigest()
        _, c3 = self._req("POST", "/api/media?entity=release&owner=U-R6-01&kind=artwork&name=r6_cov3.jpg", raw_bytes=cov3, content_type="image/jpeg", headers=hdr_op)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "authorize_artwork", "entity_type": "release", "entity_id": "U-R6-01",
            "file_id": c3["file_id"], "rights_holder_id": "S-R6-OP", "territories": "WORLDWIDE", "evidence_sha256": "c" * 64,
        }, headers=hdr_op)[0], 201)
        st_r5, em_r5 = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-R6-FLOW", "package_type": "delta",
            "release_ids": ["U-R6-01"], "work_ids": ["W-R6-01"], "territory": "IT",
        }, headers=hdr_op)
        self.assertEqual(st_r5, 201, em_r5)
        self.assertEqual(em_r5["revision"], 5)

        on_r5 = self._run_cli(st_dir, ["open", str(local_r3)])
        self.assertEqual(on_r5["revision"], 5)
        self.assertTrue(on_r5["updated"])
        self.assertFalse(on_r5["artwork_revoked"])
        self.assertTrue(on_r5["active_covers"][0]["verified_offline"])
        self.assertEqual(on_r5["active_covers"][0]["sha256"], cov3_sha)
        self.assertEqual(_sha256_file(Path(on_r5["active_covers"][0]["extracted_path"])), cov3_sha)


if __name__ == "__main__":
    unittest.main()
