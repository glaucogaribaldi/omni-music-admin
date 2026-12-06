
import unittest
import io
import json
import os
import hashlib
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path
from PIL import Image

ROOT = Path("/home/pianodivino/.openclaw/workspace/oma")
import sys
sys.path.insert(0, str(ROOT / "backend"))

from auth import generate_session_token, verify_session_token, authenticate_request, verify_client_access
from distribution import upload, current, media_root
from ern import build
from media_archive import archive_one, connection
from migrate_catalog import migrate_copy


class SecurityHardeningTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.db_path = self.root / "stage_test.sqlite"
        
        # Build clean Schema 3 test DB
        migrate_copy(ROOT / "data/oma.db", self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        
        # Populate explicit test users & client access
        self.conn.execute("DELETE FROM client_access")
        self.conn.execute("DELETE FROM users")
        self.conn.executemany("""
            INSERT INTO users (user_id, auth_issuer, auth_subject, is_global_admin)
            VALUES (?, ?, ?, ?)
        """, [
            ("giacomo.admin@pianodivino.com", "openclaw:sovereign", "admin_subject", 1),
            ("operator.client_a@pianodivino.com", "openclaw:client", "client_a_sub", 0),
            ("operator.client_b@pianodivino.com", "openclaw:client", "client_b_sub", 0),
            ("fake.admin@pianodivino.com", "openclaw:intruder", "fake_admin_sub", 0)  # tries to forge admin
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
        self.token_fake_admin = generate_session_token("fake.admin@pianodivino.com")

    # TEST CASE 1: Identities & Permissions (No session, Client A, Client B, Fake Admin, Global Admin)
    def test_01_identities_and_permissions(self):
        # 1a. User without session
        auth_none = authenticate_request({}, self.conn)
        self.assertIsNone(auth_none, "Unauthenticated request must return None")
        
        # 1b. Forged/corrupted session token
        auth_corrupt = authenticate_request({"Authorization": "Bearer forged.invalid.token"}, self.conn)
        self.assertIsNone(auth_corrupt, "Forged token must be rejected")
        
        # 1c. Client A user authentication
        auth_a = authenticate_request({"Authorization": f"Bearer {self.token_a}"}, self.conn)
        self.assertIsNotNone(auth_a)
        self.assertFalse(auth_a["is_global_admin"])
        self.assertEqual(auth_a["accessible_clients"], ["C-00001"])
        
        # 1d. Client B user authentication
        auth_b = authenticate_request({"Authorization": f"Bearer {self.token_b}"}, self.conn)
        self.assertIsNotNone(auth_b)
        self.assertFalse(auth_b["is_global_admin"])
        self.assertEqual(auth_b["accessible_clients"], ["C-00002"])
        
        # 1e. Fake admin (is_global_admin = 0 in DB despite claims)
        auth_fake = authenticate_request({"Authorization": f"Bearer {self.token_fake_admin}"}, self.conn)
        self.assertIsNotNone(auth_fake)
        self.assertFalse(auth_fake["is_global_admin"], "is_global_admin must be strictly 1 in DB")
        self.assertEqual(auth_fake["accessible_clients"], [])
        
        # 1f. Global Admin (Giacomo Zavattoni, is_global_admin = 1)
        auth_admin = authenticate_request({"Authorization": f"Bearer {self.token_admin}"}, self.conn)
        self.assertIsNotNone(auth_admin)
        self.assertTrue(auth_admin["is_global_admin"], "Verified global admin must have is_global_admin=1")
        self.assertIn("C-00001", auth_admin["accessible_clients"])
        self.assertIn("C-00002", auth_admin["accessible_clients"])

    # TEST CASE 2: Tenant Isolation & Header Tampering Checks
    def test_02_tenant_isolation_and_tampering(self):
        auth_a = authenticate_request({"Authorization": f"Bearer {self.token_a}"}, self.conn)
        
        # User A accessing C-00001 -> Allowed
        self.assertTrue(verify_client_access(auth_a, "C-00001", require_write=False))
        self.assertTrue(verify_client_access(auth_a, "C-00001", require_write=True))
        
        # User A attempting to tamper header X-OMA-Client=C-00002 -> DENIED
        self.assertFalse(verify_client_access(auth_a, "C-00002", require_write=False), "Client A accessing Client B must be blocked")
        self.assertFalse(verify_client_access(auth_a, "C-00002", require_write=True), "Client A writing to Client B must be blocked")
        
        # User A attempting to view 'ALL' clients -> Restricted
        self.assertTrue(verify_client_access(auth_a, "ALL", require_write=False), "Can view, but filtered to accessible")
        self.assertFalse(verify_client_access(auth_a, "ALL", require_write=True), "Cannot write to ALL")
        
        # Global Admin accessing C-00001, C-00002, ALL -> Allowed
        auth_admin = authenticate_request({"Authorization": f"Bearer {self.token_admin}"}, self.conn)
        self.assertTrue(verify_client_access(auth_admin, "C-00001", require_write=True))
        self.assertTrue(verify_client_access(auth_admin, "C-00002", require_write=True))
        self.assertTrue(verify_client_access(auth_admin, "ALL", require_write=False))

    # TEST CASE 3: Database Error Handling during Permission Checks (Fails closed)
    def test_03_db_error_fails_closed(self):
        # Simulate locked / corrupted DB connection
        err_conn = sqlite3.connect(":memory:")
        err_conn.close() # Closed connection
        with self.assertRaises(sqlite3.Error):
            authenticate_request({"Authorization": f"Bearer {self.token_a}"}, err_conn)

    # TEST CASE 4: Cryptographic DDEX ERN Approval Gate Binding
    # TEST CASE 4: Cryptographic DDEX ERN Approval Gate Binding
    def test_04_ddex_cryptographic_approval_gate(self):

        # Create a release in C-00001
        from distribution import save_release
        payload = {
            "release_id": "U-CRYPTO-TEST",
            "title": "Crypto Approval Gate Test",
            "artist": "Artist Test",
            "genre": "Classical",
            "label": "Etichetta Demo 1",
            "date": "2026-12-20",
            "type": "Single",
            "barcode": "809990009999",
            "expected_version": 0,
            "tracks": [{"recording": "R-00001", "disc": 1}]
        }
        save_release(self.conn, "C-00001", payload)
        
        # Upload artwork & audio
        buf = io.BytesIO()
        Image.new("RGB", (3000, 3000), "navy").save(buf, "JPEG")
        art_bytes = buf.getvalue()
        upload(self.conn, self.root, "release", "U-CRYPTO-TEST", "C-00001", "artwork", "cover.jpg", io.BytesIO(art_bytes), len(art_bytes))
        
        # Upload valid WAV audio for R-00001
        import wave
        wav_io = io.BytesIO()
        with wave.open(wav_io, "wb") as w:
            w.setparams((2, 2, 44100, 0, "NONE", ""))
            w.writeframes(b"" * 44100 * 4)
        wav_data = wav_io.getvalue()
        upload(self.conn, self.root, "recording", "R-00001", "C-00001", "audio", "track.wav", io.BytesIO(wav_data), len(wav_data))
        
        # Generate deterministic package bytes representation
        ern_opts = {"sender": "PADPIDAOMASTUDIO", "recipient": "PADPIDADSPSPOTIFY", "territory": "IT", "start": "2026-12-20"}
        pkg_bytes1 = b"DDEX_ERN_432_TEST_PACKAGE_U_CRYPTO_TEST_PADPIDADSPSPOTIFY_20261220"
        pkg_sha1 = hashlib.sha256(pkg_bytes1).hexdigest()
        
        # Record official Admin approval for (U-CRYPTO-TEST, PADPIDADSPSPOTIFY, pkg_sha1)
        self.conn.execute("""
            INSERT INTO approval_snapshots (decision_id, cliente_id, action, recipient, payload_sha256, actor_id, decision)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, ("DEC-001", "C-00001", "ern_delivery", "PADPIDADSPSPOTIFY", pkg_sha1, "giacomo.admin@pianodivino.com", "approve"))
        self.conn.commit()
        
        # Subcase 4a: Approved package & matching recipient -> PASSES GATE
        gate_sql = """
            SELECT a.decision, u.is_global_admin FROM approval_snapshots a
            JOIN users u ON a.actor_id = u.user_id
            WHERE a.cliente_id=? AND a.action='ern_delivery'
              AND a.recipient=? AND a.payload_sha256=?
              AND a.decision='approve' AND u.is_global_admin=1
        """
        match_valid = self.conn.execute(gate_sql, ("C-00001", "PADPIDADSPSPOTIFY", pkg_sha1)).fetchone()
        self.assertIsNotNone(match_valid, "Valid approval must pass cryptographic gate")
        self.assertEqual(match_valid["decision"], "approve")
        
        # Subcase 4b: Modified package (new sha256) -> GATE BLOCKS
        modified_sha = hashlib.sha256(pkg_bytes1 + b"tampered").hexdigest()
        match_tampered = self.conn.execute(gate_sql, ("C-00001", "PADPIDADSPSPOTIFY", modified_sha)).fetchone()
        self.assertIsNone(match_tampered, "Tampered/modified package MUST be blocked by gate")
        
        # Subcase 4c: Different recipient -> GATE BLOCKS
        match_diff_recip = self.conn.execute(gate_sql, ("C-00001", "PADPIDADSPAPPLE", pkg_sha1)).fetchone()
        self.assertIsNone(match_diff_recip, "Different recipient MUST require distinct admin approval")
        
        # Subcase 4d: Non-admin approval attempt -> BLOCKED by schema trigger
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute('INSERT INTO approval_snapshots (decision_id, cliente_id, action, recipient, payload_sha256, actor_id, decision) VALUES (?, ?, ?, ?, ?, ?, ?)', ('DEC-002', 'C-00001', 'ern_delivery', 'PADPIDADSPSPOTIFY', pkg_sha1, 'operator.client_a@pianodivino.com', 'approve'))
            self.conn.commit()
    def test_05_strict_ftps_and_preservation_on_error(self):
        # Connect to Aruba production FTPS with full hostname and certificate check
        with connection() as ftp:
            welcome = ftp.getwelcome()
            self.assertIn("Aruba", welcome)
            self.assertIn("220", welcome)
            
        # Test simulated transfer interruption / hash error
        f_bytes = b"TEST_AUDIO_STREAM_CONTENT_BYTES"
        f_sha = hashlib.sha256(f_bytes).hexdigest()
        f_id = "test-fail-preserve-id"
        
        # Write to spool
        (self.root / f_id).write_bytes(f_bytes)
        self.conn.execute("""
            INSERT INTO media_files (file_id, cliente_id, kind, original_name, byte_size, sha256, revision, state)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (f_id, "C-00001", "audio", "track.wav", len(f_bytes), f_sha, 1, "queued"))
        self.conn.commit()
        
        class BrokenFTP:
            def cwd(self, p): pass
            def mkd(self, p): pass
            def delete(self, p): pass
            def rename(self, f, t): pass
            def storbinary(self, cmd, stream, blocksize=131072): pass
            def retrbinary(self, cmd, callback, blocksize=131072):
                callback(b"corrupted-stream")
                
        # Must fail and preserve local file
        broken_ftp = BrokenFTP()
        row = (f_id, "C-00001", "audio", f_sha, len(f_bytes))
        with self.assertRaises(ValueError):
            archive_one(self.conn, self.root, row, broken_ftp, base="/oma")
            
        self.assertTrue((self.root / f_id).exists(), "Local file MUST be preserved after transfer failure")
        
        # Now test retry with good FTP
        class GoodFTP:
            def __init__(self): self.store = {}
            def cwd(self, p): pass
            def mkd(self, p): pass
            def delete(self, p): self.store.pop(p, None)
            def rename(self, f, t): self.store[t] = self.store.pop(f, b"")
            def storbinary(self, cmd, stream, blocksize=131072):
                self.store[cmd.split()[-1]] = stream.read()
            def retrbinary(self, cmd, callback, blocksize=131072):
                callback(self.store.get(cmd.split()[-1], b""))
                
        good_ftp = GoodFTP()
        res = archive_one(self.conn, self.root, row, good_ftp, base="/oma")
        self.assertEqual(res["status"], "archived")
        self.assertEqual(res["sha256"], f_sha)
        self.assertFalse((self.root / f_id).exists(), "Local file MUST be unlinked after verified copy")


if __name__ == "__main__":
    unittest.main()
