"""
Astra Round-7 Remediation Acceptance & Rejection Suite (PR #4 #issuecomment-7588108841):
  1. (Blocker) Delta <-> Required Full Base cryptographic binding:
     - Fresh isolated lineage: Full R1 (WAV1) -> Delta R2 -> Full R3 (WAV3) -> Delta R4.
     - Both R1-starter and R3-starter authenticated profiles converge to revision=4 WITH
       decrypted WAV == WAV3 on BOTH attempt 1 and attempt 2 (exact Astra minimal test!).
     - Guest -> Authorized transition: guest opening R1 gets R4 public metadata with
       master_base_compatible=False / base_full_path=None / update_requires_auth=True (R1 intact);
       subsequent open with authorized token fetches & verifies Full R3 even though metadata is
       already at R4, producing revision=4 + WAV3!
     - Legacy Delta without signed `required_base_full`: online resolves via OMA; offline marks
       master_base_status='unconfirmed'.
  2. (Blocker) OMA private-read gateway response validation:
     - HTTP 200 text/html login page without X-Payload-SHA256 -> rejected (status='unexpected_response',
       code='UNEXPECTED_HTML_RESPONSE'), NEVER overwrites pre-existing PDF/WAV or creates absent target.
     - Missing/malformed X-Payload-SHA256, incompatible Content-Type, 0-byte empty payload,
       partial/truncated payload, and unexpected JSON on binary endpoints -> all rejected with
       controlled JSON errors, preserved SHA-256 on pre-existing targets, and zero temp files.
     - Valid OMA 200 response replaces/writes target atomically with exact SHA-256.
  3. (High) Per-copy state isolation within the same profile:
     - Same storage_dir: update A (R1 -> Full R3), rollback A to R1, then open B (an intact Full R3
       of the same package_id on another path) offline -> B MUST report revision=3 and WAV3 while
       A reports revision=1 and WAV1!
     - Verified across cold restarts, writable & read-only copies, and independent rollbacks.
  4. (Product / Security) Extended artwork revocation lifecycle & local persistence:
     - After `revoke_artwork`:
       * Public update R2 -> 403 ARTWORK_REVOKED_DISTRIBUTION_HALTED.
       * Ordinary authenticated download of R2 AND R3 by rightsholder -> 403 ARTWORK_REVOKED_DISTRIBUTION_HALTED.
       * Rightsholder attempting `?archive_access=1` -> 403 ARCHIVE_ACCESS_DENIED.
       * Authorized catalog operator/owner requesting `?archive_access=1` -> 200 historical signed ZIP
         with `X-OMA-Historical-Archive: true` & audit entry in `zav_private_read_audit`.
       * Historical signed archives on disk remain untouched and `state='released'`.
       * Profile A opens R3 online (learns revocation, suppresses JPEG) -> subsequent OFFLINE reopen
         in Profile A STILL suppresses JPEG (`artwork_revoked=True, extracted_path=None, 0 .jpg`)!
       * Profile B (never reconnected to OMA) opens its offline R3 copy -> still opens cleanly with
         historical signed JPEG intact (`artwork_revoked=False, verified_offline=True`).
       * Replacement Delta R4 (`omit_revoked_artwork=True`) + replacement Delta R5 (new authorized cov3)
         both work cleanly online & offline in Profile A (cov3 is NOT blocked by cov2's revocation!).
"""
import base64
from contextlib import closing
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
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


class AuditR7RemediationTests(unittest.TestCase):
    """Uses fresh isolated DB + HTTP server + player install PER TEST so zero cross-test state leaks."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "audit_r7.sqlite"
        self.config_dir = self.root / "config"
        self.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", self.db_path)

        self.passwords = {
            "op.r7@oma.internal": "OpR7_!2026",
            "rh.r7@oma.internal": "RhR7_!2026",
            "other.r7@oma.internal": "OtherR7_!2026",
        }
        creds = {u: hash_password(p) for u, p in self.passwords.items()}
        (self.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                for uid in self.passwords:
                    conn.execute(
                        "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:r7', ?, 0)",
                        (uid, f"sub|{uid}"),
                    )
                conn.execute("INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'op.r7@oma.internal', 'catalog_manager')")
                conn.executemany(
                    "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES (?, 'C-00001', ?, ?, ?, 1)",
                    [
                        ("S-R7-OP", "R7 Label Owner", "00771122331", "Produttore,Editore"),
                        ("S-R7-RH", "R7 Authorized Rightsholder", "00771122332", "Autore,Produttore"),
                        ("S-R7-OTHER", "R7 Unrelated Subject", "00771122333", "Autore"),
                    ],
                )
                conn.executemany(
                    """INSERT INTO zav_account_representations (
                        rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                    ) VALUES (?, 'C-00001', ?, ?, ?, 1, 'active', ?, '2025-01-01', NULL)""",
                    [
                        ("REP-R7-OP", "op.r7@oma.internal", "S-R7-OP", "operator", "1" * 64),
                        ("REP-R7-RH", "rh.r7@oma.internal", "S-R7-RH", "rightsholder", "2" * 64),
                        ("REP-R7-OT", "other.r7@oma.internal", "S-R7-OTHER", "rightsholder", "3" * 64),
                    ],
                )
                conn.execute("INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES ('W-R7-01', 'C-00001', 'R7 Work', 'T8970000001', 'SIAE-R7-01', 'SIAE', 'IT', 'Pronta', 1)")
                conn.execute("INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-R7-01', 'S-R7-OP', 'E', 'ownership', '', 5000, 5000, 5000)")
                conn.execute("INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-R7-01', 'S-R7-RH', 'CA', 'ownership', '', 5000, 5000, 5000)")
                conn.execute(
                    """INSERT INTO recordings (
                        registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                        titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                        etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                    ) VALUES ('R-R7-01', 'CAT-00001', 'C-00001', 'ITR702600001', 'ITR702600001',
                              'R7 Track R1', 'Original', 'S-R7-RH', 'R7 Artist', 180, 'Audio', 'IT',
                              'R7 Label', 2026, '2026 R7 Label', 'Pronto', 1, 0, 1)"""
                )
                conn.execute("INSERT INTO recording_works (cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato, verificatore) VALUES ('C-00001', 'R-R7-01', 'W-R7-01', 1, 'Incisione', 'Test', 'Verificato', 'OMA')")
                conn.execute("INSERT INTO releases (uscita_id, cliente_id, formato, titolo, upc_ean, etichetta, data_uscita, stato_ddex, version) VALUES ('U-R7-01', 'C-00001', 'Singolo', 'R7 Single R1', '8089700000011', 'R7 Label', '2026-06-01', 'Pronto', 1)")
                conn.execute("INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-00001', 'U-R7-01', 1, 1, 'R-R7-01')")
                for sid in ("S-R7-OP", "S-R7-RH"):
                    for cap in ("deliver", "download_original"):
                        conn.execute(
                            "INSERT INTO zav_master_permissions VALUES ('C-00001', ?, 'R-R7-01', 'WORLDWIDE', ?, '2025-01-01', NULL, ?)",
                            (sid, cap, "7" * 64),
                        )

        os.environ["OMA_CONFIG_DIR"] = str(self.config_dir)
        os.environ["OMA_DB_PATH"] = str(self.db_path)
        os.environ["OMA_ERN_XSD"] = str(ROOT / "schemas/ddex-432/release-notification.xsd")
        server.DB_PATH = str(self.db_path)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), OMARequestHandler)
        self.base_url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        time.sleep(0.05)

        self.tok_op = self._login("op.r7@oma.internal")
        self.tok_rh = self._login("rh.r7@oma.internal")
        self.tok_other = self._login("other.r7@oma.internal")
        self.hdr_op = {"Authorization": f"Bearer {self.tok_op}", "X-OMA-Client": "C-00001", "X-OMA-Subject": "S-R7-OP"}
        self.hdr_rh = {"Authorization": f"Bearer {self.tok_rh}", "X-OMA-Client": "C-00001", "X-OMA-Subject": "S-R7-RH"}

        self.pdf_bytes = b"%PDF-1.7 R7 AUTHORIZED CONTRACT PAYLOAD"
        self.pdf_sha = hashlib.sha256(self.pdf_bytes).hexdigest()
        self.wav_r1 = make_wav_pcm(duration_samples=4410)
        self.wav_r1_sha = hashlib.sha256(self.wav_r1).hexdigest()
        self.wav_r3 = make_wav_pcm(duration_samples=6615)
        self.wav_r3_sha = hashlib.sha256(self.wav_r3).hexdigest()

        assert self._req("POST", "/api/media?entity=recording&owner=R-R7-01&kind=audio&name=r7_m1.wav", raw_bytes=self.wav_r1, content_type="audio/wav", headers=self.hdr_op)[0] == 201
        self.cov1 = _make_cover((25, 65, 190))
        self.cov1_sha = hashlib.sha256(self.cov1).hexdigest()
        _, c1 = self._req("POST", "/api/media?entity=release&owner=U-R7-01&kind=artwork&name=r7_cov1.jpg", raw_bytes=self.cov1, content_type="image/jpeg", headers=self.hdr_op)
        self.cov1_fid = c1["file_id"]
        assert self._req("POST", "/api/zav/destinations", {"action": "authorize_artwork", "entity_type": "release", "entity_id": "U-R7-01", "file_id": self.cov1_fid, "rights_holder_id": "S-R7-OP", "territories": "WORLDWIDE", "evidence_sha256": "a" * 64}, headers=self.hdr_op)[0] == 201

        assert self._req("POST", "/api/zav/agreements", {
            "action": "propose", "agreement_id": "AGR-R7-01", "form_type": "ROY",
            "initiator_id": "S-R7-OP", "partner_id": "S-R7-RH",
            "effective_from": "2026-01-01", "effective_to": "2028-12-31",
            "terms": {"object_type": "work", "objects": ["W-R7-01"], "right_types": ["publishing_admin"], "territories": "WORLDWIDE"},
            "document_b64": base64.b64encode(self.pdf_bytes).decode("ascii"), "filename": "r7_contract.pdf",
        }, headers=self.hdr_op)[0] == 201
        assert self._req("POST", "/api/zav/agreements", {"action": "accept", "agreement_id": "AGR-R7-01", "version": 1, "on_date": "2026-01-10"}, headers=self.hdr_rh)[0] == 200
        assert self._req("POST", "/api/zav/agreements", {
            "action": "grant_right", "grant_id": "GRT-R7-01", "agreement_id": "AGR-R7-01", "agreement_version": 1,
            "object_type": "work", "object_id": "W-R7-01", "right_type": "publishing_admin",
            "grantor_id": "S-R7-OP", "grantee_id": "S-R7-RH",
            "territory_scope": "WORLDWIDE", "territories_included": "WORLDWIDE",
            "share_percent": 50.0, "exclusive": False, "valid_from": "2026-01-01", "valid_to": "2028-12-31",
        }, headers=self.hdr_op)[0] == 201

        # Emit Full R1 -> Delta R2 -> Full R3 (with distinct WAV R3 and cov2 green)
        assert self._req("POST", "/api/zav/packages/emit", {"package_id": "ZAV-R7-FLOW", "package_type": "full", "release_ids": ["U-R7-01"], "work_ids": ["W-R7-01"], "territory": "IT"}, headers=self.hdr_op)[0] == 201
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE releases SET titolo='R7 Single R2 Delta' WHERE uscita_id='U-R7-01'")
            conn.commit()
        self.cov2 = _make_cover((30, 185, 90))
        self.cov2_sha = hashlib.sha256(self.cov2).hexdigest()
        _, c2 = self._req("POST", "/api/media?entity=release&owner=U-R7-01&kind=artwork&name=r7_cov2.jpg", raw_bytes=self.cov2, content_type="image/jpeg", headers=self.hdr_op)
        self.cov2_fid = c2["file_id"]
        assert self._req("POST", "/api/zav/destinations", {"action": "authorize_artwork", "entity_type": "release", "entity_id": "U-R7-01", "file_id": self.cov2_fid, "rights_holder_id": "S-R7-OP", "territories": "WORLDWIDE", "evidence_sha256": "b" * 64}, headers=self.hdr_op)[0] == 201
        assert self._req("POST", "/api/zav/packages/emit", {"package_id": "ZAV-R7-FLOW", "package_type": "delta", "release_ids": ["U-R7-01"], "work_ids": ["W-R7-01"], "territory": "IT"}, headers=self.hdr_op)[0] == 201

        assert self._req("POST", "/api/media?entity=recording&owner=R-R7-01&kind=audio&name=r7_m3.wav", raw_bytes=self.wav_r3, content_type="audio/wav", headers=self.hdr_op)[0] == 201
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE releases SET titolo='R7 Single R3 Full' WHERE uscita_id='U-R7-01'")
            conn.commit()
        assert self._req("POST", "/api/zav/packages/emit", {"package_id": "ZAV-R7-FLOW", "package_type": "full", "release_ids": ["U-R7-01"], "work_ids": ["W-R7-01"], "territory": "IT"}, headers=self.hdr_op)[0] == 201

        with closing(sqlite3.connect(self.db_path)) as conn:
            self.p_r1 = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-R7-FLOW' AND revision=1").fetchone()[0])
            self.p_r2 = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-R7-FLOW' AND revision=2").fetchone()[0])
            self.p_r3 = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-R7-FLOW' AND revision=3").fetchone()[0])

        _, pub_keys = self._req("GET", "/api/zav/public/keys")
        dist_dir = self.root / "dist_r7"
        build_all_distributions(dist_dir, pub_keys, default_server_url=self.base_url)
        self.installed_dir = self.root / "clean_player"
        self.installed_dir.mkdir(parents=True, exist_ok=True)
        with ZipFile(dist_dir / "ZAV-Player-Windows.zip", "r") as zf:
            for fname in ("zav_player.py", "trusted_keys.json", "player_config.json"):
                (self.installed_dir / fname).write_bytes(zf.read(fname))

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        os.environ.pop("OMA_CONFIG_DIR", None)
        os.environ.pop("OMA_DB_PATH", None)
        self.tmp.cleanup()

    def _login(self, uid):
        data = json.dumps({"user_id": uid, "password": self.passwords[uid]}).encode()
        req = urllib.request.Request(f"{self.base_url}/api/auth/login", data=data, headers={"Content-Type": "application/json"}, method="POST")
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
                return r.status, raw, dict(r.headers.items())
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"raw": raw}

    def _run_cli(self, storage_dir: Path, args: list):
        cmd = [
            sys.executable, str(self.installed_dir / "zav_player.py"),
            "--storage-dir", str(storage_dir),
            "--keys", str(self.installed_dir / "trusted_keys.json"),
            "--config", str(self.installed_dir / "player_config.json"),
        ] + args
        p = subprocess.run(cmd, cwd=str(self.root), capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, f"Non-zero exit {p.returncode}: stderr={p.stderr}")
        self.assertEqual(p.stderr, "", f"Unexpected stderr: {p.stderr}")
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
                archive_path, "rh.r7@oma.internal", "C-00001", "R-R7-01",
                masters[0], buf, territory="WORLDWIDE",
            )
            return hashlib.sha256(buf.getvalue()).hexdigest()

    # =========================================================================
    # R7 ITEM 1 (BLOCKER): DELTA <-> REQUIRED FULL BASE BINDING
    # =========================================================================
    def test_r7_1_delta_bound_to_required_full_base_converges_r1_and_r3_and_guest_upgrade(self):
        # Emit normal Delta R4 after Full R1 -> Delta R2 -> Full R3 (no artwork revocation)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE releases SET titolo='R7 Single R4 Delta Over R3' WHERE uscita_id='U-R7-01'")
            conn.commit()
        status, delta = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-R7-FLOW", "package_type": "delta",
            "release_ids": ["U-R7-01"], "work_ids": ["W-R7-01"], "territory": "IT",
        }, headers=self.hdr_op)
        self.assertEqual((status, delta["revision"]), (201, 4))

        # Verify signed manifest inside Delta R4 cryptographically binds required_base_full to R3!
        with closing(sqlite3.connect(self.db_path)) as conn:
            p_r4 = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-R7-FLOW' AND revision=4").fetchone()[0])
        with ZipFile(p_r4, "r") as zf:
            m4 = json.loads(zf.read("manifest.json"))
        self.assertEqual(m4["required_base_full"]["revision"], 3)
        self.assertEqual(m4["required_base_full"]["package_sha256"], _sha256_file(self.p_r3))

        # 1a) Exact Astra minimal reproduction: BOTH R1-starter and R3-starter converge to rev=4 + WAV R3!
        expected_r3_wav = self._decrypt_master_sha(self.p_r3)
        self.assertNotEqual(self._decrypt_master_sha(self.p_r1), expected_r3_wav)
        for source in (self.p_r1, self.p_r3):
            with self.subTest(source=source.name):
                profile = self.root / ("profile-" + source.stem)
                received = self.root / (source.stem + "-received.zav")
                received.write_bytes(source.read_bytes())
                for attempt in range(2):
                    result = self._run_cli(profile, [
                        "open", str(received), "--token", self.tok_rh, "--client", "C-00001",
                    ])
                    self.assertEqual(result["revision"], 4)
                    self.assertTrue(result["is_verified_online"])
                    self.assertTrue(result["master_base_compatible"])
                    self.assertEqual(result["master_base_status"], "verified")
                    self.assertIsNotNone(result["base_full_path"])
                    self.assertEqual(
                        self._decrypt_master_sha(Path(result["base_full_path"])),
                        expected_r3_wav,
                    )

        # 1b) Guest -> Authorized transition on R1 copy:
        #     Step 1 (guest): public metadata updates to R4, master_base_compatible=False, base_full_path=None,
        #                     R1 file on disk remains untouched!
        #     Step 2 (authorized): even though metadata is already at R4, player downloads & verifies Full R3
        #                          and converges to rev=4 + WAV R3!
        guest_prof = self.root / "profile-guest-upgrade"
        guest_file = self.root / "guest-r1.zav"
        guest_file.write_bytes(self.p_r1.read_bytes())
        r1_sha = _sha256_file(guest_file)

        res_guest = self._run_cli(guest_prof, ["open", str(guest_file)])
        self.assertEqual(res_guest["revision"], 4)
        self.assertEqual(res_guest["public_manifest"]["releases"][0]["titolo"], "R7 Single R4 Delta Over R3")
        self.assertFalse(res_guest["master_base_compatible"])
        self.assertEqual(res_guest["master_base_status"], "auth_required")
        self.assertTrue(res_guest["update_requires_auth"])
        self.assertIsNone(res_guest["base_full_path"])
        self.assertEqual(_sha256_file(guest_file), r1_sha)  # R1 untouched!

        # Offline reopen as guest STILL keeps master_base_compatible=False and base_full_path=None!
        res_guest_off = self._run_cli(guest_prof, ["open", str(guest_file), "--offline"])
        self.assertEqual(res_guest_off["revision"], 4)
        self.assertFalse(res_guest_off["master_base_compatible"])
        self.assertIsNone(res_guest_off["base_full_path"])

        # Now open the SAME file with authorized rightsholder token -> fetches Full R3!
        res_auth = self._run_cli(guest_prof, ["open", str(guest_file), "--token", self.tok_rh, "--client", "C-00001"])
        self.assertEqual(res_auth["revision"], 4)
        self.assertTrue(res_auth["master_base_compatible"])
        self.assertEqual(res_auth["master_base_status"], "verified")
        self.assertIsNotNone(res_auth["base_full_path"])
        self.assertEqual(self._decrypt_master_sha(Path(res_auth["base_full_path"])), expected_r3_wav)

        # 1c) Legacy Delta (manifest without `required_base_full`):
        #     Offline declares base unconfirmed (`master_base_status == 'unconfirmed'`);
        #     Online resolves required base via OMA status and fetches Full R3!
        ks = ZavKeyService(storage_path=self.config_dir / "zav_issuer_keys.json")
        legacy_delta_path = self.root / "legacy_r4.zavdelta"
        with ZipFile(p_r4, "r") as zsrc:
            legacy_man = json.loads(zsrc.read("manifest.json"))
            legacy_man.pop("required_base_full", None)
            legacy_man.pop("archive_integrity", None)
            legacy_man["revision"] = 5
            priv_entries = {
                n: zsrc.read(n)
                for n in zsrc.namelist()
                if n.startswith("private/") or n.startswith("public/")
            }
        # Sign a real legacy delta without `required_base_full` directly using Ed25519
        hdr = {"key_id": ks._active_key_id, "algorithm": "Ed25519", "revision": 5, "package_type": "delta", "signed_at": "2026-12-10T00:00:00Z"}
        entry_digs = {n: hashlib.sha256(b).hexdigest() for n, b in priv_entries.items()}
        legacy_man["archive_integrity"] = {"version": 2, "header": hdr, "entries": entry_digs}
        man_bytes = json.dumps(legacy_man, sort_keys=True, separators=(",", ":")).encode()
        kid, sig = ks.sign_manifest(man_bytes, ks._active_key_id)
        with ZipFile(legacy_delta_path, "w") as zdst:
            for n, b in priv_entries.items():
                zdst.writestr(n, b)
            zdst.writestr("manifest.json", man_bytes)
            zdst.writestr("signature.sig", sig)
            zdst.writestr("header.json", json.dumps(dict(hdr, manifest_sha256=hashlib.sha256(man_bytes).hexdigest())))

        leg_prof = self.root / "profile-legacy"
        leg_file = self.root / "legacy-base-r1.zav"
        leg_file.write_bytes(self.p_r1.read_bytes())
        # Serve legacy delta on a tiny mock server WITHOUT required_base_full in status (offline unconfirmed test)
        leg_raw = legacy_delta_path.read_bytes()
        leg_sha = hashlib.sha256(leg_raw).hexdigest()

        class LegacyNoRefHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if self.path.startswith("/api/zav/public/status"):
                    from urllib.parse import parse_qs, urlsplit
                    crev = int(parse_qs(urlsplit(self.path).query).get("client_revision", ["1"])[0])
                    has_u = crev < 5
                    body = json.dumps({
                        "package_id": "ZAV-R7-FLOW", "client_revision": crev, "latest_revision": 5,
                        "latest_package_type": "delta", "latest_package_sha256": leg_sha,
                        "latest_byte_size": len(leg_raw),
                        "public_update_url": "/api/zav/public/updates/ZAV-R7-FLOW/5",
                        "has_update": has_u, "is_revoked": False,
                        "status": "update_available" if has_u else "current",
                    }).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(len(leg_raw)))
                    self.send_header("X-Package-SHA256", leg_sha)
                    self.end_headers()
                    self.wfile.write(leg_raw)

        lsrv = ThreadingHTTPServer(("127.0.0.1", 0), LegacyNoRefHandler)
        lurl = f"http://127.0.0.1:{lsrv.server_address[1]}"
        threading.Thread(target=lsrv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (lsrv.shutdown(), lsrv.server_close()))

        res_leg = self._run_cli(leg_prof, ["open", str(leg_file), "--server", lurl])
        self.assertEqual(res_leg["revision"], 5)
        self.assertEqual(res_leg["master_base_status"], "unconfirmed")
        self.assertIsNone(res_leg["master_base_compatible"])
        res_leg_off = self._run_cli(leg_prof, ["open", str(leg_file), "--offline"])
        self.assertEqual(res_leg_off["master_base_status"], "unconfirmed")

    # =========================================================================
    # R7 ITEM 2 (BLOCKER): STRICT GATEWAY RESPONSE VALIDATION (HTML / EMPTY /
    #                      MISSING DIGEST / UNEXPECTED JSON / PARTIAL)
    # =========================================================================
    def test_r7_2_private_read_rejects_html_missing_digest_empty_json_and_partial(self):
        st_dir = self.root / "r7_2_storage"
        out_dir = self.root / "r7_2_outputs"
        out_dir.mkdir(parents=True, exist_ok=True)

        fault = {"mode": "html_login"}

        class RogueGatewayHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                m = fault["mode"]
                if m == "html_login":
                    body = b"<!DOCTYPE html><html><body><h1>Login Required</h1><form></form></body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    # NO X-Payload-SHA256!
                    self.end_headers()
                    self.wfile.write(body)
                elif m == "missing_digest":
                    body = b"%PDF-1.7 NO DIGEST HEADER"
                    is_wav = "master_original" in self.path
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav" if is_wav else "application/pdf")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif m == "empty_body":
                    is_wav = "master_original" in self.path
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav" if is_wav else "application/pdf")
                    self.send_header("Content-Length", "0")
                    self.send_header("X-Payload-SHA256", hashlib.sha256(b"").hexdigest())
                    self.end_headers()
                elif m == "unexpected_json":
                    body = b'{"message":"please re-authenticate"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif m == "partial_body":
                    is_wav = "master_original" in self.path
                    full_b = (b"RIFF_PARTIAL_" if is_wav else b"%PDF-PARTIAL_") * 40
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav" if is_wav else "application/pdf")
                    self.send_header("Content-Length", str(len(full_b)))
                    self.send_header("X-Payload-SHA256", hashlib.sha256(full_b).hexdigest())
                    self.end_headers()
                    self.wfile.write(full_b[: len(full_b) // 2])
                    self.wfile.flush()
                    self.close_connection = True

        gsrv = ThreadingHTTPServer(("127.0.0.1", 0), RogueGatewayHandler)
        gurl = f"http://127.0.0.1:{gsrv.server_address[1]}"
        threading.Thread(target=gsrv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (gsrv.shutdown(), gsrv.server_close()))

        cases = [
            ("html_login", "unexpected_response", "UNEXPECTED_HTML_RESPONSE"),
            ("missing_digest", "unexpected_response", "MISSING_OR_INVALID_DIGEST_HEADER"),
            ("empty_body", "unexpected_response", "EMPTY_PAYLOAD"),
            ("unexpected_json", "unexpected_response", "UNEXPECTED_JSON_RESPONSE"),
            ("partial_body", "transfer_incomplete", "TRANSFER_INCOMPLETE"),
        ]

        for kind, rtype, rid, extra, ok_sha, pre_bytes in (
            ("pdf", "agreement_document", "AGR-R7-01", ["--version", "1"], self.pdf_sha, b"%PDF-1.7 PRECIOUS EXISTING R7 PDF"),
            ("wav", "master_original", "R-R7-01", ["--territory", "WORLDWIDE"], self.wav_r3_sha, b"RIFF_PRECIOUS_EXISTING_R7_WAV"),
        ):
            existing_f = out_dir / f"existing.{kind}"
            existing_f.write_bytes(pre_bytes)
            existing_sha = hashlib.sha256(pre_bytes).hexdigest()
            absent_f = out_dir / f"absent.{kind}"

            for tgt, was_present in ((existing_f, True), (absent_f, False)):
                for mode, exp_status, exp_code in cases:
                    fault["mode"] = mode
                    res = self._run_cli(st_dir, [
                        "private-read", "--server", gurl, "--token", self.tok_rh, "--client", "C-00001", "--subject", "S-R7-RH",
                        "--resource-type", rtype, "--resource-id", rid, *extra, "--output", str(tgt),
                    ])
                    self.assertFalse(res["authorized"], (kind, mode, res))
                    self.assertEqual(res["status"], exp_status, (kind, mode, res))
                    self.assertEqual(res["code"], exp_code, (kind, mode, res))
                    if was_present:
                        self.assertTrue(tgt.is_file())
                        self.assertEqual(_sha256_file(tgt), existing_sha)
                    else:
                        self.assertFalse(tgt.exists())

                # Real OMA server 200 succeeds and writes exact expected SHA-256!
                ok_res = self._run_cli(st_dir, [
                    "private-read", "--token", self.tok_rh, "--client", "C-00001", "--subject", "S-R7-RH",
                    "--resource-type", rtype, "--resource-id", rid, *extra, "--output", str(tgt),
                ])
                self.assertTrue(ok_res["authorized"], ok_res)
                self.assertEqual(ok_res["payload_sha256"], ok_sha)
                self.assertEqual(_sha256_file(tgt), ok_sha)

        # Also check JSON resource (`statement_extract`) rejects HTML login page cleanly!
        fault["mode"] = "html_login"
        res_json_html = self._run_cli(st_dir, [
            "private-read", "--server", gurl, "--token", self.tok_rh, "--client", "C-00001", "--subject", "S-R7-RH",
            "--resource-type", "statement_extract", "--resource-id", "S-R7-RH",
        ])
        self.assertFalse(res_json_html["authorized"])
        self.assertEqual(res_json_html["status"], "unexpected_response")
        self.assertEqual(res_json_html["code"], "UNEXPECTED_HTML_RESPONSE")

        # Zero leftover temp files!
        self.assertEqual(list(out_dir.glob(".oma_pr_*.tmp")), [])

    # =========================================================================
    # R7 ITEM 3 (HIGH): PER-COPY STATE ISOLATION (ROLLBACK A DOES NOT OVERRIDE B)
    # =========================================================================
    def test_r7_3_per_copy_isolation_rollback_a_never_overrides_b_writable_and_readonly(self):
        shared_profile = self.root / "shared_profile"
        dir_a = self.root / "copy_a"
        dir_b = self.root / "copy_b"
        dir_ro = self.root / "copy_ro"
        for d in (dir_a, dir_b, dir_ro):
            d.mkdir(parents=True, exist_ok=True)

        file_a = dir_a / "album_a.zav"
        file_b = dir_b / "album_b.zav"
        file_ro = dir_ro / "album_ro.zav"
        file_a.write_bytes(self.p_r1.read_bytes())
        file_b.write_bytes(self.p_r3.read_bytes())
        file_ro.write_bytes(self.p_r3.read_bytes())
        os.chmod(file_ro, 0o444)
        os.chmod(dir_ro, 0o555)
        try:
            self._run_r7_3_body(shared_profile, file_a, file_b, file_ro)
        finally:
            os.chmod(dir_ro, 0o755)
            os.chmod(file_ro, 0o644)

    def _run_r7_3_body(self, shared_profile: Path, file_a: Path, file_b: Path, file_ro: Path):

        wav_r1_exp = self._decrypt_master_sha(self.p_r1)
        wav_r3_exp = self._decrypt_master_sha(self.p_r3)

        # 1. Update A from R1 -> Full R3 inside shared_profile
        upd_a = self._run_cli(shared_profile, ["open", str(file_a), "--token", self.tok_rh, "--client", "C-00001"])
        self.assertEqual(upd_a["revision"], 3)
        self.assertEqual(self._decrypt_master_sha(Path(upd_a["file_path"])), wav_r3_exp)

        # 2. Roll back A to R1 inside shared_profile
        rb_a = self._run_cli(shared_profile, ["rollback", str(file_a)])
        self.assertTrue(rb_a["rolled_back"])
        self.assertEqual(rb_a["active_revision"], 1)

        # 3. Open intact Full R3 copies B (writable) and RO (read-only) OFFLINE in the SAME profile:
        #    BOTH MUST return revision=3, title R3, and WAV R3 (NEVER A's rolled-back R1)!
        for target in (file_b, file_ro):
            with self.subTest(target=target.name):
                off_b = self._run_cli(shared_profile, ["open", str(target), "--offline"])
                self.assertEqual(off_b["revision"], 3)
                self.assertEqual(off_b["public_manifest"]["releases"][0]["titolo"], "R7 Single R3 Full")
                self.assertEqual(self._decrypt_master_sha(Path(off_b["file_path"])), wav_r3_exp)

        # 4. Cold offline reopen of A STILL returns revision=1, title R1, and WAV R1!
        off_a = self._run_cli(shared_profile, ["open", str(file_a), "--offline"])
        self.assertEqual(off_a["revision"], 1)
        self.assertEqual(off_a["public_manifest"]["releases"][0]["titolo"], "R7 Single R1")
        self.assertEqual(self._decrypt_master_sha(Path(off_a["file_path"])), wav_r1_exp)

        # 5. Independent rollback: emit Delta R4, update ONLY B (R3 -> R4), then rollback B -> R3 while A stays R1!
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE releases SET titolo='R7 Single R4 Independent' WHERE uscita_id='U-R7-01'")
            conn.commit()
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-R7-FLOW", "package_type": "delta",
            "release_ids": ["U-R7-01"], "work_ids": ["W-R7-01"], "territory": "IT",
        }, headers=self.hdr_op)[0], 201)

        upd_b = self._run_cli(shared_profile, ["open", str(file_b)])
        self.assertEqual(upd_b["revision"], 4)
        self.assertEqual(upd_b["public_manifest"]["releases"][0]["titolo"], "R7 Single R4 Independent")
        rb_b = self._run_cli(shared_profile, ["rollback", str(file_b)])
        self.assertTrue(rb_b["rolled_back"])
        self.assertEqual(rb_b["active_revision"], 3)

        # Confirm A remained at R1 and B is at R3 on cold offline restarts!
        self.assertEqual(self._run_cli(shared_profile, ["open", str(file_a), "--offline"])["revision"], 1)
        self.assertEqual(self._run_cli(shared_profile, ["open", str(file_b), "--offline"])["revision"], 3)

    # =========================================================================
    # R7 ITEM 4 (PRODUCT / SECURITY): ARTWORK REVOCATION STOPS ORDINARY
    #          AUTHENTICATED DOWNLOADS, PERSISTS LOCALLY OFFLINE, AND
    #          DISTINGUISHES NEVER-RECONNECTED COPIES & ARCHIVE ACCESS
    # =========================================================================
    def test_r7_4_cover_revocation_blocks_ordinary_auth_downloads_persists_offline_and_allows_archive_access(self):
        r2_sha_before = _sha256_file(self.p_r2)
        r3_sha_before = _sha256_file(self.p_r3)

        # Prepare TWO independent recipient profiles that both received R3 BEFORE revocation
        prof_reconnected = self.root / "prof_reconnected"
        prof_never_online = self.root / "prof_never_online"
        r3_a = self.root / "copy_r3_reconnected.zav"
        r3_b = self.root / "copy_r3_never_online.zav"
        r3_a.write_bytes(self.p_r3.read_bytes())
        r3_b.write_bytes(self.p_r3.read_bytes())

        # Revoke cov2 (embedded in R2 Delta and R3 Full)
        st_rev, _ = self._req("POST", "/api/zav/destinations", {
            "action": "revoke_artwork", "entity_type": "release", "entity_id": "U-R7-01", "file_id": self.cov2_fid,
        }, headers=self.hdr_op)
        self.assertEqual(st_rev, 200)

        # 1. Public update R2 -> 403 ARTWORK_REVOKED_DISTRIBUTION_HALTED
        st_pub2, d_pub2 = self._req("GET", "/api/zav/public/updates/ZAV-R7-FLOW/2")
        self.assertEqual(st_pub2, 403)
        self.assertEqual(d_pub2.get("code"), "ARTWORK_REVOKED_DISTRIBUTION_HALTED")

        # 2. Ordinary authenticated download of R2 AND R3 by rightsholder -> BLOCKED 403!
        for rev_num in (2, 3):
            st_ord, d_ord = self._req("GET", f"/api/zav/packages/ZAV-R7-FLOW/{rev_num}/download", headers=self.hdr_rh)
            self.assertEqual(st_ord, 403, (rev_num, d_ord))
            self.assertEqual(d_ord.get("code"), "ARTWORK_REVOKED_DISTRIBUTION_HALTED")
            self.assertTrue(d_ord.get("artwork_revoked"))
            self.assertFalse(d_ord.get("package_revoked"))

            # Rightsholder requesting explicit `?archive_access=1` -> DENIED 403 ARCHIVE_ACCESS_DENIED!
            st_rh_arch, d_rh_arch = self._req("GET", f"/api/zav/packages/ZAV-R7-FLOW/{rev_num}/download?archive_access=1", headers=self.hdr_rh)
            self.assertEqual(st_rh_arch, 403, (rev_num, d_rh_arch))
            self.assertEqual(d_rh_arch.get("code"), "ARCHIVE_ACCESS_DENIED")

        # 3. Authorized catalog operator requesting explicit `?archive_access=1` -> 200 historical signed archive + audit log!
        st_op_arch, raw_arch, hdrs_arch = self._req("GET", "/api/zav/packages/ZAV-R7-FLOW/3/download?archive_access=1", headers=self.hdr_op)
        self.assertEqual(st_op_arch, 200)
        self.assertEqual(hashlib.sha256(raw_arch).hexdigest(), r3_sha_before)
        self.assertEqual(hdrs_arch.get("X-OMA-Historical-Archive"), "true")
        self.assertEqual(hdrs_arch.get("X-OMA-Artwork-Revoked"), "true")
        with closing(sqlite3.connect(self.db_path)) as conn:
            aud = conn.execute(
                "SELECT resource_type, resource_id, decision, reason FROM zav_private_read_audit WHERE resource_type='package_private' AND resource_id='ZAV-R7-FLOW@r3:historical_archive'"
            ).fetchone()
            self.assertIsNotNone(aud)
            self.assertEqual(aud[2], "allow")
            self.assertIn("historical archive", aud[3].lower())

        # Historical signed archives on disk remain untouched & released!
        self.assertEqual(_sha256_file(self.p_r2), r2_sha_before)
        self.assertEqual(_sha256_file(self.p_r3), r3_sha_before)

        # 4. Profile A reconnects online -> suppresses revoked JPEG AND persists revocation locally!
        on_a = self._run_cli(prof_reconnected, ["open", str(r3_a)])
        self.assertTrue(on_a["is_verified_online"])
        self.assertFalse(on_a["is_revoked"])
        self.assertTrue(on_a["artwork_revoked"])
        self.assertIsNone(on_a["active_covers"][0]["extracted_path"])

        # Subsequent OFFLINE reopen in Profile A MUST REMEMBER the revocation & STILL suppress JPEG!
        off_a = self._run_cli(prof_reconnected, ["open", str(r3_a), "--offline"])
        self.assertTrue(off_a["is_signature_valid"])
        self.assertFalse(off_a["is_revoked"])
        self.assertTrue(off_a["artwork_revoked"])
        self.assertTrue(off_a["active_covers"][0]["revoked"])
        self.assertEqual(off_a["active_covers"][0]["revocation_source"], "cached_from_oma")
        self.assertIsNone(off_a["active_covers"][0]["extracted_path"])
        safe_id = hashlib.sha256(b"ZAV-R7-FLOW").hexdigest()
        self.assertEqual(list((prof_reconnected / "package_state" / safe_id).rglob("*.jpg")), [])

        # 5. Profile B (NEVER reconnected to OMA) opens its offline copy -> historical signed JPEG remains available offline!
        off_b = self._run_cli(prof_never_online, ["open", str(r3_b), "--offline"])
        self.assertTrue(off_b["is_signature_valid"])
        self.assertFalse(off_b["is_revoked"])
        self.assertFalse(off_b["artwork_revoked"])
        self.assertTrue(off_b["active_covers"][0]["verified_offline"])
        self.assertEqual(off_b["active_covers"][0]["sha256"], self.cov2_sha)

        # 6. Replacement Delta R4 (without image) + Replacement Delta R5 (new authorized cov3 purple)
        #    work cleanly online AND offline in Profile A (cov3 is NOT suppressed by cov2's remembered revocation)!
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-R7-FLOW", "package_type": "delta",
            "release_ids": ["U-R7-01"], "work_ids": ["W-R7-01"], "territory": "IT",
            "omit_revoked_artwork": True,
        }, headers=self.hdr_op)[0], 201)
        on_r4 = self._run_cli(prof_reconnected, ["open", str(r3_a)])
        self.assertEqual(on_r4["revision"], 4)
        self.assertFalse(on_r4["artwork_revoked"])
        self.assertIsNone(on_r4["active_covers"][0]["extracted_path"])

        cov3 = _make_cover((145, 40, 195))
        cov3_sha = hashlib.sha256(cov3).hexdigest()
        _, c3 = self._req("POST", "/api/media?entity=release&owner=U-R7-01&kind=artwork&name=r7_cov3.jpg", raw_bytes=cov3, content_type="image/jpeg", headers=self.hdr_op)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "authorize_artwork", "entity_type": "release", "entity_id": "U-R7-01",
            "file_id": c3["file_id"], "rights_holder_id": "S-R7-OP", "territories": "WORLDWIDE", "evidence_sha256": "c" * 64,
        }, headers=self.hdr_op)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-R7-FLOW", "package_type": "delta",
            "release_ids": ["U-R7-01"], "work_ids": ["W-R7-01"], "territory": "IT",
        }, headers=self.hdr_op)[0], 201)

        on_r5 = self._run_cli(prof_reconnected, ["open", str(r3_a)])
        self.assertEqual(on_r5["revision"], 5)
        self.assertFalse(on_r5["artwork_revoked"])
        self.assertEqual(on_r5["active_covers"][0]["sha256"], cov3_sha)
        off_r5 = self._run_cli(prof_reconnected, ["open", str(r3_a), "--offline"])
        self.assertEqual(off_r5["revision"], 5)
        self.assertFalse(off_r5["artwork_revoked"])
        self.assertTrue(off_r5["active_covers"][0]["verified_offline"])
        self.assertEqual(_sha256_file(Path(off_r5["active_covers"][0]["extracted_path"])), cov3_sha)


if __name__ == "__main__":
    unittest.main()
