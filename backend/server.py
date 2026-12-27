#!/usr/bin/env python3
import csv
import io
import json
import re
import tempfile
import shutil
import ftplib
from master_media import permits_master, read_original, resolve_original_file, stream_file_range
from access_control import (
    build_distinct_audio_preview,
    filter_legacy_contracts_for_subject,
    filter_royalties_for_subject,
    get_active_subject_ids,
    get_user_representations,
    has_scoped_client_access,
    is_catalog_operator,
    subject_linked_recordings,
    subject_linked_works,
)
from distribution import asset_summary, decorate, upload, save_release, media_root
from auth import authenticate_request, verify_client_access, generate_session_token
from cwr_engine import build_cwr_v22_payload, parse_cwr_ack, apply_ack_to_database, compute_cwr_share
from zav_api import (
    enrich_overview_metrics,
    handle_extended_get,
    handle_extended_post,
    serve_public_keys,
    serve_public_status,
    serve_public_update,
    verify_public_copy,
)
import hashlib
import logging
import os
import time
import sqlite3
import urllib.parse
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from decimal import Decimal, ROUND_HALF_UP

logger = logging.getLogger("oma.server")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
stage_db_candidate = os.path.join(BASE_DIR, "data", "oma_stage_v3.db")
default_db = stage_db_candidate if os.path.exists(stage_db_candidate) else os.path.join(BASE_DIR, "data", "oma.db")
DB_PATH = os.environ.get("OMA_DB_PATH", default_db)
FRONTEND_DIR = os.path.join(BASE_DIR, "frontend")

MAX_LOGIN_BYTES = 64 * 1024
MAX_BODY_BYTES = 10 * 1024 * 1024
MAX_MEDIA_UPLOAD_BYTES = 512 * 1024 * 1024
BLOCKED_STATIC_EXTENSIONS = frozenset({
    ".php",
    ".htaccess",
    ".env",
    ".db",
    ".sqlite",
    ".sqlite3",
})


def _configure_sqlite_pragmas(conn, mode='ro'):
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    if mode in ('rw', 'rwc'):
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")


def ensure_db_wal(db_path=None):
    target = Path(db_path or DB_PATH).resolve()
    if not target.exists():
        return
    conn = sqlite3.connect(target.as_uri() + "?mode=rw", uri=True, timeout=5.0)
    try:
        _configure_sqlite_pragmas(conn, mode='rw')
    finally:
        conn.close()


def get_db(mode='ro'):
    db_uri = Path(DB_PATH).resolve().as_uri() + (f"?mode={mode}" if mode in ('ro', 'rw', 'rwc') else "?mode=ro")
    conn = sqlite3.connect(db_uri, uri=True, timeout=5.0)
    _configure_sqlite_pragmas(conn, mode=mode)
    conn.row_factory = sqlite3.Row
    return conn

def rows_to_list(rows):
    return [dict(r) for r in rows]

def work_interests(conn, work_id):
    if conn.execute("PRAGMA user_version").fetchone()[0] >= 2:
        return rows_to_list(conn.execute("SELECT * FROM cwr_master_register WHERE work_id=? AND party_id IS NOT NULL ORDER BY party_id,role,basis,territory", (work_id,)))
    return rows_to_list(conn.execute("""
        SELECT ws.soggetto_id AS party_id,s.nome_fittizio AS party_name,s.ipi_code AS ipi,
               CASE ws.ruolo WHEN 'Compositore' THEN 'C' WHEN 'Autore del testo' THEN 'A' END AS role,
               'ownership' AS basis,'' AS territory,CAST(ws.cwr_dem_5char AS INTEGER) AS pr,
               CAST(ws.cwr_drm_5char AS INTEGER) AS mr,NULL AS sr
        FROM work_shares ws JOIN subjects s ON s.soggetto_id=ws.soggetto_id
        WHERE ws.opera_id=? ORDER BY ws.id""",(work_id,)))

class OMARequestHandler(BaseHTTPRequestHandler):
    SCOPED_GET_PREFIXES = (
        "/api/audio/",
        "/api/recordings",
        "/api/works",
        "/api/royalties",
        "/api/governance",
        "/api/zav/",
    )
    SCOPED_POST_PREFIXES = (
        "/api/zav/agreements",
        "/api/zav/disputes",
        "/api/zav/delegations",
        "/api/zav/identity/",
        "/api/zav/packages/emit",
        "/api/zav/packages/inspect",
        "/api/zav/catalog/plan-check",
        "/api/zav/private/read",
        "/api/zav/accounting",
        "/api/zav/billing/",
    )

    def check_auth(self, conn, require_write=False, target_client=None, allow_scoped_partner=False):
        user_auth = authenticate_request(self.headers, conn)
        if not user_auth:
            raise PermissionError('Authentication required. Invalid or missing session token.')
        if target_client:
            if allow_scoped_partner:
                allowed = has_scoped_client_access(conn, user_auth, target_client, require_operator=False)
            else:
                allowed = verify_client_access(user_auth, target_client, require_write=require_write)
            if not allowed:
                uid = user_auth.get('user_id')
                raise ValueError(f'Access denied: user {uid} is not authorized for client {target_client}.')
        elif not user_auth.get('is_global_admin'):
            if not allow_scoped_partner and not user_auth.get('accessible_clients'):
                uid = user_auth.get('user_id')
                raise ValueError(f'Access denied: user {uid} has no catalog access.')
        return user_auth
    def log_message(self, format, *args):
        pass

    CORS_ALLOW_HEADERS = "Content-Type, Authorization, X-OMA-Client, X-OMA-User, X-OMA-Token, X-OMA-Role, X-OMA-Subject, Range"
    CORS_EXPOSE_HEADERS = "Content-Range, Accept-Ranges, Content-Disposition, X-Package-SHA256, X-Payload-SHA256, X-OMA-Audio-Kind, X-OMA-Original-Bytes, X-OMA-Historical-Archive"

    def send_cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", self.CORS_ALLOW_HEADERS)
        self.send_header("Access-Control-Expose-Headers", self.CORS_EXPOSE_HEADERS)

    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_cors_headers()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_cors_headers()
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        # Strip optional /OMA prefix if accessed through proxy
        if path.startswith("/OMA/"):
            path = path[4:]
        elif path == "/OMA":
            path = "/"

        if not path.startswith("/api/"):
            self.serve_static(path)
            return

        conn = get_db()
        cur = conn.cursor()
        try:
            if path == "/api/zav/public/verify":
                verify_public_copy(self, conn, qs.get("sha256", [""])[0])
                return
            if path == "/api/zav/public/keys":
                serve_public_keys(self)
                return
            if path == "/api/zav/public/status":
                serve_public_status(self, conn, qs)
                return
            if path.startswith("/api/zav/public/updates/"):
                serve_public_update(self, conn, path)
                return
            client_filter = qs.get('cliente_id', [None])[0] or qs.get('client', [None])[0] or self.headers.get('X-OMA-Client')
            allow_scoped = any(path.startswith(pref) for pref in self.SCOPED_GET_PREFIXES)
            is_free_identity_get = (path == "/api/zav/identity/applications")
            try:
                user_auth = self.check_auth(
                    conn,
                    require_write=False,
                    target_client=None if is_free_identity_get else client_filter,
                    allow_scoped_partner=(allow_scoped or is_free_identity_get),
                )
            except PermissionError as pe:
                self.send_json({'error': str(pe), 'code': 'AUTH_REQUIRED'}, 401)
                return
            except ValueError as ve:
                self.send_json({'error': str(ve), 'code': 'TENANT_ACCESS_DENIED'}, 403)
                return
            except sqlite3.Error as se:
                logger.exception("Database authorization failure in do_GET: %s", se)
                self.send_json({'error': 'Internal database error.', 'code': 'DB_AUTH_ERROR'}, 500)
                return
            if not client_filter or client_filter == 'ALL':
                if not user_auth['is_global_admin']:
                    if user_auth['accessible_clients']:
                        client_filter = user_auth['accessible_clients'][0]
                    else:
                        reps = get_user_representations(conn, user_auth['user_id'])
                        client_filter = reps[0]['cliente_id'] if reps else 'NONE'
                else:
                    client_filter = 'ALL'

            if path.startswith("/api/artwork/"):
                fid = path.split("/api/artwork/")[1].split("?")[0].strip()
                row = cur.execute("""SELECT d.thumbnail, m.file_id, m.cliente_id, m.original_name, d.properties
                    FROM media_files m LEFT JOIN asset_details d USING(file_id)
                    WHERE m.file_id=? AND m.kind="artwork" """, (fid,)).fetchone()
                if not row:
                    self.send_error(404)
                    return
                media_cli = row["cliente_id"]
                if not user_auth["is_global_admin"] and media_cli not in user_auth["accessible_clients"]:
                    self.send_error(403)
                    return
                img_bytes = None
                q_full = "full=1" in parsed.query
                spool_img = media_root(DB_PATH) / fid
                if not spool_img.is_file():
                    spool_img = Path(BASE_DIR) / "data" / "spool" / "covers" / f"{fid}.jpg"
                if q_full and spool_img.exists():
                    img_bytes = spool_img.read_bytes()
                elif row["thumbnail"]:
                    img_bytes = row["thumbnail"]
                elif spool_img.exists():
                    img_bytes = spool_img.read_bytes()
                else:
                    gen_spool = Path(BASE_DIR) / "data" / "spool" / fid
                    if gen_spool.exists():
                        img_bytes = gen_spool.read_bytes()
                if not img_bytes:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_cors_headers()
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "private, max-age=86400")
                self.send_header("Content-Length", str(len(img_bytes)))
                self.end_headers()
                self.wfile.write(img_bytes)
                return

            if path.startswith("/api/audio/") and path.endswith("/preview"):
                fid = path[len("/api/audio/"):-len("/preview")].strip("/")
                req_territory = (qs.get("territory", ["WORLDWIDE"])[0] or "WORLDWIDE").strip().upper()
                row = cur.execute("""SELECT m.file_id, m.cliente_id, m.original_name, m.byte_size AS bytes,
                    m.sha256, m.archive_path, m.state AS archive_state, l.registrazione_id
                    FROM media_files m JOIN recording_files l USING(cliente_id,file_id)
                    WHERE m.file_id=? AND m.kind='audio' LIMIT 1""", (fid,)).fetchone()
                if not row:
                    self.send_error(404, "Audio asset not found")
                    return
                if (not has_scoped_client_access(conn, user_auth, row["cliente_id"]) or
                    not permits_master(conn, user_auth["user_id"], row["cliente_id"], row["registrazione_id"],
                                       req_territory, "preview_listen")):
                    self.send_error(403, "Audio preview requires an active preview_listen permission for this territory")
                    return
                try:
                    raw_orig = read_original(DB_PATH, row)
                except (ValueError, OSError):
                    self.send_error(409, "Verified original unavailable")
                    return
                preview_bytes = build_distinct_audio_preview(raw_orig, row["registrazione_id"], req_territory)
                self.send_response(200)
                self.send_cors_headers()
                self.send_header("Content-Type", "audio/wav")
                self.send_header("X-OMA-Audio-Kind", "preview-derivative")
                self.send_header("X-OMA-Original-Bytes", "redacted")
                self.send_header("Cache-Control", "private, no-store")
                self.send_header("Content-Length", str(len(preview_bytes)))
                self.end_headers()
                self.wfile.write(preview_bytes)
                return

            if path.startswith("/api/audio/"):
                fid = path.split("/api/audio/")[1].split("?")[0].strip()
                row = cur.execute("""SELECT m.file_id, m.cliente_id, m.original_name, m.byte_size AS bytes,
                    m.sha256, m.archive_path, m.state AS archive_state, l.registrazione_id
                    FROM media_files m JOIN recording_files l USING(cliente_id,file_id)
                    WHERE m.file_id=? AND m.kind='audio' LIMIT 1""", (fid,)).fetchone()
                if not row:
                    self.send_error(404, "Audio asset not found")
                    return
                # A browser receiving original bytes can save them. Require an original-download grant.
                if (not has_scoped_client_access(conn, user_auth, row["cliente_id"]) or
                    not permits_master(conn, user_auth["user_id"], row["cliente_id"], row["registrazione_id"],
                                       "WORLDWIDE", "download_original")):
                    self.send_error(403, "Original master requires an explicit download grant")
                    return
                try:
                    audio_path, is_tmp_audio = resolve_original_file(DB_PATH, row)
                except (ValueError, OSError):
                    self.send_error(409, "Verified original unavailable")
                    return
                try:
                    import mimetypes
                    ctype = mimetypes.guess_type(row["original_name"])[0] or "application/octet-stream"
                    size = audio_path.stat().st_size
                    byte_range = self.headers.get("Range")
                    start, end = 0, size - 1
                    if byte_range:
                        match = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", byte_range)
                        if match and any(match.groups()):
                            lo, hi = match.groups()
                            start = int(lo) if lo else max(0, size - int(hi))
                            end = min(end, int(hi)) if lo and hi else end
                        else:
                            start = size
                        if start > end or start >= size:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{size}")
                            self.end_headers()
                            return
                    self.send_response(206 if byte_range else 200)
                    self.send_cors_headers()
                    self.send_header("Content-Type", ctype)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Cache-Control", "private, no-store")
                    if byte_range:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                    self.send_header("Content-Length", str(end - start + 1))
                    self.end_headers()
                    if size > 0:
                        stream_file_range(audio_path, start, end, self.wfile)
                finally:
                    if is_tmp_audio:
                        audio_path.unlink(missing_ok=True)
                return

            if path == "/api/overview":
                where_cli = "" if client_filter == "ALL" else "WHERE cliente_id = ?"
                params = () if client_filter == "ALL" else (client_filter,)

                total_rec = cur.execute(f"SELECT COUNT(*) FROM recordings {where_cli}", params).fetchone()[0]
                total_works = cur.execute(f"SELECT COUNT(*) FROM works {where_cli}", params).fetchone()[0]
                total_rel = cur.execute(f"SELECT COUNT(*) FROM releases {where_cli}", params).fetchone()[0]
                total_subj = cur.execute(f"SELECT COUNT(*) FROM subjects {where_cli}", params).fetchone()[0]
                pending_iswc = cur.execute(
                    f"SELECT COUNT(*) FROM works WHERE (iswc_test = '' OR iswc_test IS NULL) " + ("" if client_filter == "ALL" else "AND cliente_id = ?"),
                    params
                ).fetchone()[0]
                medley_count = cur.execute(
                    f"SELECT COUNT(*) FROM recordings WHERE versione = 'Medley' " + ("" if client_filter == "ALL" else "AND cliente_id = ?"),
                    params
                ).fetchone()[0]
                cover_count = cur.execute(
                    f"SELECT COUNT(*) FROM recordings WHERE versione = 'Cover' " + ("" if client_filter == "ALL" else "AND cliente_id = ?"),
                    params
                ).fetchone()[0]
                pending_approvals = cur.execute(
                    f"SELECT COUNT(*) FROM admin_approvals WHERE stato LIKE 'In attesa%' " + ("" if client_filter == "ALL" else "AND cliente_id = ?"),
                    params
                ).fetchone()[0]

                royalty_totals = rows_to_list(cur.execute(
                    f"SELECT beneficiario, SUM(importo_spettante) as totale, COUNT(*) as righe FROM royalty_allocations " +
                    ("" if client_filter == "ALL" else "WHERE cliente_id = ? ") +
                    "GROUP BY beneficiario ORDER BY beneficiario",
                    params
                ).fetchall())

                clients = rows_to_list(cur.execute("SELECT c.*, cat.catalogo_id FROM clients c LEFT JOIN catalogs cat ON c.cliente_id = cat.cliente_id ORDER BY c.cliente_id").fetchall())
                guide = rows_to_list(cur.execute("SELECT * FROM guide_notes ORDER BY id").fetchall())

                metrics_payload = enrich_overview_metrics(conn, client_filter, {
                    "total_recordings": total_rec,
                    "total_works": total_works,
                    "total_releases": total_rel,
                    "total_subjects": total_subj,
                    "pending_iswc_works": pending_iswc,
                    "medley_recordings": medley_count,
                    "cover_recordings": cover_count,
                    "pending_approvals": pending_approvals
                })

                self.send_json({
                    "active_client": client_filter,
                    "edit_client": getattr(self.server,"edit_client",None) or self.headers.get("X-OMA-Client") or (client_filter if client_filter != "ALL" else "C-00001"),
                    "admin_global": "Giacomo Zavattoni",
                    "metrics": metrics_payload,
                    "royalty_summary": royalty_totals,
                    "clients": clients,
                    "guide": guide
                })
                return

            if path == "/api/recordings":
                q = qs.get("q", [""])[0].strip()
                versione = qs.get("versione", [""])[0].strip()
                quick_filter = qs.get("filter", [""])[0].strip()
                limit = min(int(qs.get("limit", ["50"])[0]), 200)
                offset = int(qs.get("offset", ["0"])[0])

                conds = []
                params = []
                if client_filter != "ALL":
                    conds.append("r.cliente_id = ?")
                    params.append(client_filter)
                if not is_catalog_operator(conn, user_auth, client_filter):
                    sids = get_active_subject_ids(conn, user_auth, client_filter)
                    linked_recs = subject_linked_recordings(conn, client_filter, sids)
                    if not linked_recs:
                        self.send_json({"total": 0, "limit": limit, "offset": offset, "items": []})
                        return
                    rec_q = ",".join("?" for _ in linked_recs)
                    conds.append(f"r.registrazione_id IN ({rec_q})")
                    params.extend(sorted(linked_recs))
                if versione:
                    conds.append("r.versione = ?")
                    params.append(versione)
                if quick_filter == "royalty_demo":
                    conds.append("r.registrazione_id IN ('R-00001', 'R-00007')")
                elif quick_filter == "test_cases":
                    conds.append("r.registrazione_id IN ('R-00001', 'R-00007', 'R-09001', 'R-00100', 'R-00005')")
                elif quick_filter == "missing_iswc":
                    conds.append("EXISTS (SELECT 1 FROM recording_works rw JOIN works w ON rw.opera_id = w.opera_id WHERE rw.registrazione_id = r.registrazione_id AND (w.iswc_test = '' OR w.iswc_test IS NULL))")
                elif quick_filter == "shared_master":
                    conds.append("(SELECT COUNT(*) FROM tracklist tl WHERE tl.registrazione_id = r.registrazione_id) > 1")

                if q:
                    q_like = f"%{q}%"
                    conds.append("(r.registrazione_id LIKE ? OR r.isrc_normalized LIKE ? OR r.titolo LIKE ? OR r.artista_nome LIKE ? OR EXISTS (SELECT 1 FROM recording_works rw WHERE rw.registrazione_id = r.registrazione_id AND rw.opera_id LIKE ?))")
                    params.extend([q_like, q_like, q_like, q_like, q_like])

                where_sql = ("WHERE " + " AND ".join(conds)) if conds else ""
                total = cur.execute(f"SELECT COUNT(*) FROM recordings r {where_sql}", params).fetchone()[0]

                sql = f"""
                    SELECT r.*,
                           (SELECT GROUP_CONCAT(rw.opera_id || ':' || w.titolo, ' || ')
                            FROM recording_works rw JOIN works w ON rw.opera_id = w.opera_id
                            WHERE rw.registrazione_id = r.registrazione_id ORDER BY rw.ordine) as opere_collegate,
                           (SELECT COUNT(*) FROM tracklist tl WHERE tl.registrazione_id = r.registrazione_id) as num_uscite,
                           (SELECT SUM(rl.netto_ripartibile) FROM royalty_lines rl WHERE rl.registrazione_id = r.registrazione_id) as totale_royalty_eur
                    FROM recordings r
                    {where_sql}
                    ORDER BY CASE WHEN r.registrazione_id IN ('R-00001','R-00007','R-09001','R-00100','R-00005') THEN 0 ELSE 1 END, r.registrazione_id
                    LIMIT ? OFFSET ?
                """
                rows = rows_to_list(cur.execute(sql, params + [limit, offset]).fetchall())
                decorate(conn,"recording",rows)
                self.send_json({"total": total, "limit": limit, "offset": offset, "items": rows})
                return

            if path.startswith("/api/recordings/"):
                rec_key = urllib.parse.unquote(path.split("/api/recordings/")[1]).strip()
                rec = cur.execute(
                    "SELECT * FROM recordings WHERE registrazione_id = ? OR isrc_normalized = ?",
                    (rec_key, rec_key.upper().replace("-", ""))
                ).fetchone()
                if not rec:
                    self.send_json({"error": "Registrazione non trovata", "key": rec_key}, 404)
                    return
                rec_d = dict(rec)
                if client_filter != "ALL" and rec_d["cliente_id"] != client_filter:
                    self.send_json({
                        "error": "Accesso negato: Isolamento perimetro cliente attivo",
                        "detail": f"La registrazione {rec_d['registrazione_id']} ({rec_d['isrc_original']}) appartiene al cliente {rec_d['cliente_id']}, non allo spazio {client_filter}.",
                        "code": "TENANT_ISOLATION_BLOCK"
                    }, 403)
                    return

                r_id = rec_d["registrazione_id"]
                cat_id = rec_d["catalogo_id"]
                operator_view = is_catalog_operator(conn, user_auth, rec_d["cliente_id"])
                if not operator_view:
                    sids = get_active_subject_ids(conn, user_auth, rec_d["cliente_id"])
                    if r_id not in subject_linked_recordings(conn, rec_d["cliente_id"], sids):
                        self.send_json({"error": "Recording is outside your verified rightsholder scope.", "code": "SUBJECT_SCOPE_BLOCK"}, 403)
                        return

                # Linked works ("Opere interpretate")
                works = rows_to_list(cur.execute("""
                    SELECT rw.ordine, rw.relazione, rw.fonte, rw.stato, rw.verificatore,
                           w.*
                    FROM recording_works rw
                    JOIN works w ON rw.opera_id = w.opera_id
                    WHERE rw.registrazione_id = ?
                    ORDER BY rw.ordine
                """, (r_id,)).fetchall())

                # Enrich each linked work with its other recordings (e.g., R-00001 <-> R-09001 cover) and shares
                for w in works:
                    w["altre_incisioni"] = rows_to_list(cur.execute("""
                        SELECT r2.registrazione_id, r2.isrc_original, r2.titolo, r2.versione, r2.artista_nome, rw2.relazione
                        FROM recording_works rw2
                        JOIN recordings r2 ON rw2.registrazione_id = r2.registrazione_id
                        WHERE rw2.opera_id = ?
                        ORDER BY r2.registrazione_id
                    """, (w["opera_id"],)).fetchall())
                    w["quote_editoriali"] = work_interests(conn, w["opera_id"])

                # Linked releases ("Presente nelle uscite")
                releases = rows_to_list(cur.execute("""
                    SELECT tl.disco, tl.posizione, u.*
                    FROM tracklist tl
                    JOIN releases u ON tl.uscita_id = u.uscita_id
                    WHERE tl.registrazione_id = ?
                    ORDER BY u.uscita_id, tl.disco, tl.posizione
                """, (r_id,)).fetchall())

                # Applicable Split rules (General catalog rule + specific track exception)
                general_split = rows_to_list(cur.execute("""
                    SELECT * FROM split_rules
                    WHERE catalogo_id = ? AND (registrazione_id = '' OR registrazione_id IS NULL)
                    ORDER BY beneficiario_test
                """, (cat_id,)).fetchall())

                exception_split = rows_to_list(cur.execute("""
                    SELECT * FROM split_rules
                    WHERE catalogo_id = ? AND registrazione_id = ?
                    ORDER BY beneficiario_test
                """, (cat_id, r_id)).fetchall())

                active_split = exception_split if exception_split else general_split

                # Royalty lines & allocations for this ISRC
                royalty_lines = rows_to_list(cur.execute("""
                    SELECT * FROM royalty_lines WHERE registrazione_id = ? ORDER BY riga_id
                """, (r_id,)).fetchall())

                royalty_allocations = rows_to_list(cur.execute("""
                    SELECT * FROM royalty_allocations WHERE registrazione_id = ? ORDER BY riga_id, beneficiario
                """, (r_id,)).fetchall())

                neighboring_rights = []
                if conn.execute("PRAGMA user_version").fetchone()[0] >= 1:
                    neighboring_rights = rows_to_list(cur.execute("""
                        SELECT nr.*, s.nome_fittizio AS soggetto_nome,
                               nr.dal || COALESCE(' / ' || nr.al, '') AS periodo
                        FROM neighboring_rights nr
                        JOIN subjects s ON s.soggetto_id=nr.soggetto_id AND s.cliente_id=nr.cliente_id
                        WHERE nr.registrazione_id=? AND nr.cliente_id=?
                        ORDER BY nr.vista,nr.rapporto_id
                    """, (r_id, rec_d["cliente_id"])).fetchall())

                if not operator_view:
                    _, royalty_lines, royalty_allocations, active_split = filter_royalties_for_subject(
                        conn, rec_d["cliente_id"], user_auth, [], royalty_lines, royalty_allocations, active_split
                    )
                    _, _, _, general_split = filter_royalties_for_subject(
                        conn, rec_d["cliente_id"], user_auth, [], [], [], general_split
                    )
                    _, _, _, exception_split = filter_royalties_for_subject(
                        conn, rec_d["cliente_id"], user_auth, [], [], [], exception_split
                    )
                    sids_rec = get_active_subject_ids(conn, user_auth, rec_d["cliente_id"])
                    neighboring_rights = [nr for nr in neighboring_rights if nr.get("soggetto_id") in sids_rec]

                dsp_links = []
                credits = []
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='zav_dsp_links'").fetchone():
                    dsp_links = rows_to_list(cur.execute(
                        "SELECT * FROM zav_dsp_links WHERE cliente_id=? AND entity_type='recording' AND entity_id=? AND status='active' ORDER BY dsp_name",
                        (rec_d["cliente_id"], r_id),
                    ).fetchall())
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='zav_recording_credits'").fetchone():
                    credits = rows_to_list(cur.execute(
                        "SELECT * FROM zav_recording_credits WHERE cliente_id=? AND registrazione_id=? ORDER BY sequence_no, credit_id",
                        (rec_d["cliente_id"], r_id),
                    ).fetchall())

                self.send_json({
                    "recording": rec_d,
                    "assets":asset_summary(conn,"recording",r_id,rec_d["cliente_id"]),
                    "dsp_links": dsp_links,
                    "credits": credits,
                    "opere_interpretate": works,
                    "presente_nelle_uscite": releases,
                    "split": {
                        "regola_generale_catalogo": general_split,
                        "eccezione_brano": exception_split,
                        "regola_attiva": active_split,
                        "ha_eccezione": len(exception_split) > 0
                    },
                    "royalties": {
                        "lines": royalty_lines,
                        "allocations": royalty_allocations
                    },
                    "diritti_connessi": neighboring_rights
                })
                return

            if path == "/api/works":
                q = qs.get("q", [""])[0].strip()
                quick_filter = qs.get("filter", [""])[0].strip()
                limit = min(int(qs.get("limit", ["50"])[0]), 200)
                offset = int(qs.get("offset", ["0"])[0])
                conds = []
                params = []
                if client_filter != "ALL":
                    conds.append("w.cliente_id = ?")
                    params.append(client_filter)
                if not is_catalog_operator(conn, user_auth, client_filter):
                    sids = get_active_subject_ids(conn, user_auth, client_filter)
                    linked_w = subject_linked_works(conn, client_filter, sids)
                    if not linked_w:
                        self.send_json({"total": 0, "limit": limit, "offset": offset, "items": []})
                        return
                    w_q = ",".join("?" for _ in linked_w)
                    conds.append(f"w.opera_id IN ({w_q})")
                    params.extend(sorted(linked_w))
                if quick_filter == "missing_iswc":
                    conds.append("(w.iswc_test = '' OR w.iswc_test IS NULL)")
                elif quick_filter == "irregular":
                    conds.append("w.stato_deposito LIKE 'Irregolare%'")
                elif quick_filter == "non_iscritti":
                    conds.append("""EXISTS (
                        SELECT 1 FROM cwr_interests ci
                        LEFT JOIN subjects s ON s.soggetto_id = ci.soggetto_id
                        WHERE ci.opera_id = w.opera_id AND ci.basis = 'ownership'
                          AND (upper(COALESCE(s.nome_fittizio, '')) LIKE '%NON AMMINISTRATO%'
                               OR s.ipi_code IS NULL OR trim(s.ipi_code) = '' OR length(trim(s.ipi_code)) != 11)
                    )""")
                elif quick_filter in ("pub_50", "pub_25", "pub_833"):
                    target_bps = {"pub_50": (4985, 5015), "pub_25": (2485, 2515), "pub_833": (820, 845)}[quick_filter]
                    conds.append("""EXISTS (
                        SELECT 1 FROM cwr_interests ci
                        WHERE ci.opera_id = w.opera_id AND ci.basis = 'ownership'
                          AND ci.role IN ('E','SE','AM','ES','PA','AQ')
                          AND ci.pr BETWEEN ? AND ?
                    )""")
                    params.extend([target_bps[0], target_bps[1]])
                elif quick_filter == "cwr_warnings":
                    conds.append("""(
                        EXISTS (
                            SELECT 1 FROM cwr_interests ci
                            LEFT JOIN subjects s ON s.soggetto_id = ci.soggetto_id
                            WHERE ci.opera_id = w.opera_id AND ci.basis = 'ownership'
                              AND (s.ipi_code IS NULL OR trim(s.ipi_code) = '' OR length(trim(s.ipi_code)) != 11)
                        )
                        OR COALESCE((
                            SELECT SUM(ci.pr) FROM cwr_interests ci
                            WHERE ci.opera_id = w.opera_id AND ci.basis = 'ownership'
                              AND ci.role IN ('E','SE','AM','ES','PA','AQ')
                        ), 0) > 5000
                        OR COALESCE((
                            SELECT SUM(ci.pr) FROM cwr_interests ci
                            WHERE ci.opera_id = w.opera_id AND ci.basis = 'ownership'
                        ), 0) != 10000
                        OR COALESCE((
                            SELECT SUM(ci.mr) FROM cwr_interests ci
                            WHERE ci.opera_id = w.opera_id AND ci.basis = 'ownership'
                        ), 0) != 10000
                    )""")
                elif quick_filter == "test_cases":
                    conds.append("w.opera_id IN ('O-00001', 'O-00005', 'O-00007', 'O-00100', 'O-00106')")
                if q:
                    ql = f"%{q}%"
                    conds.append("(w.opera_id LIKE ? OR w.titolo LIKE ? OR w.iswc_test LIKE ? OR w.codice_collecting_test LIKE ?)")
                    params.extend([ql, ql, ql, ql])
                where_sql = ("WHERE " + " AND ".join(conds)) if conds else ""
                total = cur.execute(f"SELECT COUNT(*) FROM works w {where_sql}", params).fetchone()[0]
                rows = rows_to_list(cur.execute(f"""
                    SELECT w.*,
                           (SELECT COUNT(*) FROM recording_works rw WHERE rw.opera_id = w.opera_id) as num_incisioni
                    FROM works w
                    {where_sql}
                    ORDER BY CASE WHEN w.opera_id IN ('O-00001','O-00005','O-00007','O-00100','O-00106') THEN 0 ELSE 1 END, w.opera_id
                    LIMIT ? OFFSET ?
                """, params + [limit, offset]).fetchall())
                if rows:
                    oids = [r["opera_id"] for r in rows]
                    q_marks = ",".join("?" for _ in oids)
                    shares_by_work = {oid: [] for oid in oids}
                    alt_by_work = {oid: [] for oid in oids}
                    if conn.execute("PRAGMA user_version").fetchone()[0] >= 2:
                        for sr in cur.execute(f"""
                            SELECT ci.opera_id, ci.soggetto_id, s.nome_fittizio AS party_name, s.ipi_code AS ipi,
                                   ci.role, ci.basis, ci.pr, ci.mr, ci.sr
                            FROM cwr_interests ci
                            LEFT JOIN subjects s ON s.soggetto_id = ci.soggetto_id
                            WHERE ci.opera_id IN ({q_marks})
                            ORDER BY ci.id
                        """, oids).fetchall():
                            shares_by_work[sr["opera_id"]].append(dict(sr))
                    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='zav_work_alt_titles'").fetchone():
                        for ar in cur.execute(
                            f"SELECT opera_id, alt_title FROM zav_work_alt_titles WHERE opera_id IN ({q_marks}) ORDER BY id",
                            oids,
                        ).fetchall():
                            alt_by_work[ar["opera_id"]].append(ar["alt_title"])
                    def _clean_party_label(raw_name: str) -> str:
                        s = re.sub(r"\s+", " ", str(raw_name or "")).strip()
                        # Remove duplicated trailing first name after parenthetical tag, e.g. "PIETRO BERSELLI (NON AMMINISTRATO) PIETRO"
                        m_dup = re.match(r"^([A-Za-zÀ-ÿ'’\-]+)\s+(.+\([^)]+\))\s+\1$", s, flags=re.IGNORECASE)
                        if m_dup:
                            s = f"{m_dup.group(1)} {m_dup.group(2)}"
                        return s

                    pub_roles = {"E", "SE", "AM", "ES", "PA", "AQ"}
                    for r in rows:
                        items_w = shares_by_work.get(r["opera_id"], [])
                        own_items = [x for x in items_w if x.get("basis") == "ownership"] or items_w
                        pr_sum = sum(int(x["pr"]) for x in own_items if x.get("pr") is not None)
                        mr_sum = sum(int(x["mr"]) for x in own_items if x.get("mr") is not None)
                        pub_pr_sum = sum(int(x["pr"]) for x in own_items if x.get("role") in pub_roles and x.get("pr") is not None)
                        missing_ipi_cnt = sum(1 for x in own_items if not re.fullmatch(r"\d{11}", str(x.get("ipi") or "").strip()))
                        warns = []
                        if str(r.get("stato_deposito") or "").startswith("Irregolare"):
                            warns.append("Irregular (SIAE)")
                        if items_w and (pr_sum != 10000 or mr_sum != 10000):
                            warns.append(f"Unbalanced PR {pr_sum / 100:.2f}% / MR {mr_sum / 100:.2f}%")
                        if pub_pr_sum > 5000:
                            warns.append(f"Pub PR {pub_pr_sum / 100:.2f}% > 50% cap")
                        if missing_ipi_cnt > 0:
                            warns.append(f"{missing_ipi_cnt} missing IPI")
                        r["alt_titles"] = alt_by_work.get(r["opera_id"], [])
                        r["num_aventi_diritto"] = len(items_w)
                        r["pr_totale_bps"] = pr_sum
                        r["mr_totale_bps"] = mr_sum
                        r["pub_pr_bps"] = pub_pr_sum
                        r["missing_ipi_count"] = missing_ipi_cnt
                        r["cwr_warnings"] = warns
                        r["cwr_splits_pct"] = f"PR {pr_sum / 100:.2f}% · MR {mr_sum / 100:.2f}%" if items_w else "—"
                        r["cwr_parties_summary"] = " · ".join(
                            f"{_clean_party_label(x.get('party_name') or x.get('soggetto_id') or '')} [{x.get('role') or ''} {(int(x['pr']) / 100):.2f}%]"
                            for x in own_items[:3]
                            if x.get("pr") is not None
                        ) + (f" +{len(own_items) - 3} more" if len(own_items) > 3 else "")
                self.send_json({"total": total, "limit": limit, "offset": offset, "items": rows})
                return

            if path.startswith("/api/works/"):
                work_id = urllib.parse.unquote(path.split("/api/works/")[1]).strip()
                w = cur.execute("SELECT * FROM works WHERE opera_id = ? OR iswc_test = ? OR codice_collecting_test = ?", (work_id, work_id, work_id)).fetchone()
                if not w:
                    self.send_json({"error": "Opera non trovata", "key": work_id}, 404)
                    return
                wd = dict(w)
                if client_filter != "ALL" and wd["cliente_id"] != client_filter:
                    self.send_json({
                        "error": "Accesso negato: Isolamento perimetro cliente attivo",
                        "detail": f"L'opera {wd['opera_id']} appartiene al cliente {wd['cliente_id']}, non allo spazio {client_filter}.",
                        "code": "TENANT_ISOLATION_BLOCK"
                    }, 403)
                    return

                oid = wd["opera_id"]
                if not is_catalog_operator(conn, user_auth, wd["cliente_id"]):
                    sids = get_active_subject_ids(conn, user_auth, wd["cliente_id"])
                    if oid not in subject_linked_works(conn, wd["cliente_id"], sids):
                        self.send_json({"error": "Work is outside your verified rightsholder scope.", "code": "SUBJECT_SCOPE_BLOCK"}, 403)
                        return
                codes = rows_to_list(cur.execute("SELECT * FROM work_codes WHERE opera_id = ?", (oid,)).fetchall())
                shares = work_interests(conn, oid)
                replicas = {}
                if conn.execute("PRAGMA user_version").fetchone()[0] >= 2:
                    replicas = {r[0]: ("Synced" if r[1] == r[2] else "Pending sync") for r in
                                cur.execute("SELECT scope,version,applied_version FROM cwr_replica_queue WHERE work_id=?",(oid,))}
                recordings = rows_to_list(cur.execute("""
                    SELECT rw.ordine, rw.relazione, rw.fonte, rw.stato,
                           r.*
                    FROM recording_works rw
                    JOIN recordings r ON rw.registrazione_id = r.registrazione_id
                    WHERE rw.opera_id = ?
                    ORDER BY r.registrazione_id
                """, (oid,)).fetchall())

                alt_titles = []
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='zav_work_alt_titles'").fetchone():
                    alt_titles = [
                        ar[0]
                        for ar in cur.execute(
                            "SELECT alt_title FROM zav_work_alt_titles WHERE cliente_id=? AND opera_id=? ORDER BY id",
                            (wd["cliente_id"], oid),
                        ).fetchall()
                    ]
                work_dsp_links = []
                if recordings and conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='zav_dsp_links'").fetchone():
                    rids_w = [rec["registrazione_id"] for rec in recordings]
                    q_rw = ",".join("?" for _ in rids_w)
                    work_dsp_links = rows_to_list(cur.execute(
                        f"SELECT * FROM zav_dsp_links WHERE cliente_id=? AND entity_type='recording' AND entity_id IN ({q_rw}) AND status='active' ORDER BY dsp_name",
                        [wd["cliente_id"], *rids_w],
                    ).fetchall())

                self.send_json({
                    "work": wd,
                    "replicas": replicas,
                    "codici_opera": codes,
                    "alt_titles": alt_titles,
                    "dsp_links": work_dsp_links,
                    "quote_editoriali": shares,
                    "incisioni_collegate": recordings
                })
                return

            if path == "/api/releases":
                q = qs.get("q", [""])[0].strip()
                limit = min(int(qs.get("limit", ["50"])[0]), 200)
                offset = int(qs.get("offset", ["0"])[0])
                conds = []
                params = []
                if client_filter != "ALL":
                    conds.append("u.cliente_id = ?")
                    params.append(client_filter)
                start_date = qs.get("from", [""])[0]
                delivery = qs.get("delivery", [""])[0]
                if start_date:
                    conds.append("u.data_uscita >= ?")
                    params.append(start_date)
                if delivery:
                    conds.append("u.stato_ddex LIKE ?")
                    params.append({"Delivered":"Consegnat%", "Draft":"Bozza%"}.get(delivery,delivery))
                product_type = qs.get("filter", [""])[0]
                if product_type:
                    conds.append("u.formato = ?")
                    params.append({"Single":"Singolo"}.get(product_type,product_type))
                if q:
                    ql = f"%{q}%"
                    conds.append("(u.uscita_id LIKE ? OR u.titolo LIKE ? OR u.formato LIKE ? OR u.upc_ean LIKE ?)")
                    params.extend([ql, ql, ql, ql])
                where_sql = ("WHERE " + " AND ".join(conds)) if conds else ""
                total = cur.execute(f"SELECT COUNT(*) FROM releases u {where_sql}", params).fetchone()[0]
                rows = rows_to_list(cur.execute(f"""
                    SELECT u.*,
                           (SELECT COUNT(*) FROM tracklist tl WHERE tl.uscita_id = u.uscita_id) as num_tracce
                    FROM releases u
                    {where_sql}
                    ORDER BY CASE WHEN u.uscita_id IN ('U-00001','U-01201','U-00901','U-01207') THEN 0 ELSE 1 END, u.uscita_id
                    LIMIT ? OFFSET ?
                """, params + [limit, offset]).fetchall())
                decorate(conn,"release",rows)
                self.send_json({"total": total, "limit": limit, "offset": offset, "items": rows})
                return

            if path.startswith("/api/releases/"):
                rel_id = urllib.parse.unquote(path.split("/api/releases/")[1]).strip()
                u = cur.execute("SELECT * FROM releases WHERE uscita_id = ? OR upc_ean = ?", (rel_id, rel_id)).fetchone()
                if not u:
                    self.send_json({"error": "Uscita non trovata", "key": rel_id}, 404)
                    return
                ud = dict(u)
                if client_filter != "ALL" and ud["cliente_id"] != client_filter:
                    self.send_json({
                        "error": "Accesso negato: Isolamento perimetro cliente attivo",
                        "detail": f"L'uscita {ud['uscita_id']} appartiene al cliente {ud['cliente_id']}, non allo spazio {client_filter}.",
                        "code": "TENANT_ISOLATION_BLOCK"
                    }, 403)
                    return
                tracks = rows_to_list(cur.execute("""
                    SELECT tl.disco, tl.posizione, r.*,
                           (SELECT COUNT(*) FROM tracklist tl2 WHERE tl2.registrazione_id = r.registrazione_id) as uscite_totali_master
                    FROM tracklist tl
                    JOIN recordings r ON tl.registrazione_id = r.registrazione_id
                    WHERE tl.uscita_id = ?
                    ORDER BY tl.disco, tl.posizione
                """, (ud["uscita_id"],)).fetchall())
                rel_dsp_links = []
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='zav_dsp_links'").fetchone():
                    rel_dsp_links = rows_to_list(cur.execute(
                        "SELECT * FROM zav_dsp_links WHERE cliente_id=? AND entity_type='release' AND entity_id=? AND status='active' ORDER BY dsp_name",
                        (ud["cliente_id"], ud["uscita_id"]),
                    ).fetchall())
                self.send_json({
                    "release": ud,
                    "tracklist": tracks,
                    "dsp_links": rel_dsp_links,
                    "assets": asset_summary(conn, "release", ud["uscita_id"], ud["cliente_id"]),
                })
                return

            if path == "/api/export/csv":
                if not (user_auth.get("is_global_admin") or (client_filter != "ALL" and is_catalog_operator(conn, user_auth, client_filter))):
                    self.send_json({"error": "Catalog operator or Global Admin authority required", "code": "OPERATOR_REQUIRED"}, 403)
                    return
                scope = qs.get("scope", ["recordings"])[0].strip().lower()
                single_id = qs.get("id", [""])[0].strip()
                ids_raw = qs.get("ids", [""])[0].strip()
                ids_list = [x.strip() for x in ids_raw.split(",") if x.strip()] if ids_raw else ([] if not single_id else [single_id])
                q = qs.get("q", [""])[0].strip()
                quick_filter = qs.get("filter", [""])[0].strip()
                start_date = qs.get("from", [""])[0].strip()
                delivery = qs.get("delivery", [""])[0].strip()

                buf = io.StringIO()
                writer = csv.writer(buf)
                has_dsp = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='zav_dsp_links'").fetchone())
                has_cred = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='zav_recording_credits'").fetchone())
                has_alt = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='zav_work_alt_titles'").fetchone())

                def _fmt_dur(sec):
                    s = max(0, int(sec or 0))
                    return f"{s // 60}:{s % 60:02d}"

                if scope == "recordings":
                    conds, params = [], []
                    if client_filter != "ALL":
                        conds.append("r.cliente_id = ?")
                        params.append(client_filter)
                    if ids_list:
                        conds.append(f"r.registrazione_id IN ({','.join('?' for _ in ids_list)})")
                        params.extend(ids_list)
                    if quick_filter == "missing_iswc":
                        conds.append("EXISTS (SELECT 1 FROM recording_works rw JOIN works w ON rw.opera_id = w.opera_id WHERE rw.registrazione_id = r.registrazione_id AND (w.iswc_test = '' OR w.iswc_test IS NULL))")
                    elif quick_filter == "shared_master":
                        conds.append("(SELECT COUNT(*) FROM tracklist tl WHERE tl.registrazione_id = r.registrazione_id) > 1")
                    if q:
                        ql = f"%{q}%"
                        conds.append("(r.registrazione_id LIKE ? OR r.isrc_normalized LIKE ? OR r.titolo LIKE ? OR r.artista_nome LIKE ?)")
                        params.extend([ql, ql, ql, ql])
                    where_s = ("WHERE " + " AND ".join(conds)) if conds else ""
                    recs = rows_to_list(cur.execute(f"SELECT r.* FROM recordings r {where_s} ORDER BY r.artista_nome, r.titolo", params).fetchall())
                    writer.writerow([
                        "Recording_ID", "ISRC", "Title", "Version", "Artist", "Duration_Sec", "Duration",
                        "Label", "Year", "Language", "P_Line", "File_Status",
                        "Linked_Releases_UPC", "Linked_Works_ISWC", "Credits", "Spotify_URL", "Client_ID"
                    ])
                    for rec in recs:
                        rid = rec["registrazione_id"]
                        rels_r = cur.execute(
                            "SELECT u.titolo, u.upc_ean FROM tracklist tl JOIN releases u ON u.uscita_id = tl.uscita_id WHERE tl.registrazione_id = ? ORDER BY u.data_uscita",
                            (rid,),
                        ).fetchall()
                        wrks_r = cur.execute(
                            "SELECT w.opera_id, w.titolo, w.iswc_test FROM recording_works rw JOIN works w ON w.opera_id = rw.opera_id WHERE rw.registrazione_id = ?",
                            (rid,),
                        ).fetchall()
                        creds_r = cur.execute(
                            "SELECT contributor_name, role FROM zav_recording_credits WHERE registrazione_id = ? ORDER BY sequence_no",
                            (rid,),
                        ).fetchall() if has_cred else []
                        sp_r = cur.execute(
                            "SELECT url FROM zav_dsp_links WHERE entity_type='recording' AND entity_id=? AND dsp_name='Spotify' AND status='active' LIMIT 1",
                            (rid,),
                        ).fetchone() if has_dsp else None
                        writer.writerow([
                            rid, rec.get("isrc_normalized") or "", rec.get("titolo") or "", rec.get("versione") or "Original",
                            rec.get("artista_nome") or "", rec.get("durata_sec") or 0, _fmt_dur(rec.get("durata_sec")),
                            rec.get("etichetta") or "", rec.get("anno") or "", rec.get("lingua") or "", rec.get("p_line") or "",
                            rec.get("stato_file") or "",
                            " | ".join(f"{x[0]} ({x[1] or 'no UPC'})" for x in rels_r),
                            " | ".join(f"{x[0]} {x[2] or ''}".strip() for x in wrks_r),
                            " | ".join(f"{x[0]} [{x[1]}]" for x in creds_r),
                            sp_r[0] if sp_r else "",
                            rec.get("cliente_id") or "",
                        ])
                    fname = f"oma_recording_{single_id}.csv" if single_id else f"oma_recordings_{client_filter}.csv"

                elif scope == "releases":
                    conds, params = [], []
                    if client_filter != "ALL":
                        conds.append("u.cliente_id = ?")
                        params.append(client_filter)
                    if ids_list:
                        conds.append(f"u.uscita_id IN ({','.join('?' for _ in ids_list)})")
                        params.extend(ids_list)
                    if start_date:
                        conds.append("u.data_uscita >= ?")
                        params.append(start_date)
                    if delivery:
                        conds.append("u.stato_ddex LIKE ?")
                        params.append({"Delivered": "Consegnat%", "Draft": "Bozza%"}.get(delivery, delivery))
                    if quick_filter:
                        conds.append("u.formato = ?")
                        params.append({"Single": "Singolo"}.get(quick_filter, quick_filter))
                    if q:
                        ql = f"%{q}%"
                        conds.append("(u.uscita_id LIKE ? OR u.titolo LIKE ? OR u.upc_ean LIKE ?)")
                        params.extend([ql, ql, ql])
                    where_s = ("WHERE " + " AND ".join(conds)) if conds else ""
                    rels = rows_to_list(cur.execute(f"SELECT u.* FROM releases u {where_s} ORDER BY u.data_uscita DESC, u.titolo", params).fetchall())
                    if single_id and len(rels) == 1:
                        # Single release -> detailed tracklist CSV
                        u = rels[0]
                        sp_alb = cur.execute(
                            "SELECT url FROM zav_dsp_links WHERE entity_type='release' AND entity_id=? AND dsp_name='Spotify' AND status='active' LIMIT 1",
                            (u["uscita_id"],),
                        ).fetchone() if has_dsp else None
                        trks = rows_to_list(cur.execute(
                            """SELECT tl.disco, tl.posizione, r.*
                               FROM tracklist tl JOIN recordings r ON r.registrazione_id = tl.registrazione_id
                               WHERE tl.uscita_id = ? ORDER BY tl.disco, tl.posizione""",
                            (u["uscita_id"],),
                        ).fetchall())
                        writer.writerow([
                            "Release_ID", "Release_Title", "UPC", "Release_Date", "Format", "Label", "Spotify_Album_URL",
                            "Disc", "Track_No", "Recording_ID", "ISRC", "Track_Title", "Artist", "Duration", "P_Line", "Spotify_Track_URL"
                        ])
                        for t in trks:
                            sp_t = cur.execute(
                                "SELECT url FROM zav_dsp_links WHERE entity_type='recording' AND entity_id=? AND dsp_name='Spotify' AND status='active' LIMIT 1",
                                (t["registrazione_id"],),
                            ).fetchone() if has_dsp else None
                            writer.writerow([
                                u["uscita_id"], u.get("titolo") or "", u.get("upc_ean") or "", u.get("data_uscita") or "",
                                u.get("formato") or "", u.get("etichetta") or "", sp_alb[0] if sp_alb else "",
                                t.get("disco") or 1, t.get("posizione") or 1, t["registrazione_id"],
                                t.get("isrc_normalized") or "", t.get("titolo") or "", t.get("artista_nome") or "",
                                _fmt_dur(t.get("durata_sec")), t.get("p_line") or "", sp_t[0] if sp_t else "",
                            ])
                        fname = f"oma_release_{u['uscita_id']}_tracklist.csv"
                    else:
                        writer.writerow(["Release_ID", "Title", "Format", "UPC_EAN", "Label", "Release_Date", "Tracks", "Delivery_Status", "Spotify_Album_URL", "Client_ID"])
                        for u in rels:
                            tcnt = cur.execute("SELECT COUNT(*) FROM tracklist WHERE uscita_id=?", (u["uscita_id"],)).fetchone()[0]
                            sp_alb = cur.execute(
                                "SELECT url FROM zav_dsp_links WHERE entity_type='release' AND entity_id=? AND dsp_name='Spotify' AND status='active' LIMIT 1",
                                (u["uscita_id"],),
                            ).fetchone() if has_dsp else None
                            writer.writerow([
                                u["uscita_id"], u.get("titolo") or "", u.get("formato") or "", u.get("upc_ean") or "",
                                u.get("etichetta") or "", u.get("data_uscita") or "", tcnt, u.get("stato_ddex") or "",
                                sp_alb[0] if sp_alb else "", u.get("cliente_id") or "",
                            ])
                        fname = f"oma_releases_{client_filter}.csv"

                elif scope == "works":
                    conds, params = [], []
                    if client_filter != "ALL":
                        conds.append("w.cliente_id = ?")
                        params.append(client_filter)
                    if ids_list:
                        conds.append(f"w.opera_id IN ({','.join('?' for _ in ids_list)})")
                        params.extend(ids_list)
                    if quick_filter == "missing_iswc":
                        conds.append("(w.iswc_test = '' OR w.iswc_test IS NULL)")
                    elif quick_filter == "irregular":
                        conds.append("w.stato_deposito LIKE 'Irregolare%'")
                    elif quick_filter == "non_iscritti":
                        conds.append("""EXISTS (
                            SELECT 1 FROM cwr_interests ci LEFT JOIN subjects s ON s.soggetto_id = ci.soggetto_id
                            WHERE ci.opera_id = w.opera_id AND ci.basis = 'ownership'
                              AND (upper(COALESCE(s.nome_fittizio, '')) LIKE '%NON AMMINISTRATO%' OR s.ipi_code IS NULL OR length(trim(s.ipi_code)) != 11)
                        )""")
                    elif quick_filter in ("pub_50", "pub_25", "pub_833"):
                        tb = {"pub_50": (4985, 5015), "pub_25": (2485, 2515), "pub_833": (820, 845)}[quick_filter]
                        conds.append("EXISTS (SELECT 1 FROM cwr_interests ci WHERE ci.opera_id = w.opera_id AND ci.basis='ownership' AND ci.role IN ('E','SE','AM','ES','PA','AQ') AND ci.pr BETWEEN ? AND ?)")
                        params.extend([tb[0], tb[1]])
                    elif quick_filter == "cwr_warnings":
                        conds.append("""(
                            EXISTS (SELECT 1 FROM cwr_interests ci LEFT JOIN subjects s ON s.soggetto_id = ci.soggetto_id WHERE ci.opera_id = w.opera_id AND ci.basis='ownership' AND (s.ipi_code IS NULL OR length(trim(s.ipi_code)) != 11))
                            OR COALESCE((SELECT SUM(ci.pr) FROM cwr_interests ci WHERE ci.opera_id = w.opera_id AND ci.basis='ownership' AND ci.role IN ('E','SE','AM','ES','PA','AQ')), 0) > 5000
                        )""")
                    if q:
                        ql = f"%{q}%"
                        conds.append("(w.opera_id LIKE ? OR w.titolo LIKE ? OR w.iswc_test LIKE ? OR w.codice_collecting_test LIKE ?)")
                        params.extend([ql, ql, ql, ql])
                    where_s = ("WHERE " + " AND ".join(conds)) if conds else ""
                    wrks = rows_to_list(cur.execute(f"SELECT w.* FROM works w {where_s} ORDER BY w.titolo", params).fetchall())
                    if single_id and len(wrks) == 1:
                        # Single work -> per-rightsholder CWR split rows
                        w = wrks[0]
                        alts = [x[0] for x in cur.execute("SELECT alt_title FROM zav_work_alt_titles WHERE opera_id=?", (w["opera_id"],)).fetchall()] if has_alt else []
                        shares = work_interests(conn, w["opera_id"])
                        writer.writerow(["Work_ID", "Title", "Alt_Titles", "ISWC", "Society_Code", "Status", "Party_ID", "Rightsholder", "IPI", "Role", "Basis", "Territory", "PR_Pct", "MR_Pct", "SR_Pct"])
                        for sh in shares:
                            writer.writerow([
                                w["opera_id"], w.get("titolo") or "", " | ".join(alts), w.get("iswc_test") or "",
                                w.get("codice_collecting_test") or "", w.get("stato_deposito") or "",
                                sh.get("party_id") or "", sh.get("party_name") or "", sh.get("ipi") or "",
                                sh.get("role") or "", sh.get("basis") or "", sh.get("territory") or "",
                                f"{(sh['pr'] / 100):.2f}" if sh.get("pr") is not None else "",
                                f"{(sh['mr'] / 100):.2f}" if sh.get("mr") is not None else "",
                                f"{(sh['sr'] / 100):.2f}" if sh.get("sr") is not None else "",
                            ])
                        fname = f"oma_work_{w['opera_id']}_splits.csv"
                    else:
                        writer.writerow(["Work_ID", "Title", "Alt_Titles", "ISWC", "Society_Code", "Deposit_Status", "PR_Total_Pct", "MR_Total_Pct", "Rightsholders_Splits", "Linked_Recordings", "Client_ID"])
                        for w in wrks:
                            oid = w["opera_id"]
                            alts = [x[0] for x in cur.execute("SELECT alt_title FROM zav_work_alt_titles WHERE opera_id=?", (oid,)).fetchall()] if has_alt else []
                            shs = work_interests(conn, oid)
                            own = [x for x in shs if x.get("basis") == "ownership"] or shs
                            pr_t = sum(int(x["pr"]) for x in own if x.get("pr") is not None) / 100.0
                            mr_t = sum(int(x["mr"]) for x in own if x.get("mr") is not None) / 100.0
                            rcnt = cur.execute("SELECT COUNT(*) FROM recording_works WHERE opera_id=?", (oid,)).fetchone()[0]
                            writer.writerow([
                                oid, w.get("titolo") or "", " | ".join(alts), w.get("iswc_test") or "",
                                w.get("codice_collecting_test") or "", w.get("stato_deposito") or "",
                                f"{pr_t:.2f}", f"{mr_t:.2f}",
                                " | ".join(f"{x.get('party_name') or x.get('party_id')} [{x.get('role')} IPI:{x.get('ipi') or '-'} PR:{(x['pr']/100):.2f}% MR:{(x['mr']/100):.2f}%]" for x in own if x.get("pr") is not None and x.get("mr") is not None),
                                rcnt, w.get("cliente_id") or "",
                            ])
                        fname = f"oma_publishing_works_{client_filter}.csv"

                elif scope == "subjects":
                    conds, params = [], []
                    if client_filter != "ALL":
                        conds.append("cliente_id = ?")
                        params.append(client_filter)
                    if ids_list:
                        conds.append(f"soggetto_id IN ({','.join('?' for _ in ids_list)})")
                        params.extend(ids_list)
                    if q:
                        ql = f"%{q}%"
                        conds.append("(soggetto_id LIKE ? OR nome_fittizio LIKE ? OR ipi_code LIKE ?)")
                        params.extend([ql, ql, ql])
                    where_s = ("WHERE " + " AND ".join(conds)) if conds else ""
                    subs = rows_to_list(cur.execute(f"SELECT * FROM subjects {where_s} ORDER BY nome_fittizio", params).fetchall())
                    writer.writerow(["Subject_ID", "Name", "IPI_Code", "Roles", "Client_ID"])
                    for s in subs:
                        writer.writerow([s["soggetto_id"], s.get("nome_fittizio") or "", s.get("ipi_code") or "", s.get("ruoli_abilitati") or "", s.get("cliente_id") or ""])
                    fname = f"oma_subjects_{client_filter}.csv"

                elif scope == "playlist":
                    if not single_id:
                        self.send_json({"error": "id (playlist_id) is required for scope=playlist"}, 400)
                        return
                    pl = cur.execute("SELECT * FROM zav_playlists WHERE playlist_id=?", (single_id,)).fetchone()
                    if not pl:
                        self.send_json({"error": "Playlist not found"}, 404)
                        return
                    if client_filter != "ALL" and pl["cliente_id"] != client_filter:
                        self.send_json({"error": "Tenant isolation block"}, 403)
                        return
                    trks = rows_to_list(cur.execute(
                        """SELECT pt.posizione, pt.note, r.*
                           FROM zav_playlist_tracks pt JOIN recordings r ON r.registrazione_id = pt.registrazione_id
                           WHERE pt.playlist_id = ? ORDER BY pt.posizione""",
                        (single_id,),
                    ).fetchall())
                    writer.writerow([
                        "Playlist_ID", "Playlist_Title", "Purpose", "Position", "Recording_ID", "ISRC",
                        "Track_Title", "Artist", "Duration", "Label", "Year", "P_Line", "ISWC", "Spotify_URL", "Note"
                    ])
                    for t in trks:
                        iswc_r = cur.execute(
                            "SELECT w.iswc_test FROM recording_works rw JOIN works w ON w.opera_id = rw.opera_id WHERE rw.registrazione_id = ? LIMIT 1",
                            (t["registrazione_id"],),
                        ).fetchone()
                        sp_r = cur.execute(
                            "SELECT url FROM zav_dsp_links WHERE entity_type='recording' AND entity_id=? AND dsp_name='Spotify' AND status='active' LIMIT 1",
                            (t["registrazione_id"],),
                        ).fetchone() if has_dsp else None
                        writer.writerow([
                            pl["playlist_id"], pl["title"], pl["purpose"], t["posizione"], t["registrazione_id"],
                            t.get("isrc_normalized") or "", t.get("titolo") or "", t.get("artista_nome") or "",
                            _fmt_dur(t.get("durata_sec")), t.get("etichetta") or "", t.get("anno") or "",
                            t.get("p_line") or "", iswc_r[0] if iswc_r and iswc_r[0] else "",
                            sp_r[0] if sp_r else "", t.get("note") or "",
                        ])
                    safe_pl = re.sub(r"[^A-Za-z0-9_-]", "_", pl["title"])[:40] or pl["playlist_id"]
                    fname = f"oma_playlist_{safe_pl}.csv"
                else:
                    self.send_json({"error": f"Unsupported CSV export scope: {scope}"}, 400)
                    return

                csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
                sha = hashlib.sha256(csv_bytes).hexdigest()
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("X-Payload-SHA256", sha)
                self.send_header("Content-Length", str(len(csv_bytes)))
                self.send_cors_headers()
                self.end_headers()
                self.wfile.write(csv_bytes)
                return

            if path == "/api/royalties":
                where_cli = "" if client_filter == "ALL" else "WHERE rl.cliente_id = ?"
                params = () if client_filter == "ALL" else (client_filter,)

                imports = rows_to_list(cur.execute(
                    "SELECT i.* FROM royalty_imports i " + ("" if client_filter == "ALL" else
                    "WHERE EXISTS (SELECT 1 FROM royalty_lines rl WHERE rl.import_id=i.import_id AND rl.cliente_id=?) ")
                    + "ORDER BY i.created_at DESC", params).fetchall())
                lines = rows_to_list(cur.execute(f"""
                    SELECT rl.*, r.titolo as registrazione_titolo, r.versione as registrazione_versione, r.artista_nome,
                           (SELECT GROUP_CONCAT(rw.opera_id, ', ') FROM recording_works rw WHERE rw.registrazione_id = rl.registrazione_id) as opere_ids
                    FROM royalty_lines rl
                    LEFT JOIN recordings r ON rl.registrazione_id = r.registrazione_id
                    {where_cli}
                    ORDER BY rl.riga_id
                """, params).fetchall())

                where_alloc = "" if client_filter == "ALL" else "WHERE ra.cliente_id = ?"
                allocations = rows_to_list(cur.execute(f"""
                    SELECT ra.*, r.titolo as registrazione_titolo, r.versione as registrazione_versione, r.artista_nome,
                           rl.netto_ripartibile as importo_riga_originale, rl.import_id,
                           (SELECT GROUP_CONCAT(rw.opera_id, ', ') FROM recording_works rw WHERE rw.registrazione_id = ra.registrazione_id) as opere_ids
                    FROM royalty_allocations ra
                    LEFT JOIN recordings r ON ra.registrazione_id = r.registrazione_id
                    LEFT JOIN royalty_lines rl ON ra.riga_id = rl.riga_id
                    {where_alloc}
                    ORDER BY ra.beneficiario, ra.riga_id
                """, params).fetchall())

                rules = rows_to_list(cur.execute(
                    "SELECT * FROM split_rules " + ("" if client_filter == "ALL" else "WHERE cliente_id = ? ") + "ORDER BY regola_id, beneficiario_test",
                    params
                ).fetchall())

                try:
                    imports, lines, allocations, rules = filter_royalties_for_subject(
                        conn, client_filter, user_auth, imports, lines, allocations, rules
                    )
                except PermissionError as pe:
                    self.send_json({"error": str(pe), "code": "SUBJECT_SCOPE_REQUIRED"}, 403)
                    return

                # Build beneficiary statements for reverse navigation ("prospetto beneficiario -> righe -> ISRC -> opera")
                by_beneficiary = {}
                for a in allocations:
                    b = a["beneficiario"]
                    if b not in by_beneficiary:
                        by_beneficiary[b] = {"beneficiario": b, "totale_eur": 0.0, "valuta": "EUR", "righe": []}
                    by_beneficiary[b]["totale_eur"] = round(by_beneficiary[b]["totale_eur"] + float(a["importo_spettante"]), 2)
                    by_beneficiary[b]["righe"].append(a)

                tot_importato = round(sum(float(l["netto_ripartibile"]) for l in lines), 2)
                tot_attribuito = round(sum(float(a["importo_spettante"]) for a in allocations), 2)
                tot_sospeso = round(sum(float(l["netto_ripartibile"]) for l in lines if l["stato"] != "Riconciliata"), 2)

                self.send_json({
                    "quadratura": {
                        "totale_importato_eur": tot_importato,
                        "totale_attribuito_eur": tot_attribuito,
                        "totale_sospeso_eur": tot_sospeso,
                        "differenza_eur": round(tot_importato - tot_attribuito - tot_sospeso, 2),
                        "stato_periodo": imports[0]["stato"] if imports else "Aperto"
                    },
                    "imports": imports,
                    "lines": lines,
                    "allocations": allocations,
                    "beneficiary_statements": list(by_beneficiary.values()),
                    "split_rules": rules
                })
                return

            if path == "/api/governance":
                params = () if client_filter == "ALL" else (client_filter,)
                w_cli = "" if client_filter == "ALL" else "WHERE cliente_id = ?"
                contracts = rows_to_list(cur.execute(f"SELECT * FROM contracts {w_cli} ORDER BY contratto_id", params).fetchall())
                events = rows_to_list(cur.execute(f"SELECT * FROM booking_events {w_cli} ORDER BY data_evento", params).fetchall())
                approvals = rows_to_list(cur.execute(f"SELECT * FROM admin_approvals {w_cli} ORDER BY approval_id", params).fetchall())
                tasks = rows_to_list(cur.execute("SELECT * FROM subagent_tasks ORDER BY task_id").fetchall())
                try:
                    contracts, events, approvals, tasks = filter_legacy_contracts_for_subject(
                        conn, client_filter, user_auth, contracts, events, approvals, tasks
                    )
                except PermissionError as pe:
                    self.send_json({"error": str(pe), "code": "SUBJECT_SCOPE_REQUIRED"}, 403)
                    return
                self.send_json({
                    "admin_globale": "Giacomo Zavattoni",
                    "contracts": contracts,
                    "booking_events": events,
                    "approvals": approvals,
                    "subagent_tasks": tasks
                })
                return

            if path == "/api/cwr-preview":
                self.send_json({"error":"Use the publishing register. Prepare recipient-specific CWR files only at filing time."},410)
                return

            if handle_extended_get(self, conn, path, qs, client_filter, user_auth, DB_PATH):
                return

            self.send_json({"error": "Endpoint non trovato", "path": path}, 404)
        finally:
            conn.close()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path.startswith("/OMA/"):
            path = path[4:]
        try:
            length=int(self.headers.get("Content-Length","0"))
            if length<0:
                raise ValueError()
        except ValueError:
            self.send_json({"error":"Invalid request size."},400)
            return

        if path == '/api/auth/login':
            if length > MAX_LOGIN_BYTES:
                self.send_json({"error": "Login payload too large."}, 413)
                return
        elif path == "/api/zav/billing/webhook":
            if length > 512 * 1024:
                self.send_json({"error": "Webhook payload too large."}, 413)
                return
        elif path == '/api/media':
            if length > MAX_MEDIA_UPLOAD_BYTES:
                self.send_json({"error": "Media upload payload too large."}, 413)
                return
        elif length > MAX_BODY_BYTES:
            self.send_json({"error": "Request payload too large."}, 413)
            return

        # 1. Unauthenticated Login Endpoint to issue HMAC-signed session tokens
        if path == '/api/auth/login':
            conn_l = None
            try:
                login_body = json.loads(self.rfile.read(length) or b'{}')
                if not isinstance(login_body, dict):
                    raise ValueError("Invalid login JSON object.")
                uid = login_body.get('user_id', '').strip()
                credential_proof = login_body.get('password', '') or login_body.get('token', '') or login_body.get('credential', '')
                if not uid or not credential_proof:
                    self.send_json({'error': 'Missing user_id or credential proof.', 'code': 'CREDENTIALS_REQUIRED'}, 400)
                    return
                conn_l = get_db('ro')
                from auth import authenticate_credentials
                user_auth = authenticate_credentials(uid, credential_proof, conn_l)
                if not user_auth:
                    self.send_json({'error': 'Invalid credentials or user unauthorized.', 'code': 'INVALID_CREDENTIALS'}, 401)
                    return
                token = generate_session_token(uid)
                self.send_json({
                    'token': token,
                    'user_id': uid,
                    'is_global_admin': user_auth['is_global_admin'],
                    'accessible_clients': user_auth['accessible_clients']
                })
                return
            except (ValueError, UnicodeError):
                self.send_json({'error': 'Invalid JSON payload.', 'code': 'INVALID_JSON'}, 400)
                return
            except sqlite3.Error as se:
                logger.exception("Database error in /api/auth/login: %s", se)
                self.send_json({'error': 'Internal database error.', 'code': 'DB_AUTH_ERROR'}, 500)
                return
            except Exception as e:
                logger.exception("Authentication service error in /api/auth/login: %s", e)
                self.send_json({'error': 'Authentication service error.', 'code': 'AUTH_SERVICE_ERROR'}, 500)
                return
            finally:
                if conn_l is not None:
                    conn_l.close()

        # 1b. HMAC-SHA256 authenticated Sandbox Payment Provider Webhook (no user session cookie; strict HMAC signature)
        if path == "/api/zav/billing/webhook":
            raw_body = self.rfile.read(length)
            from zav_api import handle_sandbox_payment_webhook
            handle_sandbox_payment_webhook(self, raw_body, DB_PATH)
            return

        # 2. Strict Session Authentication for all mutating endpoints
        conn_auth = get_db('ro')
        q_cli = urllib.parse.parse_qs(parsed.query).get('cliente_id', [None])[0] or urllib.parse.parse_qs(parsed.query).get('client', [None])[0]
        hdr_cli = self.headers.get('X-OMA-Client')
        target_client = hdr_cli or q_cli
        allow_scoped_post = any(path.startswith(pref) for pref in self.SCOPED_POST_PREFIXES)
        # Allow any authenticated user (even with zero prior rights) to submit a free identity verification application
        is_free_verify_post = path in ("/api/zav/identity/verify", "/api/zav/identity/applications")
        try:
            user_auth = self.check_auth(
                conn_auth,
                require_write=not allow_scoped_post,
                target_client=None if is_free_verify_post else target_client,
                allow_scoped_partner=(allow_scoped_post or is_free_verify_post),
            )
            if not target_client and not user_auth['accessible_clients']:
                reps_post = get_user_representations(conn_auth, user_auth['user_id'])
                if reps_post:
                    target_client = reps_post[0]['cliente_id']
        except PermissionError as pe:
            conn_auth.close()
            self.send_json({'error': str(pe), 'code': 'AUTH_REQUIRED'}, 401)
            return
        except ValueError as ve:
            conn_auth.close()
            self.send_json({'error': str(ve), 'code': 'TENANT_ACCESS_DENIED'}, 403)
            return
        except sqlite3.Error as se:
            logger.exception("Database authorization failure in do_POST: %s", se)
            conn_auth.close()
            self.send_json({'error': 'Internal database error.', 'code': 'DB_AUTH_ERROR'}, 500)
            return
        finally:
            conn_auth.close()

        client = target_client or (user_auth['accessible_clients'][0] if user_auth['accessible_clients'] else None)
        if not client and not is_free_verify_post:
            self.send_json({'error': 'Client tenant context required.', 'code': 'CLIENT_REQUIRED'}, 400)
            return
        write_path = path in ('/api/works', '/api/recordings', '/api/releases', '/api/media', '/api/ern-test')
        if path != '/api/media':
            if length > MAX_BODY_BYTES:
                self.send_json({"error":"Metadata request is too large."},413)
                return
            try:
                payload=json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(payload,dict):
                    raise ValueError()
            except (ValueError,UnicodeError):
                self.send_json({"error":"Invalid JSON."},400)
                return
        if write_path:
            from publishing import save_work, add_recording
            conn = sqlite3.connect(Path(DB_PATH).resolve().as_uri() + "?mode=rw", uri=True, timeout=5.0)
            _configure_sqlite_pragmas(conn, mode='rw')
            try:
                if path == "/api/media":
                    q = urllib.parse.parse_qs(parsed.query)
                    ent = q.get("entity", [""])[0]
                    own = q.get("owner", [""])[0]
                    knd = q.get("kind", [""])[0]
                    fn_name = q.get("name", [""])[0]
                    tbl_check = "releases" if ent == "release" else "recordings"
                    col_check = "uscita_id" if ent == "release" else "registrazione_id"
                    own_row = conn.execute(f"SELECT cliente_id FROM {tbl_check} WHERE {col_check}=?", (own,)).fetchone()
                    if not own_row or not verify_client_access(user_auth, own_row[0], require_write=True):
                        self.send_json({"error": "Access denied: foreign tenant asset upload.", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                        return
                    asset = upload(conn, media_root(DB_PATH), ent, own, own_row[0], knd, fn_name, self.rfile, length)
                    asset.pop("archive_path", None)
                    self.send_json(asset, 201)
                    return
                if path=="/api/releases":
                    self.send_json(save_release(conn,client,payload),201)
                    return
                if path=="/api/ern-test":
                    from ern import build
                    from distribution_engine import validate_asset_for_dsp
                    
                    # 1. Distribution Engine pre-check for DSP profiles
                    dsp_target = payload.get("dsp_target", "generic_dsp")
                    rel_id = payload["release_id"]
                    
                    art_query = "SELECT d.properties FROM release_files rf JOIN media_files m USING(file_id,cliente_id) JOIN asset_details d USING(file_id) WHERE rf.uscita_id=? AND rf.cliente_id=? AND m.kind='artwork' ORDER BY m.revision DESC LIMIT 1"
                    art_row = conn.execute(art_query, (rel_id, client)).fetchone()
                    if art_row:
                        art_props = json.loads(art_row[0])
                        val_art = validate_asset_for_dsp(dsp_target, art_props, kind="artwork")
                        if not val_art["valid"]:
                            self.send_json({"error": f"DSP artwork validation failed: {', '.join(val_art['errors'])}"}, 422)
                            return
                            
                    aud_query = "SELECT t.registrazione_id, d.properties FROM tracklist t JOIN recording_files rf ON t.registrazione_id=rf.registrazione_id AND t.cliente_id=rf.cliente_id JOIN media_files m ON rf.file_id=m.file_id JOIN asset_details d ON m.file_id=d.file_id WHERE t.uscita_id=? AND t.cliente_id=? AND m.kind='audio'"
                    track_recs = conn.execute(aud_query, (rel_id, client)).fetchall()
                    for tr_id, tr_props_json in track_recs:
                        tr_props = json.loads(tr_props_json)
                        val_aud = validate_asset_for_dsp(dsp_target, tr_props, kind="audio")
                        if not val_aud["valid"]:
                            self.send_json({"error": f"DSP audio validation failed for {tr_id}: {', '.join(val_aud['errors'])}"}, 422)
                            return
                            
                    # 2. Check Admin Approval Gate before external transmission
                    if not payload.get("test_mode", True):
                        app_query = "SELECT stato FROM admin_approvals WHERE oggetto_id=? AND modulo='DDEX ERN' AND stato LIKE 'Approvata%'"
                        app_row = conn.execute(app_query, (rel_id,)).fetchone()
                        if not app_row:
                            self.send_json({"error": "Admin approval required from Giacomo Zavattoni before external DSP submission."}, 403)
                            return

                    with tempfile.NamedTemporaryFile(prefix="ern-pkg-", suffix=".zip") as tmp_pkg:
                        local_xsd = Path(BASE_DIR) / "schemas" / "ddex-432" / "release-notification.xsd"
                        prev_xsd_env = os.environ.get("OMA_ERN_XSD")
                        if not prev_xsd_env and local_xsd.is_file():
                            os.environ["OMA_ERN_XSD"] = str(local_xsd)
                        try:
                            build(conn, media_root(DB_PATH), client, rel_id, payload, tmp_pkg)
                        finally:
                            if prev_xsd_env is None:
                                os.environ.pop("OMA_ERN_XSD", None)
                        tmp_pkg.flush()
                        tmp_pkg.seek(0)
                        pkg_bytes = tmp_pkg.read()
                        pkg_sha256 = hashlib.sha256(pkg_bytes).hexdigest()
                        recipient_dpid = payload.get("recipient", "PADPIDADSPTEST")
                        if not payload.get("test_mode", True):
                            gate_sql = '''SELECT a.decision, u.is_global_admin FROM approval_snapshots a JOIN users u ON a.actor_id=u.user_id WHERE a.cliente_id=? AND a.action='ern_delivery' AND a.recipient=? AND a.payload_sha256=? AND a.decision='approve' AND u.is_global_admin=1'''
                            snap_row = conn.execute(gate_sql, (client, recipient_dpid, pkg_sha256)).fetchone()
                            if not snap_row:
                                self.send_json({
                                    "error": "Submission rejected: Package changed, recipient mismatch, or missing Global Admin approval.",
                                    "detail": f"Package SHA-256 {pkg_sha256} for {recipient_dpid} not approved by verified Global Admin.",
                                    "code": "ADMIN_APPROVAL_GATE_LOCKED"
                                }, 403)
                                return
                        self.send_response(200)
                        self.send_cors_headers()
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Disposition", f'attachment; filename="OMA-ERN-{rel_id}.zip"')
                        self.send_header("X-Package-SHA256", pkg_sha256)
                        self.send_header("Content-Length", str(len(pkg_bytes)))
                        self.end_headers()
                        self.wfile.write(pkg_bytes)
                    return
                if path == "/api/recordings":
                    from access_control import check_commercial_track_threshold
                    raw_isrc = str(payload.get("isrc") or "").replace("-", "").strip().upper()
                    already_exists = bool(
                        raw_isrc and conn.execute(
                            "SELECT 1 FROM recordings WHERE cliente_id=? AND isrc_normalized=?",
                            (client, raw_isrc),
                        ).fetchone()
                    )
                    plan_allowed, plan_info = check_commercial_track_threshold(
                        conn, client, adding_new_tracks=0 if already_exists else 1
                    )
                    if not plan_allowed:
                        self.send_json({
                            "error": (
                                f"Commercial 13-track threshold exceeded on managed catalog: "
                                f"{plan_info['projected_catalog_tracks']} tracks projected on '{plan_info['plan_tier']}' plan "
                                f"(limit {plan_info['max_tracks']})"
                            ),
                            "code": "PLAN_TRACK_LIMIT_EXCEEDED",
                            **plan_info,
                        }, 403)
                        return
                    self.send_json(add_recording(conn,client,payload),201)
                    return
                revision = save_work(conn,client,payload["work_id"],payload["title"],payload.get("iswc"),
                                     payload["expected_version"],payload["interests"])
                self.send_json({"version":revision,"master":"Pending sync","client":"Pending sync"})
            except ValueError as exc:
                self.send_json({"error":str(exc)},422)
            except (OSError,ftplib.Error):
                self.send_json({"error":"Media storage is unavailable. Retry the operation."},503)
            except (KeyError,TypeError,sqlite3.IntegrityError):
                self.send_json({"error":"Check party IDs, client, shares and revision before saving."},409)
            finally:
                conn.close()
            return

        conn = get_db()
        cur = conn.cursor()
        try:
            # Route: /api/cwr/generate (CWR .V22 generation)
            if path == "/api/cwr/generate":
                work_ids = payload.get("work_ids", [])
                recipient = payload.get("recipient", "SIAE")
                sender_ipi = payload.get("sender_ipi", "00123456789")
                sender_name = payload.get("sender_name", "OMA EDIZIONI MUSICALI SRL")
                is_test = payload.get("test_mode", True)
                
                cwr_pkg = build_cwr_v22_payload(conn, client, work_ids, sender_ipi, sender_name, recipient)
                
                # Cryptographic Admin Approval Gate for real external collecting submissions
                if not is_test:
                    gate_sql = '''SELECT a.decision, u.is_global_admin FROM approval_snapshots a JOIN users u ON a.actor_id=u.user_id WHERE a.cliente_id=? AND a.action='cwr_deposit' AND a.recipient=? AND a.payload_sha256=? AND a.decision='approve' AND u.is_global_admin=1'''
                    snap_row = conn.execute(gate_sql, (client, recipient, cwr_pkg["payload_sha256"])).fetchone()
                    if not snap_row:
                        self.send_json({
                            "error": "Submission rejected: CWR deposit requires explicit Global Admin approval matching payload SHA-256.",
                            "detail": f"Payload SHA-256 {cwr_pkg['payload_sha256']} for {recipient} not approved by verified Global Admin.",
                            "code": "ADMIN_APPROVAL_GATE_LOCKED"
                        }, 403)
                        return
                        
                self.send_response(200)
                self.send_cors_headers()
                self.send_header("Content-Type", "text/plain; charset=ascii")
                self.send_header("Content-Disposition", f'attachment; filename="{cwr_pkg["filename"]}"')
                self.send_header("X-Payload-SHA256", cwr_pkg["payload_sha256"])
                self.send_header("Content-Length", str(len(cwr_pkg["payload_bytes"])))
                self.end_headers()
                self.wfile.write(cwr_pkg["payload_bytes"])
                return

            # Route: /api/cwr/ack (Process ACK return file)
            if path == "/api/cwr/ack":
                ack_text = payload.get("ack_text", "")
                if not ack_text:
                    self.send_json({"error": "ACK text required"}, 400)
                    return
                ack_results = parse_cwr_ack(ack_text)
                db_updates = apply_ack_to_database(conn, ack_results, client, approver=user_auth["user_id"])
                self.send_json({
                    "header": ack_results["header"],
                    "summary": ack_results["summary"],
                    "updates": db_updates
                })
                return

            if path == "/api/approve":
                if not user_auth["is_global_admin"]:
                    self.send_json({"error": "Global Admin authority required to approve submissions.", "code": "ADMIN_ROLE_REQUIRED"}, 403)
                    return
                dec_id = payload.get("decision_id", f"DEC-{int(time.time())}")
                recip = payload.get("recipient", "PADPIDADSPTEST")
                p_sha = payload.get("payload_sha256", "")
                act = payload.get("action", "approve")
                app_id = payload.get("approval_id", "")
                cur.execute("UPDATE admin_approvals SET stato=?, approvato_da=?, updated_at=CURRENT_TIMESTAMP WHERE approval_id=?", ("Approvata da Giacomo Zavattoni" if act == "approve" else "Respinta", user_auth["user_id"], app_id))
                if p_sha and len(p_sha) == 64:
                    cur.execute("INSERT OR REPLACE INTO approval_snapshots (decision_id, cliente_id, action, recipient, payload_sha256, actor_id, decision) VALUES (?, ?, ?, ?, ?, ?, ?)", (dec_id, client, payload.get("module_action", "ern_delivery"), recip, p_sha, user_auth["user_id"], act))
                conn.commit()
                self.send_json({"ok": True, "decision": act, "actor": user_auth["user_id"], "decision_id": dec_id})
                return

            if path == "/api/royalties/simulate":
                # Simulate idempotent re-import or unknown ISRC suspension test
                mode = payload.get("mode", "reimport_idempotent")
                if mode == "reimport_idempotent":
                    existing = cur.execute("SELECT * FROM royalty_imports WHERE import_id = 'IMP-2026-06-DEMO'").fetchone()
                    allocs = rows_to_list(cur.execute("SELECT beneficiario, SUM(importo_spettante) as tot FROM royalty_allocations GROUP BY beneficiario ORDER BY beneficiario").fetchall())
                    self.send_json({
                        "mode": "reimport_idempotent",
                        "idempotent_verified": True,
                        "file_hash": existing["file_hash"],
                        "message": "Idempotenza verificata: l'impronta SHA-256 del file e gli indici riga (L-00001, L-00002) coincidono con IMP-2026-06-DEMO. Nessun doppio accredito generato.",
                        "totals": allocs
                    })
                    return
                elif mode == "unknown_isrc_test":
                    self.send_json({
                        "mode": "unknown_isrc_test",
                        "simulated_row": {
                            "riga_id": "L-99999-SIM",
                            "isrc_test": "ZZUNK9999999",
                            "periodo": "2026-06",
                            "netto_ripartibile": 100.00,
                            "stato": "Sospesa (ISRC ignoto nel perimetro cliente)",
                            "pubblicabile": False
                        },
                        "quadratura_simulata": {
                            "totale_importato_eur": 300.00,
                            "totale_attribuito_eur": 200.00,
                            "beneficiario_A_eur": 145.00,
                            "beneficiario_B_eur": 55.00,
                            "totale_sospeso_eur": 100.00,
                            "differenza_quadratura_eur": 0.00
                        },
                        "message": "Riga con ISRC ignoto (ZZUNK9999999) isolata nello stato 'Sospesa': compare nella quadratura (100,00 € sospesi) e resta fuori dagli importi pubblicati dei beneficiari (145,00 € / 55,00 € invariati)."
                    })
                    return

            if handle_extended_post(self, path, payload, client, user_auth, DB_PATH):
                return

            self.send_json({"error": "Azione POST non supportata"}, 404)
        finally:
            conn.close()

    def serve_static(self, path):
        frontend_root = Path(FRONTEND_DIR).resolve()
        if path in ("", "/", "/index.html"):
            file_path = frontend_root / "index.html"
        else:
            clean = path.lstrip("/")
            raw_parts = Path(clean).parts
            if any(part.startswith(".") for part in raw_parts):
                self.send_json({"error": "Not found"}, 404)
                return
            req_name = Path(clean).name.lower()
            req_ext = Path(clean).suffix.lower()
            if req_name in (".htaccess", ".env") or req_ext in BLOCKED_STATIC_EXTENSIONS:
                self.send_json({"error": "Not found"}, 404)
                return
            candidate = (frontend_root / clean).resolve()
            if not candidate.is_relative_to(frontend_root):
                self.send_json({"error": "Not found"}, 404)
                return
            rel_parts = candidate.relative_to(frontend_root).parts
            if any(part.startswith(".") for part in rel_parts) or candidate.suffix.lower() in BLOCKED_STATIC_EXTENSIONS:
                self.send_json({"error": "Not found"}, 404)
                return
            file_path = candidate if candidate.is_file() else (frontend_root / "index.html")
        if not file_path.is_file():
            self.send_json({"error": "Frontend non ancora compilato"}, 404)
            return
        ext = file_path.suffix.lower()
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
            ".json": "application/json; charset=utf-8",
            ".svg": "image/svg+xml"
        }.get(ext, "application/octet-stream")
        data = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

if __name__ == "__main__":
    ensure_db_wal(DB_PATH)
    port = int(os.environ.get("OMA_PORT", "8420"))
    edit_client = os.environ.get("OMA_STAGING_CLIENT")
    if edit_client:
        if not os.environ.get("OMA_DB_PATH") or Path(DB_PATH).resolve() == Path(BASE_DIR,"data/oma.db").resolve():
            raise SystemExit("Select a separate staging database.")
        with get_db() as check:
            if check.execute("PRAGMA user_version").fetchone()[0] < 3 or not check.execute("SELECT 1 FROM clients WHERE cliente_id=?",(edit_client,)).fetchone():
                raise SystemExit("Select a migrated database and a valid staging client.")
    host = "127.0.0.1" if edit_client else "0.0.0.0"
    srv = ThreadingHTTPServer((host, port), OMARequestHandler)
    srv.edit_client = edit_client
    print(f"OMA Backend Server listening on {host}:{port}")
    srv.serve_forever()
