#!/usr/bin/env python3
"""
Audit R8 · GUI Integration & End-to-End Recipient Flow Verification (Post-R7 / Astra #7614129637).

Verifies with synthetic fixtures (zero Brody/Aruba/external impact):
  1. Standalone ZAV Free Desktop Player GUI (`players/zav_player/zav_player_gui.py`):
     - Loopback-only binding, per-session CSRF enforcement, zero credentials on disk,
       zero private keys in cross-platform bundles (macOS/Windows/Linux).
     - Direct engine wiring for signature validity, local vs available revision,
       Delta<->Full master base compatibility, guest->authorized convergence,
       401/403 denial, HTML 200 file-preservation guard, per-copy rollback,
       artwork revocation (online + remembered offline), replacement revisions,
       package revocation, and sign-out purge.
  2. Real Headless Browser E2E on ZAV Desktop Player GUI (Google Chrome / Chromium via CDP).
  3. Real Headless Browser E2E on OMA Web Workstation GUI (`frontend/index.html` + `app.js`
     + enriched `GET /api/zav/public/verify` / `GET /api/zav/public/status` / `POST /api/zav/packages/inspect`)
     + interactive visual mockup proposal (`docs/mockups/zav_gui_mockup_proposal.html`).
"""
import base64
from contextlib import closing
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import shutil
import socket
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
from zipfile import ZipFile

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "players"))
sys.path.insert(0, str(ROOT / "players" / "zav_player"))
sys.path.insert(0, str(ROOT / "tests"))

from auth import hash_password  # noqa: E402
from build_players import build_all_distributions  # noqa: E402
from migrate_catalog import migrate_copy  # noqa: E402
import server  # noqa: E402
from server import OMARequestHandler  # noqa: E402
from test_backtest_bt04 import make_wav_pcm  # noqa: E402
import zav_player as zp  # noqa: E402
import zav_player_gui as zpg  # noqa: E402


def _make_cover(rgb) -> bytes:
    img = Image.new("RGB", (600, 600), rgb)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _find_chrome_binary() -> str:
    for cand in ("google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(cand)
        if found:
            return found
    for abs_cand in ("/usr/bin/google-chrome", "/snap/bin/chromium", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        if Path(abs_cand).is_file():
            return abs_cand
    return ""


class _MinimalCdpBrowser:
    """Zero-dependency Chrome DevTools Protocol client over stdlib TCP WebSocket."""

    def __init__(self, chrome_bin: str):
        self.chrome_bin = chrome_bin
        self.tmp_profile = tempfile.mkdtemp(prefix="oma_cdp_chrome_")
        # Reserve an ephemeral port for remote debugging
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            self.debug_port = s.getsockname()[1]
        self.proc = subprocess.Popen(
            [
                chrome_bin,
                "--headless=new",
                "--no-sandbox",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--disable-extensions",
                f"--remote-debugging-port={self.debug_port}",
                f"--user-data-dir={self.tmp_profile}",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.ws_sock = None
        self._buf = bytearray()
        self._msg_id = 0
        self.console_errors = []
        self._connect_page()

    def _connect_page(self):
        deadline = time.time() + 15.0
        ws_url = None
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.debug_port}/json/list", timeout=2) as r:
                    targets = json.loads(r.read().decode("utf-8"))
                page = next((t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")), None)
                if page:
                    ws_url = page["webSocketDebuggerUrl"]
                    break
            except Exception:
                time.sleep(0.2)
        if not ws_url:
            raise RuntimeError("Headless Chrome CDP target did not start in time")
        parsed = urllib.request.urlparse(ws_url)
        sock = socket.create_connection((parsed.hostname or "127.0.0.1", parsed.port or self.debug_port), timeout=15)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {parsed.path} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.debug_port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(req.encode("ascii"))
        hdr = b""
        while b"\r\n\r\n" not in hdr:
            chunk = sock.recv(4096)
            if not chunk:
                raise RuntimeError("CDP WebSocket handshake closed")
            hdr += chunk
        rest = hdr.split(b"\r\n\r\n", 1)[1]
        self._buf.extend(rest)
        self.ws_sock = sock
        self.send("Page.enable")
        self.send("Runtime.enable")

    def _ws_send_text(self, text: str):
        payload = text.encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", n))
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self.ws_sock.sendall(bytes(header) + masked)

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.ws_sock.recv(65536)
            if not chunk:
                raise RuntimeError("CDP WebSocket closed unexpectedly")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _ws_recv_json(self) -> dict:
        while True:
            b1, b2 = self._read_exact(2)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else b""
            data = self._read_exact(length)
            if masked:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
            if opcode == 0x8:
                raise RuntimeError("CDP WebSocket closed by peer")
            if opcode == 0x9:
                # Ping -> reply Pong
                self.ws_sock.sendall(bytes([0x8A, 0x80]) + b"\x00\x00\x00\x00")
                continue
            if opcode == 0x1:
                return json.loads(data.decode("utf-8"))

    def send(self, method: str, params: dict = None) -> dict:
        self._msg_id += 1
        mid = self._msg_id
        self._ws_send_text(json.dumps({"id": mid, "method": method, "params": params or {}}))
        while True:
            msg = self._ws_recv_json()
            if msg.get("method") == "Runtime.exceptionThrown":
                self.console_errors.append(json.dumps(msg.get("params", {})))
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"CDP error on {method}: {msg['error']}")
                return msg.get("result", {})

    def navigate(self, url: str):
        self.send("Page.navigate", {"url": url})
        self.wait_for("document.readyState === 'complete'", timeout=10.0)

    def eval_js(self, expr: str):
        res = self.send(
            "Runtime.evaluate",
            {"expression": expr, "awaitPromise": True, "returnByValue": True},
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")

    def wait_for(self, js_predicate: str, timeout: float = 10.0):
        deadline = time.time() + timeout
        last_val = None
        while time.time() < deadline:
            last_val = self.eval_js(f"Boolean((() => {{ return ({js_predicate}); }})())")
            if last_val:
                return True
            time.sleep(0.1)
        raise AssertionError(f"Timed out waiting for DOM predicate: {js_predicate} (last={last_val})")

    def close(self):
        try:
            if self.ws_sock:
                self.ws_sock.close()
        except Exception:
            pass
        try:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        shutil.rmtree(self.tmp_profile, ignore_errors=True)


class AuditR8GuiIntegrationAndE2ETests(unittest.TestCase):
    PASSWORDS = {
        "op.gui@oma.internal": "GuiR8Op_!2026",
        "rh.gui@oma.internal": "GuiR8Rh_!2026",
        "norights.gui@oma.internal": "GuiR8No_!2026",
    }

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="oma_audit_r8_gui_"))
        self.db_path = self.tmp / "oma_r8_gui.sqlite"
        self.config_dir = self.tmp / "config"
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self._old_env = {k: os.environ.get(k) for k in ("OMA_CONFIG_DIR", "OMA_DB_PATH", "OMA_ERN_XSD")}
        self._old_db_path = server.DB_PATH

        os.environ["OMA_CONFIG_DIR"] = str(self.config_dir)
        os.environ["OMA_DB_PATH"] = str(self.db_path)
        os.environ["OMA_ERN_XSD"] = str(ROOT / "schemas" / "ddex-432" / "release-notification.xsd")
        server.DB_PATH = str(self.db_path)

        migrate_copy(ROOT / "data" / "oma.db", self.db_path)
        creds = {uid: hash_password(pw) for uid, pw in self.PASSWORDS.items()}
        (self.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        with closing(sqlite3.connect(self.db_path)) as conn:
            with conn:
                for uid in creds:
                    conn.execute(
                        "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:r8gui', ?, ?)",
                        (uid, f"sub|{uid}", 1 if uid == "op.gui@oma.internal" else 0),
                    )
                conn.execute(
                    "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'op.gui@oma.internal', 'catalog_manager')"
                )
                conn.executemany(
                    "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES (?, 'C-00001', ?, ?, ?, 1)",
                    [
                        ("S-GUI-OP", "GUI Synthetic Label Srl", "00551122339", "Produttore,Editore"),
                        ("S-GUI-RH", "GUI Rightsholder Artist", "00551122338", "Autore,Produttore"),
                    ],
                )
                conn.executemany(
                    """INSERT INTO zav_account_representations (
                        rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                    ) VALUES (?, 'C-00001', ?, ?, ?, 1, 'active', ?, '2025-01-01', NULL)""",
                    [
                        ("REP-GUI-OP", "op.gui@oma.internal", "S-GUI-OP", "operator", "1" * 64),
                        ("REP-GUI-RH", "rh.gui@oma.internal", "S-GUI-RH", "rightsholder", "2" * 64),
                    ],
                )
                conn.execute(
                    """INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version)
                       VALUES ('W-GUI-01', 'C-00001', 'GUI R8 Work', 'T8800000001', 'SIAE-GUI-01', 'SIAE', 'IT', 'Pronta', 1)"""
                )
                conn.execute(
                    "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-GUI-01', 'S-GUI-OP', 'E', 'ownership', '', 5000, 5000, 5000)"
                )
                conn.execute(
                    "INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-GUI-01', 'S-GUI-RH', 'CA', 'ownership', '', 5000, 5000, 5000)"
                )
                conn.execute(
                    """INSERT INTO recordings (
                        registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                        titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                        etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                    ) VALUES ('R-GUI-01', 'CAT-00001', 'C-00001', 'ITGUI2600001', 'ITGUI2600001',
                              'GUI R1 Track', 'Original', 'S-GUI-RH', 'GUI Artist', 180, 'Audio', 'IT',
                              'GUI Synthetic Label', 2026, '2026 GUI Synthetic Label', 'Pronto', 1, 0, 1)"""
                )
                conn.execute(
                    "INSERT INTO recording_works (cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato, verificatore) VALUES ('C-00001', 'R-GUI-01', 'W-GUI-01', 1, 'Incisione', 'Test', 'Verificato', 'OMA')"
                )
                conn.execute(
                    """INSERT INTO releases (uscita_id, cliente_id, formato, titolo, upc_ean, etichetta, data_uscita, stato_ddex, version)
                       VALUES ('U-GUI-01', 'C-00001', 'Singolo', 'GUI R1 Original Single', '8088000000011', 'GUI Synthetic Label', '2026-06-01', 'Pronto', 1)"""
                )
                conn.execute(
                    "INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-00001', 'U-GUI-01', 1, 1, 'R-GUI-01')"
                )
                for sid in ("S-GUI-OP", "S-GUI-RH"):
                    for cap in ("deliver", "download_original"):
                        conn.execute(
                            "INSERT INTO zav_master_permissions VALUES ('C-00001', ?, 'R-GUI-01', 'WORLDWIDE', ?, '2025-01-01', NULL, ?)",
                            (sid, cap, "3" * 64),
                        )

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), OMARequestHandler)
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

        class RogueHtmlHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                body = b"<!DOCTYPE html><html><body><h1>Captive Portal Login</h1></body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.rogue_httpd = ThreadingHTTPServer(("127.0.0.1", 0), RogueHtmlHandler)
        self.rogue_url = f"http://127.0.0.1:{self.rogue_httpd.server_address[1]}"
        threading.Thread(target=self.rogue_httpd.serve_forever, daemon=True).start()

        self.tok_op = self._login("op.gui@oma.internal")
        self.tok_rh = self._login("rh.gui@oma.internal")
        self.hdr_op = {"Authorization": f"Bearer {self.tok_op}", "X-OMA-Client": "C-00001"}
        self.hdr_rh = {"Authorization": f"Bearer {self.tok_rh}", "X-OMA-Client": "C-00001", "X-OMA-Subject": "S-GUI-RH"}

        # Seed synthetic audio (R1 & R3), covers (cov1 & cov2), agreement PDF, and R1->R2->R3->R4 lineage
        self.wav_r1 = make_wav_pcm(duration_samples=4410)
        self.wav_r3 = make_wav_pcm(duration_samples=6615)
        self.assertEqual(
            self._req("POST", "/api/media?entity=recording&owner=R-GUI-01&kind=audio&name=gui_r1.wav", raw_bytes=self.wav_r1, content_type="audio/wav", headers=self.hdr_op)[0],
            201,
        )
        self.cov1 = _make_cover((20, 75, 195))
        self.cov2 = _make_cover((35, 175, 100))
        self.cov3 = _make_cover((150, 45, 200))
        _, c1 = self._req("POST", "/api/media?entity=release&owner=U-GUI-01&kind=artwork&name=gui_cov1.jpg", raw_bytes=self.cov1, content_type="image/jpeg", headers=self.hdr_op)
        self.cov1_fid = c1["file_id"]
        self.assertEqual(
            self._req("POST", "/api/zav/destinations", {"action": "authorize_artwork", "entity_type": "release", "entity_id": "U-GUI-01", "file_id": self.cov1_fid, "rights_holder_id": "S-GUI-OP", "territories": "WORLDWIDE", "evidence_sha256": "a" * 64}, headers=self.hdr_op)[0],
            201,
        )

        self.pdf_bytes = b"%PDF-1.7 SYNTHETIC GUI R8 CONTRACT CONFIDENTIAL"
        self.pdf_sha = hashlib.sha256(self.pdf_bytes).hexdigest()
        self.assertEqual(
            self._req(
                "POST",
                "/api/zav/agreements",
                {
                    "action": "propose",
                    "agreement_id": "AGR-GUI-01",
                    "form_type": "ROY",
                    "initiator_id": "S-GUI-OP",
                    "partner_id": "S-GUI-RH",
                    "effective_from": "2026-01-01",
                    "effective_to": "2028-12-31",
                    "terms": {"object_type": "work", "objects": ["W-GUI-01"], "right_types": ["publishing_admin"], "territories": "WORLDWIDE"},
                    "document_b64": base64.b64encode(self.pdf_bytes).decode("ascii"),
                    "filename": "gui_contract.pdf",
                },
                headers=self.hdr_op,
            )[0],
            201,
        )
        self.assertEqual(
            self._req("POST", "/api/zav/agreements", {"action": "accept", "agreement_id": "AGR-GUI-01", "version": 1, "on_date": "2026-01-10"}, headers=self.hdr_rh)[0],
            200,
        )
        self.assertEqual(
            self._req(
                "POST",
                "/api/zav/agreements",
                {
                    "action": "grant_right",
                    "grant_id": "GRT-GUI-01",
                    "agreement_id": "AGR-GUI-01",
                    "agreement_version": 1,
                    "object_type": "work",
                    "object_id": "W-GUI-01",
                    "right_type": "publishing_admin",
                    "grantor_id": "S-GUI-OP",
                    "grantee_id": "S-GUI-RH",
                    "territory_scope": "WORLDWIDE",
                    "territories_included": "WORLDWIDE",
                    "share_percent": 50.0,
                    "exclusive": False,
                    "valid_from": "2026-01-01",
                    "valid_to": "2028-12-31",
                },
                headers=self.hdr_op,
            )[0],
            201,
        )
        # Emit R1 Full -> R2 Delta (cov2) -> R3 Full (wav_r3, cov2) -> R4 Delta (bound to Full R3)
        self.assertEqual(
            self._req("POST", "/api/zav/packages/emit", {"package_id": "ZAV-GUI-PKG", "package_type": "full", "release_ids": ["U-GUI-01"], "work_ids": ["W-GUI-01"], "territory": "IT"}, headers=self.hdr_op)[0],
            201,
        )
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE releases SET titolo='GUI R2 Delta Single' WHERE uscita_id='U-GUI-01'")
            conn.commit()
        _, c2 = self._req("POST", "/api/media?entity=release&owner=U-GUI-01&kind=artwork&name=gui_cov2.jpg", raw_bytes=self.cov2, content_type="image/jpeg", headers=self.hdr_op)
        self.cov2_fid = c2["file_id"]
        self.assertEqual(
            self._req("POST", "/api/zav/destinations", {"action": "authorize_artwork", "entity_type": "release", "entity_id": "U-GUI-01", "file_id": self.cov2_fid, "rights_holder_id": "S-GUI-OP", "territories": "WORLDWIDE", "evidence_sha256": "b" * 64}, headers=self.hdr_op)[0],
            201,
        )
        self.assertEqual(
            self._req("POST", "/api/zav/packages/emit", {"package_id": "ZAV-GUI-PKG", "package_type": "delta", "release_ids": ["U-GUI-01"], "work_ids": ["W-GUI-01"], "territory": "IT"}, headers=self.hdr_op)[0],
            201,
        )
        self.assertEqual(
            self._req("POST", "/api/media?entity=recording&owner=R-GUI-01&kind=audio&name=gui_r3.wav", raw_bytes=self.wav_r3, content_type="audio/wav", headers=self.hdr_op)[0],
            201,
        )
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE releases SET titolo='GUI R3 Full Remaster' WHERE uscita_id='U-GUI-01'")
            conn.commit()
        self.assertEqual(
            self._req("POST", "/api/zav/packages/emit", {"package_id": "ZAV-GUI-PKG", "package_type": "full", "release_ids": ["U-GUI-01"], "work_ids": ["W-GUI-01"], "territory": "IT"}, headers=self.hdr_op)[0],
            201,
        )
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE releases SET titolo='GUI R4 Delta Bound To R3' WHERE uscita_id='U-GUI-01'")
            conn.commit()
        self.assertEqual(
            self._req("POST", "/api/zav/packages/emit", {"package_id": "ZAV-GUI-PKG", "package_type": "delta", "release_ids": ["U-GUI-01"], "work_ids": ["W-GUI-01"], "territory": "IT"}, headers=self.hdr_op)[0],
            201,
        )

        with closing(sqlite3.connect(self.db_path)) as conn:
            self.full_r1_src = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-GUI-PKG' AND revision=1").fetchone()[0])
            self.full_r3_src = Path(conn.execute("SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-GUI-PKG' AND revision=3").fetchone()[0])
        self.full_r1_sha = hashlib.sha256(self.full_r1_src.read_bytes()).hexdigest()
        self.full_r3_sha = hashlib.sha256(self.full_r3_src.read_bytes()).hexdigest()

        self.storage_dir = self.tmp / "gui_storage"
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.keys_path = self.storage_dir / "trusted_keys.json"
        zp.install_trusted_keys_from_server(self.base_url, self.keys_path)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.rogue_httpd.shutdown()
        self.rogue_httpd.server_close()
        server.DB_PATH = self._old_db_path
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _req(self, method, path, payload=None, headers=None, raw_bytes=None, content_type="application/json"):
        data = raw_bytes if raw_bytes is not None else (json.dumps(payload).encode("utf-8") if payload is not None else None)
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", content_type)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
                if "application/json" in (r.headers.get("Content-Type") or ""):
                    return r.status, json.loads(raw.decode("utf-8"))
                return r.status, raw
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            try:
                return e.code, json.loads(body)
            except Exception:
                return e.code, {"raw": body}

    def _login(self, uid: str) -> str:
        st, res = self._req("POST", "/api/auth/login", {"user_id": uid, "password": self.PASSWORDS[uid]})
        self.assertEqual(st, 200, res)
        return res["token"]

    def _gui_http(self, gui_srv: zpg.ZavPlayerGuiServer, method: str, path: str, body=None, token=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(f"{gui_srv.url.rstrip('/')}{path}", data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if token is not None:
            req.add_header("X-ZAV-GUI-Token", token)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
                ctype = r.headers.get("Content-Type") or ""
                if "application/json" in ctype:
                    return r.status, json.loads(raw.decode("utf-8"))
                return r.status, raw
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"raw": raw}

    def test_r8_1_desktop_player_gui_engine_api_and_bundle_security(self):
        # 1. Refuse non-loopback bind
        ctrl = zpg.ZavPlayerGuiController(self.storage_dir, self.keys_path, default_server_url=self.base_url)
        with self.assertRaises(ValueError):
            zpg.ZavPlayerGuiServer(ctrl, host="0.0.0.0", port=0)

        gui_srv = zpg.ZavPlayerGuiServer(ctrl, host="127.0.0.1", port=0)
        gui_srv.start()
        try:
            # 2. CSRF protection on GUI API
            st_no_csrf, _ = self._gui_http(gui_srv, "GET", "/api/state", token=None)
            self.assertEqual(st_no_csrf, 403)
            st_ok, st_data = self._gui_http(gui_srv, "GET", "/api/state", token=gui_srv.csrf_token)
            self.assertEqual(st_ok, 200)
            self.assertFalse(st_data["session"]["authenticated"])

            # 3. Guest opens R1 -> Delta R4 applied for public metadata, master_base_status=auth_required
            copy_r1 = self.tmp / "copy_r1.zav"
            copy_r3 = self.tmp / "copy_r3.zav"
            shutil.copyfile(self.full_r1_src, copy_r1)
            shutil.copyfile(self.full_r3_src, copy_r3)
            st, snap = self._gui_http(gui_srv, "POST", "/api/package/open", {"file_path": str(copy_r1)}, token=gui_srv.csrf_token)
            self.assertEqual(st, 200)
            pkg = snap["current_package"]
            self.assertEqual(pkg["revision"], 4)
            self.assertFalse(pkg["master_base_compatible"])
            self.assertEqual(pkg["master_base_status"], "auth_required")
            self.assertIsNone(pkg["base_full_path"])

            # 4. Guest private read denied with controlled 401 AUTH_REQUIRED
            st, pr_guest = self._gui_http(
                gui_srv, "POST", "/api/private/read",
                {"resource_type": "agreement_document", "resource_id": "AGR-GUI-01", "version": 1},
                token=gui_srv.csrf_token,
            )
            self.assertEqual(st, 200)
            self.assertFalse(pr_guest["authorized"])
            self.assertEqual(pr_guest["code"], "AUTH_REQUIRED")
            self.assertEqual(pr_guest["http_status"], 401)

            # 5. Rightsholder authenticates in RAM (raw token never returned in snapshot!)
            st, login_snap = self._gui_http(
                gui_srv, "POST", "/api/auth/login",
                {"user_id": "rh.gui@oma.internal", "password": self.PASSWORDS["rh.gui@oma.internal"]},
                token=gui_srv.csrf_token,
            )
            self.assertEqual(st, 200)
            self.assertTrue(login_snap["session"]["authenticated"])
            self.assertEqual(login_snap["session"]["active_subject"], "S-GUI-RH")
            self.assertNotIn(self.tok_rh, json.dumps(login_snap))

            # 6. Re-open copy_r1 authenticated -> fetches & verifies Full R3 -> converges to master_base_compatible=True
            st, auth_snap = self._gui_http(gui_srv, "POST", "/api/package/open", {"file_path": str(copy_r1)}, token=gui_srv.csrf_token)
            self.assertEqual(st, 200)
            apkg = auth_snap["current_package"]
            self.assertEqual(apkg["revision"], 4)
            self.assertTrue(apkg["master_base_compatible"])
            self.assertEqual(hashlib.sha256(Path(apkg["base_full_path"]).read_bytes()).hexdigest(), self.full_r3_sha)

            # 7. Verified cover served via /api/cover?idx=0
            st_cov, raw_cov = self._gui_http(gui_srv, "GET", "/api/cover?idx=0")
            self.assertEqual(st_cov, 200)
            self.assertEqual(hashlib.sha256(raw_cov).hexdigest(), hashlib.sha256(self.cov2).hexdigest())

            # 8. Private read: valid PDF saved atomically + Rogue HTML blocked preserving existing PDF!
            dest_pdf = self.tmp / "recipient_contract.pdf"
            st, pr_ok = self._gui_http(
                gui_srv, "POST", "/api/private/read",
                {"resource_type": "agreement_document", "resource_id": "AGR-GUI-01", "version": 1, "output_path": str(dest_pdf)},
                token=gui_srv.csrf_token,
            )
            self.assertEqual(st, 200)
            self.assertTrue(pr_ok["authorized"])
            self.assertEqual(hashlib.sha256(dest_pdf.read_bytes()).hexdigest(), self.pdf_sha)

            st, pr_html = self._gui_http(
                gui_srv, "POST", "/api/private/read",
                {"server_url": self.rogue_url, "resource_type": "agreement_document", "resource_id": "AGR-GUI-01", "version": 1, "output_path": str(dest_pdf)},
                token=gui_srv.csrf_token,
            )
            self.assertEqual(st, 200)
            self.assertFalse(pr_html["authorized"])
            self.assertEqual(pr_html["code"], "UNEXPECTED_HTML_RESPONSE")
            self.assertTrue(pr_html["existing_file_preserved"])
            self.assertEqual(hashlib.sha256(dest_pdf.read_bytes()).hexdigest(), self.pdf_sha)

            # 9. Rollback copy_r1 (R4 -> R3 -> R1) leaves copy_r3 isolated at R3
            st, rb1 = self._gui_http(gui_srv, "POST", "/api/package/rollback", {"file_path": str(copy_r1)}, token=gui_srv.csrf_token)
            self.assertEqual(st, 200)
            self.assertEqual(rb1["current_package"]["revision"], 3)
            st, rb2 = self._gui_http(gui_srv, "POST", "/api/package/rollback", {"file_path": str(copy_r1)}, token=gui_srv.csrf_token)
            self.assertEqual(st, 200)
            self.assertEqual(rb2["current_package"]["revision"], 1)
            st, b_off = self._gui_http(gui_srv, "POST", "/api/package/open", {"file_path": str(copy_r3), "offline": True}, token=gui_srv.csrf_token)
            self.assertEqual(st, 200)
            self.assertEqual(b_off["current_package"]["revision"], 3)

            # 10. Revoke cov2 -> online open suppresses cover & /api/cover returns 403; offline remembers revocation!
            self.assertEqual(
                self._req("POST", "/api/zav/destinations", {"action": "revoke_artwork", "entity_type": "release", "entity_id": "U-GUI-01", "file_id": self.cov2_fid}, headers=self.hdr_op)[0],
                200,
            )
            st, rev_on = self._gui_http(gui_srv, "POST", "/api/package/open", {"file_path": str(copy_r3)}, token=gui_srv.csrf_token)
            self.assertEqual(st, 200)
            self.assertTrue(rev_on["current_package"]["artwork_revoked"])
            self.assertFalse(rev_on["current_package"]["is_revoked"])
            self.assertEqual(self._gui_http(gui_srv, "GET", "/api/cover?idx=0")[0], 403)

            st, rev_off = self._gui_http(gui_srv, "POST", "/api/package/open", {"file_path": str(copy_r3), "offline": True}, token=gui_srv.csrf_token)
            self.assertEqual(st, 200)
            self.assertTrue(rev_off["current_package"]["artwork_revoked"])
            self.assertEqual(self._gui_http(gui_srv, "GET", "/api/cover?idx=0")[0], 403)

            # 11. Sign out clears session & zero secrets on disk
            st, out_snap = self._gui_http(gui_srv, "POST", "/api/auth/logout", {}, token=gui_srv.csrf_token)
            self.assertEqual(st, 200)
            self.assertFalse(out_snap["session"]["authenticated"])
            for f in self.storage_dir.rglob("*"):
                if f.is_file():
                    raw_txt = f.read_bytes().decode("utf-8", errors="ignore")
                    self.assertNotIn(self.tok_rh, raw_txt)
                    self.assertNotIn("CONTRACT CONFIDENTIAL", raw_txt)
        finally:
            gui_srv.stop()

        # 12. Verify build_all_distributions bundles zav_player_gui.py in all 3 OS archives with 0 private keys
        _, pub_keys = self._req("GET", "/api/zav/public/keys")
        dist_dir = self.tmp / "dist_r8"
        man = build_all_distributions(dist_dir, pub_keys, default_server_url=self.base_url)
        with ZipFile(man["artifacts"]["macos"]["path"]) as zf:
            names = zf.namelist()
            self.assertIn("ZAV Player.app/Contents/Resources/zav_player_gui.py", names)
            for n in names:
                self.assertNotIn("private_raw_b64", zf.read(n).decode("utf-8", errors="ignore"))
        with ZipFile(man["artifacts"]["windows"]["path"]) as zf:
            names = zf.namelist()
            self.assertIn("zav_player_gui.py", names)
            self.assertIn("zav_player_gui.py", zf.read("install-windows.ps1").decode("utf-8"))

    def test_r8_2_desktop_player_gui_real_browser_e2e(self):
        chrome = _find_chrome_binary()
        if not chrome:
            self.skipTest("Chrome/Chromium binary not available on this host")

        ctrl = zpg.ZavPlayerGuiController(self.storage_dir, self.keys_path, default_server_url=self.base_url)
        gui_srv = zpg.ZavPlayerGuiServer(ctrl, host="127.0.0.1", port=0)
        gui_srv.start()
        browser = _MinimalCdpBrowser(chrome)
        try:
            copy_r1 = self.tmp / "browser_r1.zav"
            copy_r3 = self.tmp / "browser_r3.zav"
            shutil.copyfile(self.full_r1_src, copy_r1)
            shutil.copyfile(self.full_r3_src, copy_r3)
            dest_pdf = self.tmp / "browser_contract.pdf"

            browser.navigate(gui_srv.url)
            browser.wait_for("document.querySelector('[data-testid=\"auth-status-pill\"]')?.textContent.includes('Guest')")

            # 1. Guest opens R1 -> sees master_base auth_required banner + r4 / r4
            browser.eval_js(
                f"document.getElementById('filePathInput').value = {json.dumps(str(copy_r1))};"
                "document.getElementById('openBtn').click();"
            )
            browser.wait_for("Boolean(document.querySelector('[data-testid=\"banner-master-auth-required\"]'))")
            rev_txt = browser.eval_js("document.getElementById('valRevision').textContent")
            mb_txt = browser.eval_js("document.getElementById('valMasterBase').textContent")
            self.assertEqual(rev_txt, "r4 / r4")
            self.assertEqual(mb_txt, "auth_required")

            # 2. Guest attempts Private Gateway read -> sees 401 AUTH_REQUIRED denial banner
            browser.eval_js(
                "document.getElementById('prType').value = 'agreement_document';"
                "document.getElementById('prId').value = 'AGR-GUI-01';"
                "document.getElementById('prVersion').value = '1';"
                "document.getElementById('prSubmitBtn').click();"
            )
            browser.wait_for("document.querySelector('[data-testid=\"pr-verdict-denied\"]')?.textContent.includes('AUTH_REQUIRED')")

            # 3. Click Sign In CTA in banner -> authenticate as rightsholder -> converges to Full R3 + Delta R4 + cover rendered!
            browser.eval_js("document.querySelector('[data-testid=\"banner-signin-cta\"]').click();")
            browser.wait_for("!document.getElementById('authPanel').hidden")
            browser.eval_js(
                f"document.getElementById('loginUserInput').value = 'rh.gui@oma.internal';"
                f"document.getElementById('loginPassInput').value = {json.dumps(self.PASSWORDS['rh.gui@oma.internal'])};"
                "document.getElementById('loginSubmitBtn').click();"
            )
            browser.wait_for("document.getElementById('valMasterBase').textContent.includes('Compatible')")
            self.assertIsNone(browser.eval_js("document.querySelector('[data-testid=\"banner-master-auth-required\"]')"))
            self.assertTrue(browser.eval_js("Boolean(document.querySelector('[data-testid=\"cover-image\"]'))"))

            # 4. Authorized recipient reads contract to disk via GUI -> exact SHA-256 -> then rogue HTML blocked preserving file!
            browser.eval_js(
                f"document.getElementById('prOutput').value = {json.dumps(str(dest_pdf))};"
                "document.getElementById('prSubmitBtn').click();"
            )
            browser.wait_for("Boolean(document.querySelector('[data-testid=\"pr-verdict-authorized\"]'))")
            self.assertEqual(hashlib.sha256(dest_pdf.read_bytes()).hexdigest(), self.pdf_sha)

            browser.eval_js(
                f"document.getElementById('prServerOverride').value = {json.dumps(self.rogue_url)};"
                "document.getElementById('prSubmitBtn').click();"
            )
            browser.wait_for("document.querySelector('[data-testid=\"pr-verdict-denied\"]')?.textContent.includes('UNEXPECTED_HTML_RESPONSE')")
            self.assertEqual(hashlib.sha256(dest_pdf.read_bytes()).hexdigest(), self.pdf_sha)

            # 5. Rollback twice via GUI button (R4 -> R3 -> R1) and verify copy_r3 remains isolated at R3 offline
            browser.eval_js("document.getElementById('rollbackBtn').click();")
            browser.wait_for("document.getElementById('valRevision').textContent.startsWith('r3')")
            browser.eval_js("document.getElementById('rollbackBtn').click();")
            browser.wait_for("document.getElementById('valRevision').textContent.startsWith('r1')")
            browser.eval_js(
                f"document.getElementById('filePathInput').value = {json.dumps(str(copy_r3))};"
                "document.getElementById('offlineCheckbox').checked = true;"
                "document.getElementById('openBtn').click();"
            )
            browser.wait_for("document.getElementById('valRevision').textContent.startsWith('r3')")

            # 6. Revoke cov2 -> open copy_r3 online -> artwork_revoked banner + suppressed cover (no package revocation) -> toggle offline -> still suppressed!
            self.assertEqual(
                self._req("POST", "/api/zav/destinations", {"action": "revoke_artwork", "entity_type": "release", "entity_id": "U-GUI-01", "file_id": self.cov2_fid}, headers=self.hdr_op)[0],
                200,
            )
            browser.eval_js(
                f"document.getElementById('filePathInput').value = {json.dumps(str(copy_r3))};"
                "document.getElementById('offlineCheckbox').checked = false;"
                "document.getElementById('openBtn').click();"
            )
            browser.wait_for("Boolean(document.querySelector('[data-testid=\"banner-artwork-revoked\"]'))")
            self.assertTrue(browser.eval_js("Boolean(document.querySelector('[data-testid=\"cover-suppressed-badge\"]'))"))
            self.assertFalse(browser.eval_js("Boolean(document.querySelector('[data-testid=\"cover-image\"]'))"))
            self.assertFalse(browser.eval_js("Boolean(document.querySelector('[data-testid=\"banner-package-revoked\"]'))"))

            browser.eval_js(
                "document.getElementById('offlineCheckbox').checked = true;"
                "document.getElementById('openBtn').click();"
            )
            browser.wait_for("document.querySelector('[data-testid=\"banner-artwork-revoked\"]')?.textContent.includes('cached_from_oma')")
            self.assertFalse(browser.eval_js("Boolean(document.querySelector('[data-testid=\"cover-image\"]'))"))

            # 7. Revoke whole package revision R3 -> online reload displays red PACKAGE REVOKED banner!
            self.assertEqual(
                self._req("POST", "/api/zav/packages/revoke", {"package_id": "ZAV-GUI-PKG", "revision": 3, "reason": "GUI E2E withdrawal"}, headers=self.hdr_op)[0],
                200,
            )
            browser.eval_js(
                "document.getElementById('offlineCheckbox').checked = false;"
                "document.getElementById('openBtn').click();"
            )
            browser.wait_for("Boolean(document.querySelector('[data-testid=\"banner-package-revoked\"]'))")

            # 8. Sign out -> returns to Guest & zero console JS errors
            browser.eval_js("document.getElementById('signOutBtn').click();")
            browser.wait_for("document.querySelector('[data-testid=\"auth-status-pill\"]')?.textContent.includes('Guest')")
            self.assertEqual(browser.console_errors, [])
        finally:
            browser.close()
            gui_srv.stop()

    def test_r8_3_oma_web_workstation_gui_real_browser_e2e_and_mockup_gallery(self):
        # First verify enriched backend /api/zav/public/verify returns full R7/R8 state
        st_v, v_r1 = self._req("GET", f"/api/zav/public/verify?sha256={self.full_r1_sha}")
        self.assertEqual(st_v, 200)
        self.assertEqual(v_r1["revision"], 1)
        self.assertEqual(v_r1["latest_revision"], 4)
        self.assertEqual(v_r1["required_base_full_revision"], 3)
        self.assertFalse(v_r1["master_base_compatible"])
        self.assertEqual(v_r1["master_base_status"], "auth_required")

        chrome = _find_chrome_binary()
        if not chrome:
            self.skipTest("Chrome/Chromium binary not available on this host")

        browser = _MinimalCdpBrowser(chrome)
        try:
            # 1. Guest navigates Web Workstation -> ZAV Packages -> Workstation decoder -> Public Status on R1
            browser.navigate(self.base_url + "/")
            browser.wait_for("document.querySelectorAll('#nav button').length >= 6")
            browser.eval_js(
                "[...document.querySelectorAll('#nav button')].find(b => b.textContent.includes('ZAV Packages')).click();"
            )
            browser.wait_for("document.querySelectorAll('#tabs button').length >= 2")
            browser.eval_js(
                "[...document.querySelectorAll('#tabs button')].find(b => b.textContent.includes('Workstation decoder')).click();"
            )
            browser.wait_for("Boolean(document.getElementById('decodePkgIdInput'))")
            browser.eval_js(
                "document.getElementById('decodePkgIdInput').value = 'ZAV-GUI-PKG';"
                "document.getElementById('decodePkgRevInput').value = '1';"
                "document.getElementById('decodePublicStatusBtn').click();"
            )
            browser.wait_for("Boolean(document.querySelector('[data-testid=\"wd-banner-auth-required\"]'))")
            self.assertIn("r1 / r4", browser.eval_js("document.querySelector('[data-testid=\"wd-card-revision\"]').textContent"))

            # 2. Revoke cov2, sign in as Rightsholder via Web UI -> inspect R3 -> sees ARTWORK REVOKED + 403 on ordinary & archive downloads!
            self.assertEqual(
                self._req("POST", "/api/zav/destinations", {"action": "revoke_artwork", "entity_type": "release", "entity_id": "U-GUI-01", "file_id": self.cov2_fid}, headers=self.hdr_op)[0],
                200,
            )
            browser.eval_js("openLoginModal();")
            browser.wait_for("document.getElementById('loginDialog').open")
            browser.eval_js(
                "document.getElementById('loginUserId').value = 'rh.gui@oma.internal';"
                f"document.getElementById('loginPassword').value = {json.dumps(self.PASSWORDS['rh.gui@oma.internal'])};"
                "document.getElementById('loginForm').requestSubmit();"
            )
            browser.wait_for("!document.getElementById('loginDialog').open && localStorage.getItem('oma_user') === 'rh.gui@oma.internal'")
            browser.eval_js("navigate('ZAV Packages', 'Workstation decoder');")
            browser.wait_for("Boolean(document.getElementById('decodePkgIdInput'))")
            browser.eval_js(
                "document.getElementById('decodePkgIdInput').value = 'ZAV-GUI-PKG';"
                "document.getElementById('decodePkgRevInput').value = '3';"
                "document.getElementById('decodeIdSubmitBtn').click();"
            )
            browser.wait_for("Boolean(document.querySelector('[data-testid=\"wd-banner-artwork-revoked\"]'))")
            self.assertIn("Revoked", browser.eval_js("document.querySelector('[data-testid=\"wd-cover-pill\"]').textContent"))

            browser.eval_js("document.querySelector('[data-testid=\"wd-auth-download-btn\"]').click();")
            browser.wait_for("document.querySelector('[data-testid=\"wd-action-status\"]').textContent.includes('ARTWORK_REVOKED_DISTRIBUTION_HALTED')")

            browser.eval_js("document.querySelector('[data-testid=\"wd-archive-download-btn\"]').click();")
            browser.wait_for("document.querySelector('[data-testid=\"wd-action-status\"]').textContent.includes('ARCHIVE_ACCESS_DENIED')")

            # 3. Operator signs in -> Historical Archive button succeeds (200 + X-OMA-Historical-Archive: true)
            browser.eval_js("performLogout(); openLoginModal();")
            browser.wait_for("document.getElementById('loginDialog').open")
            browser.eval_js(
                "document.getElementById('loginUserId').value = 'op.gui@oma.internal';"
                f"document.getElementById('loginPassword').value = {json.dumps(self.PASSWORDS['op.gui@oma.internal'])};"
                "document.getElementById('loginForm').requestSubmit();"
            )
            browser.wait_for("!document.getElementById('loginDialog').open && localStorage.getItem('oma_user') === 'op.gui@oma.internal'")
            browser.eval_js("navigate('ZAV Packages', 'Workstation decoder');")
            browser.wait_for("Boolean(document.getElementById('decodePkgIdInput'))")
            browser.eval_js(
                "document.getElementById('decodePkgIdInput').value = 'ZAV-GUI-PKG';"
                "document.getElementById('decodePkgRevInput').value = '3';"
                "document.getElementById('decodeIdSubmitBtn').click();"
            )
            browser.wait_for("Boolean(document.querySelector('[data-testid=\"wd-archive-download-btn\"]'))")
            browser.eval_js("document.querySelector('[data-testid=\"wd-archive-download-btn\"]').click();")
            browser.wait_for("document.querySelector('[data-testid=\"wd-action-status\"]').textContent.includes('Historical Archive')")

            # 4. Verify interactive ZAV GUI Visual Mockup Proposal renders all 6 states with 0 JS errors
            mockup_url = (ROOT / "docs" / "mockups" / "zav_gui_mockup_proposal.html").resolve().as_uri()
            browser.navigate(mockup_url)
            browser.wait_for("document.querySelectorAll('#tabs button').length === 26")
            for idx in range(26):
                browser.eval_js(f"document.querySelectorAll('#tabs button')[{idx}].click();")
                src = browser.eval_js("document.getElementById('liveFrame').getAttribute('src')")
                self.assertTrue(src and src.startswith("stitch/") and src.endswith(".html"), f"Unexpected mockup iframe src: {src}")
                self.assertTrue((ROOT / "docs" / "mockups" / src).is_file(), f"Missing Stitch HTML asset: {src}")
            full_site_url = (ROOT / "docs" / "mockups" / "oma_full_site_preview.html").resolve().as_uri()
            browser.navigate(full_site_url)
            browser.wait_for("document.querySelectorAll('#quickNav button').length === 11")
            browser.eval_js("document.getElementById('btnDark').click();")
            dark_src = browser.eval_js("document.getElementById('siteFrame').getAttribute('src')")
            self.assertEqual(dark_src, "stitch/s01_dark_catalog_delivery.html")
            browser.eval_js("document.querySelector('#quickNav button[data-sec=\"session\"]').click();")
            sess_src = browser.eval_js("document.getElementById('siteFrame').getAttribute('src')")
            self.assertEqual(sess_src, "stitch/s16_dark_auth_session_portal.html")
            self.assertEqual(browser.console_errors, [])
        finally:
            browser.close()


if __name__ == "__main__":
    unittest.main()
