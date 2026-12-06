import os
import unittest
import json
import sqlite3
import tempfile
import threading
import time
import urllib.request
import urllib.error
from http.server import HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "backend"))

from migrate_catalog import migrate_copy
from auth import hash_password, generate_session_token
import auth
import server
from server import OMARequestHandler


class HttpIntegrationLiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp_dir.name)
        cls.db_path = cls.root / "live_test.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(parents=True, exist_ok=True)

        # 1. Ephemeral database
        migrate_copy(ROOT / "data/oma.db", cls.db_path)
        conn = sqlite3.connect(cls.db_path)
        conn.row_factory = sqlite3.Row
        
        # 2. Ephemeral credentials (clean test users, zero secrets in git)
        cls.ephemeral_admin_pass = "TestAdminPass_!2026_Live"
        cls.ephemeral_client_a_pass = "TestClientA_!Pass_2026"
        cls.ephemeral_client_b_pass = "TestClientB_!Pass_2026"

        creds = {
            "test.admin@ephemeral.internal": hash_password(cls.ephemeral_admin_pass),
            "test.client_a@ephemeral.internal": hash_password(cls.ephemeral_client_a_pass),
            "test.client_b@ephemeral.internal": hash_password(cls.ephemeral_client_b_pass)
        }
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        # Insert test users into DB
        with conn:
            conn.execute("INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, ?, ?, ?)",
                         ("test.admin@ephemeral.internal", "test:ephemeral", "oidc_sub_admin_999", 1))
            conn.execute("INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, ?, ?, ?)",
                         ("test.client_a@ephemeral.internal", "test:ephemeral", "oidc_sub_client_a_111", 0))
            conn.execute("INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, ?, ?, ?)",
                         ("test.client_b@ephemeral.internal", "test:ephemeral", "oidc_sub_client_b_222", 0))

            conn.execute("INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'test.client_a@ephemeral.internal', 'catalog_manager')")
            conn.execute("INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00002', 'test.client_b@ephemeral.internal', 'catalog_manager')")
        conn.close()

        # 3. Patch module globals to point to ephemeral files
        os.environ["OMA_CONFIG_DIR"] = str(cls.config_dir)
        os.environ["OMA_DB_PATH"] = str(cls.db_path)
        server.DB_PATH = str(cls.db_path)

        # 4. Bind ephemeral HTTP Server on 127.0.0.1:0
        cls.server = HTTPServer(("127.0.0.1", 0), OMARequestHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"

        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()
        time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        os.environ.pop("OMA_CONFIG_DIR", None)
        os.environ.pop("OMA_DB_PATH", None)
        cls.temp_dir.cleanup()

    def _http_request(self, method, path, payload=None, headers=None):
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if headers:
            for k, v in headers.items():
                req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                body = resp.read().decode("utf-8")
                return resp.status, json.loads(body) if body else {}
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8")
            try:
                parsed = json.loads(body)
            except Exception:
                parsed = {"raw": body}
            return e.code, parsed

    def test_live_http_1_unauthenticated_rejected(self):
        status, data = self._http_request("GET", "/api/recordings?client=C-00001")
        self.assertEqual(status, 401)
        self.assertEqual(data.get("code"), "AUTH_REQUIRED")

    def test_live_http_2_login_rejection_of_bypasses(self):
        # Missing password -> 400
        status, data = self._http_request("POST", "/api/auth/login", {
            "user_id": "test.client_a@ephemeral.internal",
            "password": ""
        })
        self.assertEqual(status, 400)
        self.assertEqual(data.get("code"), "CREDENTIALS_REQUIRED")

        # auth_subject passed as password -> MUST BE REJECTED (401)
        status, data = self._http_request("POST", "/api/auth/login", {
            "user_id": "test.client_a@ephemeral.internal",
            "password": "oidc_sub_client_a_111"
        })
        self.assertEqual(status, 401)
        self.assertEqual(data.get("code"), "INVALID_CREDENTIALS")

        # master passphrase -> MUST BE REJECTED (401)
        status, data = self._http_request("POST", "/api/auth/login", {
            "user_id": "test.client_a@ephemeral.internal",
            "password": "OMA_SOVEREIGN_AUTH_KEY_ZAVATTONI_GIACOMO_2026"
        })
        self.assertEqual(status, 401)
        self.assertEqual(data.get("code"), "INVALID_CREDENTIALS")

    def test_live_http_3_valid_login_and_token_emission(self):
        status, data = self._http_request("POST", "/api/auth/login", {
            "user_id": "test.client_a@ephemeral.internal",
            "password": self.ephemeral_client_a_pass
        })
        self.assertEqual(status, 200)
        self.assertIn("token", data)
        token = data["token"]
        self.assertEqual(data["user_id"], "test.client_a@ephemeral.internal")
        self.assertEqual(data["accessible_clients"], ["C-00001"])

        # Use emitted token to make authorized HTTP GET
        status, rec_data = self._http_request("GET", "/api/recordings?client=C-00001", headers={
            "Authorization": f"Bearer {token}",
            "X-OMA-Client": "C-00001"
        })
        self.assertEqual(status, 200)
        self.assertIn("items", rec_data)

    def test_live_http_4_cross_tenant_isolation_blocked(self):
        # Log in as Client A
        status, a_login = self._http_request("POST", "/api/auth/login", {
            "user_id": "test.client_a@ephemeral.internal",
            "password": self.ephemeral_client_a_pass
        })
        self.assertEqual(status, 200)
        token_a = a_login["token"]

        # Attempt to access Client B catalog using Client A token -> 403 TENANT_ACCESS_DENIED
        status, data = self._http_request("GET", "/api/recordings?client=C-00002", headers={
            "Authorization": f"Bearer {token_a}",
            "X-OMA-Client": "C-00002"
        })
        self.assertEqual(status, 403)
        self.assertIn("Access denied", data.get("error", ""))

    def test_live_http_5_cwr_ack_quarantine_via_http(self):
        # Log in as Client A
        status, a_login = self._http_request("POST", "/api/auth/login", {
            "user_id": "test.client_a@ephemeral.internal",
            "password": self.ephemeral_client_a_pass
        })
        self.assertEqual(status, 200)
        token_a = a_login["token"]

        # Post malformed ACK missing TRL via real HTTP POST
        bad_ack = "HDR04400123456789OMA EDIZIONI MUSICALI SRL                         02.202026120619300020261206\nACK00000001O-00001        RA12345678\n"
        status, resp = self._http_request("POST", "/api/cwr/ack", payload={"ack_text": bad_ack}, headers={
            "Authorization": f"Bearer {token_a}",
            "X-OMA-Client": "C-00001"
        })
        self.assertEqual(status, 200)
        self.assertFalse(resp["updates"]["applied"])
        self.assertIn("quarantined", resp["updates"]["error"])
        self.assertEqual(len(resp["updates"]["updated_works"]), 0)


if __name__ == "__main__":
    unittest.main()
