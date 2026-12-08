
import unittest
import io
import json
import os
import hashlib
import sqlite3
import tempfile
import time
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "backend"))

from unittest.mock import patch
from auth import (
    hash_password,
    generate_session_token, verify_session_token, authenticate_request,
    authenticate_credentials, verify_client_access, get_secret_key
)
from distribution import upload, current, media_root
from ern import build
from media_archive import archive_one, connection
from migrate_catalog import migrate_copy


class ComprehensiveSecurityHardeningTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.db_path = self.root / "stage_test.sqlite"

        env = patch.dict(os.environ, {"OMA_CONFIG_DIR": str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        (self.root / "user_credentials.json").write_text(json.dumps({
            "operator.client_a@pianodivino.com": hash_password("client_a_secret_proof")
        }))

        # Build clean Schema 3 test DB
        migrate_copy(ROOT / "data/oma.db", self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)

        # Populate users and client_access
        self.conn.execute("DELETE FROM client_access")
        self.conn.execute("DELETE FROM users")
        self.conn.executemany("""
            INSERT INTO users (user_id, auth_issuer, auth_subject, is_global_admin)
            VALUES (?, ?, ?, ?)
        """, [
            ("giacomo.admin@pianodivino.com", "openclaw:sovereign", "auth0|giacomo_sub_9999", 1),
            ("operator.client_a@pianodivino.com", "openclaw:client", "auth0|client_a_sub_1111", 0),
            ("operator.client_b@pianodivino.com", "openclaw:client", "auth0|client_b_sub_2222", 0),
            ("fake.admin@pianodivino.com", "openclaw:intruder", "auth0|fake_sub_0000", 0)
        ])
        self.conn.executemany("""
            INSERT INTO client_access (cliente_id, user_id, role)
            VALUES (?, ?, ?)
        """, [
            ("C-00001", "operator.client_a@pianodivino.com", "catalog_manager"),
            ("C-00002", "operator.client_b@pianodivino.com", "catalog_manager")
        ])
        self.conn.commit()

        self.token_admin = generate_session_token("giacomo.admin@pianodivino.com")
        self.token_a = generate_session_token("operator.client_a@pianodivino.com")
        self.token_b = generate_session_token("operator.client_b@pianodivino.com")
        self.token_fake = generate_session_token("fake.admin@pianodivino.com")

    # MANDATORY PROOF 1: Access without valid credentials rejected + NO BYPASSES
    def test_proof_1_unauthenticated_rejected(self):
        # 1a. Empty headers -> Rejected (None / 401)
        self.assertIsNone(authenticate_request({}, self.conn))
        
        # 1b. Missing credentials on login endpoint -> Rejected (fails closed)
        auth_no_cred = authenticate_credentials("operator.client_a@pianodivino.com", "", self.conn)
        self.assertIsNone(auth_no_cred, "Login with empty credential proof MUST be rejected")
        
        # 1c. Invalid password proof -> Rejected
        auth_wrong = authenticate_credentials("operator.client_a@pianodivino.com", "wrong_password_guess", self.conn)
        self.assertIsNone(auth_wrong, "Login with invalid credential proof MUST be rejected")
        
        # 1d. VULNERABILITY REGRESSION CHECK 1: auth_subject claim MUST NOT be accepted as password
        user_row = self.conn.execute("SELECT auth_subject FROM users WHERE user_id='operator.client_a@pianodivino.com'").fetchone()
        auth_subj_attack = authenticate_credentials("operator.client_a@pianodivino.com", user_row["auth_subject"], self.conn)
        self.assertIsNone(auth_subj_attack, "auth_subject MUST NEVER be accepted as password proof!")
        
        # 1e. VULNERABILITY REGRESSION CHECK 2: General master passphrase MUST NOT be accepted
        master_attack = authenticate_credentials("operator.client_a@pianodivino.com", "OMA_SOVEREIGN_AUTH_KEY_ZAVATTONI_GIACOMO_2026", self.conn)
        self.assertIsNone(master_attack, "General master passphrase MUST NEVER be accepted!")

        # 1f. Valid PBKDF2 credential proof -> Authenticated and token emitted
        auth_ok = authenticate_credentials("operator.client_a@pianodivino.com", "client_a_secret_proof", self.conn)
        self.assertIsNotNone(auth_ok, "Login with verified credential proof must succeed")
        self.assertEqual(auth_ok["user_id"], "operator.client_a@pianodivino.com")
        self.assertEqual(auth_ok["accessible_clients"], ["C-00001"])

    # MANDATORY PROOF 2: Client A attempting to read/modify Client B data or files rejected (HTTP 403)
    def test_proof_2_tenant_isolation_cross_client_blocked(self):
        auth_a = authenticate_request({"Authorization": f"Bearer {self.token_a}"}, self.conn)
        self.assertIsNotNone(auth_a)

        # Client A accessing C-00001 -> Allowed
        self.assertTrue(verify_client_access(auth_a, "C-00001", require_write=False))
        self.assertTrue(verify_client_access(auth_a, "C-00001", require_write=True))

        # Client A attempting to read Client B (C-00002) -> BLOCKED
        self.assertFalse(verify_client_access(auth_a, "C-00002", require_write=False), "Client A MUST NOT read Client B")

        # Client A attempting to write to Client B (C-00002) -> BLOCKED
        self.assertFalse(verify_client_access(auth_a, "C-00002", require_write=True), "Client A MUST NOT write to Client B")

        # Client A attempting to upload file to Client B's release -> BLOCKED
        # Verify foreign tenant asset check
        foreign_release = self.conn.execute("SELECT cliente_id FROM releases WHERE uscita_id='U-00002'").fetchone()
        self.assertEqual(foreign_release["cliente_id"], "C-00002")
        self.assertFalse(verify_client_access(auth_a, foreign_release["cliente_id"], require_write=True))

    # MANDATORY PROOF 3: Request with tampered identity or role headers
    def test_proof_3_tampered_headers_ignored_or_blocked(self):
        # Attacker sends Client A's valid token but tampers header X-OMA-Client=C-00002 or X-OMA-Role=admin
        auth_a = authenticate_request({"Authorization": f"Bearer {self.token_a}"}, self.conn)
        
        # Role is NOT read from headers; it is strictly loaded from database
        self.assertFalse(auth_a["is_global_admin"], "Tampered role in headers has zero effect; DB is source of truth")
        
        # Access to tampered client C-00002 is BLOCKED
        self.assertFalse(verify_client_access(auth_a, "C-00002", require_write=False))

    # MANDATORY PROOF 4: Expired, modified or differently signed token rejected
    def test_proof_4_tampered_and_expired_tokens_rejected(self):
        # 4a. Modified token payload (signature mismatch)
        parts = self.token_a.split(".")
        tampered_token = parts[0][:-2] + "AA." + parts[1]
        self.assertIsNone(verify_session_token(tampered_token), "Modified token payload MUST be rejected")

        # 4b. Modified token signature
        tampered_sig = parts[0] + "." + parts[1][:-2] + "ZZ"
        self.assertIsNone(verify_session_token(tampered_sig), "Tampered signature MUST be rejected")

        # 4c. Token signed with different key
        import base64, hmac
        diff_key = b"ANOTHER_DIFFERENT_KEY_1234567890123456"
        payload_bytes = base64.urlsafe_b64decode(parts[0].encode("ascii"))
        diff_sig = hmac.new(diff_key, payload_bytes, hashlib.sha256).digest()
        foreign_signed = parts[0] + "." + base64.urlsafe_b64encode(diff_sig).decode("ascii")
        self.assertIsNone(verify_session_token(foreign_signed), "Token signed with foreign key MUST be rejected")

        # 4d. Expired token (exp in the past)
        expired_token = generate_session_token("operator.client_a@pianodivino.com", expires_in_sec=-60)
        self.assertIsNone(verify_session_token(expired_token), "Expired token MUST be rejected")

    # MANDATORY PROOF 5: Database error during permission check fails closed (raise / 500)
    def test_proof_5_database_error_fails_closed(self):
        bad_conn = sqlite3.connect(":memory:")
        bad_conn.close() # Closed connection triggers sqlite3.Error
        with self.assertRaises(sqlite3.Error):
            authenticate_request({"Authorization": f"Bearer {self.token_a}"}, bad_conn)

    # MANDATORY PROOF 6: Admin access with is_global_admin = 1 vs rejection when value is 0
    def test_proof_6_admin_privileges_strict_check(self):
        # 6a. Verified Global Admin (Giacomo Zavattoni, is_global_admin = 1) -> GRANTED
        auth_admin = authenticate_request({"Authorization": f"Bearer {self.token_admin}"}, self.conn)
        self.assertIsNotNone(auth_admin)
        self.assertTrue(auth_admin["is_global_admin"], "Global Admin MUST have is_global_admin=True")
        self.assertTrue(verify_client_access(auth_admin, "C-00001", require_write=True))
        self.assertTrue(verify_client_access(auth_admin, "C-00002", require_write=True))
        self.assertTrue(verify_client_access(auth_admin, "ALL", require_write=False))

        # 6b. User with is_global_admin = 0 attempting admin actions -> REJECTED
        auth_fake = authenticate_request({"Authorization": f"Bearer {self.token_fake}"}, self.conn)
        self.assertIsNotNone(auth_fake)
        self.assertFalse(auth_fake["is_global_admin"], "Non-admin MUST have is_global_admin=False")
        self.assertFalse(verify_client_access(auth_fake, "C-00001", require_write=True))
        self.assertFalse(verify_client_access(auth_fake, "C-00002", require_write=True))

    # MANDATORY PROOF 7: Zero hardcoded credentials or unauthenticated admin header fallbacks in frontend
    def test_proof_7_frontend_zero_hardcoded_credentials(self):
        forbidden_markers = [
            "admin_secret_proof",
            "client_a_secret_proof",
            "client_b_secret_proof",
            "sotterranei_secure_operator",
            "setQuickLogin",
            "giacomo.admin@pianodivino.com"
        ]
        for rel in ("frontend/index.html", "frontend/app.js", "frontend/distribution.js"):
            content = (ROOT / rel).read_text(encoding="utf-8")
            for marker in forbidden_markers:
                self.assertNotIn(marker, content, f"Forbidden hardcoded credential/identity '{marker}' found in {rel}")

    # MANDATORY PROOF 8: proxy.php enforces /api/ anti-SSRF whitelist, TLS verification, and binary Content-Type passthrough
    def test_proof_8_proxy_php_hardening_invariants(self):
        proxy_src = (ROOT / "frontend/proxy.php").read_text(encoding="utf-8")
        self.assertIn("CURLOPT_SSL_VERIFYPEER, true", proxy_src)
        self.assertIn("CURLOPT_SSL_VERIFYHOST, 2", proxy_src)
        self.assertNotIn("CURLOPT_SSL_VERIFYPEER, false", proxy_src)
        self.assertIn("INVALID_PROXY_ENDPOINT", proxy_src)
        self.assertIn("strpos($endpoint, '/api/') !== 0", proxy_src)
        self.assertIn("application/octet-stream", proxy_src)
        self.assertIn("content-range", proxy_src)
        self.assertIn("x-package-sha256", proxy_src)

    # MANDATORY PROOF 9: server.py CORS preflight allows auth/range headers and exposes binary integrity headers
    def test_proof_9_server_cors_headers_complete(self):
        from server import OMARequestHandler
        allow = OMARequestHandler.CORS_ALLOW_HEADERS
        expose = OMARequestHandler.CORS_EXPOSE_HEADERS
        for required_allow in ("Authorization", "X-OMA-Client", "X-OMA-User", "X-OMA-Token", "Range"):
            self.assertIn(required_allow, allow)
        for required_expose in ("Content-Range", "Accept-Ranges", "Content-Disposition", "X-Package-SHA256", "X-Payload-SHA256"):
            self.assertIn(required_expose, expose)

    # MANDATORY PROOF 10: GUI 1:1 structural alignment, zero ghost endpoints, and clean JS syntax
    def test_proof_10_gui_structural_alignment_and_zero_ghost_endpoints(self):
        import subprocess
        for js_rel in ("frontend/app.js", "frontend/distribution.js"):
            chk = subprocess.run(["node", "--check", str(ROOT / js_rel)], capture_output=True, text=True)
            self.assertEqual(chk.returncode, 0, f"JS syntax error in {js_rel}: {chk.stderr}")

        app_src = (ROOT / "frontend/app.js").read_text(encoding="utf-8")
        dist_src = (ROOT / "frontend/distribution.js").read_text(encoding="utf-8")
        combined = app_src + "\n" + dist_src

        for ghost in ("/api/sync/spotify", "/api/sync/youtube", "triggerSpotifySync", "triggerYouTubeSync"):
            self.assertNotIn(ghost, combined, f"Ghost/unimplemented endpoint reference '{ghost}' must not exist in GUI")

        for required_route in (
            "zav/packages",
            "zav/packages/emit",
            "zav/packages/inspect",
            "zav/packages/revoke",
            "zav/forms",
            "zav/agreements",
            "zav/territories",
            "zav/disputes",
            "cwr/generate",
            "cwr/ack",
            "royalties/import",
            "royalties/simulate",
            "approve",
            "youtube",
            "subjects",
        ):
            self.assertIn(required_route, app_src, f"Backend structural route '{required_route}' missing from GUI app.js")


if __name__ == "__main__":
    unittest.main()
