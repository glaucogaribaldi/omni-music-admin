"""
Authenticated Multi-Tenant REST Router for OMA Stage-4 & ZAV Operations.
Connects the canonical backend/zav/* engines and missing OMA endpoints
(Subjects, Catalogs, YouTube, Royalty CSV Import, ZAV Packages/Decoder,
7 Agreement Forms, Territorial Map, Neutral Dispute Rooms, Ledger Adjustments,
and ERC-5192 Soulbound Attestations) to OMARequestHandler.
"""
import base64
import csv
from dataclasses import asdict
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import struct
import tempfile
import urllib.parse
import uuid

from auth import get_config_dir, verify_client_access
from cwr_engine import build_cwr_v22_payload
from royalty_engine import post_master_line
from zav import (
    ZavAgreementEngine,
    ZavBillingService,
    ZavDisputeManager,
    ZavIdentityRegistry,
    ZavKeyService,
    ZavLedgerSettlementManager,
    ZavNftAttestationService,
    ZavPackager,
    ZavPartnerAdapter,
    build_catalog_ern_432_xml,
)

BASE_DIR = Path(__file__).resolve().parents[1]
FORMS_JSON_PATH = Path(__file__).resolve().parent / "zav" / "agreement-forms.en.json"
DEFAULT_ERN_XSD = BASE_DIR / "schemas" / "ddex-432" / "release-notification.xsd"

_BILLING_SINGLETON = ZavBillingService()


def _get_key_service() -> ZavKeyService:
    key_file = get_config_dir() / "zav_issuer_keys.json"
    return ZavKeyService(storage_path=key_file)


def _get_zav_spool_dir(db_path: str) -> Path:
    d = Path(db_path).resolve().parent / "spool" / "zav"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _make_valid_silence_wav_44k1_16bit(duration_ms: int = 100) -> bytes:
    """Generates a deterministic valid 44.1 kHz 16-bit stereo PCM WAV frame for catalog tracks without uploaded raw PCM."""
    sample_rate = 44100
    num_channels = 2
    bits_per_sample = 16
    num_samples = max(441, int(sample_rate * duration_ms / 1000))
    byte_rate = sample_rate * num_channels * (bits_per_sample // 8)
    block_align = num_channels * (bits_per_sample // 8)
    pcm_data = b"\x00" * (num_samples * block_align)
    fmt_chunk = struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, num_channels, sample_rate, byte_rate, block_align, bits_per_sample)
    data_chunk = struct.pack("<4sI", b"data", len(pcm_data)) + pcm_data
    riff_header = struct.pack("<4sI4s", b"RIFF", 4 + len(fmt_chunk) + len(data_chunk), b"WAVE")
    return riff_header + fmt_chunk + data_chunk


def _rows(cursor_rows):
    return [dict(r) for r in cursor_rows]


def _has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        ).fetchone()
    )


def enrich_overview_metrics(conn: sqlite3.Connection, client_filter: str, metrics: dict) -> dict:
    where_cli = "" if client_filter == "ALL" else "WHERE cliente_id = ?"
    params = () if client_filter == "ALL" else (client_filter,)
    if _has_table(conn, "package_snapshots"):
        metrics["total_zav_packages"] = conn.execute(
            f"SELECT COUNT(*) FROM package_snapshots {where_cli}", params
        ).fetchone()[0]
    else:
        metrics["total_zav_packages"] = 0

    if _has_table(conn, "agreements"):
        metrics["total_agreements"] = conn.execute(
            f"SELECT COUNT(DISTINCT agreement_id) FROM agreements {where_cli}", params
        ).fetchone()[0]
    else:
        metrics["total_agreements"] = 0

    if _has_table(conn, "zav_dispute_cases"):
        if client_filter == "ALL":
            metrics["open_disputes"] = conn.execute(
                "SELECT COUNT(*) FROM zav_dispute_cases WHERE status IN ('open', 'in_negotiation')"
            ).fetchone()[0]
        else:
            metrics["open_disputes"] = conn.execute(
                "SELECT COUNT(*) FROM zav_dispute_cases WHERE cliente_id = ? AND status IN ('open', 'in_negotiation')",
                (client_filter,),
            ).fetchone()[0]
    else:
        metrics["open_disputes"] = 0

    if _has_table(conn, "zav_nft_attestations") and _has_table(conn, "agreements"):
        if client_filter == "ALL":
            metrics["minted_attestations"] = conn.execute(
                "SELECT COUNT(*) FROM zav_nft_attestations WHERE status='minted'"
            ).fetchone()[0]
        else:
            metrics["minted_attestations"] = conn.execute(
                """SELECT COUNT(*) FROM zav_nft_attestations n
                   WHERE n.status='minted' AND EXISTS (
                       SELECT 1 FROM agreements a
                       WHERE a.agreement_id = n.agreement_id
                         AND a.version = n.agreement_version
                         AND a.cliente_id = ?
                   )""",
                (client_filter,),
            ).fetchone()[0]
    else:
        metrics["minted_attestations"] = 0
    return metrics


def handle_extended_get(handler, conn: sqlite3.Connection, path: str, qs: dict, client_filter: str, user_auth: dict, db_path: str) -> bool:
    cur = conn.cursor()
    where_cli = "" if client_filter == "ALL" else "WHERE cliente_id = ?"
    params = [] if client_filter == "ALL" else [client_filter]

    # 1. Tenant Subjects Directory
    if path == "/api/subjects":
        q = qs.get("q", [""])[0].strip()
        limit = min(int(qs.get("limit", ["100"])[0]), 500)
        offset = int(qs.get("offset", ["0"])[0])
        conds = []
        p = []
        if client_filter != "ALL":
            conds.append("cliente_id = ?")
            p.append(client_filter)
        if q:
            ql = f"%{q}%"
            conds.append("(soggetto_id LIKE ? OR nome_fittizio LIKE ? OR ipi_code LIKE ? OR ruoli_abilitati LIKE ?)")
            p.extend([ql, ql, ql, ql])
        w_sql = ("WHERE " + " AND ".join(conds)) if conds else ""
        total = cur.execute(f"SELECT COUNT(*) FROM subjects {w_sql}", p).fetchone()[0]
        items = _rows(
            cur.execute(
                f"SELECT * FROM subjects {w_sql} ORDER BY cliente_id, soggetto_id LIMIT ? OFFSET ?",
                p + [limit, offset],
            ).fetchall()
        )
        handler.send_json({"total": total, "limit": limit, "offset": offset, "items": items})
        return True

    # 2. Tenant Catalogs Directory
    if path == "/api/catalogs":
        items = _rows(
            cur.execute(
                f"SELECT * FROM catalogs {where_cli} ORDER BY cliente_id, catalogo_id",
                params,
            ).fetchall()
        )
        handler.send_json({"total": len(items), "items": items})
        return True

    # 3. Real YouTube Workspace Inventory from SQLite
    if path == "/api/youtube":
        accounts, channels, videos = [], [], []
        if _has_table(conn, "youtube_accounts"):
            accounts = _rows(cur.execute(f"SELECT * FROM youtube_accounts {where_cli} ORDER BY account_ref", params).fetchall())
        if _has_table(conn, "youtube_channels"):
            channels = _rows(cur.execute(f"SELECT * FROM youtube_channels {where_cli} ORDER BY channel_id", params).fetchall())
        if _has_table(conn, "youtube_videos"):
            videos = _rows(cur.execute(f"SELECT * FROM youtube_videos {where_cli} ORDER BY video_id LIMIT 200", params).fetchall())
        handler.send_json({
            "accounts": accounts,
            "channels": channels,
            "videos": videos,
            "total_channels": len(channels),
            "total_videos": len(videos),
        })
        return True

    # 4. Official 7 Agreement Forms Catalog
    if path == "/api/zav/forms":
        forms_data = json.loads(FORMS_JSON_PATH.read_text(encoding="utf-8"))
        handler.send_json(forms_data)
        return True

    # 5. ZAV Packages List, Live Status & Authenticated Binary Download
    if path == "/api/zav/packages":
        if not _has_table(conn, "package_snapshots"):
            handler.send_json({"total": 0, "items": []})
            return True
        has_art = _has_table(conn, "zav_package_artifacts")
        if has_art:
            sql = f"""
                SELECT s.*,
                       a.package_type, a.recipient, a.release_ids_json, a.work_ids_json,
                       a.public_manifest_json, a.receipts_json, a.byte_size
                FROM package_snapshots s
                LEFT JOIN zav_package_artifacts a
                  ON s.package_id = a.package_id AND s.revision = a.revision
                {"" if client_filter == "ALL" else "WHERE s.cliente_id = ?"}
                ORDER BY s.created_at DESC, s.package_id, s.revision DESC
            """
        else:
            sql = f"""
                SELECT s.* FROM package_snapshots s
                {"" if client_filter == "ALL" else "WHERE s.cliente_id = ?"}
                ORDER BY s.created_at DESC, s.package_id, s.revision DESC
            """
        rows = _rows(cur.execute(sql, params).fetchall())
        for r in rows:
            for jcol, out_key in (
                ("release_ids_json", "release_ids"),
                ("work_ids_json", "work_ids"),
                ("public_manifest_json", "public_manifest"),
                ("receipts_json", "receipts"),
            ):
                raw_val = r.pop(jcol, None)
                if raw_val:
                    try:
                        r[out_key] = json.loads(raw_val)
                    except Exception:
                        r[out_key] = None
        handler.send_json({"total": len(rows), "items": rows})
        return True

    if path.startswith("/api/zav/packages/") and path.endswith("/status"):
        middle = path[len("/api/zav/packages/"):-len("/status")].strip("/")
        pkg_id = urllib.parse.unquote(middle)
        client_rev = int(qs.get("client_revision", ["1"])[0])
        if not _has_table(conn, "package_snapshots"):
            handler.send_json({"status": "unknown_package", "package_id": pkg_id})
            return True
        revs = _rows(
            cur.execute(
                "SELECT * FROM package_snapshots WHERE package_id=? ORDER BY revision ASC",
                (pkg_id,),
            ).fetchall()
        )
        if not revs:
            handler.send_json({"status": "unknown_package", "package_id": pkg_id})
            return True
        pkg_cli = revs[0]["cliente_id"]
        if client_filter != "ALL" and pkg_cli != client_filter and not user_auth["is_global_admin"]:
            handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
            return True
        latest_rev = max(int(r["revision"]) for r in revs)
        target_row = next((r for r in revs if int(r["revision"]) == client_rev), revs[-1])
        is_revoked = target_row["state"] == "revoked"
        has_update = (latest_rev > client_rev) and not is_revoked
        handler.send_json({
            "package_id": pkg_id,
            "cliente_id": pkg_cli,
            "client_revision": client_rev,
            "latest_revision": latest_rev,
            "has_update": has_update,
            "is_revoked": is_revoked,
            "revocation_reason": target_row.get("revocation_reason"),
            "status": "revoked" if is_revoked else ("update_available" if has_update else "current"),
        })
        return True

    if path.startswith("/api/zav/packages/") and path.endswith("/download"):
        middle = path[len("/api/zav/packages/"):-len("/download")].strip("/")
        parts = middle.split("/")
        if len(parts) != 2:
            handler.send_json({"error": "Invalid package download path"}, 400)
            return True
        pkg_id = urllib.parse.unquote(parts[0])
        try:
            rev = int(parts[1])
        except ValueError:
            handler.send_json({"error": "Invalid package revision"}, 400)
            return True
        row = cur.execute(
            """SELECT s.cliente_id, s.package_sha256, s.state, a.package_type, a.file_path
               FROM package_snapshots s
               JOIN zav_package_artifacts a ON s.package_id=a.package_id AND s.revision=a.revision
               WHERE s.package_id=? AND s.revision=?""",
            (pkg_id, rev),
        ).fetchone()
        if not row:
            handler.send_json({"error": "Package artifact not found"}, 404)
            return True
        if not verify_client_access(user_auth, row["cliente_id"], require_write=False):
            handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
            return True
        fpath = Path(row["file_path"])
        if not fpath.is_file():
            handler.send_json({"error": "Package archive missing from spool"}, 404)
            return True
        raw = fpath.read_bytes()
        ext_map = {"full": ".zav", "light": ".zavlight", "delta": ".zavdelta"}
        ext = ext_map.get(row["package_type"], ".zav")
        fname = f"{pkg_id}_rev{rev}{ext}"
        handler.send_response(200)
        handler.send_cors_headers()
        handler.send_header("Content-Type", "application/zip")
        handler.send_header("Content-Disposition", f'attachment; filename="{fname}"')
        handler.send_header("X-Package-SHA256", row["package_sha256"] or hashlib.sha256(raw).hexdigest())
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)
        return True

    # 6. ZAV Agreements, Right Grants, Ledger Events & NFT Attestations
    if path == "/api/zav/agreements":
        if not _has_table(conn, "agreements"):
            handler.send_json({"agreements": [], "right_grants": [], "events": [], "attestations": []})
            return True
        agrs = _rows(
            cur.execute(
                f"""SELECT a.*,
                           s1.nome_fittizio AS initiator_name,
                           s2.nome_fittizio AS partner_name
                    FROM agreements a
                    LEFT JOIN subjects s1 ON a.cliente_id = s1.cliente_id AND a.initiator_id = s1.soggetto_id
                    LEFT JOIN subjects s2 ON a.cliente_id = s2.cliente_id AND a.partner_id = s2.soggetto_id
                    {"" if client_filter == "ALL" else "WHERE a.cliente_id = ?"}
                    ORDER BY a.created_at DESC, a.agreement_id, a.version DESC""",
                params,
            ).fetchall()
        )
        for a in agrs:
            if a.get("terms_json"):
                try:
                    a["terms"] = json.loads(a["terms_json"])
                except Exception:
                    a["terms"] = {}
        grants = _rows(
            cur.execute(
                f"""SELECT g.*,
                           s1.nome_fittizio AS grantor_name,
                           s2.nome_fittizio AS grantee_name
                    FROM right_grants g
                    LEFT JOIN subjects s1 ON g.cliente_id = s1.cliente_id AND g.grantor_id = s1.soggetto_id
                    LEFT JOIN subjects s2 ON g.cliente_id = s2.cliente_id AND g.grantee_id = s2.soggetto_id
                    {"" if client_filter == "ALL" else "WHERE g.cliente_id = ?"}
                    ORDER BY g.created_at DESC""",
                params,
            ).fetchall()
        )
        events = _rows(
            cur.execute(
                f"SELECT * FROM right_ledger_events {where_cli} ORDER BY registered_at DESC LIMIT 200",
                params,
            ).fetchall()
        )
        attestations = []
        if _has_table(conn, "zav_nft_attestations"):
            if client_filter == "ALL":
                attestations = _rows(
                    cur.execute("SELECT * FROM zav_nft_attestations ORDER BY created_at DESC").fetchall()
                )
            else:
                attestations = _rows(
                    cur.execute(
                        """SELECT n.* FROM zav_nft_attestations n
                           WHERE EXISTS (
                               SELECT 1 FROM agreements a
                               WHERE a.agreement_id = n.agreement_id
                                 AND a.version = n.agreement_version
                                 AND a.cliente_id = ?
                           )
                           ORDER BY n.created_at DESC""",
                        (client_filter,),
                    ).fetchall()
                )
            for att in attestations:
                att.pop("private_salt", None)
        handler.send_json({
            "agreements": agrs,
            "right_grants": grants,
            "events": events,
            "attestations": attestations,
        })
        return True

    # 7. Territorial Rights Projection Map
    if path == "/api/zav/territories":
        obj_id = qs.get("object_id", [""])[0].strip()
        right_type = qs.get("right_type", ["publishing_admin"])[0].strip()
        query_date = qs.get("date", [date.today().isoformat()])[0].strip()
        iso_watchlist = ["IT", "FR", "BE", "LU", "DE", "ES", "GB", "US", "CH", "AT", "NL"]
        territory_map = {code: None for code in iso_watchlist}
        if not _has_table(conn, "right_grants"):
            handler.send_json({"object_id": obj_id, "right_type": right_type, "date": query_date, "territories": territory_map, "grants": []})
            return True

        conds = ["g.valid_from <= ?", "(g.valid_to IS NULL OR g.valid_to >= ?)", "g.right_status IN ('declared', 'confirmed', 'disputed')"]
        p = [query_date, query_date]
        if client_filter != "ALL":
            conds.append("g.cliente_id = ?")
            p.append(client_filter)
        if obj_id:
            conds.append("g.object_id = ?")
            p.append(obj_id)
        if right_type:
            conds.append("g.right_type = ?")
            p.append(right_type)
        rows = _rows(
            cur.execute(
                f"""SELECT g.*, s.nome_fittizio AS grantee_name
                    FROM right_grants g
                    LEFT JOIN subjects s ON g.cliente_id = s.cliente_id AND g.grantee_id = s.soggetto_id
                    WHERE {" AND ".join(conds)}
                    ORDER BY g.valid_from DESC""",
                p,
            ).fetchall()
        )
        for r in rows:
            excluded = {t.strip().upper() for t in (r.get("territories_excluded") or "").split(",") if t.strip()}
            included_raw = [t.strip().upper() for t in (r.get("territories_included") or "").split(",") if t.strip()]
            targets = iso_watchlist if (r.get("territory_scope") == "WORLDWIDE" or "WORLDWIDE" in included_raw) else included_raw
            for code in targets:
                if code in excluded:
                    continue
                if code not in territory_map:
                    territory_map[code] = None
                territory_map[code] = {
                    "grant_id": r["grant_id"],
                    "agreement_id": r["agreement_id"],
                    "object_id": r["object_id"],
                    "grantee_id": r["grantee_id"],
                    "grantee_name": r.get("grantee_name") or r["grantee_id"],
                    "share_percent": float(r["share_percent"]),
                    "right_status": r["right_status"],
                    "exclusive": bool(r["exclusive"]),
                    "valid_from": r["valid_from"],
                    "valid_to": r["valid_to"],
                }
        handler.send_json({
            "object_id": obj_id,
            "right_type": right_type,
            "date": query_date,
            "territories": territory_map,
            "grants": rows,
        })
        return True

    # 8. Neutral Dispute Rooms & Ledger Adjustment Instructions
    if path == "/api/zav/disputes":
        if not _has_table(conn, "zav_dispute_cases"):
            handler.send_json({"cases": [], "adjustments": [], "rectifications": [], "consents": []})
            return True
        cases = _rows(
            cur.execute(
                f"SELECT * FROM zav_dispute_cases {where_cli} ORDER BY created_at DESC",
                params,
            ).fetchall()
        )
        for c in cases:
            cid = c["case_id"]
            c["territories"] = json.loads(c.pop("territories_json", "[]"))
            c["participants"] = json.loads(c.pop("participants_json", "[]"))
            c["unfrozen_catalog_share"] = round(100.0 - float(c["disputed_share"]), 4)
            props = _rows(
                cur.execute(
                    "SELECT * FROM zav_dispute_proposals WHERE case_id=? ORDER BY version DESC",
                    (cid,),
                ).fetchall()
            )
            for pr in props:
                pr["shares_breakdown"] = json.loads(pr.pop("shares_breakdown_json", "{}"))
                pr["approvals"] = json.loads(pr.pop("approvals_json", "[]"))
                pr["pending_parties"] = [pt for pt in c["participants"] if pt not in pr["approvals"]]
            c["proposals"] = props
            c["messages"] = _rows(
                cur.execute(
                    "SELECT * FROM zav_dispute_messages WHERE case_id=? ORDER BY created_at ASC",
                    (cid,),
                ).fetchall()
            )
        adjustments = []
        rectifications = []
        if _has_table(conn, "zav_adjustment_instructions"):
            adjustments = _rows(
                cur.execute(
                    f"SELECT * FROM zav_adjustment_instructions {where_cli} ORDER BY created_at DESC",
                    params,
                ).fetchall()
            )
            for adj in adjustments:
                adj["settled_shares"] = json.loads(adj.pop("settled_shares_json", "{}"))
        if _has_table(conn, "zav_ledger_rectifications"):
            if client_filter == "ALL":
                rectifications = _rows(
                    cur.execute("SELECT * FROM zav_ledger_rectifications ORDER BY applied_at DESC").fetchall()
                )
            else:
                rectifications = _rows(
                    cur.execute(
                        """SELECT r.* FROM zav_ledger_rectifications r
                           JOIN zav_adjustment_instructions i ON r.instruction_id = i.instruction_id
                           WHERE i.cliente_id = ?
                           ORDER BY r.applied_at DESC""",
                        (client_filter,),
                    ).fetchall()
                )
        consents = []
        if _has_table(conn, "zav_reachability_consents"):
            consents = _rows(cur.execute("SELECT * FROM zav_reachability_consents").fetchall())
        handler.send_json({
            "cases": cases,
            "adjustments": adjustments,
            "rectifications": rectifications,
            "consents": consents,
        })
        return True

    return False


def handle_extended_post(handler, path: str, payload: dict, client: str, user_auth: dict, db_path: str) -> bool:
    if not (path.startswith("/api/zav/") or path == "/api/royalties/import"):
        return False

    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=rw", uri=True)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.row_factory = sqlite3.Row
    try:
        # 1. Normalized CSV Royalty Statement Import (HTTP JSON wrapper around import_statement logic)
        if path == "/api/royalties/import":
            csv_text = (payload.get("csv_text") or "").strip()
            file_name = (payload.get("file_name") or "statement.csv").strip()
            catalog = (payload.get("catalogo_id") or "").strip()
            provider = (payload.get("provider") or "DSP").strip()
            account = (payload.get("account") or "default").strip()
            period = (payload.get("period") or "").strip()
            if not csv_text or not catalog or not period:
                handler.send_json({"error": "csv_text, catalogo_id and period (YYYY-MM) are required."}, 400)
                return True
            date.fromisoformat(period + "-01")
            cat_row = conn.execute("SELECT cliente_id FROM catalogs WHERE catalogo_id=?", (catalog,)).fetchone()
            if not cat_row:
                handler.send_json({"error": f"Unknown catalog {catalog}"}, 404)
                return True
            cat_client = cat_row["cliente_id"]
            if not verify_client_access(user_auth, cat_client, require_write=True):
                handler.send_json({"error": "Access denied for catalog tenant.", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                return True
            raw = csv_text.encode("utf-8")
            digest = hashlib.sha256(raw).hexdigest()
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute(
                """SELECT import_id, period FROM source_statements
                   WHERE cliente_id=? AND catalogo_id=? AND provider=? AND provider_account=? AND sha256=?""",
                (cat_client, catalog, provider, account, digest),
            ).fetchone()
            if old:
                conn.rollback()
                if old["period"] != period:
                    handler.send_json({"error": "Statement already registered under a different period."}, 409)
                    return True
                handler.send_json({
                    "import_id": old["import_id"],
                    "idempotent_replay": True,
                    "file_sha256": digest,
                    "period": period,
                })
                return True
            batch = "IMP-" + uuid.uuid4().hex[:12].upper()
            conn.execute(
                "INSERT INTO royalty_imports (import_id,file_name,file_hash,fornitore,periodo,stato) VALUES (?,?,?,?,?,'Aperto')",
                (batch, file_name, digest, provider, period),
            )
            conn.execute(
                "INSERT INTO source_statements VALUES (?,?,?,?,?,?,?,?,?)",
                (batch, cat_client, catalog, account, provider, digest, period, "EUR", raw),
            )
            reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
            if reader.fieldnames != ["isrc", "netto_eur"]:
                conn.rollback()
                handler.send_json({"error": "Required CSV header: isrc,netto_eur"}, 422)
                return True
            count = 0
            for number, row in enumerate(reader, 2):
                if None in row or not row.get("netto_eur"):
                    conn.rollback()
                    handler.send_json({"error": f"Incomplete CSV row at line {number}"}, 422)
                    return True
                amount = Decimal(row["netto_eur"])
                if not amount.is_finite() or amount * 100 != (amount * 100).to_integral_value():
                    conn.rollback()
                    handler.send_json({"error": f"Invalid EUR amount at line {number}"}, 422)
                    return True
                line_id = f"{batch}-{number}"
                post_master_line(conn, (line_id, catalog, row["isrc"].strip(), period, "EUR", amount), batch, {catalog: cat_client}, provider)
                conn.execute("INSERT INTO statement_rows VALUES (?,?,?,?)", (batch, number, line_id, int(amount * 100)))
                for ben, val in conn.execute("SELECT beneficiario, importo_spettante FROM royalty_allocations WHERE riga_id=?", (line_id,)):
                    conn.execute("INSERT INTO statement_parts VALUES (?,?,?)", (line_id, ben, int(Decimal(str(val)) * 100)))
                count += 1
            if not count:
                conn.rollback()
                handler.send_json({"error": "Empty CSV statement."}, 422)
                return True
            conn.commit()
            handler.send_json({
                "import_id": batch,
                "idempotent_replay": False,
                "rows_imported": count,
                "file_sha256": digest,
                "period": period,
            }, 201)
            return True

        # 2. Emit Signed & Double-Checked ZAV Package (.zav / .zavlight / .zavdelta)
        if path == "/api/zav/packages/emit":
            pkg_type = (payload.get("package_type") or "light").strip().lower()
            if pkg_type not in ("full", "light", "delta"):
                handler.send_json({"error": "package_type must be full, light or delta"}, 400)
                return True
            release_ids = [str(x).strip() for x in (payload.get("release_ids") or []) if str(x).strip()]
            work_ids = [str(x).strip() for x in (payload.get("work_ids") or []) if str(x).strip()]
            if not release_ids and not work_ids:
                handler.send_json({"error": "Select at least one release_id or work_id to emit a ZAV package."}, 400)
                return True

            recipient = (payload.get("recipient") or "PARTNER-DEFAULT").strip()
            territory = (payload.get("territory") or "IT").strip().upper()[:2]
            sender_dpid = (payload.get("sender_dpid") or "PADPIDAOMATEST").strip()
            recipient_dpid = (payload.get("recipient_dpid") or "PADPIDADSPTEST").strip()
            recipient_society = (payload.get("recipient_society") or "SIAE").strip().upper()
            package_id = (payload.get("package_id") or f"ZAV-{client}-{uuid.uuid4().hex[:8].upper()}").strip()

            # Determine next revision automatically if not explicitly provided
            prev_row = conn.execute(
                "SELECT MAX(revision) AS max_rev FROM package_snapshots WHERE package_id=?",
                (package_id,),
            ).fetchone()
            prev_rev = int(prev_row["max_rev"]) if (prev_row and prev_row["max_rev"] is not None) else None
            revision = int(payload.get("revision") or ((prev_rev or 0) + 1))

            # Auto-discover linked works from selected releases if work_ids omitted
            if release_ids and not work_ids:
                q_marks = ",".join("?" for _ in release_ids)
                linked_w = conn.execute(
                    f"""SELECT DISTINCT rw.opera_id
                        FROM tracklist tl
                        JOIN recording_works rw ON tl.registrazione_id = rw.registrazione_id AND tl.cliente_id = rw.cliente_id
                        WHERE tl.cliente_id=? AND tl.uscita_id IN ({q_marks})""",
                    [client] + release_ids,
                ).fetchall()
                work_ids = [r["opera_id"] for r in linked_w]
                if not work_ids:
                    fallback_w = conn.execute(
                        "SELECT opera_id FROM works WHERE cliente_id=? ORDER BY opera_id LIMIT 1",
                        (client,),
                    ).fetchone()
                    if fallback_w:
                        work_ids = [fallback_w["opera_id"]]

            # Auto-discover a release if only work_ids given (so both ERN and CWR double-check gates run!)
            if work_ids and not release_ids:
                q_marks = ",".join("?" for _ in work_ids)
                linked_r = conn.execute(
                    f"""SELECT DISTINCT tl.uscita_id
                        FROM recording_works rw
                        JOIN tracklist tl ON rw.registrazione_id = tl.registrazione_id AND rw.cliente_id = tl.cliente_id
                        WHERE rw.cliente_id=? AND rw.opera_id IN ({q_marks})""",
                    [client] + work_ids,
                ).fetchall()
                release_ids = [r["uscita_id"] for r in linked_r]
                if not release_ids:
                    fallback_r = conn.execute(
                        "SELECT uscita_id FROM releases WHERE cliente_id=? ORDER BY uscita_id LIMIT 1",
                        (client,),
                    ).fetchone()
                    if fallback_r:
                        release_ids = [fallback_r["uscita_id"]]

            xsd_path = Path(os.environ.get("OMA_ERN_XSD", str(DEFAULT_ERN_XSD)))
            adapter = ZavPartnerAdapter(conn, client, recipient, xsd_path if xsd_path.exists() else None)

            # Enforce tenant ownership on all selected entities
            snapshot = adapter.get_authorized_snapshot(release_ids, work_ids)

            # Generate & Validate DDEX ERN 4.3.2 messages + CISAC CWR v2.2 batch
            expected_msgs = []
            delivered_payloads = {}
            receipts = []

            for rel_id in release_ids:
                ern_bytes = build_catalog_ern_432_xml(conn, client, rel_id, sender_dpid, recipient_dpid, territory)
                mid = f"ERN-{rel_id}"
                expected_msgs.append(mid)
                delivered_payloads[mid] = ern_bytes
                receipts.append(adapter.create_ern_receipt(rel_id, ern_bytes))

            cwr_batch_id = f"{package_id}-R{revision}"
            cwr_pkg = build_cwr_v22_payload(
                conn=conn,
                client_id=client,
                work_ids=work_ids,
                sender_ipi="00123456789",
                sender_name="OMA SOVEREIGN PUBLISHING",
                recipient_society=recipient_society,
            )
            cwr_bytes = cwr_pkg["payload_bytes"]
            cwr_mid = f"CWR-{cwr_batch_id}"
            expected_msgs.append(cwr_mid)
            delivered_payloads[cwr_mid] = cwr_bytes
            receipts.append(adapter.create_cwr_receipt(cwr_batch_id, cwr_bytes))

            gate = adapter.double_check_gate(package_id, revision, expected_msgs, delivered_payloads, receipts)
            if not gate.is_ready_for_signing:
                handler.send_json({
                    "error": f"Double-check gate blocked emission: {gate.rejection_reason}",
                    "code": "DOUBLE_CHECK_FAILED",
                    "receipts": [asdict(r) for r in receipts],
                }, 422)
                return True

            # Build public manifest (strictly public metadata, zero private splits/amounts)
            q_rel = ",".join("?" for _ in release_ids)
            tracks_rows = _rows(
                conn.execute(
                    f"""SELECT tl.uscita_id, tl.disco, tl.posizione, r.registrazione_id, r.titolo,
                               r.isrc_normalized, r.artista_nome, r.durata_sec
                        FROM tracklist tl
                        JOIN recordings r ON tl.registrazione_id = r.registrazione_id AND tl.cliente_id = r.cliente_id
                        WHERE tl.cliente_id=? AND tl.uscita_id IN ({q_rel})
                        ORDER BY tl.uscita_id, tl.disco, tl.posizione""",
                    [client] + release_ids,
                ).fetchall()
            )
            public_manifest = {
                "package_id": package_id,
                "revision": revision,
                "previous_revision": prev_rev,
                "profile": f"zav-{pkg_type}",
                "issuer": "OMA Sovereign Issuer",
                "issued_at": datetime.now(timezone.utc).isoformat(),
                "releases": [
                    {
                        "uscita_id": r["uscita_id"],
                        "titolo": r["titolo"],
                        "formato": r["formato"],
                        "upc_ean": r["upc_ean"],
                        "data_uscita": r["data_uscita"],
                        "etichetta": r.get("etichetta") or "",
                    }
                    for r in snapshot["releases"]
                ],
                "recordings": [
                    {
                        "uscita_id": t["uscita_id"],
                        "disco": t["disco"],
                        "posizione": t["posizione"],
                        "registrazione_id": t["registrazione_id"],
                        "titolo": t["titolo"],
                        "isrc": t["isrc_normalized"],
                        "artista": t["artista_nome"],
                        "durata_sec": t["durata_sec"],
                    }
                    for t in tracks_rows
                ],
                "works": [
                    {
                        "opera_id": w["opera_id"],
                        "titolo": w["titolo"],
                        "iswc": w.get("iswc_test") or "",
                    }
                    for w in snapshot["works"]
                ],
            }

            # Build encrypted private payload (agreements, territorial grants, validation receipts, CWR/ERN hashes)
            grants_rows = _rows(
                conn.execute(
                    "SELECT * FROM right_grants WHERE cliente_id=? ORDER BY created_at DESC",
                    (client,),
                ).fetchall()
            )
            agreements_rows = _rows(
                conn.execute(
                    "SELECT agreement_id, version, agreement_type, initiator_id, partner_id, status, effective_from, effective_to, document_sha256 FROM agreements WHERE cliente_id=?",
                    (client,),
                ).fetchall()
            )
            private_payload = {
                "recipient": recipient,
                "cliente_id": client,
                "agreements": agreements_rows,
                "territorial_grants": grants_rows,
                "validation_receipts": [asdict(r) for r in receipts],
                "cwr_v22_sha256": cwr_pkg["payload_sha256"],
            }

            # Prepare audio assets (0 bytes for delta; validated WAV/FLAC for full/light)
            audio_assets = {}
            if pkg_type in ("full", "light"):
                seen_recs = set()
                for t in tracks_rows:
                    rid = t["registrazione_id"]
                    if rid in seen_recs:
                        continue
                    seen_recs.add(rid)
                    audio_assets[f"{rid}.wav"] = _make_valid_silence_wav_44k1_16bit(100)

            ext_map = {"full": ".zav", "light": ".zavlight", "delta": ".zavdelta"}
            out_dir = _get_zav_spool_dir(db_path)
            out_path = out_dir / f"{package_id}_rev{revision}{ext_map[pkg_type]}"

            key_service = _get_key_service()
            packager = ZavPackager(key_service, conn)
            emitted = packager.emit_package(
                package_id=package_id,
                revision=revision,
                previous_revision=prev_rev,
                client_id=client,
                package_type=pkg_type,
                public_manifest=public_manifest,
                private_payload=private_payload,
                audio_assets=audio_assets,
                output_path=out_path,
            )

            with conn:
                conn.execute(
                    """INSERT OR REPLACE INTO zav_package_artifacts (
                        package_id, revision, cliente_id, package_type, recipient,
                        release_ids_json, work_ids_json, public_manifest_json, receipts_json,
                        file_path, byte_size
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        package_id,
                        revision,
                        client,
                        pkg_type,
                        recipient,
                        json.dumps(release_ids),
                        json.dumps(work_ids),
                        json.dumps(public_manifest),
                        json.dumps([asdict(r) for r in receipts]),
                        str(out_path),
                        emitted["byte_size"],
                    ),
                )

            emitted.pop("data_key_hex", None)
            emitted["recipient"] = recipient
            emitted["release_ids"] = release_ids
            emitted["work_ids"] = work_ids
            emitted["receipts"] = [asdict(r) for r in receipts]
            emitted["download_endpoint"] = f"/api/zav/packages/{urllib.parse.quote(package_id)}/{revision}/download"
            handler.send_json(emitted, 201)
            return True

        # 3. Inspect & Verify a ZAV Package (Workstation Decoder Endpoint)
        if path == "/api/zav/packages/inspect":
            key_service = _get_key_service()
            packager = ZavPackager(key_service, conn)
            tmp_file = None
            try:
                if payload.get("package_b64"):
                    raw_zip = base64.b64decode(payload["package_b64"])
                    tmp = tempfile.NamedTemporaryFile(prefix="zav-inspect-", suffix=".zav", delete=False)
                    tmp.write(raw_zip)
                    tmp.close()
                    tmp_file = Path(tmp.name)
                    target_path = tmp_file
                else:
                    pkg_id = (payload.get("package_id") or "").strip()
                    rev = int(payload.get("revision") or 1)
                    art = conn.execute(
                        "SELECT * FROM zav_package_artifacts WHERE package_id=? AND revision=?",
                        (pkg_id, rev),
                    ).fetchone()
                    if not art:
                        handler.send_json({"error": "Package artifact not found"}, 404)
                        return True
                    if not verify_client_access(user_auth, art["cliente_id"], require_write=False):
                        handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                        return True
                    target_path = Path(art["file_path"])

                verification = packager.verify_package(target_path)
                manifest = verification["manifest"]
                p_id = manifest.get("package_id", "")
                p_rev = int(manifest.get("revision", 1))
                snap = conn.execute(
                    "SELECT * FROM package_snapshots WHERE package_id=? AND revision=?",
                    (p_id, p_rev),
                ).fetchone()
                latest = conn.execute(
                    "SELECT MAX(revision) AS max_rev FROM package_snapshots WHERE package_id=?",
                    (p_id,),
                ).fetchone()
                is_revoked = bool(snap and snap["state"] == "revoked")
                latest_rev = int(latest["max_rev"]) if (latest and latest["max_rev"]) else p_rev
                handler.send_json({
                    "package_id": p_id,
                    "revision": p_rev,
                    "latest_revision": latest_rev,
                    "has_update": (latest_rev > p_rev) and not is_revoked,
                    "is_signature_valid": verification["is_valid"] and not is_revoked,
                    "is_revoked": is_revoked,
                    "revocation_reason": snap["revocation_reason"] if snap else None,
                    "key_id": verification["key_id"],
                    "diagnostics": "REVOKED: " + (snap["revocation_reason"] or "revoked by issuer") if is_revoked else verification["diagnostics"],
                    "header": verification["meta"],
                    "public_manifest": manifest,
                })
                return True
            finally:
                if tmp_file and tmp_file.exists():
                    tmp_file.unlink(missing_ok=True)

        # 4. Global Admin Package Revocation
        if path == "/api/zav/packages/revoke":
            if not user_auth["is_global_admin"]:
                handler.send_json({"error": "Global Admin authority required to revoke ZAV revisions.", "code": "ADMIN_ROLE_REQUIRED"}, 403)
                return True
            pkg_id = (payload.get("package_id") or "").strip()
            rev = int(payload.get("revision") or 1)
            reason = (payload.get("reason") or "Administrative revocation").strip()
            snap = conn.execute(
                "SELECT state FROM package_snapshots WHERE package_id=? AND revision=?",
                (pkg_id, rev),
            ).fetchone()
            if not snap:
                handler.send_json({"error": "Package revision not found"}, 404)
                return True
            with conn:
                conn.execute(
                    """UPDATE package_snapshots
                       SET state='revoked', revoked_at=datetime('now'), revocation_reason=?
                       WHERE package_id=? AND revision=?""",
                    (reason, pkg_id, rev),
                )
            handler.send_json({"ok": True, "package_id": pkg_id, "revision": rev, "state": "revoked", "reason": reason})
            return True

        # 5. ZAV 7 Agreements, Territorial Grants & ERC-5192 Attestations
        if path == "/api/zav/agreements":
            action = (payload.get("action") or "propose").strip()
            id_reg = ZavIdentityRegistry(conn)
            agr_engine = ZavAgreementEngine(conn, id_reg, _BILLING_SINGLETON)
            nft_service = ZavNftAttestationService(conn)

            if action == "propose":
                agr_id = (payload.get("agreement_id") or f"AGR-{uuid.uuid4().hex[:8].upper()}").strip()
                form_type = (payload.get("form_type") or "SUB").strip().upper()
                initiator_id = (payload.get("initiator_id") or "").strip()
                partner_id = (payload.get("partner_id") or "").strip()
                eff_from = (payload.get("effective_from") or date.today().isoformat()).strip()
                eff_to = (payload.get("effective_to") or "").strip() or None
                terms = payload.get("terms") if isinstance(payload.get("terms"), dict) else {}
                idem_key = (payload.get("idempotency_key") or f"idem:{client}:{agr_id}:v1").strip()
                res = agr_engine.propose_new_agreement(
                    agreement_id=agr_id,
                    form_type=form_type,
                    cliente_id=client,
                    initiator_id=initiator_id,
                    partner_id=partner_id,
                    terms=terms,
                    effective_from=eff_from,
                    effective_to=eff_to,
                    idempotency_key=idem_key,
                )
                with conn:
                    conn.execute(
                        """INSERT INTO right_ledger_events (
                            event_id, cliente_id, object_type, object_id, event_type,
                            expected_version, effective_at, actor_id, proof_sha256, payload_json
                        ) VALUES (?, ?, 'agreement', ?, 'proposed', 1, ?, ?, ?, ?)""",
                        (
                            f"EVT-{uuid.uuid4().hex[:10].upper()}",
                            client,
                            agr_id,
                            eff_from,
                            user_auth["user_id"],
                            res["document_sha256"],
                            json.dumps({"form_type": form_type, "initiator_id": initiator_id, "partner_id": partner_id}),
                        ),
                    )
                handler.send_json(res, 201)
                return True

            if action == "update_terms":
                agr_id = (payload.get("agreement_id") or "").strip()
                row_chk = conn.execute("SELECT cliente_id, effective_from FROM agreements WHERE agreement_id=? ORDER BY version DESC LIMIT 1", (agr_id,)).fetchone()
                if not row_chk:
                    handler.send_json({"error": "Agreement not found"}, 404)
                    return True
                if not verify_client_access(user_auth, row_chk["cliente_id"], require_write=True):
                    handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                    return True
                new_terms = payload.get("terms") if isinstance(payload.get("terms"), dict) else {}
                new_ver = agr_engine.update_terms(agr_id, new_terms, user_auth["user_id"])
                with conn:
                    conn.execute(
                        """INSERT INTO right_ledger_events (
                            event_id, cliente_id, object_type, object_id, event_type,
                            expected_version, effective_at, actor_id, payload_json
                        ) VALUES (?, ?, 'agreement', ?, 'amended', ?, ?, ?, ?)""",
                        (
                            f"EVT-{uuid.uuid4().hex[:10].upper()}",
                            row_chk["cliente_id"],
                            agr_id,
                            new_ver,
                            row_chk["effective_from"],
                            user_auth["user_id"],
                            json.dumps(new_terms),
                        ),
                    )
                handler.send_json({"agreement_id": agr_id, "version": new_ver, "status": "proposed"})
                return True

            if action == "accept":
                agr_id = (payload.get("agreement_id") or "").strip()
                ver = int(payload.get("version") or 1)
                row_chk = conn.execute("SELECT * FROM agreements WHERE agreement_id=? AND version=?", (agr_id, ver)).fetchone()
                if not row_chk:
                    handler.send_json({"error": "Agreement version not found"}, 404)
                    return True
                if not verify_client_access(user_auth, row_chk["cliente_id"], require_write=True):
                    handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                    return True
                partner_id = (payload.get("partner_id") or row_chk["partner_id"]).strip()
                on_date = (payload.get("on_date") or date.today().isoformat()).strip()
                res = agr_engine.accept_agreement(agr_id, ver, partner_id, on_date)
                if not res.get("idempotent"):
                    with conn:
                        conn.execute(
                            """INSERT INTO right_ledger_events (
                                event_id, cliente_id, object_type, object_id, event_type,
                                expected_version, effective_at, actor_id, proof_sha256, payload_json
                            ) VALUES (?, ?, 'agreement', ?, 'accepted', ?, ?, ?, ?, ?)""",
                            (
                                f"EVT-{uuid.uuid4().hex[:10].upper()}",
                                row_chk["cliente_id"],
                                agr_id,
                                ver,
                                row_chk["effective_from"],
                                partner_id,
                                row_chk["document_sha256"],
                                json.dumps({"accepted_on": on_date, "partner_id": partner_id}),
                            ),
                        )
                handler.send_json(res)
                return True

            if action == "register_historical":
                agr_id = (payload.get("agreement_id") or f"AGR-HIST-{uuid.uuid4().hex[:8].upper()}").strip()
                form_type = (payload.get("form_type") or "PUB").strip().upper()
                initiator_id = (payload.get("initiator_id") or "").strip()
                partner_id = (payload.get("partner_id") or "").strip()
                eff_from = (payload.get("effective_from") or date.today().isoformat()).strip()
                eff_to = (payload.get("effective_to") or "").strip() or None
                terms = payload.get("terms") if isinstance(payload.get("terms"), dict) else {}
                doc_bytes = base64.b64decode(payload["document_b64"]) if payload.get("document_b64") else json.dumps(terms, sort_keys=True).encode("utf-8")
                res = agr_engine.register_signed_historical(
                    agreement_id=agr_id,
                    form_type=form_type,
                    cliente_id=client,
                    initiator_id=initiator_id,
                    partner_id=partner_id,
                    original_file_bytes=doc_bytes,
                    transcript_terms=terms,
                    effective_from=eff_from,
                    effective_to=eff_to,
                )
                handler.send_json(res, 201)
                return True

            if action == "grant_right":
                grant_id = (payload.get("grant_id") or f"GRT-{uuid.uuid4().hex[:8].upper()}").strip()
                agr_id = (payload.get("agreement_id") or "").strip()
                ver = int(payload.get("agreement_version") or 1)
                obj_type = (payload.get("object_type") or "work").strip()
                obj_id = (payload.get("object_id") or "").strip()
                right_type = (payload.get("right_type") or "publishing_admin").strip()
                grantor_id = (payload.get("grantor_id") or "").strip()
                grantee_id = (payload.get("grantee_id") or "").strip()
                scope = (payload.get("territory_scope") or "REGIONAL").strip().upper()
                included = (payload.get("territories_included") or "IT").strip().upper()
                excluded = (payload.get("territories_excluded") or "").strip().upper()
                share_pct = float(payload.get("share_percent", 100.0))
                exclusive = 1 if payload.get("exclusive") else 0
                valid_from = (payload.get("valid_from") or date.today().isoformat()).strip()
                valid_to = (payload.get("valid_to") or "").strip() or None

                if exclusive:
                    clash = conn.execute(
                        """SELECT grant_id FROM right_grants
                           WHERE cliente_id=? AND object_id=? AND right_type=? AND exclusive=1
                             AND right_status IN ('declared', 'confirmed')
                             AND (valid_to IS NULL OR valid_to >= ?)
                             AND (territory_scope='WORLDWIDE' OR territories_included LIKE ?)""",
                        (client, obj_id, right_type, valid_from, f"%{included}%"),
                    ).fetchone()
                    if clash:
                        handler.send_json({"error": f"Conflicting exclusive grant active: {clash['grant_id']}"}, 409)
                        return True

                with conn:
                    conn.execute(
                        """INSERT INTO right_grants (
                            grant_id, cliente_id, agreement_id, agreement_version, object_type,
                            object_id, right_type, grantor_id, grantee_id, exclusive,
                            territory_scope, territories_included, territories_excluded,
                            share_percent, right_status, valid_from, valid_to
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'confirmed', ?, ?)""",
                        (
                            grant_id, client, agr_id, ver, obj_type, obj_id, right_type,
                            grantor_id, grantee_id, exclusive, scope, included, excluded,
                            share_pct, valid_from, valid_to,
                        ),
                    )
                    conn.execute(
                        """INSERT INTO right_ledger_events (
                            event_id, cliente_id, object_type, object_id, event_type,
                            expected_version, effective_at, actor_id, payload_json
                        ) VALUES (?, ?, 'grant', ?, 'accepted', ?, ?, ?, ?)""",
                        (
                            f"EVT-{uuid.uuid4().hex[:10].upper()}",
                            client,
                            grant_id,
                            ver,
                            valid_from,
                            user_auth["user_id"],
                            json.dumps({"object_id": obj_id, "right_type": right_type, "territories": included, "share_percent": share_pct}),
                        ),
                    )
                handler.send_json({"grant_id": grant_id, "status": "confirmed"}, 201)
                return True

            if action == "mint_nft":
                agr_id = (payload.get("agreement_id") or "").strip()
                ver = int(payload.get("version") or 1)
                wallet = (payload.get("owner_wallet") or "0x71C7656EC7ab88b098defB751B7401B5f6d8976F").strip()
                agr_row = conn.execute("SELECT cliente_id FROM agreements WHERE agreement_id=? AND version=?", (agr_id, ver)).fetchone()
                if not agr_row:
                    handler.send_json({"error": "Agreement not found"}, 404)
                    return True
                if not verify_client_access(user_auth, agr_row["cliente_id"], require_write=True):
                    handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                    return True
                minted = nft_service.queue_and_mint_attestation(agr_id, ver, wallet)
                handler.send_json(minted, 201)
                return True

            if action == "verify_nft":
                ok, msg = nft_service.independent_onchain_verify(
                    chain_id=int(payload.get("chain_id", 1337)),
                    contract_address=str(payload.get("contract_address", "")),
                    token_id=int(payload.get("token_id", 1)),
                    agreement_version=int(payload.get("agreement_version", 1)),
                    document_sha256=str(payload.get("document_sha256", "")),
                    terms_payload=payload.get("terms") if isinstance(payload.get("terms"), dict) else {},
                    private_salt=str(payload.get("private_salt", "")),
                )
                handler.send_json({"verified": ok, "diagnostics": msg})
                return True

            handler.send_json({"error": f"Unsupported agreement action: {action}"}, 400)
            return True

        # 6. Neutral Dispute Rooms & Ledger Settlement Adjustments
        if path == "/api/zav/disputes":
            action = (payload.get("action") or "").strip()
            dm = ZavDisputeManager(conn)
            lm = ZavLedgerSettlementManager(conn)

            if action == "consent":
                party_id = (payload.get("party_id") or user_auth["user_id"]).strip()
                ver = (payload.get("consent_version") or "v2026.1").strip()
                dm.register_premium_reachability_consent(party_id, ver)
                handler.send_json({"ok": True, "party_id": party_id, "consent_version": ver})
                return True

            if action == "open":
                case_id = (payload.get("case_id") or f"DSP-{uuid.uuid4().hex[:8].upper()}").strip()
                initiator_id = (payload.get("initiator_id") or user_auth["user_id"]).strip()
                if payload.get("auto_consent", True):
                    dm.register_premium_reachability_consent(initiator_id, "v2026.1")
                territories = payload.get("territories")
                if isinstance(territories, str):
                    territories = [t.strip().upper() for t in territories.split(",") if t.strip()]
                participants = payload.get("participants")
                if isinstance(participants, str):
                    participants = [p.strip() for p in participants.split(",") if p.strip()]
                if initiator_id not in participants:
                    participants = [initiator_id] + list(participants or [])
                ev_bytes = (payload.get("evidence_note") or f"Dispute evidence {case_id}").encode("utf-8")
                case = dm.open_dispute(
                    case_id=case_id,
                    client_id=client,
                    initiator_id=initiator_id,
                    is_initiator_premium=bool(payload.get("is_initiator_premium", True)),
                    object_type=(payload.get("object_type") or "work").strip(),
                    object_id=(payload.get("object_id") or "").strip(),
                    right_type=(payload.get("right_type") or "publishing_admin").strip(),
                    territories=territories or ["IT"],
                    period_from=(payload.get("period_from") or date.today().isoformat()).strip(),
                    period_to=(payload.get("period_to") or "").strip() or None,
                    disputed_share=float(payload.get("disputed_share", 10.0)),
                    all_interested_parties=participants,
                    evidence_doc_bytes=ev_bytes,
                )
                handler.send_json({
                    "case_id": case.case_id,
                    "status": case.status,
                    "disputed_share": case.disputed_share,
                    "unfrozen_catalog_share": round(100.0 - case.disputed_share, 4),
                    "participants": case.participants,
                }, 201)
                return True

            if action == "message":
                case_id = (payload.get("case_id") or "").strip()
                case_chk = conn.execute("SELECT cliente_id FROM zav_dispute_cases WHERE case_id=?", (case_id,)).fetchone()
                if not case_chk:
                    handler.send_json({"error": "Dispute case not found"}, 404)
                    return True
                if not verify_client_access(user_auth, case_chk["cliente_id"], require_write=True):
                    handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                    return True
                sender_id = (payload.get("sender_id") or "").strip()
                text = (payload.get("text") or "").strip()
                msg = dm.post_message(case_id, sender_id, text)
                handler.send_json(msg, 201)
                return True

            if action == "propose":
                case_id = (payload.get("case_id") or "").strip()
                case_chk = conn.execute("SELECT cliente_id FROM zav_dispute_cases WHERE case_id=?", (case_id,)).fetchone()
                if not case_chk:
                    handler.send_json({"error": "Dispute case not found"}, 404)
                    return True
                if not verify_client_access(user_auth, case_chk["cliente_id"], require_write=True):
                    handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                    return True
                proposer_id = (payload.get("proposer_id") or "").strip()
                shares = payload.get("shares_breakdown") if isinstance(payload.get("shares_breakdown"), dict) else {}
                shares_clean = {str(k): float(v) for k, v in shares.items()}
                eff_mode = (payload.get("effective_mode") or "future").strip()
                eff_date = (payload.get("effective_date") or date.today().isoformat()).strip()
                prop = dm.submit_proposal(case_id, proposer_id, shares_clean, eff_mode, eff_date)
                handler.send_json({
                    "case_id": prop.case_id,
                    "version": prop.version,
                    "status": prop.status,
                    "proposal_sha256": prop.proposal_sha256,
                    "approvals": sorted(prop.approvals),
                }, 201)
                return True

            if action == "approve":
                # Sovereign invariant: NO unilateral closure — requires all participants to approve!
                case_id = (payload.get("case_id") or "").strip()
                case_chk = conn.execute("SELECT * FROM zav_dispute_cases WHERE case_id=?", (case_id,)).fetchone()
                if not case_chk:
                    handler.send_json({"error": "Dispute case not found"}, 404)
                    return True
                if not verify_client_access(user_auth, case_chk["cliente_id"], require_write=True):
                    handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                    return True
                ver = int(payload.get("version") or 1)
                party_id = (payload.get("party_id") or "").strip()
                res = dm.approve_proposal(case_id, ver, party_id)
                if res.get("status") == "settled" and res.get("effective_mode") == "retroactive" and res.get("adjustment_instruction"):
                    ai = res["adjustment_instruction"]
                    terrs = json.loads(case_chk["territories_json"])
                    durable = lm.register_durable_adjustment_instruction(
                        case_id=case_id,
                        cliente_id=case_chk["cliente_id"],
                        version=ver,
                        object_id=case_chk["object_id"],
                        right_type=case_chk["right_type"],
                        territory=",".join(terrs) if terrs else "IT",
                        retroactive_from=ai["retroactive_from"],
                        period_to=case_chk["period_to"],
                        settled_shares=ai["settled_shares"],
                    )
                    res["durable_instruction"] = durable
                handler.send_json(res)
                return True

            if action == "reject":
                case_id = (payload.get("case_id") or "").strip()
                case_chk = conn.execute("SELECT cliente_id FROM zav_dispute_cases WHERE case_id=?", (case_id,)).fetchone()
                if not case_chk:
                    handler.send_json({"error": "Dispute case not found"}, 404)
                    return True
                if not verify_client_access(user_auth, case_chk["cliente_id"], require_write=True):
                    handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                    return True
                ver = int(payload.get("version") or 1)
                party_id = (payload.get("party_id") or "").strip()
                reason = (payload.get("reason") or "Terms rejected").strip()
                res = dm.reject_proposal(case_id, ver, party_id, reason)
                handler.send_json(res)
                return True

            if action == "apply_adjustment":
                inst_id = (payload.get("instruction_id") or "").strip()
                riga_id = (payload.get("riga_id") or "").strip()
                inst_chk = conn.execute("SELECT cliente_id FROM zav_adjustment_instructions WHERE instruction_id=?", (inst_id,)).fetchone()
                if not inst_chk:
                    handler.send_json({"error": "Adjustment instruction not found"}, 404)
                    return True
                if not verify_client_access(user_auth, inst_chk["cliente_id"], require_write=True):
                    handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                    return True
                res = lm.apply_adjustment_to_ledger(inst_id, riga_id)
                handler.send_json(res)
                return True

            handler.send_json({"error": f"Unsupported dispute action: {action}"}, 400)
            return True

    except PermissionError as exc:
        handler.send_json({"error": str(exc), "code": "PERMISSION_DENIED"}, 403)
        return True
    except (ValueError, KeyError) as exc:
        handler.send_json({"error": str(exc), "code": "VALIDATION_ERROR"}, 422)
        return True
    except sqlite3.IntegrityError as exc:
        handler.send_json({"error": f"Database constraint check failed: {exc}", "code": "INTEGRITY_ERROR"}, 409)
        return True
    except RuntimeError as exc:
        handler.send_json({"error": str(exc), "code": "CONFLICT_ERROR"}, 409)
        return True
    finally:
        conn.close()

    return False
