"""
Astra Third Audit Remediation — Block 2 Acceptance & Rejection Suite:
Server-Side Recipient-to-Tenant Identity Binding & Explicit Receiving Delegation (Schema v14).

Verifies Astra's exact closing criterion ("due partner validi, uno solo destinatario"):
  1. Sender (`C-00001`, PianoDivino) + TWO DISTINCT VALID REGISTERED PARTNERS:
     - Partner A: `DISCHI-SOTTERRANEI` (DPID `PADPIDA2026050202B`, bound server-side to `C-00007`).
     - Partner B: `ETICHETTA-BETA` (DPID `PADPIDA2026050303C`, bound server-side to `C-PARTNER-B`).
     - Delegate C: `DIST-DELEGATE` (tenant `C-DELEGATE-C`, NOT bound to Partner A's DPID).
  2. Sender emits an `external_verified` ZAV package addressed ONLY to Partner A (`DISCHI-SOTTERRANEI`):
     - Partner B tries to import Partner A's package into `C-PARTNER-B` (both by `package_id` and
       by raw `archive_b64`, spoofing recipient=`DISCHI-SOTTERRANEI` or `ETICHETTA-BETA`):
       -> REJECTED 403 `RECIPIENT_TENANT_MISMATCH`.
       -> ZERO writes in `C-PARTNER-B` (works=0, recordings=0, releases=0, agreements=0,
          right_grants=0, zav_package_deliveries=0).
     - Partner B tries to self-bind Partner A's DPID -> 403 (Global Admin required);
       Global Admin attempting to bind Partner A's active DPID to Partner B -> 422
       `DPID_ALREADY_BOUND_TO_ANOTHER_TENANT`.
     - Partner A imports the package into `C-00007` -> 200 OK (`direct_tenant_binding`,
       `attested_recipient_dpid='PADPIDA2026050202B'`, XSD=PASS, CWR=PASS, partner=pending).
  3. Explicit Time-Bounded Receiving Delegation (evaluated against Server UTC Clock):
     - Before delegation: `C-DELEGATE-C` is REJECTED 403 (zero writes).
     - Partner B CANNOT grant delegation on behalf of Partner A (403).
     - Partner A grants explicit June 2026 import delegation to `C-DELEGATE-C` for Partner A's DPID.
     - Inside server UTC window (2026-06-15): `C-DELEGATE-C` imports successfully (200 OK,
       `recipient_binding_mode='explicit_delegation'`, `delegation_id` recorded).
     - After expiry (server UTC = 2026-07-01): `C-DELEGATE-C` is REJECTED 403.
     - After revocation (`revoke_import_delegation`, even back inside June window): REJECTED 403.
"""
import base64
from contextlib import closing
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from auth import hash_password
import contracts_accounting
from migrate_catalog import migrate_copy
import server
from server import OMARequestHandler


def _make_cover() -> bytes:
    img = Image.new("RGB", (600, 600), (40, 140, 190))
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=90)
    return out.getvalue()


class AuditR3Step2RecipientBindingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "audit_r3_step2_v14.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {
            "giacomo@oma.internal": "GiacomoR3B2_!2026",
            "sender.r3@oma.internal": "SenderR3B2_!2026",
            "partner.a@oma.internal": "PartnerAR3_!2026",
            "partner.b@oma.internal": "PartnerBR3_!2026",
            "delegate.c@oma.internal": "DelegateCR3_!2026",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        with closing(sqlite3.connect(cls.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                assert conn.execute("PRAGMA user_version").fetchone()[0] == 14
                conn.execute(
                    "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES ('giacomo@oma.internal', 'test:r3s2', 'sub|giacomo', 1)"
                )
                for uid in ("sender.r3@oma.internal", "partner.a@oma.internal", "partner.b@oma.internal", "delegate.c@oma.internal"):
                    conn.execute(
                        "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:r3s2', ?, 0)",
                        (uid, f"sub|{uid}"),
                    )
                for cid, name in (
                    ("C-00007", "Dischi Sotterranei Srl"),
                    ("C-PARTNER-B", "Etichetta Beta Srl"),
                    ("C-DELEGATE-C", "Distributore Delegato Srl"),
                ):
                    conn.execute(
                        "INSERT OR IGNORE INTO clients (cliente_id, nome, gsheet_id, stato, version) VALUES (?, ?, ?, 'Attivo', 1)",
                        (cid, name, f"GS-{cid}"),
                    )
                    conn.execute(
                        "INSERT OR REPLACE INTO zav_client_plans (cliente_id, plan_tier, max_tracks) VALUES (?, 'pro', 12)",
                        (cid,),
                    )
                conn.executemany(
                    "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES (?, ?, 'catalog_manager')",
                    [
                        ("C-00001", "sender.r3@oma.internal"),
                        ("C-00007", "partner.a@oma.internal"),
                        ("C-PARTNER-B", "partner.b@oma.internal"),
                        ("C-DELEGATE-C", "delegate.c@oma.internal"),
                    ],
                )
                conn.execute(
                    "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES ('S-R3S2-SND', 'C-00001', 'PianoDivino Srl', '00456789012', 'Editore,Produttore', 1)"
                )
                conn.execute(
                    """INSERT INTO zav_account_representations (
                        rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                    ) VALUES ('REP-R3S2-SND', 'C-00001', 'sender.r3@oma.internal', 'S-R3S2-SND', 'operator', 1, 'active', ?, '2025-01-01', NULL)""",
                    ("1" * 64,),
                )
                conn.execute("INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES ('W-R3S2-01', 'C-00001', 'Counterparty Bound Work', 'T8500000001', 'SIAE-R3S2-01', 'SIAE', 'IT', 'Pronta', 1)")
                conn.execute("INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-R3S2-01', 'S-R3S2-SND', 'E', 'ownership', '', 5000, 5000, 5000)")
                conn.execute("INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr) VALUES ('C-00001', 'W-R3S2-01', 'S-R3S2-SND', 'CA', 'ownership', '', 5000, 5000, 5000)")
                conn.execute(
                    """INSERT INTO recordings (
                        registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                        titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                        etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                    ) VALUES ('R-R3S2-01', 'CAT-00001', 'C-00001', 'ITR3B2600001', 'ITR3B2600001',
                              'Counterparty Bound Track', 'Original', 'S-R3S2-SND', 'Bound Artist', 180, 'Audio', 'IT',
                              'PianoDivino Records', 2026, '2026 PianoDivino', 'Pronto', 1, 0, 1)"""
                )
                conn.execute("INSERT INTO recording_works (cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato, verificatore) VALUES ('C-00001', 'R-R3S2-01', 'W-R3S2-01', 1, 'Incisione', 'Test', 'Verificato', 'OMA')")
                conn.execute("INSERT INTO releases (uscita_id, cliente_id, formato, titolo, upc_ean, etichetta, data_uscita, stato_ddex, version) VALUES ('U-R3S2-01', 'C-00001', 'Singolo', 'Counterparty Bound Single', '8085000000011', 'PianoDivino Records', '2026-06-01', 'Pronto', 1)")
                conn.execute("INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-00001', 'U-R3S2-01', 1, 1, 'R-R3S2-01')")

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
        contracts_accounting.set_server_utc_clock(None)
        cls.srv.shutdown()
        cls.srv.server_close()
        os.environ.pop("OMA_CONFIG_DIR", None)
        os.environ.pop("OMA_DB_PATH", None)
        cls.tmp.cleanup()

    def _hdr(self, uid, client):
        data = json.dumps({"user_id": uid, "password": self.passwords[uid]}).encode("utf-8")
        req = urllib.request.Request(f"{self.base_url}/api/auth/login", data=data, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            tok = json.loads(r.read().decode())["token"]
        return {"Authorization": f"Bearer {tok}", "X-OMA-Client": client}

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
                raw = r.read().decode()
                return r.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"raw": raw}

    def _tenant_row_counts(self, cliente_id: str) -> dict:
        with closing(sqlite3.connect(self.db_path)) as conn:
            return {
                tbl: conn.execute(f"SELECT COUNT(*) FROM {tbl} WHERE cliente_id=?", (cliente_id,)).fetchone()[0]
                for tbl in ("works", "recordings", "releases", "agreements", "right_grants", "zav_package_deliveries")
            }

    def _set_server_utc(self, iso_ts: str):
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).astimezone(timezone.utc)
        contracts_accounting.set_server_utc_clock(lambda _dt=dt: _dt)

    def test_r3_step2_two_valid_partners_only_recipient_imports_zero_writes_elsewhere_and_explicit_delegation(self):
        hdr_g = self._hdr("giacomo@oma.internal", "C-00001")
        hdr_snd = self._hdr("sender.r3@oma.internal", "C-00001")
        hdr_pa = self._hdr("partner.a@oma.internal", "C-00007")
        hdr_pb = self._hdr("partner.b@oma.internal", "C-PARTNER-B")
        hdr_dc = self._hdr("delegate.c@oma.internal", "C-DELEGATE-C")

        # 1. Sender configures sender + SIAE + TWO distinct valid registered partners (Partner A & Partner B)
        for body in (
            {"action": "configure_identity", "role": "sender", "code": "PIANODIVINO", "legal_name": "PianoDivino Srl", "dpid": "PADPIDA2026050101A", "ipi_name_number": "00456789012"},
            {"action": "configure_identity", "role": "society", "code": "SIAE", "legal_name": "SIAE", "cisac_society_code": "044"},
            {"action": "configure_identity", "role": "partner", "code": "DISCHI-SOTTERRANEI", "legal_name": "Dischi Sotterranei Srl", "dpid": "PADPIDA2026050202B", "ipi_name_number": "00987654321"},
            {"action": "configure_identity", "role": "partner", "code": "ETICHETTA-BETA", "legal_name": "Etichetta Beta Srl", "dpid": "PADPIDA2026050303C", "ipi_name_number": "00776655443"},
        ):
            self.assertEqual(self._req("POST", "/api/zav/destinations", body, headers=hdr_snd)[0], 201)

        # 2. Owner (Global Admin) attests server-side tenant <-> DPID bindings for Partner A (C-00007) and Partner B (C-PARTNER-B)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "bind_tenant_identity", "target_cliente_id": "C-00007",
            "organization_code": "DISCHI-SOTTERRANEI", "legal_name": "Dischi Sotterranei Srl",
            "dpid": "PADPIDA2026050202B", "ipi_name_number": "00987654321",
        }, headers=hdr_g)[0], 201)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "bind_tenant_identity", "target_cliente_id": "C-PARTNER-B",
            "organization_code": "ETICHETTA-BETA", "legal_name": "Etichetta Beta Srl",
            "dpid": "PADPIDA2026050303C", "ipi_name_number": "00776655443",
        }, headers=hdr_g)[0], 201)

        # Security rejections on binding:
        # (a) Non-admin Partner B CANNOT self-bind Partner A's DPID -> 403
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "bind_tenant_identity", "target_cliente_id": "C-PARTNER-B",
            "organization_code": "DISCHI-SOTTERRANEI", "legal_name": "Hijack Attempt",
            "dpid": "PADPIDA2026050202B",
        }, headers=hdr_pb)[0], 403)
        # (b) Even Global Admin CANNOT bind an already-active DPID to a second tenant -> 422 DPID_ALREADY_BOUND_TO_ANOTHER_TENANT
        st_dup, err_dup = self._req("POST", "/api/zav/destinations", {
            "action": "bind_tenant_identity", "target_cliente_id": "C-PARTNER-B",
            "organization_code": "DISCHI-SOTTERRANEI", "legal_name": "Duplicate DPID",
            "dpid": "PADPIDA2026050202B",
        }, headers=hdr_g)
        self.assertEqual(st_dup, 422, err_dup)
        self.assertIn("dpid_already_bound_to_another_tenant", err_dup.get("error", "").lower())

        # 3. Upload & authorize cover art, then emit external_verified package addressed ONLY to Partner A (DISCHI-SOTTERRANEI)
        _, cov = self._req(
            "POST", "/api/media?entity=release&owner=U-R3S2-01&kind=artwork&name=r3s2_cov.jpg",
            raw_bytes=_make_cover(), content_type="image/jpeg", headers=hdr_snd,
        )
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "authorize_artwork", "entity_type": "release", "entity_id": "U-R3S2-01",
            "file_id": cov["file_id"], "rights_holder_id": "S-R3S2-SND", "territories": "WORLDWIDE", "evidence_sha256": "d" * 64,
        }, headers=hdr_snd)[0], 201)

        st_em, em = self._req("POST", "/api/zav/packages/emit", {
            "package_id": "ZAV-R3S2-FOR-PARTNER-A", "package_type": "light",
            "release_ids": ["U-R3S2-01"], "work_ids": ["W-R3S2-01"],
            "recipient": "DISCHI-SOTTERRANEI", "recipient_society": "SIAE",
        }, headers=hdr_snd)
        self.assertEqual(st_em, 201, em)
        self.assertEqual(em["delivery_profile"], "external_verified")

        with closing(sqlite3.connect(self.db_path)) as conn:
            pkg_path = Path(conn.execute(
                "SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-R3S2-FOR-PARTNER-A' AND revision=1"
            ).fetchone()[0])
        pkg_b64 = base64.b64encode(pkg_path.read_bytes()).decode("ascii")

        # Baseline counts in C-PARTNER-B and C-DELEGATE-C MUST be 0 across all catalog/delivery tables
        zero_counts = {k: 0 for k in ("works", "recordings", "releases", "agreements", "right_grants", "zav_package_deliveries")}
        self.assertEqual(self._tenant_row_counts("C-PARTNER-B"), zero_counts)
        self.assertEqual(self._tenant_row_counts("C-DELEGATE-C"), zero_counts)

        # ---- 4. NON-RECIPIENT VALID PARTNER B ATTEMPTS IMPORT -> 403 RECIPIENT_TENANT_MISMATCH + ZERO WRITES! ----
        for body in (
            {"package_id": "ZAV-R3S2-FOR-PARTNER-A", "revision": 1, "recipient": "ETICHETTA-BETA"},
            {"package_id": "ZAV-R3S2-FOR-PARTNER-A", "revision": 1, "recipient": "DISCHI-SOTTERRANEI"},
            {"archive_b64": pkg_b64, "recipient": "DISCHI-SOTTERRANEI"},
        ):
            st_b, err_b = self._req("POST", "/api/zav/packages/import", body, headers=hdr_pb)
            self.assertEqual(st_b, 403, (body.keys(), err_b))
            self.assertIn("recipient_tenant_mismatch", err_b.get("error", "").lower())

        # CRITICAL INVARIANT: ZERO writes occurred in C-PARTNER-B!
        self.assertEqual(self._tenant_row_counts("C-PARTNER-B"), zero_counts)

        # Delegate C without delegation -> ALSO 403 + ZERO writes!
        st_c0, err_c0 = self._req("POST", "/api/zav/packages/import", {
            "archive_b64": pkg_b64, "recipient": "DISCHI-SOTTERRANEI",
        }, headers=hdr_dc)
        self.assertEqual(st_c0, 403, err_c0)
        self.assertEqual(self._tenant_row_counts("C-DELEGATE-C"), zero_counts)

        # ---- 5. ATTESTED RECIPIENT PARTNER A (C-00007) IMPORTS CLEANLY -> 200 OK ----
        st_a, imp_a = self._req("POST", "/api/zav/packages/import", {
            "package_id": "ZAV-R3S2-FOR-PARTNER-A", "revision": 1,
            "recipient": "DISCHI-SOTTERRANEI", "expected_source_client": "C-00001",
        }, headers=hdr_pa)
        self.assertEqual(st_a, 200, imp_a)
        self.assertEqual(imp_a["recipient_binding_mode"], "direct_tenant_binding")
        self.assertEqual(imp_a["attested_recipient_dpid"], "PADPIDA2026050202B")
        self.assertEqual(imp_a["outcomes"]["xsd"]["status"], "PASS")
        self.assertEqual(imp_a["outcomes"]["cwr"]["status"], "PASS")
        self.assertEqual(imp_a["outcomes"]["partner_acceptance"]["status"], "pending")
        self.assertEqual(imp_a["reconstructed"]["counts"]["works_created"], 1)
        self.assertEqual(imp_a["reconstructed"]["counts"]["recordings_created"], 1)
        self.assertEqual(imp_a["reconstructed"]["counts"]["releases_created"], 1)

        # Verify Partner B STILL has zero writes!
        self.assertEqual(self._tenant_row_counts("C-PARTNER-B"), zero_counts)

        # ---- 6. EXPLICIT TIME-BOUNDED RECEIVING DELEGATION (Partner A -> C-DELEGATE-C) ----
        # Rejection: Partner B cannot delegate Partner A's receiving rights (403)
        self.assertEqual(self._req("POST", "/api/zav/destinations", {
            "action": "grant_import_delegation", "principal_cliente_id": "C-00007",
            "delegate_cliente_id": "C-DELEGATE-C", "valid_from": "2026-06-01T00:00:00Z",
            "expires_at": "2026-06-30T23:59:59Z", "reason": "Unauthorized delegation attempt",
        }, headers=hdr_pb)[0], 403)

        # Partner A grants explicit time-bounded receiving delegation to C-DELEGATE-C for June 2026
        st_del, del_res = self._req("POST", "/api/zav/destinations", {
            "action": "grant_import_delegation", "principal_cliente_id": "C-00007",
            "delegate_cliente_id": "C-DELEGATE-C",
            "scope_package_id": "ZAV-R3S2-FOR-PARTNER-A",
            "valid_from": "2026-06-01T00:00:00Z", "expires_at": "2026-06-30T23:59:59Z",
            "reason": "Authorized external technical distributor import for June 2026",
        }, headers=hdr_pa)
        self.assertEqual(st_del, 201, del_res)
        del_id = del_res["delegation_id"]

        try:
            # (a) Inside server UTC window (2026-06-15): C-DELEGATE-C imports cleanly (200 OK, explicit_delegation)
            self._set_server_utc("2026-06-15T12:00:00Z")
            st_c_ok, imp_c = self._req("POST", "/api/zav/packages/import", {
                "archive_b64": pkg_b64, "recipient": "DISCHI-SOTTERRANEI",
            }, headers=hdr_dc)
            self.assertEqual(st_c_ok, 200, imp_c)
            self.assertEqual(imp_c["recipient_binding_mode"], "explicit_delegation")
            self.assertEqual(imp_c["delegation_id"], del_id)
            self.assertEqual(imp_c["attested_recipient_dpid"], "PADPIDA2026050202B")

            # (b) After server UTC expiry (2026-07-01): C-DELEGATE-C is immediately blocked (403)!
            self._set_server_utc("2026-07-01T00:00:01Z")
            st_c_exp, err_c_exp = self._req("POST", "/api/zav/packages/import", {
                "archive_b64": pkg_b64, "recipient": "DISCHI-SOTTERRANEI",
            }, headers=hdr_dc)
            self.assertEqual(st_c_exp, 403, err_c_exp)
            self.assertIn("recipient_tenant_mismatch", err_c_exp.get("error", "").lower())

            # (c) Revocation by Partner A: C-DELEGATE-C is blocked even back inside June window (403)!
            self._set_server_utc("2026-06-15T12:00:00Z")
            self.assertEqual(self._req("POST", "/api/zav/destinations", {
                "action": "revoke_import_delegation", "principal_cliente_id": "C-00007", "delegation_id": del_id,
            }, headers=hdr_pa)[0], 200)
            st_c_rev, _ = self._req("POST", "/api/zav/packages/import", {
                "archive_b64": pkg_b64, "recipient": "DISCHI-SOTTERRANEI",
            }, headers=hdr_dc)
            self.assertEqual(st_c_rev, 403)
        finally:
            contracts_accounting.set_server_utc_clock(None)


if __name__ == "__main__":
    unittest.main()
