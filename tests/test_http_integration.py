import os
import unittest
import json
from contextlib import closing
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
            partner = "test.partner@ephemeral.internal"
            conn.execute("INSERT INTO users VALUES (?,?,?,0)", (partner,"test:ephemeral","partner"))
            conn.execute("INSERT INTO client_access (cliente_id,user_id,role) VALUES ('C-00001',?,'catalog_manager')", (partner,))
            conn.executemany("INSERT INTO zav_verified_accounts VALUES ('C-00001',?,?,?)",
                [("test.client_a@ephemeral.internal","S-00001",1),(partner,"S-00007",0)])
            creds[partner] = hash_password("Partner_fixture")
            (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds))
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

    def _login(self, uid, pwd):
        st, d = self._http_request("POST", "/api/auth/login", {"user_id": uid, "password": pwd})
        self.assertEqual(st, 200)
        return d["token"]

    def test_live_http_6_zav_package_emit_inspect_download_and_revoke(self):
        token_a = self._login("test.client_a@ephemeral.internal", self.ephemeral_client_a_pass)
        token_b = self._login("test.client_b@ephemeral.internal", self.ephemeral_client_b_pass)
        token_admin = self._login("test.admin@ephemeral.internal", self.ephemeral_admin_pass)
        hdr_a = {"Authorization": f"Bearer {token_a}", "X-OMA-Client": "C-00001"}
        hdr_b = {"Authorization": f"Bearer {token_b}", "X-OMA-Client": "C-00002"}
        hdr_adm = {"Authorization": f"Bearer {token_admin}", "X-OMA-Client": "C-00001"}

        from test_backtest_bt04 import make_wav_pcm
        raw = make_wav_pcm()
        with closing(sqlite3.connect(self.db_path)) as db:
            tracks = db.execute("SELECT registrazione_id FROM tracklist WHERE uscita_id='U-00001'").fetchall()
            for (recording,) in tracks:
                for capability, territory in (("deliver","FR"),("download_original","WORLDWIDE")):
                    db.execute("INSERT INTO zav_master_permissions VALUES ('C-00001','S-00001',?,?,?,?,NULL,?)",
                               (recording, territory, capability, "2020-01-01", "a"*64))
            db.commit()
        st_empty, _ = self._http_request("POST", "/api/zav/packages/emit", {
            "package_type": "full", "territory":"FR", "release_ids": ["U-00001"]}, headers=hdr_a)
        self.assertEqual(st_empty, 422)
        for (rid,) in tracks:
            req = urllib.request.Request(f"{self.base_url}/api/media?entity=recording&owner={rid}&kind=audio&name=original.wav",
                                         data=raw, headers={**hdr_a, "Content-Type":"audio/wav"})
            with urllib.request.urlopen(req, timeout=5) as response:
                self.assertEqual(response.status, 201)
                fid = json.load(response)["file_id"]
        media = urllib.request.Request(f"{self.base_url}/api/audio/{fid}", headers={**hdr_a, "Range":"bytes=0-31"})
        with urllib.request.urlopen(media) as response:
            self.assertEqual(response.status, 206)
            self.assertEqual(response.read(), raw[:32])

        # 1. Emit v1 Full (.zav) with ERN 4.3.2 XSD + CWR v2.2 double-check gate
        st, emitted = self._http_request("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-HTTP-001",
            "package_type": "full",
            "release_ids": ["U-00001"],
            "work_ids": ["O-00001"],
            "recipient": "PARTNER-FR-01",
            "territory": "FR"
        }, headers=hdr_a)
        self.assertEqual(st, 201, f"Emit failed: {emitted}")
        self.assertEqual(emitted["revision"], 1)
        self.assertEqual(len(emitted["receipts"]), 2)
        self.assertTrue(all(r["is_valid"] for r in emitted["receipts"]))

        # 2. Emit v2 Delta (.zavdelta) -> auto-increments revision to 2, 0 audio bytes
        st2, emitted_delta = self._http_request("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-HTTP-001",
            "package_type": "delta",
            "release_ids": ["U-00001"],
            "work_ids": ["O-00001"],
            "recipient": "PARTNER-FR-01"
        }, headers=hdr_a)
        self.assertEqual(st2, 201)
        self.assertEqual(emitted_delta["revision"], 2)
        self.assertLess(emitted_delta["byte_size"], emitted["byte_size"])

        # 3. Check live status from rev 1 -> update_available (latest_revision == 2)
        st_stat, stat_info = self._http_request("GET", "/api/zav/packages/ZAV-HTTP-001/status?client_revision=1", headers=hdr_a)
        self.assertEqual(st_stat, 200)
        self.assertEqual(stat_info["status"], "update_available")
        self.assertEqual(stat_info["latest_revision"], 2)

        # 4. Inspect rev 1 via Workstation Decoder endpoint
        st_ins, ins_data = self._http_request("POST", "/api/zav/packages/inspect", {
            "package_id": "ZAV-HTTP-001",
            "revision": 1
        }, headers=hdr_a)
        self.assertEqual(st_ins, 200)
        self.assertTrue(ins_data["is_signature_valid"])
        self.assertFalse(ins_data["is_revoked"])

        # 5. Cross-tenant isolation: Client B blocked from downloading Client A's ZAV package (403)
        st_dl_b, _ = self._http_request("GET", "/api/zav/packages/ZAV-HTTP-001/1/download", headers=hdr_b)
        self.assertEqual(st_dl_b, 403)

        # 6. Authorized binary download for Client A verifies exact SHA-256 header & bytes
        import hashlib
        dl_req = urllib.request.Request(f"{self.base_url}/api/zav/packages/ZAV-HTTP-001/1/download", headers=hdr_a)
        with urllib.request.urlopen(dl_req, timeout=5) as dl_resp:
            raw_zip = dl_resp.read()
            self.assertEqual(dl_resp.status, 200)
            self.assertEqual(dl_resp.headers.get("X-Package-SHA256"), emitted["package_sha256"])
            self.assertEqual(hashlib.sha256(raw_zip).hexdigest(), emitted["package_sha256"])

        status, public = self._http_request("GET", "/api/zav/public/verify?sha256=" + emitted["package_sha256"])
        self.assertEqual(status, 200)
        self.assertTrue(public["has_update"])
        self.assertTrue(public["is_signature_valid"])
        self.assertNotIn("archive_integrity", public["public_manifest"])
        self.assertNotIn("revocation_reason", public)

        # 7. Non-admin cannot revoke (403); Global Admin revokes rev 1 -> status becomes revoked
        st_rev_deny, _ = self._http_request("POST", "/api/zav/packages/revoke", {
            "package_id": "ZAV-HTTP-001", "revision": 1, "reason": "Test attempt"
        }, headers=hdr_a)
        self.assertEqual(st_rev_deny, 403)

        st_rev_ok, rev_res = self._http_request("POST", "/api/zav/packages/revoke", {
            "package_id": "ZAV-HTTP-001", "revision": 1, "reason": "Superseded by v2 mandate"
        }, headers=hdr_adm)
        st_gone, _ = self._http_request("GET", "/api/zav/packages/ZAV-HTTP-001/1/download", headers=hdr_a)
        self.assertEqual(st_gone, 410)
        self.assertEqual(st_rev_ok, 200)
        self.assertEqual(rev_res["state"], "revoked")

    def test_live_http_7_agreements_territorial_map_and_soulbound_nft(self):
        token_a = self._login("test.client_a@ephemeral.internal", self.ephemeral_client_a_pass)
        hdr_a = {"Authorization": f"Bearer {token_a}", "X-OMA-Client": "C-00001"}

        # 1. Verify official 7 forms endpoint & tenant subjects
        st_f, forms = self._http_request("GET", "/api/zav/forms", headers=hdr_a)
        self.assertEqual(st_f, 200)
        self.assertEqual(len(forms["forms"]), 7)

        st_s, subjs = self._http_request("GET", "/api/subjects?limit=5", headers=hdr_a)
        self.assertEqual(st_s, 200)
        self.assertGreaterEqual(len(subjs["items"]), 2)
        p1, p2 = subjs["items"][0]["soggetto_id"], subjs["items"][1]["soggetto_id"]

        # 2. Propose SUB agreement -> Update terms (v2) -> Partner accepts v2 -> Grant FR,BE,LU -> Mint ERC-5192 NFT
        st_p, prop = self._http_request("POST", "/api/zav/agreements", {
            "action": "propose",
            "agreement_id": "AGR-HTTP-SUB-1",
            "form_type": "SUB",
            "initiator_id": p1,
            "partner_id": p2,
            "effective_from": "2026-01-01",
            "effective_to": "2028-12-31",
            "terms": {"commission_pct": 15, "territories": "FR,BE"}
        }, headers=hdr_a)
        self.assertEqual(st_p, 201)
        self.assertEqual(prop["version"], 1)

        st_u, upd = self._http_request("POST", "/api/zav/agreements", {
            "action": "update_terms",
            "agreement_id": "AGR-HTTP-SUB-1",
            "terms": {"commission_pct": 12.5, "territories": "FR,BE,LU"}
        }, headers=hdr_a)
        self.assertEqual(st_u, 200)
        self.assertEqual(upd["version"], 2)

        partner_token = self._login("test.partner@ephemeral.internal", "Partner_fixture")
        hdr_partner = {"Authorization": f"Bearer {partner_token}", "X-OMA-Client": "C-00001"}
        denied, _ = self._http_request("POST", "/api/zav/agreements", {
            "action":"accept", "agreement_id":"AGR-HTTP-SUB-1", "version":2, "partner_id":p2
        }, headers=hdr_a)
        self.assertEqual(denied, 403)
        st_acc, acc = self._http_request("POST", "/api/zav/agreements", {
            "action": "accept",
            "agreement_id": "AGR-HTTP-SUB-1",
            "version": 2,
            "partner_id": p2,
            "on_date": "2026-02-01"
        }, headers=hdr_partner)
        self.assertEqual(st_acc, 200)
        self.assertEqual(acc["status"], "accepted")

        st_g, grt = self._http_request("POST", "/api/zav/agreements", {
            "action": "grant_right",
            "agreement_id": "AGR-HTTP-SUB-1",
            "agreement_version": 2,
            "object_type": "work",
            "object_id": "O-00001",
            "right_type": "publishing_admin",
            "grantor_id": p1,
            "grantee_id": p2,
            "territory_scope": "REGIONAL",
            "territories_included": "FR,BE,LU",
            "share_percent": 50.0,
            "exclusive": True,
            "valid_from": "2026-01-01",
            "valid_to": "2028-12-31"
        }, headers=hdr_a)
        self.assertEqual(st_g, 201)

        st_map, tmap = self._http_request("GET", "/api/zav/territories?object_id=O-00001&right_type=publishing_admin&date=2026-06-01", headers=hdr_a)
        self.assertEqual(st_map, 200)
        self.assertEqual(tmap["territories"]["FR"]["grantee_id"], p2)
        self.assertIsNone(tmap["territories"]["IT"])

        st_nft, nft = self._http_request("POST", "/api/zav/agreements", {
            "action": "mint_nft",
            "agreement_id": "AGR-HTTP-SUB-1",
            "version": 2,
            "owner_wallet": "0x71C7656EC7ab88b098defB751B7401B5f6d8976F"
        }, headers=hdr_a)
        self.assertEqual(st_nft, 201)
        self.assertTrue(nft["is_locked"])

    def test_live_http_8_dispute_room_and_royalty_csv_import(self):
        token_a = self._login("test.client_a@ephemeral.internal", self.ephemeral_client_a_pass)
        hdr_a = {"Authorization": f"Bearer {token_a}", "X-OMA-Client": "C-00001"}

        # 1. Open neutral dispute room on 10% slice -> propose 6/4 retroactive -> unanimous approval -> durable instruction created
        st_c, _ = self._http_request("POST", "/api/zav/disputes", {"action":"consent"}, headers=hdr_a)
        self.assertEqual(st_c, 200)
        st_o, opened = self._http_request("POST", "/api/zav/disputes", {
            "action": "open",
            "case_id": "DSP-HTTP-01",
            "initiator_id": "S-00001",
            "object_type": "work",
            "object_id": "O-00001",
            "right_type": "publishing_admin",
            "territories": ["BE"],
            "period_from": "2026-01-01",
            "disputed_share": 10.0,
            "participants": ["S-00001", "S-00007"]
        }, headers=hdr_a)
        self.assertEqual(st_o, 201)
        self.assertEqual(opened["unfrozen_catalog_share"], 90.0)

        st_pr, prop = self._http_request("POST", "/api/zav/disputes", {
            "action": "propose",
            "case_id": "DSP-HTTP-01",
            "proposer_id": "S-00001",
            "shares_breakdown": {"Beneficiario A": 6.0, "Beneficiario B": 4.0},
            "effective_mode": "retroactive",
            "effective_date": "2026-01-01"
        }, headers=hdr_a)
        self.assertEqual(st_pr, 201)

        partner_token = self._login("test.partner@ephemeral.internal", "Partner_fixture")
        hdr_partner = {"Authorization": f"Bearer {partner_token}", "X-OMA-Client": "C-00001"}
        st_ap, settled = self._http_request("POST", "/api/zav/disputes", {
            "action": "approve",
            "case_id": "DSP-HTTP-01",
            "version": 1,
            "party_id": "S-00007"
        }, headers=hdr_partner)
        self.assertEqual(st_ap, 200)
        self.assertEqual(settled["status"], "settled")
        self.assertIn("durable_instruction", settled)

        # 2. Import normalized CSV royalty statement & verify idempotent replay
        csv_body = "isrc,netto_eur\nZZTST2600001,50.00\n"
        st_imp1, imp1 = self._http_request("POST", "/api/royalties/import", {
            "csv_text": csv_body,
            "file_name": "july_test.csv",
            "catalogo_id": "CAT-00001",
            "provider": "Spotify",
            "account": "acc-http-test",
            "period": "2026-07"
        }, headers=hdr_a)
        self.assertEqual(st_imp1, 201)
        self.assertFalse(imp1["idempotent_replay"])

        st_imp2, imp2 = self._http_request("POST", "/api/royalties/import", {
            "csv_text": csv_body,
            "file_name": "july_test.csv",
            "catalogo_id": "CAT-00001",
            "provider": "Spotify",
            "account": "acc-http-test",
            "period": "2026-07"
        }, headers=hdr_a)
        self.assertEqual(st_imp2, 200)
        self.assertTrue(imp2["idempotent_replay"])
        self.assertEqual(imp1["import_id"], imp2["import_id"])

        # 3. Verify YouTube DB route returns 200 cleanly
        st_yt, yt_data = self._http_request("GET", "/api/youtube", headers=hdr_a)
        self.assertEqual(st_yt, 200)
        self.assertIn("channels", yt_data)


if __name__ == "__main__":
    unittest.main()
