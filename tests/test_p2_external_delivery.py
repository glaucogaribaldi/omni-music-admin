"""
P2 Block 8 End-to-End Pilot Verification Suite: External Delivery & Handover for Dischi Sotterranei (C-00007).

Exercises the complete external delivery pilot over live loopback HTTP + standalone
`players/zav_player/zav_player.py` CLI on a clean Schema v10 database copy:
  (a) Anonymous Public Delivery (Light R1 -> Delta R2):
      - Zero-account verification (`GET /api/zav/public/keys`, `/verify`, `/status`, `/updates/...`).
      - Standalone player CLI offline verification + online read-only managed copy update (0o555/0o444).
  (b) Authorized Private Delivery (Full `.zav`):
      - Real 44.1 kHz 16-bit stereo WAV master, real DPID/IPI/CISAC identities, recording credits,
        explicitly authorized JPEG cover art, DSP links, 2 UPCs -> 1 deduplicated master,
        XSD ERN 4.3.2 (x2) + CWR v2.2 (x1) PASS receipts.
      - Scoped external partner (`partner.ds@oma.internal`, zero general `client_access` on `C-00001`)
        authenticated download via HTTP 206 Range + unified private online read (`GET /api/zav/private/read`
        for `agreement_document`, `statement_extract`, `master_original`, `package_private`) +
        authorized chunked master decryption (`stream_authorized_master`).
  (c) Recipient Feedback, Update & Rectification Loop:
      - Zero-duplicate round-trip import into clean `C-00007` tenant (1st import creates, 2nd replay reuses).
      - Partner receipt & return link (`POST /api/zav/packages/partner-outcome`, `GET /api/zav/destinations`)
        tracking distinct `xsd`, `cwr`, and `partner_acceptance` outcomes.
      - Revision update link (R1 -> R2 delta update verified by recipient standalone player CLI).
      - Rectification / dispute link: opening neutral dispute room on contested share, closing period,
        unanimous retroactive settlement, reopening accounting period, applying bound adjustment
        (`0` variance, `0` suspended cents).
  (d) Cross-Platform Free Player Matrix Generation:
      - Builds & verifies `ZAV-Player-macOS.zip` (`ZAV Player.app`), `ZAV-Player-Windows.zip`
        (`.bat`/`.ps1`/`install-windows.ps1`), `ZAV-Player-Linux.tar.gz` (`.sh`/`.desktop`/`install-linux.sh`),
        `SHA256SUMS.txt`, zero private keys across all bundles, and Linux bundle CLI smoke execution.
  (e) Concrete Fail-Closed Rejections:
      - Anonymous caller fetching Full package via `/api/zav/public/updates` (403).
      - Anonymous caller reading private contract or master via `/api/zav/private/read` (401).
      - Unrelated authenticated user accessing Dischi Sotterranei private deliverables (403).
      - Partner `accepted` decision on an XSD-failing package (409).
      - Tampered public archive rejected offline by standalone player CLI (`is_signature_valid=False`).
"""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import tarfile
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

from auth import hash_password
from build_players import build_all_distributions
from migrate_catalog import migrate_copy
import server
from server import OMARequestHandler
from zav.packager import ZavKeyService, ZavPackager, hash_file_chunked


def _make_wav_16bit_stereo(duration_samples: int = 8820) -> bytes:
    """Generates a deterministic 44.1 kHz 16-bit stereo PCM WAV master."""
    pcm = b"\x22\x04\xdd\xfb" * (duration_samples // 2)
    fmt_chunk = struct.pack("<HHIIHH", 1, 2, 44100, 44100 * 4, 4, 16)
    body = (
        b"WAVE"
        + b"fmt "
        + struct.pack("<I", len(fmt_chunk))
        + fmt_chunk
        + b"data"
        + struct.pack("<I", len(pcm))
        + pcm
    )
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _make_jpeg_cover(color=(18, 64, 132)) -> bytes:
    img = Image.new("RGB", (640, 640), color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


class P2ExternalDeliveryPilotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.db_path = cls.root / "p2_pilot_ds_v10.sqlite"
        cls.config_dir = cls.root / "config"
        cls.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        migrate_copy(ROOT / "data/oma.db", cls.db_path)

        cls.passwords = {
            "sender.op@oma.internal": "SenderPilot8_!2026",
            "partner.ds@oma.internal": "DischiPilot8_!2026",
            "unrelated.user@oma.internal": "Unrelated8_!2026",
        }
        creds = {u: hash_password(p) for u, p in cls.passwords.items()}
        (cls.config_dir / "user_credentials.json").write_text(json.dumps(creds), encoding="utf-8")

        conn = sqlite3.connect(cls.db_path)
        conn.row_factory = sqlite3.Row
        with conn:
            schema_ver = conn.execute("PRAGMA user_version").fetchone()[0]
            assert schema_ver >= 10, f"Expected Schema >= v10, got v{schema_ver}"

            for uid in cls.passwords:
                conn.execute(
                    "INSERT OR REPLACE INTO users (user_id, auth_issuer, auth_subject, is_global_admin) VALUES (?, 'test:p2b8', ?, 0)",
                    (uid, f"sub|{uid}"),
                )

            # Tenant C-00001 (Sender: PianoDivino) & clean Tenant C-00007 (Pilot Partner: Dischi Sotterranei)
            conn.execute(
                "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00001', 'sender.op@oma.internal', 'catalog_manager')"
            )
            conn.execute(
                "INSERT OR IGNORE INTO clients (cliente_id, nome, gsheet_id, stato, version) VALUES ('C-00007', 'Dischi Sotterranei Srl', 'GSHEET-PILOT-C-00007', 'Attivo', 1)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00007', 'partner.ds@oma.internal', 'catalog_manager')"
            )
            # Notice: partner.ds@oma.internal has ZERO general client_access on C-00001;
            # it accesses C-00001 strictly as a scoped verified external partner!
            conn.execute(
                "INSERT OR REPLACE INTO client_access (cliente_id, user_id, role) VALUES ('C-00002', 'unrelated.user@oma.internal', 'catalog_manager')"
            )

            # Subjects in C-00001 (Sender + Partner) and C-00007 (Partner operator)
            conn.execute(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES ('S-DS-SENDER', 'C-00001', 'Giacomo Zavattoni Publishing', '00456789012', 'Editore,Autore,Produttore', 1)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES ('S-DS-PARTNER', 'C-00001', 'Dischi Sotterranei Srl', '00987654321', 'Sub-Editore,Distributore', 1)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES ('S-C7-OPERATOR', 'C-00007', 'Dischi Sotterranei Srl', '00987654321', 'Editore,Produttore', 1)"
            )

            conn.executemany(
                """INSERT INTO zav_account_representations (
                    rep_id, cliente_id, user_id, soggetto_id, access_scope, premium, status, evidence_sha256, valid_from, valid_to
                ) VALUES (?, ?, ?, ?, ?, 1, 'active', ?, '2025-01-01', NULL)""",
                [
                    ("REP-P2-SND", "C-00001", "sender.op@oma.internal", "S-DS-SENDER", "operator", "1" * 64),
                    ("REP-P2-DS-EXT", "C-00001", "partner.ds@oma.internal", "S-DS-PARTNER", "external_partner", "2" * 64),
                    ("REP-P2-DS-OWN", "C-00007", "partner.ds@oma.internal", "S-C7-OPERATOR", "operator", "3" * 64),
                ],
            )

            conn.execute(
                """INSERT OR REPLACE INTO zav_tenant_identities (
                    binding_id, cliente_id, organization_code, legal_name, dpid, ipi_name_number, active, attested_by_user_id
                ) VALUES ('TBND-P2-DS', 'C-00007', 'DISCHI-SOTTERRANEI', 'Dischi Sotterranei Srl', 'PADPIDA2026040202B', '00987654321', 1, 'sender.op@oma.internal')"""
            )

            # Pilot Catalog in C-00001: 1 Work + 1 Shared Recording Master -> 2 Releases (Single + Album = 2 UPCs)
            conn.execute(
                "INSERT INTO works (opera_id, cliente_id, titolo, iswc_test, codice_collecting_test, ente_test, lingua, stato_deposito, version) VALUES ('W-DS-001', 'C-00001', 'Faro di Mezzanotte', 'T9911223344', 'SIAE-DS-001', 'SIAE', 'IT', 'Pronta', 1)"
            )
            conn.execute(
                """INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr)
                   VALUES ('C-00001', 'W-DS-001', 'S-DS-SENDER', 'CA', 'ownership', '', 5000, 5000, 5000)"""
            )
            conn.execute(
                """INSERT INTO cwr_interests (cliente_id, opera_id, soggetto_id, role, basis, territory, pr, mr, sr)
                   VALUES ('C-00001', 'W-DS-001', 'S-DS-SENDER', 'E', 'ownership', '', 5000, 5000, 5000)"""
            )
            conn.execute(
                """INSERT INTO recordings (
                    registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                    titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                    etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                ) VALUES (
                    'R-DS-MASTER', 'CAT-00001', 'C-00001', 'IT-DS0-26-00001', 'ITDS02600001',
                    'Faro di Mezzanotte', 'Original Mix', 'S-DS-SENDER', 'Giacomo Zavattoni', 228, 'Audio', 'IT',
                    'PianoDivino Records', 2026, '2026 PianoDivino Records', 'Pronto', 1, 0, 1
                )"""
            )
            conn.execute(
                """INSERT INTO recording_works (
                    cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato, verificatore
                ) VALUES ('C-00001', 'R-DS-MASTER', 'W-DS-001', 1, 'Incisione', 'Pilot P2', 'Verificato', 'OMA Pilot')"""
            )
            # Single release (UPC 8059999000011)
            conn.execute(
                "INSERT INTO releases (uscita_id, cliente_id, titolo, formato, upc_ean, data_uscita, etichetta, stato_ddex, version) VALUES ('U-DS-SINGLE', 'C-00001', 'Faro di Mezzanotte (Single)', 'Singolo', '8059999000011', '2026-06-01', 'PianoDivino Records', 'Pronto', 1)"
            )
            conn.execute(
                "INSERT INTO release_distribution (cliente_id, uscita_id, artist, genre) VALUES ('C-00001', 'U-DS-SINGLE', 'Giacomo Zavattoni', 'Indie Electronic')"
            )
            conn.execute(
                "INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-00001', 'U-DS-SINGLE', 1, 1, 'R-DS-MASTER')"
            )
            # Album release (UPC 8059999000028) sharing the EXACT SAME master R-DS-MASTER
            conn.execute(
                "INSERT INTO releases (uscita_id, cliente_id, titolo, formato, upc_ean, data_uscita, etichetta, stato_ddex, version) VALUES ('U-DS-ALBUM', 'C-00001', 'Faro di Mezzanotte LP', 'Album', '8059999000028', '2026-07-01', 'PianoDivino Records', 'Pronto', 1)"
            )
            conn.execute(
                "INSERT INTO release_distribution (cliente_id, uscita_id, artist, genre) VALUES ('C-00001', 'U-DS-ALBUM', 'Giacomo Zavattoni', 'Indie Electronic')"
            )
            conn.execute(
                "INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES ('C-00001', 'U-DS-ALBUM', 1, 1, 'R-DS-MASTER')"
            )

            # Sender master permissions (deliver + download_original WORLDWIDE)
            conn.executemany(
                """INSERT INTO zav_master_permissions (
                    cliente_id, soggetto_id, registrazione_id, territory, capability, valid_from, valid_to, evidence_sha256
                ) VALUES ('C-00001', 'S-DS-SENDER', 'R-DS-MASTER', 'WORLDWIDE', ?, '2025-01-01', NULL, ?)""",
                [("deliver", "a" * 64), ("download_original", "b" * 64)],
            )

            # Accepted DST pilot agreement + confirmed territorial grant in IT
            conn.execute(
                """INSERT INTO agreements (
                    agreement_id, cliente_id, version, agreement_type, initiator_id, partner_id,
                    document_sha256, status, effective_from, effective_to, terms_json
                ) VALUES (
                    'AGR-DS-PILOT', 'C-00001', 1, 'DST', 'S-DS-SENDER', 'S-DS-PARTNER',
                    ?, 'accepted', '2026-01-01', '2028-12-31',
                    '{"objects":["W-DS-001"],"territories":"IT","max_share_percent":50.0,"pilot":"Dischi Sotterranei"}'
                )""",
                ("4" * 64,),
            )
            conn.execute(
                """INSERT INTO right_grants (
                    grant_id, cliente_id, agreement_id, agreement_version, object_type, object_id,
                    right_type, grantor_id, grantee_id, exclusive, territory_scope, territories_included,
                    territories_excluded, share_percent, right_status, valid_from, valid_to
                ) VALUES (
                    'GRT-DS-IT', 'C-00001', 'AGR-DS-PILOT', 1, 'work', 'W-DS-001',
                    'publishing_admin', 'S-DS-SENDER', 'S-DS-PARTNER', 1, 'REGIONAL', 'IT', '',
                    50.0, 'confirmed', '2026-01-01', '2028-12-31'
                )"""
            )
        conn.close()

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

        # Shared pilot artifacts built during setUpClass via live HTTP
        cls.wav_bytes = _make_wav_16bit_stereo(8820)
        cls.wav_sha256 = hashlib.sha256(cls.wav_bytes).hexdigest()
        cls.contract_pdf_bytes = (
            b"%PDF-1.4\n% OMA Pilot Distribution Agreement AGR-DS-PILOT (PianoDivino <-> Dischi Sotterranei Srl)\n%%EOF\n"
        )
        cls.contract_pdf_sha256 = hashlib.sha256(cls.contract_pdf_bytes).hexdigest()
        cls._seed_pilot_via_http()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        os.environ.pop("OMA_CONFIG_DIR", None)
        os.environ.pop("OMA_DB_PATH", None)
        cls.tmp.cleanup()

    @classmethod
    def _login_cls(cls, uid: str) -> str:
        data = json.dumps({"user_id": uid, "password": cls.passwords[uid]}).encode("utf-8")
        req = urllib.request.Request(
            f"{cls.base_url}/api/auth/login",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8"))["token"]

    @classmethod
    def _req_cls(cls, method: str, path: str, payload=None, headers=None, raw_bytes=None, content_type="application/json"):
        url = f"{cls.base_url}{path}"
        if raw_bytes is not None:
            data = raw_bytes
        elif payload is not None:
            data = json.dumps(payload).encode("utf-8")
        else:
            data = None
        req = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", content_type)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
                ctype = r.headers.get("Content-Type", "")
                if "application/json" in ctype:
                    return r.status, json.loads(raw.decode("utf-8")) if raw else {}, dict(r.headers)
                return r.status, raw, dict(r.headers)
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw.decode("utf-8")), dict(e.headers)
            except Exception:
                return e.code, {"raw": raw.decode("utf-8", errors="replace")}, dict(e.headers)

    @classmethod
    def _seed_pilot_via_http(cls):
        tok_snd = cls._login_cls("sender.op@oma.internal")
        hdr_snd = {"Authorization": f"Bearer {tok_snd}", "X-OMA-Client": "C-00001"}

        # 1. Configure REAL DPID / 11-digit IPI / CISAC society identities
        for body in (
            {
                "action": "configure_identity",
                "role": "sender",
                "code": "PIANODIVINO",
                "legal_name": "PianoDivino Edizioni Musicali Srl",
                "dpid": "PADPIDA2026040101A",
                "ipi_name_number": "00456789012",
                "isni": "0000000123456789",
                "require_real": True,
            },
            {
                "action": "configure_identity",
                "role": "society",
                "code": "SIAE",
                "legal_name": "Societa Italiana degli Autori ed Editori",
                "cisac_society_code": "044",
                "require_real": True,
            },
            {
                "action": "configure_identity",
                "role": "partner",
                "code": "DISCHI-SOTTERRANEI",
                "legal_name": "Dischi Sotterranei Srl",
                "dpid": "PADPIDA2026040202B",
                "ipi_name_number": "00987654321",
                "require_real": True,
            },
        ):
            st, res, _ = cls._req_cls("POST", "/api/zav/destinations", body, headers=hdr_snd)
            assert st == 201, f"Identity setup failed: {st} {res}"

        # 2. Upload real 44.1 kHz WAV master + 2 authorized JPEG covers
        st_w, up_w, _ = cls._req_cls(
            "POST",
            "/api/media?entity=recording&owner=R-DS-MASTER&kind=audio&name=faro_di_mezzanotte_master.wav",
            raw_bytes=cls.wav_bytes,
            content_type="audio/wav",
            headers=hdr_snd,
        )
        assert st_w == 201, up_w

        st_c1, up_c1, _ = cls._req_cls(
            "POST",
            "/api/media?entity=release&owner=U-DS-SINGLE&kind=artwork&name=faro_single_cover.jpg",
            raw_bytes=_make_jpeg_cover((22, 58, 128)),
            content_type="image/jpeg",
            headers=hdr_snd,
        )
        assert st_c1 == 201, up_c1
        st_c2, up_c2, _ = cls._req_cls(
            "POST",
            "/api/media?entity=release&owner=U-DS-ALBUM&kind=artwork&name=faro_album_cover.jpg",
            raw_bytes=_make_jpeg_cover((132, 38, 62)),
            content_type="image/jpeg",
            headers=hdr_snd,
        )
        assert st_c2 == 201, up_c2

        for eid, fid in (("U-DS-SINGLE", up_c1["file_id"]), ("U-DS-ALBUM", up_c2["file_id"])):
            st_a, res_a, _ = cls._req_cls(
                "POST",
                "/api/zav/destinations",
                {
                    "action": "authorize_artwork",
                    "entity_type": "release",
                    "entity_id": eid,
                    "file_id": fid,
                    "rights_holder_id": "S-DS-SENDER",
                    "territories": "WORLDWIDE",
                    "evidence_sha256": "c" * 64,
                },
                headers=hdr_snd,
            )
            assert st_a == 201, res_a

        # 3. Register recording credits & DSP links
        for cred in (
            {"action": "add_credit", "registrazione_id": "R-DS-MASTER", "contributor_name": "Giacomo Zavattoni", "role": "Composer", "ipi_code": "00456789012", "sequence_no": 1},
            {"action": "add_credit", "registrazione_id": "R-DS-MASTER", "contributor_name": "Chiara Verdi", "role": "MixingEngineer", "ipi_code": "00777888999", "sequence_no": 2},
            {"action": "add_credit", "registrazione_id": "R-DS-MASTER", "contributor_name": "Luca Neri", "role": "MasteringEngineer", "ipi_code": "00666777888", "sequence_no": 3},
        ):
            st, r, _ = cls._req_cls("POST", "/api/zav/destinations", cred, headers=hdr_snd)
            assert st == 201, r

        for link in (
            {"action": "add_dsp_link", "entity_type": "release", "entity_id": "U-DS-SINGLE", "dsp_name": "Spotify", "url": "https://open.spotify.com/album/dsSinglePilot", "external_id": "dsSinglePilot"},
            {"action": "add_dsp_link", "entity_type": "release", "entity_id": "U-DS-ALBUM", "dsp_name": "AppleMusic", "url": "https://music.apple.com/it/album/dsAlbumPilot", "external_id": "dsAlbumPilot"},
            {"action": "add_dsp_link", "entity_type": "recording", "entity_id": "R-DS-MASTER", "dsp_name": "YouTubeMusic", "url": "https://music.youtube.com/watch?v=dsTrackPilot", "external_id": "dsTrackPilot"},
        ):
            st, r, _ = cls._req_cls("POST", "/api/zav/destinations", link, headers=hdr_snd)
            assert st == 201, r

        # 4. Deposit immutable encrypted contract original (AGR-DS-PILOT v1)
        st_doc, res_doc, _ = cls._req_cls(
            "POST",
            "/api/zav/agreements/document",
            {
                "agreement_id": "AGR-DS-PILOT",
                "version": 1,
                "filename": "AGR-DS-PILOT_v1_DischiSotterranei.pdf",
                "mime_type": "application/pdf",
                "document_b64": base64.b64encode(cls.contract_pdf_bytes).decode("ascii"),
            },
            headers=hdr_snd,
        )
        assert st_doc == 201, res_doc

        # 5. Grant documented WORLDWIDE download_original master delegation to Dischi Sotterranei partner
        st_del, res_del, _ = cls._req_cls(
            "POST",
            "/api/zav/delegations",
            {
                "action": "grant",
                "grantor_soggetto_id": "S-DS-SENDER",
                "grantee_soggetto_id": "S-DS-PARTNER",
                "recording_id": "R-DS-MASTER",
                "territory": "WORLDWIDE",
                "capability": "download_original",
                "valid_from": "2026-01-01",
                "valid_to": "2028-12-31",
                "evidence_sha256": "d" * 64,
            },
            headers=hdr_snd,
        )
        assert st_del == 201, res_del

        # 6. Register publishing economic splits for W-DS-001 in IT (Sender 60%, Dischi Sotterranei 40%)
        for subj, bps in (("S-DS-SENDER", 6000), ("S-DS-PARTNER", 4000)):
            st_sp, res_sp, _ = cls._req_cls(
                "POST",
                "/api/zav/accounting",
                {
                    "action": "register_split",
                    "domain": "publishing",
                    "object_type": "work",
                    "object_id": "W-DS-001",
                    "soggetto_id": subj,
                    "territory": "IT",
                    "share_bps": bps,
                    "valid_from": "2026-01-01",
                    "valid_to": "2028-12-31",
                    "source_agreement_id": "AGR-DS-PILOT",
                },
                headers=hdr_snd,
            )
            assert st_sp == 201, res_sp

        # 7. Emit Anonymous Public Package R1 (Light) + R2 (Delta) -> ZAV-PILOT-DS-PUB
        st_pub1, cls.pub_r1, _ = cls._req_cls(
            "POST",
            "/api/zav/packages/emit",
            {
                "package_id": "ZAV-PILOT-DS-PUB",
                "package_type": "light",
                "release_ids": ["U-DS-SINGLE"],
                "include_all_master_releases": True,
                "recipient": "DISCHI-SOTTERRANEI",
                "recipient_society": "SIAE",
                "territory": "IT",
                "require_real_identifiers": True,
                "require_authorized_artwork": True,
            },
            headers=hdr_snd,
        )
        assert st_pub1 == 201, cls.pub_r1

        st_pub2, cls.pub_r2, _ = cls._req_cls(
            "POST",
            "/api/zav/packages/emit",
            {
                "package_id": "ZAV-PILOT-DS-PUB",
                "package_type": "delta",
                "release_ids": ["U-DS-SINGLE"],
                "include_all_master_releases": True,
                "recipient": "DISCHI-SOTTERRANEI",
                "recipient_society": "SIAE",
                "territory": "IT",
                "require_real_identifiers": True,
                "require_authorized_artwork": True,
            },
            headers=hdr_snd,
        )
        assert st_pub2 == 201, cls.pub_r2

        # 8. Emit Authorized Private Package R1 (Full with encrypted WAV master) -> ZAV-PILOT-DS-PRIV
        st_priv1, cls.priv_r1, _ = cls._req_cls(
            "POST",
            "/api/zav/packages/emit",
            {
                "package_id": "ZAV-PILOT-DS-PRIV",
                "package_type": "full",
                "release_ids": ["U-DS-SINGLE"],
                "include_all_master_releases": True,
                "recipient": "DISCHI-SOTTERRANEI",
                "recipient_society": "SIAE",
                "territory": "IT",
                "require_real_identifiers": True,
                "require_authorized_artwork": True,
            },
            headers=hdr_snd,
        )
        assert st_priv1 == 201, cls.priv_r1

        # Snapshot artifact file paths for player & archive inspection
        conn = sqlite3.connect(cls.db_path)
        cls.pub_r1_path = Path(
            conn.execute(
                "SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-PILOT-DS-PUB' AND revision=1"
            ).fetchone()[0]
        )
        cls.priv_r1_path = Path(
            conn.execute(
                "SELECT file_path FROM zav_package_artifacts WHERE package_id='ZAV-PILOT-DS-PRIV' AND revision=1"
            ).fetchone()[0]
        )
        conn.close()

    def _hdr(self, uid: str, client: str) -> dict:
        return {"Authorization": f"Bearer {self._login_cls(uid)}", "X-OMA-Client": client}

    # -------------------------------------------------------------------------
    # (a) Anonymous Public Delivery (Light R1 -> Delta R2) + Read-Only Player CLI
    # -------------------------------------------------------------------------
    def test_p2_b8_1_anonymous_public_delivery_and_readonly_player_cli(self):
        # 1. Zero-account public keys endpoint (never leaks private keys)
        st_k, pub_keys, _ = self._req_cls("GET", "/api/zav/public/keys")
        self.assertEqual(st_k, 200)
        self.assertTrue(pub_keys.get("active_key_id"))
        self.assertNotIn("private_raw_b64", json.dumps(pub_keys))

        # 2. Zero-account SHA-256 verification of Light R1 (detects Delta R2 available)
        r1_sha = hash_file_chunked(self.pub_r1_path)
        st_v, ver, _ = self._req_cls("GET", f"/api/zav/public/verify?sha256={r1_sha}")
        self.assertEqual(st_v, 200, ver)
        self.assertTrue(ver["is_signature_valid"])
        self.assertFalse(ver["is_revoked"])
        self.assertEqual(ver["package_id"], "ZAV-PILOT-DS-PUB")
        self.assertEqual(ver["revision"], 1)
        self.assertEqual(ver["latest_revision"], 2)
        self.assertTrue(ver["has_update"])

        # 3. Zero-account revision status check & HTTP 206 Range probe on Delta R2 public update
        st_s, status, _ = self._req_cls(
            "GET", "/api/zav/public/status?package_id=ZAV-PILOT-DS-PUB&client_revision=1"
        )
        self.assertEqual(st_s, 200, status)
        self.assertEqual(status["status"], "update_available")
        self.assertTrue(status["has_update"])
        self.assertEqual(status["latest_revision"], 2)
        self.assertEqual(status["public_update_url"], "/api/zav/public/updates/ZAV-PILOT-DS-PUB/2")

        st_rng, rng_bytes, rng_hdrs = self._req_cls(
            "GET",
            status["public_update_url"],
            headers={"Range": "bytes=0-255"},
        )
        self.assertEqual(st_rng, 206)
        self.assertEqual(len(rng_bytes), 256)
        self.assertEqual(rng_hdrs.get("Accept-Ranges"), "bytes")
        self.assertTrue(rng_hdrs.get("X-Package-SHA256"))

        # 4. Standalone player CLI on a read-only copy (0o555 dir + 0o444 file)
        ro_env = self.root / "ds_public_ro_env"
        ro_dir = ro_env / "readonly_media"
        ro_dir.mkdir(parents=True)
        ro_file = ro_dir / "ZAV-PILOT-DS-PUB_rev1.zavlight"
        ro_file.write_bytes(self.pub_r1_path.read_bytes())
        orig_sha = hash_file_chunked(ro_file)
        os.chmod(ro_file, 0o444)
        os.chmod(ro_dir, 0o555)
        self.addCleanup(lambda: (os.chmod(ro_dir, 0o755), os.chmod(ro_file, 0o644)))

        player_home = ro_env / "player_home"
        cli = [sys.executable, str(ROOT / "players/zav_player/zav_player.py"), "--storage-dir", str(player_home)]

        out_keys = json.loads(subprocess.check_output(cli + ["install-keys", "--server", self.base_url], text=True))
        self.assertGreaterEqual(out_keys["trusted_key_count"], 1)

        out_off = json.loads(subprocess.check_output(cli + ["open", str(ro_file), "--offline"], text=True))
        self.assertTrue(out_off["is_signature_valid"])
        self.assertFalse(out_off["is_online"])
        self.assertEqual(out_off["revision"], 1)
        self.assertEqual(out_off["active_view"], "public")

        out_on = json.loads(
            subprocess.check_output(cli + ["open", str(ro_file), "--server", self.base_url], text=True)
        )
        self.assertTrue(out_on["is_signature_valid"])
        self.assertTrue(out_on["updated"])
        self.assertTrue(out_on["managed_copy_used"])
        self.assertEqual(out_on["revision"], 2)
        self.assertEqual(hash_file_chunked(ro_file), orig_sha, "Read-only media copy must never be mutated")
        # Delta R2 must carry 0 encrypted masters
        with ZipFile(Path(out_on["file_path"]), "r") as zdelta:
            self.assertEqual([n for n in zdelta.namelist() if n.startswith("masters/")], [])

    # -------------------------------------------------------------------------
    # (b) Authorized Private Delivery (Full .zav, Range 206, Unified Read, Chunked Decrypt)
    # -------------------------------------------------------------------------
    def test_p2_b8_2_authorized_private_delivery_range_unified_read_and_decrypt(self):
        hdr_ds_c1 = self._hdr("partner.ds@oma.internal", "C-00001")

        # 1. Inspect Full package emission invariants: 2 UPCs -> 1 master + 3 PASS receipts (2 ERN + 1 CWR)
        self.assertEqual(set(self.priv_r1["release_ids"]), {"U-DS-SINGLE", "U-DS-ALBUM"})
        self.assertEqual(len(self.priv_r1["receipts"]), 3)
        self.assertTrue(all(r["is_valid"] for r in self.priv_r1["receipts"]))

        with ZipFile(self.priv_r1_path, "r") as zf:
            masters = [n for n in zf.namelist() if n.startswith("masters/") and n.endswith(".enc")]
            self.assertEqual(masters, ["masters/R-DS-MASTER.wav.enc"])
            ks_check = ZavKeyService(self.config_dir / "zav_issuer_keys.json")
            wrapped = zf.read("private/wrapped-key.bin")
            dk = ks_check.decrypt_private_payload(ks_check._wrapping_key, wrapped[:12], wrapped[12:])
            priv_payload = json.loads(
                ks_check.decrypt_private_payload(dk, zf.read("private/nonce.bin"), zf.read("private/payload.bin")).decode("utf-8")
            )
            ern_single = base64.b64decode(priv_payload["partner_messages_b64"]["ERN-U-DS-SINGLE"]).decode("utf-8")
            ern_album = base64.b64decode(priv_payload["partner_messages_b64"]["ERN-U-DS-ALBUM"]).decode("utf-8")
            cwr_payload = base64.b64decode(priv_payload["partner_messages_b64"]["CWR-ZAV-PILOT-DS-PRIV-R1"]).decode("latin-1")
            self.assertIn("PADPIDA2026040101A", ern_single)
            self.assertIn("PADPIDA2026040202B", ern_single)
            self.assertIn("8059999000011", ern_single)
            self.assertIn("8059999000028", ern_album)
            self.assertIn("00456789012", ern_single)
            self.assertIn("T9911223344", ern_single)
            self.assertIn("MixingEngineer", ern_single)
            self.assertIn("MasteringEngineer", ern_single)
            self.assertIn("https://open.spotify.com/album/dsSinglePilot", ern_single)
            self.assertIn("https://music.apple.com/it/album/dsAlbumPilot", ern_album)
            self.assertIn("https://music.youtube.com/watch?v=dsTrackPilot", ern_single)
            self.assertIn("456789012", cwr_payload.splitlines()[0])

        # 2. Authenticated download by scoped partner via HTTP 206 Range (2-part resumable transfer)
        st_p1, part1, hdr1 = self._req_cls(
            "GET",
            "/api/zav/packages/ZAV-PILOT-DS-PRIV/1/download",
            headers={**hdr_ds_c1, "Range": "bytes=0-4095"},
        )
        self.assertEqual(st_p1, 206)
        self.assertEqual(len(part1), 4096)
        expected_sha = hdr1["X-Package-SHA256"]

        st_p2, part2, hdr2 = self._req_cls(
            "GET",
            "/api/zav/packages/ZAV-PILOT-DS-PRIV/1/download",
            headers={**hdr_ds_c1, "Range": "bytes=4096-"},
        )
        self.assertEqual(st_p2, 206)
        assembled = part1 + part2
        self.assertEqual(hashlib.sha256(assembled).hexdigest(), expected_sha)

        dl_pkg = self.root / "ds_downloaded_priv_rev1.zav"
        dl_pkg.write_bytes(assembled)

        # 3. Unified Private Online Read Gateway (`GET /api/zav/private/read`)
        #    3a. Agreement document (immutable encrypted PDF original)
        st_agr, pdf_raw, agr_hdrs = self._req_cls(
            "GET",
            "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-DS-PILOT&version=1",
            headers=hdr_ds_c1,
        )
        self.assertEqual(st_agr, 200)
        self.assertEqual(pdf_raw, self.contract_pdf_bytes)
        self.assertEqual(agr_hdrs.get("X-Payload-SHA256"), self.contract_pdf_sha256)

        #    3b. Package private section (filtered strictly to partner's rights/agreements)
        st_pp, pp_json, _ = self._req_cls(
            "GET",
            "/api/zav/private/read?resource_type=package_private&resource_id=ZAV-PILOT-DS-PRIV&version=1",
            headers=hdr_ds_c1,
        )
        self.assertEqual(st_pp, 200, pp_json)
        self.assertEqual(pp_json["package_id"], "ZAV-PILOT-DS-PRIV")
        self.assertTrue(
            any(a["agreement_id"] == "AGR-DS-PILOT" for a in pp_json["private_payload"]["agreements"])
        )

        #    3c. Statement extract (isolated strictly to S-DS-PARTNER)
        st_ext, ext_json, _ = self._req_cls(
            "GET",
            "/api/zav/private/read?resource_type=statement_extract&resource_id=self&periodo=2026-06",
            headers=hdr_ds_c1,
        )
        self.assertEqual(st_ext, 200, ext_json)
        self.assertEqual(ext_json["subjects"], ["S-DS-PARTNER"])
        self.assertEqual(len(ext_json["extract_sha256"]), 64)

        #    3d. Master original (44.1 kHz WAV lossless original authorized via WORLDWIDE delegation)
        st_m, wav_raw, m_hdrs = self._req_cls(
            "GET",
            "/api/zav/private/read?resource_type=master_original&resource_id=R-DS-MASTER&territory=WORLDWIDE",
            headers=hdr_ds_c1,
        )
        self.assertEqual(st_m, 200)
        self.assertEqual(wav_raw, self.wav_bytes)
        self.assertEqual(m_hdrs.get("X-Payload-SHA256"), self.wav_sha256)

        # 4. Authorized chunked master decryption from the downloaded Full .zav archive
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        ks = ZavKeyService(self.config_dir / "zav_issuer_keys.json")
        packager = ZavPackager(ks, conn)
        dec_buf = io.BytesIO()
        dec_len = packager.stream_authorized_master(
            dl_pkg,
            user_id="partner.ds@oma.internal",
            client_id="C-00001",
            recording_id="R-DS-MASTER",
            master_entry_name="R-DS-MASTER.wav",
            dst_stream=dec_buf,
            territory="WORLDWIDE",
        )
        conn.close()
        self.assertEqual(dec_len, len(self.wav_bytes))
        self.assertEqual(hashlib.sha256(dec_buf.getvalue()).hexdigest(), self.wav_sha256)

    # -------------------------------------------------------------------------
    # (c) Recipient Feedback, Zero-Duplicate Import, Revision Update & Dispute Rectification Loop
    # -------------------------------------------------------------------------
    def test_p2_b8_3_recipient_feedback_update_and_rectification_loop(self):
        hdr_snd = self._hdr("sender.op@oma.internal", "C-00001")
        hdr_ds_c1 = self._hdr("partner.ds@oma.internal", "C-00001")
        hdr_ds_c7 = self._hdr("partner.ds@oma.internal", "C-00007")

        # 1. Round-trip import #1 into clean C-00007 (Dischi Sotterranei tenant)
        st_i1, imp1, _ = self._req_cls(
            "POST",
            "/api/zav/packages/import",
            {
                "package_id": "ZAV-PILOT-DS-PRIV",
                "revision": 1,
                "recipient": "DISCHI-SOTTERRANEI",
                "expected_source_client": "C-00001",
            },
            headers=hdr_ds_c7,
        )
        self.assertEqual(st_i1, 200, imp1)
        self.assertEqual(imp1["outcomes"]["xsd"]["status"], "PASS")
        self.assertEqual(imp1["outcomes"]["cwr"]["status"], "PASS")
        self.assertEqual(imp1["outcomes"]["partner_acceptance"]["status"], "pending")
        self.assertEqual(imp1["reconstructed"]["distinct_upcs"], ["8059999000011", "8059999000028"])
        self.assertEqual(imp1["reconstructed"]["distinct_isrcs"], ["ITDS02600001"])
        self.assertEqual(imp1["reconstructed"]["unique_master_count"], 1)
        self.assertEqual(imp1["reconstructed"]["counts"]["works_created"], 1)
        self.assertEqual(imp1["reconstructed"]["counts"]["recordings_created"], 1)
        self.assertEqual(imp1["reconstructed"]["counts"]["releases_created"], 2)
        self.assertEqual(imp1["reconstructed"]["counts"]["grants_created"], 1)

        # 2. Round-trip import #2 (Replay): ZERO duplicates created!
        st_i2, imp2, _ = self._req_cls(
            "POST",
            "/api/zav/packages/import",
            {
                "package_id": "ZAV-PILOT-DS-PRIV",
                "revision": 1,
                "recipient": "DISCHI-SOTTERRANEI",
                "expected_source_client": "C-00001",
            },
            headers=hdr_ds_c7,
        )
        self.assertEqual(st_i2, 200, imp2)
        c2 = imp2["reconstructed"]["counts"]
        self.assertEqual(c2["works_created"], 0)
        self.assertEqual(c2["works_reused"], 1)
        self.assertEqual(c2["recordings_created"], 0)
        self.assertEqual(c2["recordings_reused"], 1)
        self.assertEqual(c2["releases_created"], 0)
        self.assertEqual(c2["releases_reused"], 2)
        self.assertEqual(c2["grants_created"], 0)
        self.assertEqual(c2["grants_reused"], 1)

        # 3. Partner receipt & return link: first rejected (distinct from XSD/CWR PASS), then accepted
        delivery_id = imp1["delivery_id"]
        st_rej, rej, _ = self._req_cls(
            "POST",
            "/api/zav/packages/partner-outcome",
            {
                "delivery_id": delivery_id,
                "decision": "rejected",
                "diagnostics": "Dischi Sotterranei hold: awaiting final metadata revision R2",
            },
            headers=hdr_ds_c7,
        )
        self.assertEqual(st_rej, 200, rej)
        self.assertEqual(rej["outcomes"]["xsd"]["status"], "PASS")
        self.assertEqual(rej["outcomes"]["cwr"]["status"], "PASS")
        self.assertEqual(rej["outcomes"]["partner_acceptance"]["status"], "rejected")

        st_acc, acc, _ = self._req_cls(
            "POST",
            "/api/zav/packages/partner-outcome",
            {
                "delivery_id": delivery_id,
                "decision": "accepted",
                "diagnostics": "Dischi Sotterranei pilot ingestion accepted (2 UPCs -> 1 master verified)",
            },
            headers=hdr_ds_c7,
        )
        self.assertEqual(st_acc, 200, acc)
        self.assertEqual(acc["outcomes"]["partner_acceptance"]["status"], "accepted")

        # Verify persisted partner delivery receipt via GET /api/zav/destinations
        st_dest, dest, _ = self._req_cls("GET", "/api/zav/destinations", headers=hdr_ds_c7)
        self.assertEqual(st_dest, 200, dest)
        matched = [d for d in dest["deliveries"] if d["delivery_id"] == delivery_id]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["xsd_status"], "PASS")
        self.assertEqual(matched[0]["cwr_status"], "PASS")
        self.assertEqual(matched[0]["partner_status"], "accepted")

        # 4. Revision update link (R1 -> R2 delta on private package verified by recipient standalone player CLI)
        st_priv2, priv_r2, _ = self._req_cls(
            "POST",
            "/api/zav/packages/emit",
            {
                "package_id": "ZAV-PILOT-DS-PRIV",
                "package_type": "delta",
                "release_ids": ["U-DS-SINGLE"],
                "include_all_master_releases": True,
                "recipient": "DISCHI-SOTTERRANEI",
                "recipient_society": "SIAE",
                "territory": "IT",
                "require_real_identifiers": True,
                "require_authorized_artwork": True,
            },
            headers=hdr_snd,
        )
        self.assertEqual(st_priv2, 201, priv_r2)
        self.assertEqual(priv_r2["revision"], 2)

        upd_env = self.root / "ds_priv_update_env"
        upd_env.mkdir()
        local_priv = upd_env / "ZAV-PILOT-DS-PRIV.zav"
        local_priv.write_bytes(self.priv_r1_path.read_bytes())
        tok_ds = self._login_cls("partner.ds@oma.internal")
        cli_ds = [
            sys.executable,
            str(ROOT / "players/zav_player/zav_player.py"),
            "--storage-dir",
            str(upd_env / "player_home"),
        ]
        subprocess.check_output(cli_ds + ["install-keys", "--server", self.base_url], text=True)
        out_upd = json.loads(
            subprocess.check_output(
                cli_ds
                + [
                    "open",
                    str(local_priv),
                    "--server",
                    self.base_url,
                    "--token",
                    tok_ds,
                    "--client",
                    "C-00001",
                ],
                text=True,
            )
        )
        self.assertTrue(out_upd["is_signature_valid"])
        self.assertTrue(out_upd["updated"])
        self.assertEqual(out_upd["revision"], 2)
        self.assertTrue(out_upd["base_full_preserved"])
        self.assertEqual(out_upd["base_master_entries"], ["masters/R-DS-MASTER.wav.enc"])
        self.assertIsNotNone(out_upd["delta_path"])
        # CRITICAL P0 ASSERTION: Full .zav on disk STILL has the encrypted master intact byte-for-byte!
        self.assertEqual(hash_file_chunked(local_priv), hash_file_chunked(self.priv_r1_path))
        with ZipFile(local_priv, "r") as zchk:
            self.assertIn("masters/R-DS-MASTER.wav.enc", zchk.namelist())
        with ZipFile(Path(out_upd["delta_path"]), "r") as zd:
            self.assertEqual(json.loads(zd.read("manifest.json"))["revision"], 2)
            self.assertEqual([n for n in zd.namelist() if n.startswith("masters/") and n.endswith(".enc")], [])

        # 5. Rectification / Dispute Loop:
        #    Open dispute room (10% contested share on W-DS-001 IT June 2026) -> post accounting line
        #    (1000 cents suspended, 9000 allocated) -> close period -> unanimous retroactive settlement ->
        #    reopen period -> apply bound adjustment -> 0 variance & 0 suspended cents!
        self.assertEqual(
            self._req_cls("POST", "/api/zav/disputes", {"action": "consent", "consent_version": "v2026.1"}, headers=hdr_snd)[0],
            200,
        )
        self.assertEqual(
            self._req_cls("POST", "/api/zav/disputes", {"action": "consent", "consent_version": "v2026.1"}, headers=hdr_ds_c1)[0],
            200,
        )

        st_open, opened, _ = self._req_cls(
            "POST",
            "/api/zav/disputes",
            {
                "action": "open",
                "case_id": "DSP-PILOT-DS-202606",
                "initiator_id": "S-DS-SENDER",
                "object_type": "work",
                "object_id": "W-DS-001",
                "right_type": "publishing_admin",
                "territories": ["IT"],
                "period_from": "2026-06-01",
                "period_to": "2026-06-30",
                "disputed_share": 10.0,
                "participants": ["S-DS-SENDER", "S-DS-PARTNER"],
                "evidence_note": "Dischi Sotterranei pilot IT publishing share clarification",
            },
            headers=hdr_snd,
        )
        self.assertEqual(st_open, 201, opened)
        self.assertEqual(set(opened["participants"]), {"S-DS-SENDER", "S-DS-PARTNER"})

        st_line, line_res, _ = self._req_cls(
            "POST",
            "/api/zav/accounting",
            {
                "action": "post_line",
                "domain": "publishing",
                "object_type": "work",
                "object_id": "W-DS-001",
                "territory": "IT",
                "periodo": "2026-06",
                "usage_date": "2026-06-15",
                "net_cents": 10000,
                "currency": "EUR",
                "idempotency_key": "pilot:ds:pub:2026-06",
                "note": "June 2026 IT publishing statement",
            },
            headers=hdr_snd,
        )
        self.assertEqual(st_line, 201, line_res)
        self.assertEqual(line_res["line"]["allocated_cents"], 9000)
        self.assertEqual(line_res["line"]["suspended_cents"], 1000)
        contested_line_id = line_res["line"]["line_id"]

        # Close period 2026-06 before settlement
        st_cls, _, _ = self._req_cls(
            "POST",
            "/api/zav/accounting",
            {"action": "close_period", "periodo": "2026-06", "currency": "EUR"},
            headers=hdr_snd,
        )
        self.assertEqual(st_cls, 200)

        # Unanimous retroactive settlement proposal (6% Sender / 4% Dischi Sotterranei of the 10% contested slice)
        st_prop, prop_res, _ = self._req_cls(
            "POST",
            "/api/zav/disputes",
            {
                "action": "propose",
                "case_id": "DSP-PILOT-DS-202606",
                "proposer_id": "S-DS-SENDER",
                "shares_breakdown": {"S-DS-SENDER": 6.0, "S-DS-PARTNER": 4.0},
                "effective_mode": "retroactive",
                "effective_date": "2026-06-01",
            },
            headers=hdr_snd,
        )
        self.assertEqual(st_prop, 201, prop_res)

        st_app, settled, _ = self._req_cls(
            "POST",
            "/api/zav/disputes",
            {
                "action": "approve",
                "case_id": "DSP-PILOT-DS-202606",
                "version": 1,
                "party_id": "S-DS-PARTNER",
            },
            headers=hdr_ds_c1,
        )
        self.assertEqual(st_app, 200, settled)
        self.assertEqual(settled["status"], "settled")
        inst_id = settled["durable_instruction"]["instruction_id"]

        # Reopen closed period 2026-06, then apply bound adjustment
        st_reopen, reopened, _ = self._req_cls(
            "POST",
            "/api/zav/accounting",
            {
                "action": "reopen_period",
                "periodo": "2026-06",
                "currency": "EUR",
                "reason": "Unanimous retroactive settlement DSP-PILOT-DS-202606",
            },
            headers=hdr_snd,
        )
        self.assertEqual(st_reopen, 200, reopened)

        st_adj, adj_res, _ = self._req_cls(
            "POST",
            "/api/zav/disputes",
            {
                "action": "apply_adjustment",
                "instruction_id": inst_id,
                "accounting_line_id": contested_line_id,
            },
            headers=hdr_snd,
        )
        self.assertEqual(st_adj, 200, adj_res)
        self.assertEqual(adj_res["released_cents"], 1000)

        # Verify cent-exact reconciliation: 0 variance, 0 suspended cents, reopen_count=1
        st_rec, rec, _ = self._req_cls(
            "GET", "/api/zav/accounting/reconciliation?client=C-00001&periodo=2026-06", headers=hdr_snd
        )
        self.assertEqual(st_rec, 200, rec)
        self.assertTrue(rec["balanced_to_the_cent"])
        self.assertEqual(rec["variance_cents"], 0)
        self.assertEqual(rec["total_suspended_cents"], 0)
        self.assertEqual(rec["total_allocated_cents"], 10000)
        self.assertEqual(rec["reopen_count"], 1)

        # Partner's isolated statement extract via unified private read now reflects the settled 400 cents too!
        st_ext2, ext2, _ = self._req_cls(
            "GET",
            "/api/zav/private/read?resource_type=statement_extract&resource_id=self&periodo=2026-06",
            headers=hdr_ds_c1,
        )
        self.assertEqual(st_ext2, 200, ext2)
        self.assertEqual(ext2["total_cents"], 4000)  # 3600 initial (40% of 9000) + 400 settled (40% of 1000)

    # -------------------------------------------------------------------------
    # (d) Cross-Platform Free Player Matrix Generation (macOS / Windows / Linux)
    # -------------------------------------------------------------------------
    def test_p2_b8_4_cross_platform_free_player_matrix_and_zero_private_keys(self):
        st_k, pub_keyring, _ = self._req_cls("GET", "/api/zav/public/keys")
        self.assertEqual(st_k, 200)

        dist_dir = self.root / "pilot_player_matrix"
        manifest = build_all_distributions(dist_dir, pub_keyring, default_server_url=self.base_url)
        self.assertEqual(set(manifest["artifacts"].keys()), {"macos", "windows", "linux"})

        # Verify SHA256SUMS.txt matches every built artifact byte-for-byte
        sums_path = dist_dir / "SHA256SUMS.txt"
        self.assertTrue(sums_path.is_file())
        parsed_sums = {}
        for line in sums_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                digest, fname = line.split("  ", 1)
                parsed_sums[fname] = digest
                self.assertEqual(hash_file_chunked(dist_dir / fname), digest)
        self.assertEqual(
            set(parsed_sums.keys()),
            {"ZAV-Player-macOS.zip", "ZAV-Player-Windows.zip", "ZAV-Player-Linux.tar.gz"},
        )

        # Verify macOS .app bundle contents & ZERO private key material across every entry
        with ZipFile(dist_dir / "ZAV-Player-macOS.zip", "r") as zmac:
            mac_names = set(zmac.namelist())
            self.assertTrue(
                {
                    "ZAV Player.app/Contents/Info.plist",
                    "ZAV Player.app/Contents/MacOS/zav-player",
                    "ZAV Player.app/Contents/Resources/zav_player.py",
                    "ZAV Player.app/Contents/Resources/trusted_keys.json",
                    "Install-ZAV-Player-macOS.command",
                }.issubset(mac_names)
            )
            for name in mac_names:
                raw_txt = zmac.read(name).decode("utf-8", errors="ignore")
                self.assertNotIn("private_raw_b64", raw_txt)
                self.assertNotIn("BEGIN PRIVATE KEY", raw_txt)

        # Verify Windows bundle contents & ZERO private key material across every entry
        with ZipFile(dist_dir / "ZAV-Player-Windows.zip", "r") as zwin:
            win_names = set(zwin.namelist())
            self.assertTrue(
                {"zav_player.py", "zav-player.bat", "zav-player.ps1", "install-windows.ps1", "trusted_keys.json"}.issubset(
                    win_names
                )
            )
            for name in win_names:
                raw_txt = zwin.read(name).decode("utf-8", errors="ignore")
                self.assertNotIn("private_raw_b64", raw_txt)
                self.assertNotIn("BEGIN PRIVATE KEY", raw_txt)

        # Verify Linux tarball contents, ZERO private key material, and execute extracted zav-player.sh!
        lin_extract = self.root / "linux_bundle_smoke"
        lin_extract.mkdir()
        with tarfile.open(dist_dir / "ZAV-Player-Linux.tar.gz", "r:gz") as tlin:
            lin_names = set(tlin.getnames())
            self.assertTrue(
                {
                    "zav-player-linux/zav_player.py",
                    "zav-player-linux/zav-player.sh",
                    "zav-player-linux/zav-player.desktop",
                    "zav-player-linux/install-linux.sh",
                    "zav-player-linux/trusted_keys.json",
                }.issubset(lin_names)
            )
            for member in tlin.getmembers():
                if member.isfile():
                    fh = tlin.extractfile(member)
                    raw_txt = fh.read().decode("utf-8", errors="ignore")
                    self.assertNotIn("private_raw_b64", raw_txt)
                    self.assertNotIn("BEGIN PRIVATE KEY", raw_txt)
            tlin.extractall(lin_extract, filter="data")

        sh_bin = lin_extract / "zav-player-linux" / "zav-player.sh"
        os.chmod(sh_bin, 0o755)
        out_lin = json.loads(subprocess.check_output([str(sh_bin), "verify", str(self.pub_r1_path)], text=True))
        self.assertTrue(out_lin["is_valid"])
        self.assertEqual(out_lin["manifest"]["package_id"], "ZAV-PILOT-DS-PUB")

    # -------------------------------------------------------------------------
    # (e) Concrete Fail-Closed Rejections
    # -------------------------------------------------------------------------
    def test_p2_b8_5_fail_closed_rejections(self):
        # REJECTION 1: Anonymous caller trying to fetch Full package from /api/zav/public/updates -> 403
        st_anon_full, err_anon_full, _ = self._req_cls("GET", "/api/zav/public/updates/ZAV-PILOT-DS-PRIV/1")
        self.assertEqual(st_anon_full, 403, err_anon_full)
        self.assertEqual(err_anon_full.get("code"), "AUTH_REQUIRED_FOR_FULL")

        # REJECTION 2: Anonymous caller reading private contract or master via /api/zav/private/read -> 401
        st_anon_doc, err_anon_doc, _ = self._req_cls(
            "GET", "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-DS-PILOT&version=1"
        )
        self.assertEqual(st_anon_doc, 401, err_anon_doc)

        st_anon_mst, err_anon_mst, _ = self._req_cls(
            "GET", "/api/zav/private/read?resource_type=master_original&resource_id=R-DS-MASTER&territory=WORLDWIDE"
        )
        self.assertEqual(st_anon_mst, 401, err_anon_mst)

        # REJECTION 3: Unrelated authenticated user (C-00002) accessing private Dischi Sotterranei deliverables -> 403
        hdr_unrel_c1 = self._hdr("unrelated.user@oma.internal", "C-00001")
        hdr_unrel_c7 = self._hdr("unrelated.user@oma.internal", "C-00007")

        st_u_dl, _, _ = self._req_cls("GET", "/api/zav/packages/ZAV-PILOT-DS-PRIV/1/download", headers=hdr_unrel_c1)
        self.assertEqual(st_u_dl, 403)

        st_u_doc, _, _ = self._req_cls(
            "GET",
            "/api/zav/private/read?resource_type=agreement_document&resource_id=AGR-DS-PILOT&version=1",
            headers=hdr_unrel_c1,
        )
        self.assertEqual(st_u_doc, 403)

        st_u_mst, _, _ = self._req_cls(
            "GET",
            "/api/zav/private/read?resource_type=master_original&resource_id=R-DS-MASTER&territory=WORLDWIDE",
            headers=hdr_unrel_c1,
        )
        self.assertEqual(st_u_mst, 403)

        st_u_dest, _, _ = self._req_cls("GET", "/api/zav/destinations", headers=hdr_unrel_c7)
        self.assertEqual(st_u_dest, 403)

        # REJECTION 4: Partner attempting `accepted` decision on an XSD-failing package -> 409
        hdr_ds_c7 = self._hdr("partner.ds@oma.internal", "C-00007")
        ks = ZavKeyService(self.config_dir / "zav_issuer_keys.json")
        # Extract valid CWR payload from emitted private package so CWR=PASS while ERN XSD=FAIL
        with ZipFile(self.priv_r1_path, "r") as zf:
            wrapped = zf.read("private/wrapped-key.bin")
            dk = ks.decrypt_private_payload(ks._wrapping_key, wrapped[:12], wrapped[12:])
            priv = json.loads(
                ks.decrypt_private_payload(dk, zf.read("private/nonce.bin"), zf.read("private/payload.bin")).decode()
            )
            valid_cwr_b64 = next(v for k, v in priv["partner_messages_b64"].items() if k.startswith("CWR-"))

        bad_xsd_zip = self.root / "ds_bad_xsd.zavlight"
        conn = sqlite3.connect(self.db_path)
        ZavPackager(ks, conn).emit_package(
            package_id="ZAV-PILOT-DS-BAD-XSD",
            revision=1,
            previous_revision=None,
            client_id="C-00001",
            package_type="light",
            public_manifest={
                "package_id": "ZAV-PILOT-DS-BAD-XSD",
                "revision": 1,
                "delivery_profile": "external_verified",
                "identities": {"recipient_dpid": "PADPIDA2026040202B"},
                "releases": [],
                "recordings": [],
                "works": [],
            },
            private_payload={
                "cliente_id": "C-00001",
                "partner_messages_b64": {
                    "ERN-BROKEN": base64.b64encode(
                        b"<ern:NewReleaseMessage xmlns:ern='http://ddex.net/xml/ern/432'><InvalidNode/></ern:NewReleaseMessage>"
                    ).decode("ascii"),
                    "CWR-VALID": valid_cwr_b64,
                },
            },
            audio_assets={},
            output_path=bad_xsd_zip,
        )
        conn.close()

        st_bi, bad_imp, _ = self._req_cls(
            "POST",
            "/api/zav/packages/import",
            {
                "archive_b64": base64.b64encode(bad_xsd_zip.read_bytes()).decode("ascii"),
                "recipient": "DISCHI-SOTTERRANEI",
            },
            headers=hdr_ds_c7,
        )
        self.assertEqual(st_bi, 200, bad_imp)
        self.assertEqual(bad_imp["outcomes"]["xsd"]["status"], "FAIL")
        self.assertEqual(bad_imp["outcomes"]["cwr"]["status"], "PASS")

        st_409, err_409, _ = self._req_cls(
            "POST",
            "/api/zav/packages/partner-outcome",
            {
                "delivery_id": bad_imp["delivery_id"],
                "decision": "accepted",
                "diagnostics": "Attempted acceptance despite XSD failure",
            },
            headers=hdr_ds_c7,
        )
        self.assertEqual(st_409, 409, err_409)

        # REJECTION 5: Tampered public archive rejected offline by standalone player CLI
        tamp_env = self.root / "ds_tamper_env"
        tamp_env.mkdir()
        cli_t = [
            sys.executable,
            str(ROOT / "players/zav_player/zav_player.py"),
            "--storage-dir",
            str(tamp_env / "player_home"),
        ]
        subprocess.check_output(cli_t + ["install-keys", "--server", self.base_url], text=True)

        tampered_zip = tamp_env / "tampered_corrupt.zavlight"
        raw_t = bytearray(self.pub_r1_path.read_bytes())
        raw_t[len(raw_t) // 2] ^= 0xFF
        tampered_zip.write_bytes(bytes(raw_t))
        out_t1 = json.loads(subprocess.check_output(cli_t + ["open", str(tampered_zip), "--offline"], text=True))
        self.assertFalse(out_t1["is_signature_valid"])

        # Also test valid ZIP container whose manifest.json was altered (invalid Ed25519 signature)
        tampered_sig = tamp_env / "tampered_manifest.zavlight"
        with ZipFile(self.pub_r1_path, "r") as zin, ZipFile(tampered_sig, "w") as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "manifest.json":
                    m = json.loads(data.decode("utf-8"))
                    m["issuer"] = "TAMPERED-ISSUER"
                    data = json.dumps(m).encode("utf-8")
                zout.writestr(item, data)
        out_t2 = json.loads(subprocess.check_output(cli_t + ["open", str(tampered_sig), "--offline"], text=True))
        self.assertFalse(out_t2["is_signature_valid"])
        self.assertIn("signature", out_t2["diagnostics"].lower())


if __name__ == "__main__":
    unittest.main()
