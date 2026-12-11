"""
Authenticated Multi-Tenant REST Router for OMA Stage-4 & ZAV Operations.
Connects the canonical backend/zav/* engines and missing OMA endpoints
(Subjects, Catalogs, YouTube, Royalty CSV Import, ZAV Packages/Decoder,
7 Agreement Forms, Territorial Map, Neutral Dispute Rooms, Ledger Adjustments,
and ERC-5192 Soulbound Attestations) to OMARequestHandler.
"""
import base64
from contextlib import closing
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
import tempfile
from typing import Any, Dict, List, Optional
import re
from master_media import hash_file_chunked, permits_master, read_original, resolve_original_file, stream_file_range
from access_control import (
    check_commercial_track_threshold,
    decide_identity_application,
    enable_identity_rights,
    get_active_subject_ids,
    get_user_representations,
    grant_master_delegation,
    has_scoped_client_access,
    is_catalog_operator,
    is_independent_identity_reviewer,
    resolve_acting_subject,
    review_identity_application,
    revoke_master_delegation,
    revoke_representation_or_verification,
    submit_identity_application,
    verify_and_register_subject,
)
from contracts_accounting import (
    authorize_and_read_private_resource,
    close_accounting_period,
    deposit_agreement_document,
    get_period_reconciliation,
    grant_private_read_exception,
    post_accounting_line,
    post_reversal_line,
    register_economic_split,
    reopen_accounting_period,
    revoke_private_read_exception,
    settle_contested_line,
)
from mandate_dispute_governance import (
    apply_dispute_instruction_to_accounting_line,
    discover_required_dispute_participants,
    validate_grant_against_accepted_mandate,
)
from package_destinations import (
    authorize_artwork,
    bind_tenant_partner_identity,
    configure_partner_identity,
    expand_releases_for_masters,
    find_revoked_artwork_for_manifest,
    grant_partner_import_delegation,
    import_zav_package_roundtrip,
    record_partner_acceptance,
    register_dsp_link,
    register_recording_credit,
    resolve_authorized_cover,
    resolve_destination_identities,
    revoke_artwork_authorization,
    revoke_partner_import_delegation,
)
from zipfile import BadZipFile
from distribution import current
import urllib.parse
import uuid

from auth import get_config_dir, verify_client_access
from cwr_engine import build_cwr_v22_payload
from royalty_engine import post_master_line
from zav import (
    EvmRpcError,
    EvmRpcRevertError,
    MainnetForbiddenError,
    OmaPaymentBillingManager,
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
    independent_rpc_verify_attestation,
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


def _catalog_audio_path(conn, db_path, client, recording):
    """Returns (archive_entry_name, Path, is_temp) using bounded-memory chunked verification."""
    asset = current(conn, "recording", recording, client, "audio")
    if not asset:
        raise ValueError(f"No original master uploaded for {recording}")
    fpath, is_temp = resolve_original_file(db_path, asset)
    with fpath.open("rb") as fh:
        magic = fh.read(4)
    ext = ".flac" if magic == b"fLaC" else ".wav"
    return recording + ext, fpath, is_temp


def _parse_single_byte_range(header_val: str, total_size: int):
    if not header_val:
        return None
    m = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", header_val.strip())
    if not m or not any(m.groups()):
        return ("invalid", total_size)
    lo, hi = m.groups()
    if lo:
        start = int(lo)
        end = min(total_size - 1, int(hi)) if hi else (total_size - 1)
    else:
        suffix = int(hi)
        if suffix <= 0:
            return ("invalid", total_size)
        start = max(0, total_size - suffix)
        end = total_size - 1
    if start >= total_size or start > end:
        return ("invalid", total_size)
    return (start, end)


def _stream_verified_package(
    handler,
    conn,
    row,
    fpath: Path,
    pkg_id: str,
    rev: int,
    extra_headers: Optional[Dict[str, str]] = None,
):
    """Verifies package SHA-256 (chunked) and v2 signature, then streams via HTTP Range (256 KiB chunks)."""
    if not fpath.is_file():
        handler.send_json({"error": "Package archive missing from spool"}, 404)
        return True
    actual_sha = hash_file_chunked(fpath)
    if actual_sha != row["package_sha256"]:
        handler.send_json({"error": "Archive digest mismatch"}, 409)
        return True
    if not ZavPackager(_get_key_service(), conn).verify_package(fpath)["is_valid"]:
        handler.send_json({"error": "Envelope requires reissue"}, 409)
        return True
    size = fpath.stat().st_size
    ext_map = {"full": ".zav", "light": ".zavlight", "delta": ".zavdelta"}
    ext = ext_map.get(row["package_type"], ".zav")
    fname = f"{pkg_id}_rev{rev}{ext}"

    byte_range = handler.headers.get("Range")
    parsed_range = _parse_single_byte_range(byte_range, size) if byte_range else None
    if parsed_range and parsed_range[0] == "invalid":
        handler.send_response(416)
        handler.send_cors_headers()
        handler.send_header("Content-Range", f"bytes */{size}")
        handler.send_header("Content-Length", "0")
        handler.end_headers()
        return True

    if parsed_range:
        start, end = parsed_range
        handler.send_response(206)
        handler.send_cors_headers()
        handler.send_header("Content-Type", "application/zip")
        handler.send_header("Content-Disposition", f'attachment; filename="{fname}"')
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        handler.send_header("Content-Length", str((end - start) + 1))
        handler.send_header("X-Package-SHA256", actual_sha)
        for hk, hv in (extra_headers or {}).items():
            handler.send_header(hk, hv)
        handler.end_headers()
        stream_file_range(fpath, start, end, handler.wfile)
    else:
        handler.send_response(200)
        handler.send_cors_headers()
        handler.send_header("Content-Type", "application/zip")
        handler.send_header("Content-Disposition", f'attachment; filename="{fname}"')
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("Content-Length", str(size))
        handler.send_header("X-Package-SHA256", actual_sha)
        for hk, hv in (extra_headers or {}).items():
            handler.send_header(hk, hv)
        handler.end_headers()
        if size > 0:
            stream_file_range(fpath, 0, size - 1, handler.wfile)
    return True


def serve_public_keys(handler):
    """Serves ONLY public Ed25519 issuer verification keys for desktop players (never private keys)."""
    ks = _get_key_service()
    handler.send_json(ks.export_public_keyring())


def _build_public_package_status(conn: sqlite3.Connection, pkg_id: str, client_rev: int) -> Dict[str, Any]:
    """Compute canonical public revision, base-Full compatibility, and revocation state."""
    if not _has_table(conn, "package_snapshots"):
        return {"status": "unknown_package", "package_id": pkg_id}
    revs = _rows(
        conn.execute(
            """SELECT s.package_id, s.cliente_id, s.revision, s.state, s.package_sha256, s.manifest_sha256,
                      s.revocation_reason, a.package_type, a.byte_size, a.public_manifest_json
               FROM package_snapshots s
               LEFT JOIN zav_package_artifacts a ON s.package_id=a.package_id AND s.revision=a.revision
               WHERE s.package_id=? ORDER BY s.revision ASC""",
            (pkg_id,),
        ).fetchall()
    )
    if not revs:
        return {"status": "unknown_package", "package_id": pkg_id}
    released_revs = [r for r in revs if r["state"] == "released"]
    latest_row = released_revs[-1] if released_revs else revs[-1]
    latest_rev = int(latest_row["revision"])
    target_row = next((r for r in revs if int(r["revision"]) == client_rev), None)
    if not target_row:
        return {"status": "unknown_package", "package_id": pkg_id, "client_revision": client_rev}
    is_revoked = target_row["state"] != "released"
    has_update = (latest_rev > client_rev) and not is_revoked and latest_row["state"] == "released"
    pkg_type = latest_row.get("package_type") or "light"
    target_pkg_type = target_row.get("package_type") or "light"

    def _parse_manifest_json(row_obj):
        raw_mj = row_obj.get("public_manifest_json")
        if not raw_mj:
            return None
        try:
            return json.loads(raw_mj)
        except Exception:
            return None

    target_manifest = _parse_manifest_json(target_row)
    latest_manifest = _parse_manifest_json(latest_row)
    target_art_rev = find_revoked_artwork_for_manifest(conn, target_row["cliente_id"], target_manifest)
    latest_art_rev = find_revoked_artwork_for_manifest(conn, latest_row["cliente_id"], latest_manifest)

    # R7-1: Resolve required base Full for the latest revision (prefer signed required_base_full in manifest,
    # fall back to latest released Full in lineage for legacy deltas).
    released_fulls = [r for r in released_revs if (r.get("package_type") or "") == "full"]
    latest_full_row = released_fulls[-1] if released_fulls else None
    req_full_row = None
    if pkg_type == "delta":
        signed_rbf = (latest_manifest or {}).get("required_base_full")
        if isinstance(signed_rbf, dict) and signed_rbf.get("revision") is not None:
            rbf_rev = int(signed_rbf["revision"])
            req_full_row = next((r for r in revs if int(r["revision"]) == rbf_rev), None)
        if req_full_row is None:
            req_full_row = latest_full_row
    elif pkg_type == "full":
        req_full_row = latest_row
    else:
        req_full_row = latest_full_row

    req_full_art_rev = (
        find_revoked_artwork_for_manifest(conn, req_full_row["cliente_id"], _parse_manifest_json(req_full_row))
        if req_full_row
        else {"has_embedded_revoked_artwork": False}
    )

    # R7-4: Halt BOTH new public AND ordinary authenticated deliveries of any revision embedding revoked artwork!
    dist_halted_artwork = bool(latest_art_rev["has_embedded_revoked_artwork"])
    target_dist_halted_artwork = bool(target_art_rev["has_embedded_revoked_artwork"])
    public_dl = (
        f"/api/zav/public/updates/{urllib.parse.quote(pkg_id)}/{latest_rev}"
        if (pkg_type in ("light", "delta") and not dist_halted_artwork)
        else None
    )
    auth_dl = (
        None
        if dist_halted_artwork
        else f"/api/zav/packages/{urllib.parse.quote(pkg_id)}/{latest_rev}/download"
    )
    target_auth_dl = (
        None
        if (is_revoked or target_dist_halted_artwork)
        else f"/api/zav/packages/{urllib.parse.quote(pkg_id)}/{client_rev}/download"
    )
    req_full_dl = (
        f"/api/zav/packages/{urllib.parse.quote(pkg_id)}/{int(req_full_row['revision'])}/download"
        if (req_full_row and not req_full_art_rev["has_embedded_revoked_artwork"])
        else None
    )
    return {
        "package_id": pkg_id,
        "client_revision": client_rev,
        "package_type": target_pkg_type,
        "latest_revision": latest_rev,
        "latest_package_type": pkg_type,
        "latest_package_sha256": latest_row["package_sha256"],
        "latest_byte_size": latest_row.get("byte_size"),
        "required_base_full_revision": int(req_full_row["revision"]) if req_full_row else None,
        "required_base_full_sha256": req_full_row["package_sha256"] if req_full_row else None,
        "required_base_full_byte_size": req_full_row.get("byte_size") if req_full_row else None,
        "required_base_full_download_url": req_full_dl,
        "required_base_full_artwork_revoked": bool(req_full_art_rev["has_embedded_revoked_artwork"]),
        "public_update_url": public_dl,
        "public_distribution_blocked_reason": "ARTWORK_REVOKED" if dist_halted_artwork else None,
        "ordinary_distribution_blocked_reason": "ARTWORK_REVOKED" if dist_halted_artwork else None,
        "target_distribution_blocked_reason": "ARTWORK_REVOKED" if target_dist_halted_artwork else ("REVOKED" if is_revoked else None),
        "authenticated_download_url": auth_dl,
        "target_authenticated_download_url": target_auth_dl,
        "historical_archive_download_url": f"/api/zav/packages/{urllib.parse.quote(pkg_id)}/{latest_rev}/download?archive_access=1",
        "target_historical_archive_download_url": f"/api/zav/packages/{urllib.parse.quote(pkg_id)}/{client_rev}/download?archive_access=1",
        "has_update": has_update,
        "is_revoked": is_revoked,
        "package_revoked": is_revoked,
        "artwork_revoked": bool(target_art_rev["artwork_revoked"]),
        "latest_artwork_revoked": bool(latest_art_rev["artwork_revoked"]),
        "revoked_artwork_file_ids": target_art_rev["revoked_file_ids"],
        "revoked_artwork_sha256s": target_art_rev["revoked_sha256s"],
        "revoked_artwork_release_ids": target_art_rev["revoked_release_ids"],
        "revocation_reason": target_row.get("revocation_reason"),
        "status": "revoked" if is_revoked else ("update_available" if has_update else "current"),
    }


def serve_public_status(handler, conn: sqlite3.Connection, qs: dict):
    """Public read-only package revision & revocation check for free desktop players."""
    pkg_id = (qs.get("package_id", [""])[0] or "").strip()
    if not pkg_id:
        handler.send_json({"error": "package_id query parameter is required"}, 400)
        return
    try:
        client_rev = int(qs.get("client_revision", ["1"])[0])
    except ValueError:
        handler.send_json({"error": "client_revision must be an integer"}, 400)
        return
    handler.send_json(_build_public_package_status(conn, pkg_id, client_rev))


def serve_public_update(handler, conn: sqlite3.Connection, path: str):
    """Serves light/delta revision updates over chunked HTTP Range for anonymous free players.
    Full packages containing encrypted masters remain strictly behind authenticated download.
    Revisions embedding revoked artwork have new public distribution halted while preserving
    historical signed archives untouched."""
    middle = path[len("/api/zav/public/updates/"):].strip("/")
    parts = middle.split("/")
    if len(parts) != 2:
        handler.send_json({"error": "Invalid public update path"}, 400)
        return
    pkg_id = urllib.parse.unquote(parts[0])
    try:
        rev = int(parts[1])
    except ValueError:
        handler.send_json({"error": "Invalid package revision"}, 400)
        return
    row = conn.execute(
        """SELECT s.cliente_id, s.package_sha256, s.state, a.package_type, a.file_path, a.public_manifest_json
           FROM package_snapshots s
           JOIN zav_package_artifacts a ON s.package_id=a.package_id AND s.revision=a.revision
           WHERE s.package_id=? AND s.revision=?""",
        (pkg_id, rev),
    ).fetchone()
    if not row:
        handler.send_json({"error": "Package artifact not found"}, 404)
        return
    if row["state"] != "released":
        handler.send_json({"error": "Revision withdrawn"}, 410)
        return
    if row["package_type"] == "full":
        handler.send_json(
            {"error": "Full packages require authenticated download", "code": "AUTH_REQUIRED_FOR_FULL"},
            403,
        )
        return
    try:
        pub_man = json.loads(row["public_manifest_json"]) if row["public_manifest_json"] else None
    except Exception:
        pub_man = None
    art_rev = find_revoked_artwork_for_manifest(conn, row["cliente_id"], pub_man)
    if art_rev["has_embedded_revoked_artwork"]:
        handler.send_json(
            {
                "error": (
                    "New public distribution halted: this revision embeds revoked artwork. "
                    "Historical signed archive remains preserved; emit a replacement revision without "
                    "the revoked image or with newly authorized artwork."
                ),
                "code": "ARTWORK_REVOKED_DISTRIBUTION_HALTED",
                "artwork_revoked": True,
                "package_revoked": False,
                "historical_archive_preserved": True,
                "revoked_artwork_file_ids": art_rev["revoked_file_ids"],
                "revoked_artwork_release_ids": art_rev["revoked_release_ids"],
            },
            403,
        )
        return
    _stream_verified_package(handler, conn, row, Path(row["file_path"]), pkg_id, rev)


def verify_public_copy(handler, conn, digest):
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        handler.send_json({"error": "SHA-256 of the received file required"}, 400)
        return
    row = conn.execute("""SELECT s.*, a.file_path FROM package_snapshots s
        JOIN zav_package_artifacts a USING(package_id, revision, cliente_id)
        WHERE s.package_sha256=?""", (digest,)).fetchone()
    if not row:
        handler.send_json({"error": "Unrecognized package"}, 404)
        return
    try:
        path = Path(row["file_path"])
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError("Archive digest mismatch")
        check = ZavPackager(_get_key_service(), conn).verify_package(path)
    except (OSError, KeyError, ValueError, BadZipFile):
        handler.send_json({"error": "Issuer copy unavailable or invalid"}, 409)
        return
    if not check["is_valid"]:
        handler.send_json({"error": "Envelope requires reissue"}, 409)
        return
    manifest = check["manifest"]
    status_info = _build_public_package_status(conn, row["package_id"], int(row["revision"]))
    revoked = row["state"] != "released"
    target_pkg_type = status_info.get("package_type") or (manifest.get("profile") or "light")
    req_full_rev = status_info.get("required_base_full_revision")
    req_full_sha = status_info.get("required_base_full_sha256")
    req_full_art_rev = bool(status_info.get("required_base_full_artwork_revoked"))

    if target_pkg_type == "full":
        if req_full_rev is None or (int(req_full_rev) == int(row["revision"]) and (not req_full_sha or req_full_sha == digest)):
            master_base_compatible = True
            master_base_status = "compatible"
        elif req_full_art_rev:
            master_base_compatible = False
            master_base_status = "base_artwork_revoked"
        else:
            master_base_compatible = False
            master_base_status = "auth_required"
    elif target_pkg_type == "delta":
        signed_rbf = manifest.get("required_base_full")
        if req_full_art_rev:
            master_base_compatible = False
            master_base_status = "base_artwork_revoked"
        elif isinstance(signed_rbf, dict) or req_full_rev is not None:
            master_base_compatible = False
            master_base_status = "auth_required"
        else:
            master_base_compatible = False
            master_base_status = "unconfirmed"
    else:
        master_base_compatible = False
        master_base_status = "light_metadata_only"

    fields = (
        "profile",
        "issuer",
        "issued_at",
        "package_id",
        "revision",
        "releases",
        "recordings",
        "works",
        "credits",
        "authorized_covers",
        "covers",
        "dsp_links",
        "required_base_full",
    )
    resp = dict(status_info)
    # Public copy verification must never expose internal administrative revocation notes
    resp.pop("revocation_reason", None)
    resp.update(
        package_id=row["package_id"],
        revision=int(row["revision"]),
        package_sha256=digest,
        latest_revision=status_info.get("latest_revision", int(row["revision"])),
        has_update=bool(status_info.get("has_update", False)),
        is_revoked=revoked,
        package_revoked=revoked,
        is_signature_valid=not revoked,
        key_id=check["key_id"],
        master_base_compatible=master_base_compatible,
        master_base_status=master_base_status,
        diagnostics="Revision withdrawn" if revoked else check["diagnostics"],
        public_manifest={k: manifest[k] for k in fields if k in manifest},
    )
    handler.send_json(resp)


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

    # Master Catalog analytics (live SQLite aggregation for Overview charts & Reconciliation KPI)
    pub_roles_sql = "('E','SE','AM','ES','PA','AQ')"
    cli_and = "" if client_filter == "ALL" else "AND w.cliente_id = ?"
    cli_p = () if client_filter == "ALL" else (client_filter,)

    total_works = int(metrics.get("total_works") or 0)
    total_recs = int(metrics.get("total_recordings") or 0)

    # 1. Publisher share brackets (preferring primary tenant publisher when multiple exist, else max publisher share per work)
    share_brackets = [
        {"label": "Publisher share = 50.00% (Sole Publisher)", "val": 0, "color": "#16a34a"},
        {"label": "Publisher share = 33.33%", "val": 0, "color": "#10b981"},
        {"label": "Publisher share = 25.00% (50/50 Co-Publishing)", "val": 0, "color": "#1d5ce5"},
        {"label": "Publisher share = 12.50% - 20.84%", "val": 0, "color": "#3b82f6"},
        {"label": "Publisher share = 8.33% (1/6 Co-Publishing)", "val": 0, "color": "#7c3aed"},
        {"label": "Other fractional shares (< 8.33% or > 50%)", "val": 0, "color": "#64748b"},
    ]
    if _has_table(conn, "cwr_interests") and total_works > 0:
        # Detect dominant tenant publisher (most works in cwr_interests with publisher role)
        dom_row = conn.execute(
            f"""SELECT ci.soggetto_id, s.nome_fittizio, COUNT(DISTINCT ci.opera_id) cnt
                FROM cwr_interests ci
                LEFT JOIN subjects s ON s.soggetto_id = ci.soggetto_id
                WHERE ci.basis='ownership' AND ci.role IN {pub_roles_sql}
                  {'' if client_filter == 'ALL' else 'AND ci.cliente_id = ?'}
                GROUP BY ci.soggetto_id
                ORDER BY cnt DESC LIMIT 1""",
            cli_p,
        ).fetchone()
        dom_sid = dom_row[0] if dom_row else None
        dom_name = (dom_row[1] or "Primary Publisher") if dom_row else "Primary Publisher"
        if dom_sid:
            work_shares_rows = conn.execute(
                f"""SELECT ci.opera_id, SUM(ci.pr) pr_bps
                    FROM cwr_interests ci
                    WHERE ci.basis='ownership' AND ci.soggetto_id = ?
                      {'' if client_filter == 'ALL' else 'AND ci.cliente_id = ?'}
                    GROUP BY ci.opera_id""",
                (dom_sid, *cli_p),
            ).fetchall()
            for _, bps in work_shares_rows:
                pct = float(bps or 0) / 100.0
                if abs(pct - 50.0) <= 0.15:
                    share_brackets[0]["val"] += 1
                elif abs(pct - 33.33) <= 0.5:
                    share_brackets[1]["val"] += 1
                elif abs(pct - 25.0) <= 0.15:
                    share_brackets[2]["val"] += 1
                elif 12.4 <= pct <= 21.0:
                    share_brackets[3]["val"] += 1
                elif abs(pct - 8.33) <= 0.15:
                    share_brackets[4]["val"] += 1
                else:
                    share_brackets[5]["val"] += 1
        # Top co-publishers (excluding dominant tenant publisher)
        copub_rows = conn.execute(
            f"""SELECT COALESCE(s.nome_fittizio, ci.soggetto_id) AS name, COUNT(DISTINCT ci.opera_id) AS cnt
                FROM cwr_interests ci
                LEFT JOIN subjects s ON s.soggetto_id = ci.soggetto_id
                WHERE ci.basis='ownership' AND ci.role IN {pub_roles_sql}
                  AND (? IS NULL OR ci.soggetto_id != ?)
                  {'' if client_filter == 'ALL' else 'AND ci.cliente_id = ?'}
                GROUP BY ci.soggetto_id
                ORDER BY cnt DESC LIMIT 6""",
            (dom_sid, dom_sid, *cli_p),
        ).fetchall()
        top_copubs = [{"label": r[0], "val": int(r[1])} for r in copub_rows]
    else:
        dom_name = "Primary Publisher"
        top_copubs = []

    # 2. Master <-> Work matching breakdown
    match_approved = conn.execute(
        f"""SELECT COUNT(DISTINCT r.registrazione_id) FROM recordings r
            JOIN recording_works rw ON rw.registrazione_id = r.registrazione_id AND rw.cliente_id = r.cliente_id
            WHERE COALESCE(rw.stato, '') NOT IN ('REVIEW_PENDING', 'DA REVISIONARE')
              {'' if client_filter == 'ALL' else 'AND r.cliente_id = ?'}""",
        cli_p,
    ).fetchone()[0]
    match_review = conn.execute(
        f"""SELECT COUNT(DISTINCT r.registrazione_id) FROM recordings r
            JOIN recording_works rw ON rw.registrazione_id = r.registrazione_id AND rw.cliente_id = r.cliente_id
            WHERE rw.stato IN ('REVIEW_PENDING', 'DA REVISIONARE')
              {'' if client_filter == 'ALL' else 'AND r.cliente_id = ?'}""",
        cli_p,
    ).fetchone()[0]
    match_unlinked = max(0, total_recs - int(match_approved) - int(match_review))

    # 3. SIAE / CWR health breakdown
    w_regular = conn.execute(
        f"SELECT COUNT(*) FROM works w WHERE COALESCE(w.stato_deposito, '') NOT LIKE 'Irregolare%' {cli_and}", cli_p
    ).fetchone()[0]
    w_irreg = conn.execute(
        f"SELECT COUNT(*) FROM works w WHERE w.stato_deposito LIKE 'Irregolare%' {cli_and}", cli_p
    ).fetchone()[0]
    w_iswc = conn.execute(
        f"SELECT COUNT(*) FROM works w WHERE w.iswc_test IS NOT NULL AND trim(w.iswc_test) != '' {cli_and}", cli_p
    ).fetchone()[0]
    w_non_isc = conn.execute(
        f"""SELECT COUNT(DISTINCT ci.opera_id)
            FROM cwr_interests ci
            LEFT JOIN subjects s ON s.soggetto_id = ci.soggetto_id
            WHERE ci.basis='ownership'
              AND (upper(COALESCE(s.nome_fittizio, '')) LIKE '%NON AMMINISTRATO%'
                   OR s.ipi_code IS NULL OR trim(s.ipi_code) = '' OR length(trim(s.ipi_code)) != 11)
              {'' if client_filter == 'ALL' else 'AND ci.cliente_id = ?'}""",
        cli_p,
    ).fetchone()[0] if _has_table(conn, "cwr_interests") else 0

    # 4. DSP links & Reviews summary
    spotify_tracks = conn.execute(
        f"SELECT COUNT(*) FROM zav_dsp_links WHERE entity_type='recording' AND dsp_name='Spotify' AND status='active' {'' if client_filter == 'ALL' else 'AND cliente_id = ?'}",
        cli_p,
    ).fetchone()[0] if _has_table(conn, "zav_dsp_links") else 0
    spotify_albums = conn.execute(
        f"SELECT COUNT(*) FROM zav_dsp_links WHERE entity_type='release' AND dsp_name='Spotify' AND status='active' {'' if client_filter == 'ALL' else 'AND cliente_id = ?'}",
        cli_p,
    ).fetchone()[0] if _has_table(conn, "zav_dsp_links") else 0

    reviews_summary = {"total": 0, "decided": 0, "pending": 0}
    if _has_table(conn, "zav_catalog_reviews"):
        rv_tot = conn.execute(f"SELECT COUNT(*) FROM zav_catalog_reviews {where_cli}", params).fetchone()[0]
        rv_dec = conn.execute(
            f"SELECT COUNT(*) FROM zav_catalog_reviews {'WHERE' if not where_cli else where_cli + ' AND'} decision IS NOT NULL",
            params,
        ).fetchone()[0]
        reviews_summary = {"total": int(rv_tot), "decided": int(rv_dec), "pending": int(rv_tot) - int(rv_dec)}
    metrics["pending_reviews"] = reviews_summary["pending"]
    metrics["spotify_linked"] = int(spotify_tracks) + int(spotify_albums)
    metrics["catalog_analytics"] = {
        "dominant_publisher": dom_name,
        "total_works": total_works,
        "total_recordings": total_recs,
        "share_distribution": share_brackets,
        "top_copublishers": top_copubs,
        "matching_breakdown": [
            {"label": "Confirmed / high-confidence matches", "val": int(match_approved), "color": "#16a34a"},
            {"label": "Pending review (fuzzy / homonym)", "val": int(match_review), "color": "#d97706"},
            {"label": "Master only / unlinked to work", "val": int(match_unlinked), "color": "#dc2626"},
        ],
        "siae_health": [
            {"label": "Works in Regular status (SIAE)", "val": int(w_regular), "color": "#16a34a"},
            {"label": "Works with assigned ISWC", "val": int(w_iswc), "color": "#1d5ce5"},
            {"label": "Works with unadministered / missing IPI writers", "val": int(w_non_isc), "color": "#d97706"},
            {"label": "Works in Irregular status (SIAE)", "val": int(w_irreg), "color": "#dc2626"},
        ],
        "spotify_tracks": int(spotify_tracks),
        "spotify_albums": int(spotify_albums),
        "reviews_summary": reviews_summary,
    }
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
            """SELECT s.cliente_id, s.package_sha256, s.state, a.package_type, a.file_path, a.public_manifest_json
               FROM package_snapshots s
               JOIN zav_package_artifacts a ON s.package_id=a.package_id AND s.revision=a.revision
               WHERE s.package_id=? AND s.revision=?""",
            (pkg_id, rev),
        ).fetchone()
        if not row:
            handler.send_json({"error": "Package artifact not found"}, 404)
            return True
        if not has_scoped_client_access(conn, user_auth, row["cliente_id"]):
            handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
            return True
        if row["state"] != "released":
            handler.send_json({"error": "Revision withdrawn"}, 410)
            return True
        try:
            pub_man = json.loads(row["public_manifest_json"]) if row["public_manifest_json"] else None
        except Exception:
            pub_man = None
        art_rev = find_revoked_artwork_for_manifest(conn, row["cliente_id"], pub_man)
        extra_hdrs = None
        if art_rev["has_embedded_revoked_artwork"]:
            archive_req = (
                (qs.get("archive_access", ["0"])[0] or "").strip().lower() in ("1", "true", "yes")
                or (handler.headers.get("X-OMA-Archive-Access") or "").strip().lower() in ("1", "true", "yes")
            )
            if not archive_req:
                handler.send_json(
                    {
                        "error": (
                            "Ordinary authenticated delivery halted: this revision embeds revoked artwork. "
                            "Historical signed archive remains preserved; emit a replacement revision without "
                            "the revoked image or request explicit authorized historical archive access."
                        ),
                        "code": "ARTWORK_REVOKED_DISTRIBUTION_HALTED",
                        "artwork_revoked": True,
                        "package_revoked": False,
                        "historical_archive_preserved": True,
                        "archive_access_available": True,
                        "revoked_artwork_file_ids": art_rev["revoked_file_ids"],
                        "revoked_artwork_release_ids": art_rev["revoked_release_ids"],
                    },
                    403,
                )
                return True
            if not (user_auth.get("is_global_admin") or is_catalog_operator(conn, user_auth, row["cliente_id"])):
                handler.send_json(
                    {
                        "error": (
                            "Explicit historical archive access for revisions containing revoked artwork "
                            "requires owner or authorized catalog operator privileges."
                        ),
                        "code": "ARCHIVE_ACCESS_DENIED",
                        "artwork_revoked": True,
                        "package_revoked": False,
                    },
                    403,
                )
                return True
            if _has_table(conn, "zav_private_read_audit"):
                with closing(sqlite3.connect(db_path)) as wconn:
                    with wconn:
                        wconn.execute(
                            """INSERT INTO zav_private_read_audit (
                                audit_id, cliente_id, user_id, soggetto_id, resource_type, resource_id, territory, decision, reason
                            ) VALUES (?, ?, ?, ?, 'package_private', ?, 'WORLDWIDE', 'allow', ?)""",
                            (
                                f"AUD-{uuid.uuid4().hex[:12].upper()}",
                                row["cliente_id"],
                                user_auth["user_id"],
                                None,
                                f"{pkg_id}@r{rev}:historical_archive",
                                "Explicit authorized historical archive access (revoked artwork)",
                            ),
                        )
            extra_hdrs = {
                "X-OMA-Historical-Archive": "true",
                "X-OMA-Artwork-Revoked": "true",
            }
        return _stream_verified_package(handler, conn, row, Path(row["file_path"]), pkg_id, rev, extra_headers=extra_hdrs)

    # 5b. Multiple Verified Representations, Identity Applications & Documented Master Delegations
    if path == "/api/zav/identity/applications":
        if not _has_table(conn, "zav_identity_applications"):
            handler.send_json({"total": 0, "applications": []})
            return True
        status_f = (qs.get("status", [""])[0] or "").strip()
        is_rev = is_independent_identity_reviewer(conn, user_auth, client_filter)
        conds = []
        p_app = []
        if client_filter and client_filter not in ("ALL", "NONE"):
            conds.append("cliente_id = ?")
            p_app.append(client_filter)
        if not is_rev:
            conds.append("applicant_user_id = ?")
            p_app.append(user_auth["user_id"])
        if status_f:
            conds.append("status = ?")
            p_app.append(status_f)
        w_app = ("WHERE " + " AND ".join(conds)) if conds else ""
        rows_app = _rows(cur.execute(f"SELECT * FROM zav_identity_applications {w_app} ORDER BY created_at DESC", p_app).fetchall())
        for a in rows_app:
            try:
                a["sample_works"] = json.loads(a.pop("sample_works_json", "[]"))
            except Exception:
                a["sample_works"] = []
            try:
                a["review_checklist"] = json.loads(a.pop("review_checklist_json", "{}"))
            except Exception:
                a["review_checklist"] = {}
        handler.send_json({"total": len(rows_app), "applications": rows_app})
        return True

    if path == "/api/zav/identity/representations":
        include_inactive = qs.get("include_inactive", ["0"])[0] in ("1", "true", "yes")
        reps = get_user_representations(
            conn,
            user_auth["user_id"],
            client_id=None if client_filter in (None, "ALL", "NONE") else client_filter,
            include_inactive=include_inactive,
        )
        handler.send_json({"user_id": user_auth["user_id"], "total": len(reps), "representations": reps})
        return True

    if path == "/api/zav/delegations":
        if not _has_table(conn, "zav_master_delegations"):
            handler.send_json({"total": 0, "delegations": []})
            return True
        if is_catalog_operator(conn, user_auth, client_filter):
            rows = _rows(
                cur.execute(
                    f"SELECT * FROM zav_master_delegations {where_cli} ORDER BY created_at DESC",
                    params,
                ).fetchall()
            )
        else:
            sids = get_active_subject_ids(conn, user_auth, client_filter)
            if not sids:
                handler.send_json({"error": "Verified representation required", "code": "SUBJECT_SCOPE_REQUIRED"}, 403)
                return True
            q_s = ",".join("?" for _ in sids)
            s_list = sorted(sids)
            rows = _rows(
                cur.execute(
                    f"""SELECT * FROM zav_master_delegations
                        WHERE cliente_id=? AND (grantor_soggetto_id IN ({q_s}) OR grantee_soggetto_id IN ({q_s}))
                        ORDER BY created_at DESC""",
                    [client_filter, *s_list, *s_list],
                ).fetchall()
            )
        handler.send_json({"total": len(rows), "delegations": rows})
        return True

    # 5c. Single Unified Private Online Read Gateway & Scoped Owner Exceptions
    if path == "/api/zav/private/exceptions":
        if not user_auth.get("is_global_admin"):
            handler.send_json({"error": "Global Admin (Owner) privileges required to list private read exceptions", "code": "ADMIN_ROLE_REQUIRED"}, 403)
            return True
        if not _has_table(conn, "zav_private_read_exceptions"):
            handler.send_json({"total": 0, "exceptions": []})
            return True
        rows = _rows(cur.execute(f"SELECT * FROM zav_private_read_exceptions {where_cli} ORDER BY created_at DESC", params).fetchall())
        handler.send_json({"total": len(rows), "exceptions": rows})
        return True

    if path == "/api/zav/private/read":
        res_type = (qs.get("resource_type", [""])[0] or "").strip()
        res_id = (qs.get("resource_id", [""])[0] or "").strip()
        ver_raw = qs.get("version", [None])[0]
        ver = int(ver_raw) if (ver_raw is not None and str(ver_raw).strip() != "") else None
        terr = (qs.get("territory", ["WORLDWIDE"])[0] or "WORLDWIDE").strip().upper()
        periodo = (qs.get("periodo", [""])[0] or "").strip() or None
        domain = (qs.get("domain", [""])[0] or "").strip() or None
        currency = (qs.get("currency", ["EUR"])[0] or "EUR").strip().upper()
        claimed_subj = (handler.headers.get("X-OMA-Subject") or qs.get("subject_id", [""])[0] or "").strip() or None
        try:
            kind, content, meta = authorize_and_read_private_resource(
                conn=conn,
                db_path=db_path,
                key_service=_get_key_service(),
                user_auth=user_auth,
                client_id=client_filter,
                resource_type=res_type,
                resource_id=res_id,
                version=ver,
                territory=terr,
                periodo=periodo,
                domain=domain,
                currency=currency,
                claimed_subject=claimed_subj,
            )
        except PermissionError as exc:
            handler.send_json({"error": str(exc), "code": "PRIVATE_READ_DENIED"}, 403)
            return True
        except FileNotFoundError as exc:
            handler.send_json({"error": str(exc), "code": "PRIVATE_RESOURCE_NOT_FOUND"}, 404)
            return True
        except ValueError as exc:
            handler.send_json({"error": str(exc), "code": "VALIDATION_ERROR"}, 422)
            return True

        if kind == "binary":
            handler.send_response(200)
            handler.send_cors_headers()
            handler.send_header("Content-Type", meta.get("mime_type", "application/octet-stream"))
            handler.send_header("Content-Disposition", f'attachment; filename="{meta.get("filename", "private.bin")}"')
            handler.send_header("X-Payload-SHA256", meta.get("original_sha256", ""))
            handler.send_header("Cache-Control", "private, no-store")
            handler.send_header("Content-Length", str(len(content)))
            handler.end_headers()
            handler.wfile.write(content)
            return True
        handler.send_json(content)
        return True

    if path == "/api/zav/accounting/reconciliation":
        if not is_catalog_operator(conn, user_auth, client_filter):
            handler.send_json({"error": "Operator privileges required for full tenant reconciliation; use /api/zav/private/read?resource_type=statement_extract for subject extract", "code": "OPERATOR_REQUIRED"}, 403)
            return True
        periodo = (qs.get("periodo", [""])[0] or "").strip()
        currency = (qs.get("currency", ["EUR"])[0] or "EUR").strip().upper()
        if not periodo:
            handler.send_json({"error": "periodo (YYYY-MM) is required"}, 400)
            return True
        handler.send_json(get_period_reconciliation(conn, client_filter, periodo, currency))
        return True

    if path == "/api/zav/accounting/audit":
        if not _has_table(conn, "zav_private_read_audit"):
            handler.send_json({"entries": []})
            return True
        if is_catalog_operator(conn, user_auth, client_filter):
            entries = _rows(cur.execute(f"SELECT * FROM zav_private_read_audit {where_cli} ORDER BY created_at DESC LIMIT 200", params).fetchall())
        else:
            entries = _rows(
                cur.execute(
                    "SELECT * FROM zav_private_read_audit WHERE cliente_id=? AND user_id=? ORDER BY created_at DESC LIMIT 200",
                    (client_filter, user_auth["user_id"]),
                ).fetchall()
            )
        handler.send_json({"total": len(entries), "entries": entries})
        return True

    if path == "/api/zav/destinations":
        if not verify_client_access(user_auth, client_filter, require_write=False) and not has_scoped_client_access(conn, user_auth, client_filter):
            handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
            return True
        identities = _rows(cur.execute(f"SELECT * FROM zav_partner_identities {where_cli} ORDER BY role, code", params).fetchall()) if _has_table(conn, "zav_partner_identities") else []
        credits = _rows(cur.execute(f"SELECT * FROM zav_recording_credits {where_cli} ORDER BY registrazione_id, sequence_no", params).fetchall()) if _has_table(conn, "zav_recording_credits") else []
        dsp_links = _rows(cur.execute(f"SELECT * FROM zav_dsp_links {where_cli} ORDER BY entity_type, entity_id, dsp_name", params).fetchall()) if _has_table(conn, "zav_dsp_links") else []
        art_auths = _rows(cur.execute(f"SELECT * FROM zav_artwork_authorizations {where_cli} ORDER BY authorized_at DESC", params).fetchall()) if _has_table(conn, "zav_artwork_authorizations") else []
        deliveries = _rows(cur.execute(f"SELECT * FROM zav_package_deliveries {where_cli} ORDER BY updated_at DESC", params).fetchall()) if _has_table(conn, "zav_package_deliveries") else []
        for d in deliveries:
            try:
                d["reconstructed_summary"] = json.loads(d.pop("reconstructed_summary_json", "{}"))
            except Exception:
                d["reconstructed_summary"] = {}
        tenant_identities = _rows(cur.execute(f"SELECT * FROM zav_tenant_identities {where_cli} ORDER BY created_at DESC", params).fetchall()) if _has_table(conn, "zav_tenant_identities") else []
        import_delegations = _rows(
            cur.execute(
                "SELECT * FROM zav_import_delegations WHERE principal_cliente_id=? OR delegate_cliente_id=? ORDER BY created_at DESC",
                (client_filter, client_filter),
            ).fetchall()
        ) if _has_table(conn, "zav_import_delegations") else []
        handler.send_json({
            "identities": identities,
            "tenant_identities": tenant_identities,
            "import_delegations": import_delegations,
            "credits": credits,
            "dsp_links": dsp_links,
            "artwork_authorizations": art_auths,
            "deliveries": deliveries,
        })
        return True

    if path == "/api/zav/proofs":
        agr_id_f = (qs.get("agreement_id", [""])[0] or "").strip()
        case_id_f = (qs.get("case_id", [""])[0] or "").strip()
        op_view = is_catalog_operator(conn, user_auth, client_filter)
        active_sids = get_active_subject_ids(conn, user_auth, client_filter)
        if not op_view and not active_sids:
            handler.send_json({"error": "Verified representation required", "code": "SUBJECT_SCOPE_REQUIRED"}, 403)
            return True

        sigs = []
        if _has_table(conn, "zav_agreement_signatures"):
            c_s = ["cliente_id = ?"] if client_filter != "ALL" else []
            p_s = [client_filter] if client_filter != "ALL" else []
            if agr_id_f:
                c_s.append("agreement_id = ?")
                p_s.append(agr_id_f)
            w_s = ("WHERE " + " AND ".join(c_s)) if c_s else ""
            sigs = _rows(cur.execute(f"SELECT * FROM zav_agreement_signatures {w_s} ORDER BY agreement_id, version, created_at", p_s).fetchall())
            if not op_view:
                sigs = [s for s in sigs if s["signer_soggetto_id"] in active_sids]

        invoices = []
        if _has_table(conn, "zav_billing_charges"):
            c_b = ["cliente_id = ?"] if client_filter != "ALL" else []
            p_b = [client_filter] if client_filter != "ALL" else []
            if agr_id_f:
                c_b.append("agreement_id = ?")
                p_b.append(agr_id_f)
            w_b = ("WHERE " + " AND ".join(c_b)) if c_b else ""
            invoices = _rows(cur.execute(f"SELECT * FROM zav_billing_charges {w_b} ORDER BY charged_at", p_b).fetchall())
            if not op_view:
                invoices = [inv for inv in invoices if inv["initiator_id"] in active_sids]

        consents = []
        if _has_table(conn, "zav_consent_proofs"):
            if op_view:
                consents = _rows(cur.execute("SELECT * FROM zav_consent_proofs ORDER BY consented_at DESC").fetchall())
            else:
                q_c = ",".join("?" for _ in active_sids)
                consents = _rows(cur.execute(f"SELECT * FROM zav_consent_proofs WHERE party_id IN ({q_c}) ORDER BY consented_at DESC", sorted(active_sids)).fetchall())

        disp_approvals = []
        if _has_table(conn, "zav_dispute_approval_proofs"):
            c_d = []
            p_d = []
            if case_id_f:
                c_d.append("case_id = ?")
                p_d.append(case_id_f)
            w_d = ("WHERE " + " AND ".join(c_d)) if c_d else ""
            disp_approvals = _rows(cur.execute(f"SELECT * FROM zav_dispute_approval_proofs {w_d} ORDER BY case_id, version, approved_at", p_d).fetchall())
            if not op_view:
                disp_approvals = [a for a in disp_approvals if a["party_id"] in active_sids]

        handler.send_json({
            "agreement_signatures": sigs,
            "billing_charges": invoices,
            "consent_proofs": consents,
            "dispute_approval_proofs": disp_approvals,
        })
        return True

    op_view = False
    active_sids = set()
    if path in ("/api/zav/agreements", "/api/zav/disputes", "/api/zav/territories"):
        op_view = is_catalog_operator(conn, user_auth, client_filter)
        active_sids = get_active_subject_ids(conn, user_auth, client_filter)
        if not op_view and not active_sids:
            handler.send_json({"error": "Select a catalog with verified representation"}, 403)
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
                att.setdefault("network_mode", "local_simulation")
                att.setdefault("is_simulated", att["network_mode"] == "local_simulation")
                att["rights_transfer_effect"] = False
                if _has_table(conn, "zav_nft_attestation_jobs"):
                    jrow = cur.execute(
                        """SELECT job_id, network_mode, status AS job_status, block_number, supersedes_job_id
                           FROM zav_nft_attestation_jobs
                           WHERE agreement_id=? AND agreement_version=?
                           ORDER BY updated_at DESC LIMIT 1""",
                        (att["agreement_id"], att["agreement_version"]),
                    ).fetchone()
                    if jrow:
                        att["job_id"] = jrow["job_id"]
                        att["network_mode"] = jrow["network_mode"]
                        att["is_simulated"] = (jrow["network_mode"] == "local_simulation")
                        att["job_status"] = jrow["job_status"]
                        att["block_number"] = jrow["block_number"]
                        att["supersedes_job_id"] = jrow["supersedes_job_id"]
        if not op_view:
            grants = [g for g in grants if g["grantor_id"] in active_sids or g["grantee_id"] in active_sids]
            visible_versions = {(g["agreement_id"], g["agreement_version"]) for g in grants}
            agrs = [a for a in agrs if a["initiator_id"] in active_sids or a["partner_id"] in active_sids
                    or (a["agreement_id"], a["version"]) in visible_versions]
            visible_versions.update((a["agreement_id"], a["version"]) for a in agrs)
            attestations = [a for a in attestations if (a["agreement_id"], a["agreement_version"]) in visible_versions]
            events = [e for e in events if e["object_type"] == "agreement"
                      and (e["object_id"], e["expected_version"]) in visible_versions]
        handler.send_json({
            "agreements": agrs,
            "right_grants": grants,
            "events": events,
            "attestations": attestations,
        })
        return True

    # 6b. Payment Transactions & Sandbox Webhook Audit (P1 Block 7)
    if path == "/api/zav/billing/charges":
        op_view = is_catalog_operator(conn, user_auth, client_filter)
        active_sids = get_active_subject_ids(conn, user_auth, client_filter)
        if not op_view and not active_sids:
            handler.send_json({"error": "Verified representation or catalog operator access required"}, 403)
            return True
        agr_id_f = qs.get("agreement_id", [""])[0].strip() or None
        txs = []
        webhooks = []
        if _has_table(conn, "zav_payment_transactions"):
            conds = []
            p = []
            if client_filter != "ALL":
                conds.append("cliente_id = ?")
                p.append(client_filter)
            if agr_id_f:
                conds.append("agreement_id = ?")
                p.append(agr_id_f)
            w = ("WHERE " + " AND ".join(conds)) if conds else ""
            txs = _rows(cur.execute(f"SELECT * FROM zav_payment_transactions {w} ORDER BY created_at DESC", p).fetchall())
            if not op_view:
                txs = [t for t in txs if t["initiator_id"] in active_sids]
            for t in txs:
                t["is_simulated"] = (t["payment_mode"] == "local_simulation")
            if txs and _has_table(conn, "zav_payment_webhook_events"):
                keys = [t["idempotency_key"] for t in txs]
                q = ",".join("?" for _ in keys)
                webhooks = _rows(cur.execute(
                    f"SELECT * FROM zav_payment_webhook_events WHERE idempotency_key IN ({q}) ORDER BY received_at DESC",
                    keys,
                ).fetchall())
        handler.send_json({
            "transactions": txs,
            "webhook_events": webhooks,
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
        if not op_view:
            rows = [r for r in rows if r["grantor_id"] in active_sids or r["grantee_id"] in active_sids]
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
        if not op_view:
            cases = [c for c in cases if bool(active_sids.intersection(json.loads(c["participants_json"])))]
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
        if _has_table(conn, "zav_reachability_consents") and active_sids:
            q_c = ",".join("?" for _ in active_sids)
            consents = _rows(cur.execute(f"SELECT * FROM zav_reachability_consents WHERE user_id IN ({q_c})", sorted(active_sids)))
        if not op_view:
            case_ids = {c["case_id"] for c in cases}
            adjustments = [a for a in adjustments if a["case_id"] in case_ids]
            instruction_ids = {a["instruction_id"] for a in adjustments}
            rectifications = [r for r in rectifications if r["instruction_id"] in instruction_ids]
        handler.send_json({
            "cases": cases,
            "adjustments": adjustments,
            "rectifications": rectifications,
            "consents": consents,
        })
        return True

    # 8. Master Catalog Reconciliation Reviews (494 Dubbi persisted in SQLite)
    if path == "/api/zav/reviews":
        if not (user_auth.get("is_global_admin") or (client_filter != "ALL" and is_catalog_operator(conn, user_auth, client_filter))):
            handler.send_json({"error": "Catalog operator or Global Admin authority required", "code": "OPERATOR_REQUIRED"}, 403)
            return True
        if not _has_table(conn, "zav_catalog_reviews"):
            handler.send_json({"total": 0, "limit": 50, "offset": 0, "items": [], "summary": {"total": 0, "decided": 0, "pending": 0, "categories": []}})
            return True
        q = qs.get("q", [""])[0].strip()
        cat = qs.get("category", [""])[0].strip()
        status_f = qs.get("status", [""])[0].strip().lower()
        limit = min(int(qs.get("limit", ["50"])[0]), 500)
        offset = max(0, int(qs.get("offset", ["0"])[0]))
        conds = []
        p_list = []
        if client_filter != "ALL":
            conds.append("cliente_id = ?")
            p_list.append(client_filter)
        if cat and cat != "ALL":
            conds.append("category = ?")
            p_list.append(cat)
        if status_f == "pending":
            conds.append("decision IS NULL")
        elif status_f == "decided":
            conds.append("decision IS NOT NULL")
        if q:
            ql = f"%{q}%"
            conds.append("(review_id LIKE ? OR category LIKE ? OR identifier LIKE ? OR artist LIKE ? OR question LIKE ? OR option_1 LIKE ? OR option_2 LIKE ?)")
            p_list.extend([ql] * 7)
        where_r = ("WHERE " + " AND ".join(conds)) if conds else ""
        total = cur.execute(f"SELECT COUNT(*) FROM zav_catalog_reviews {where_r}", p_list).fetchone()[0]
        items = _rows(cur.execute(
            f"SELECT * FROM zav_catalog_reviews {where_r} ORDER BY review_id LIMIT ? OFFSET ?",
            p_list + [limit, offset],
        ))
        sum_where = "" if client_filter == "ALL" else "WHERE cliente_id = ?"
        sum_p = [] if client_filter == "ALL" else [client_filter]
        tot_all = cur.execute(f"SELECT COUNT(*) FROM zav_catalog_reviews {sum_where}", sum_p).fetchone()[0]
        dec_all = cur.execute(
            f"SELECT COUNT(*) FROM zav_catalog_reviews {'WHERE' if not sum_where else sum_where + ' AND'} decision IS NOT NULL",
            sum_p,
        ).fetchone()[0]
        cats = [
            {"category": r[0], "total": int(r[1]), "decided": int(r[2])}
            for r in cur.execute(
                f"SELECT category, COUNT(*), SUM(CASE WHEN decision IS NOT NULL THEN 1 ELSE 0 END) FROM zav_catalog_reviews {sum_where} GROUP BY category ORDER BY category",
                sum_p,
            ).fetchall()
        ]
        handler.send_json({
            "total": int(total),
            "limit": limit,
            "offset": offset,
            "items": items,
            "summary": {"total": int(tot_all), "decided": int(dec_all), "pending": int(tot_all) - int(dec_all), "categories": cats},
        })
        return True

    # 9. Catalog Playlists (list & detail)
    if path == "/api/zav/playlists":
        if not (user_auth.get("is_global_admin") or (client_filter != "ALL" and is_catalog_operator(conn, user_auth, client_filter))):
            handler.send_json({"error": "Catalog operator or Global Admin authority required", "code": "OPERATOR_REQUIRED"}, 403)
            return True
        if not _has_table(conn, "zav_playlists"):
            handler.send_json({"total": 0, "items": []})
            return True
        q = qs.get("q", [""])[0].strip()
        conds = []
        p_list = []
        if client_filter != "ALL":
            conds.append("p.cliente_id = ?")
            p_list.append(client_filter)
        if q:
            ql = f"%{q}%"
            conds.append("(p.playlist_id LIKE ? OR p.title LIKE ? OR p.description LIKE ? OR p.purpose LIKE ?)")
            p_list.extend([ql] * 4)
        where_p = ("WHERE " + " AND ".join(conds)) if conds else ""
        rows = _rows(cur.execute(
            f"""SELECT p.*,
                       (SELECT COUNT(*) FROM zav_playlist_tracks pt WHERE pt.playlist_id = p.playlist_id) AS track_count,
                       (SELECT COALESCE(SUM(r.durata_sec), 0)
                        FROM zav_playlist_tracks pt
                        JOIN recordings r ON r.registrazione_id = pt.registrazione_id
                        WHERE pt.playlist_id = p.playlist_id) AS total_duration_sec
                FROM zav_playlists p
                {where_p}
                ORDER BY p.updated_at DESC, p.created_at DESC""",
            p_list,
        ))
        for pl in rows:
            first_trk = cur.execute(
                """SELECT pt.registrazione_id FROM zav_playlist_tracks pt
                   WHERE pt.playlist_id = ? ORDER BY pt.posizione LIMIT 1""",
                (pl["playlist_id"],),
            ).fetchone()
            if first_trk and _has_table(conn, "recording_files") and _has_table(conn, "media_files"):
                art = cur.execute(
                    """SELECT mf.file_id FROM recording_files rf
                       JOIN media_files mf ON mf.file_id = rf.file_id
                       WHERE rf.registrazione_id = ? AND mf.kind = 'artwork' AND rf.is_current = 1
                       LIMIT 1""",
                    (first_trk[0],),
                ).fetchone()
                pl["artwork_id"] = art[0] if art else None
            else:
                pl["artwork_id"] = None
        handler.send_json({"total": len(rows), "items": rows})
        return True

    if path.startswith("/api/zav/playlists/"):
        pl_id = urllib.parse.unquote(path.split("/api/zav/playlists/")[1]).strip()
        if not _has_table(conn, "zav_playlists"):
            handler.send_json({"error": "Playlists table not initialized"}, 404)
            return True
        pl = cur.execute("SELECT * FROM zav_playlists WHERE playlist_id = ?", (pl_id,)).fetchone()
        if not pl:
            handler.send_json({"error": "Playlist not found", "playlist_id": pl_id}, 404)
            return True
        pl_d = dict(pl)
        if client_filter != "ALL" and pl_d["cliente_id"] != client_filter:
            handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
            return True
        if not (user_auth.get("is_global_admin") or is_catalog_operator(conn, user_auth, pl_d["cliente_id"])):
            handler.send_json({"error": "Catalog operator or Global Admin authority required", "code": "OPERATOR_REQUIRED"}, 403)
            return True
        tracks = _rows(cur.execute(
            """SELECT pt.posizione, pt.note, pt.added_at, r.*,
                      (SELECT dl.url FROM zav_dsp_links dl
                       WHERE dl.cliente_id = r.cliente_id AND dl.entity_type = 'recording'
                         AND dl.entity_id = r.registrazione_id AND dl.dsp_name = 'Spotify' AND dl.status = 'active'
                       LIMIT 1) AS spotify_url,
                      (SELECT dl.external_id FROM zav_dsp_links dl
                       WHERE dl.cliente_id = r.cliente_id AND dl.entity_type = 'recording'
                         AND dl.entity_id = r.registrazione_id AND dl.dsp_name = 'Spotify' AND dl.status = 'active'
                       LIMIT 1) AS spotify_id,
                      (SELECT mf.file_id FROM recording_files rf
                       JOIN media_files mf ON mf.file_id = rf.file_id
                       WHERE rf.registrazione_id = r.registrazione_id AND mf.kind = 'artwork' AND rf.is_current = 1
                       LIMIT 1) AS artwork_id,
                      (SELECT mf.file_id FROM recording_files rf
                       JOIN media_files mf ON mf.file_id = rf.file_id
                       WHERE rf.registrazione_id = r.registrazione_id AND mf.kind = 'audio' AND rf.is_current = 1
                       LIMIT 1) AS audio_id
               FROM zav_playlist_tracks pt
               JOIN recordings r ON r.registrazione_id = pt.registrazione_id AND r.cliente_id = pt.cliente_id
               WHERE pt.playlist_id = ?
               ORDER BY pt.posizione""",
            (pl_id,),
        ))
        pl_d["track_count"] = len(tracks)
        pl_d["total_duration_sec"] = sum(int(t.get("durata_sec") or 0) for t in tracks)
        handler.send_json({"playlist": pl_d, "tracks": tracks})
        return True

    return False


def handle_extended_post(handler, path: str, payload: dict, client: str, user_auth: dict, db_path: str) -> bool:
    if not (path.startswith("/api/zav/") or path == "/api/royalties/import"):
        return False

    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=rw", uri=True)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.row_factory = sqlite3.Row
    def verified_subject(claim=None, premium=False):
        eff_claim = claim or handler.headers.get("X-OMA-Subject") or payload.get("acting_subject_id")
        rep = resolve_acting_subject(conn, user_auth, client, claimed_subject=eff_claim, require_premium=premium)
        return rep["soggetto_id"]

    out_path = None
    try:
        # 0. Four-Stage Identity Verification (Domanda gratuita -> Istruttoria -> Decisione indipendente -> Abilitazione diritti),
        #    Revocation (with legal-rep cascade), Master Delegations & Formalized 13-Track Managed Catalog Plan Gate
        if path in ("/api/zav/identity/applications", "/api/zav/identity/verify"):
            target_cli = (payload.get("cliente_id") or client or "").strip()
            if not target_cli:
                handler.send_json({"error": "cliente_id is required for identity verification application"}, 400)
                return True
            target_uid = (payload.get("user_id") or user_auth["user_id"]).strip()
            if target_uid != user_auth["user_id"] and not is_catalog_operator(conn, user_auth, target_cli):
                handler.send_json({"error": "Cannot submit application for another account without operator privileges", "code": "PERMISSION_DENIED"}, 403)
                return True
            if bool(payload.get("premium", False)):
                handler.send_json({
                    "error": "Identity application is strictly free tier (0 EUR); Premium activation requires separate billing/operator enablement after approval",
                    "code": "PREMIUM_APPROVAL_REQUIRED",
                }, 403)
                return True
            if path == "/api/zav/identity/applications":
                res = submit_identity_application(
                    conn=conn,
                    client_id=target_cli,
                    applicant_user_id=target_uid,
                    soggetto_id=(payload.get("soggetto_id") or "").strip(),
                    subject_type=(payload.get("subject_type") or "individual").strip(),
                    document_type=(payload.get("document_type") or "").strip(),
                    document_number=(payload.get("document_number") or "").strip(),
                    document_sha256=(payload.get("document_sha256") or payload.get("proof_sha256") or "").strip(),
                    full_name=(payload.get("full_name") or "").strip() or None,
                    ipi_code=(payload.get("ipi_code") or "").strip() or None,
                    access_scope=(payload.get("access_scope") or "rightsholder").strip(),
                    representative_soggetto_id=(payload.get("representative_soggetto_id") or "").strip() or None,
                    legal_rep_proof_type=(payload.get("legal_rep_proof_type") or "").strip() or None,
                    legal_rep_proof_sha256=(payload.get("legal_rep_proof_sha256") or "").strip() or None,
                    company_registration_number=(payload.get("company_registration_number") or "").strip() or None,
                    sample_titles=payload.get("sample_titles"),
                )
            else:
                res = verify_and_register_subject(
                    conn=conn,
                    client_id=target_cli,
                    user_id=target_uid,
                    soggetto_id=(payload.get("soggetto_id") or "").strip(),
                    subject_type=(payload.get("subject_type") or "individual").strip(),
                    proof_type=(payload.get("proof_type") or "national_id").strip(),
                    proof_sha256=(payload.get("proof_sha256") or payload.get("document_sha256") or "").strip(),
                    access_scope=(payload.get("access_scope") or "rightsholder").strip(),
                    premium=False,
                    representative_soggetto_id=(payload.get("representative_soggetto_id") or "").strip() or None,
                    sample_titles=payload.get("sample_titles"),
                    document_number=(payload.get("document_number") or "").strip() or None,
                    full_name=(payload.get("full_name") or "").strip() or None,
                    ipi_code=(payload.get("ipi_code") or "").strip() or None,
                    legal_rep_proof_type=(payload.get("legal_rep_proof_type") or "").strip() or None,
                    legal_rep_proof_sha256=(payload.get("legal_rep_proof_sha256") or "").strip() or None,
                    company_registration_number=(payload.get("company_registration_number") or "").strip() or None,
                )
            handler.send_json(res, 201)
            return True

        if path == "/api/zav/identity/review":
            res = review_identity_application(
                conn=conn,
                reviewer_user_auth=user_auth,
                application_id=(payload.get("application_id") or "").strip(),
                checklist=payload.get("checklist") if isinstance(payload.get("checklist"), dict) else {},
                notes=(payload.get("notes") or "").strip(),
            )
            handler.send_json(res, 200)
            return True

        if path == "/api/zav/identity/decision":
            res = decide_identity_application(
                conn=conn,
                decider_user_auth=user_auth,
                application_id=(payload.get("application_id") or "").strip(),
                decision=(payload.get("decision") or "").strip(),
                reason=(payload.get("reason") or "").strip(),
            )
            handler.send_json(res, 200)
            return True

        if path == "/api/zav/identity/enable-rights":
            res = enable_identity_rights(
                conn=conn,
                operator_user_auth=user_auth,
                application_id=(payload.get("application_id") or "").strip(),
                access_scope=(payload.get("access_scope") or "").strip() or None,
                premium=bool(payload.get("premium", False)),
                valid_from=(payload.get("valid_from") or "").strip() or None,
                valid_to=(payload.get("valid_to") or "").strip() or None,
            )
            handler.send_json(res, 200)
            return True

        if path == "/api/zav/identity/revoke":
            target_cli = (payload.get("cliente_id") or client or "").strip()
            target_uid = (payload.get("user_id") or "").strip() or None
            sogg_id = (payload.get("soggetto_id") or "").strip()
            reason = (payload.get("reason") or "Revoked").strip()
            if not is_catalog_operator(conn, user_auth, target_cli) and target_uid != user_auth["user_id"]:
                handler.send_json({"error": "Not authorized to revoke this representation", "code": "PERMISSION_DENIED"}, 403)
                return True
            res = revoke_representation_or_verification(conn, target_cli, target_uid, sogg_id, reason)
            handler.send_json(res)
            return True

        if path == "/api/zav/delegations":
            action = (payload.get("action") or "grant").strip()
            if action == "grant":
                res = grant_master_delegation(
                    conn=conn,
                    client_id=client,
                    grantor_user_auth=user_auth,
                    grantor_soggetto_id=(payload.get("grantor_soggetto_id") or handler.headers.get("X-OMA-Subject") or "").strip() or None,
                    grantee_soggetto_id=(payload.get("grantee_soggetto_id") or "").strip(),
                    recording_id=(payload.get("recording_id") or "").strip(),
                    territory=(payload.get("territory") or "").strip(),
                    capability=(payload.get("capability") or "").strip(),
                    valid_from=(payload.get("valid_from") or date.today().isoformat()).strip(),
                    valid_to=(payload.get("valid_to") or "").strip() or None,
                    evidence_sha256=(payload.get("evidence_sha256") or "").strip(),
                    can_subdelegate=bool(payload.get("can_subdelegate", False)),
                )
                handler.send_json(res, 201)
                return True
            if action == "revoke":
                del_id = (payload.get("delegation_id") or "").strip()
                reason = (payload.get("reason") or "Revoked by grantor").strip()
                res = revoke_master_delegation(conn, client, user_auth, del_id, reason)
                handler.send_json(res)
                return True
            handler.send_json({"error": f"Unsupported delegation action: {action}"}, 400)
            return True

        if path == "/api/zav/catalog/plan-check":
            track_count = int(payload.get("track_count") or 0)
            adding_new = int(payload.get("adding_new_tracks") or 0)
            allowed, info = check_commercial_track_threshold(
                conn, client, track_count=track_count, adding_new_tracks=adding_new
            )
            if not allowed:
                handler.send_json({
                    "error": (
                        f"Commercial 13-track threshold exceeded on managed catalog: "
                        f"{info['managed_catalog_tracks']} managed / {info['track_count']} effective tracks on "
                        f"'{info['plan_tier']}' plan (limit {info['max_tracks']})"
                    ),
                    "code": "PLAN_TRACK_LIMIT_EXCEEDED",
                    **info,
                }, 403)
                return True
            handler.send_json(info)
            return True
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

        # 1b. P1 Block 5 Destinations: Real DPID/IPI Identities, Credits, DSP Links & Artwork Authorizations
        if path == "/api/zav/destinations":
            action = (payload.get("action") or "").strip()
            if action == "bind_tenant_identity":
                res = bind_tenant_partner_identity(
                    conn=conn,
                    actor_user_auth=user_auth,
                    target_cliente_id=(payload.get("target_cliente_id") or payload.get("cliente_id") or client).strip(),
                    organization_code=(payload.get("organization_code") or payload.get("code") or "").strip(),
                    legal_name=(payload.get("legal_name") or "").strip(),
                    dpid=(payload.get("dpid") or "").strip(),
                    ipi_name_number=(payload.get("ipi_name_number") or "").strip() or None,
                )
                handler.send_json(res, 201)
                return True
            if action == "grant_import_delegation":
                res = grant_partner_import_delegation(
                    conn=conn,
                    actor_user_auth=user_auth,
                    principal_cliente_id=(payload.get("principal_cliente_id") or client).strip(),
                    delegate_cliente_id=(payload.get("delegate_cliente_id") or "").strip(),
                    expires_at=(payload.get("expires_at") or "").strip(),
                    reason=(payload.get("reason") or "").strip(),
                    valid_from=(payload.get("valid_from") or "").strip() or None,
                    scope_package_id=(payload.get("scope_package_id") or "").strip() or None,
                    scope_source_cliente_id=(payload.get("scope_source_cliente_id") or "").strip() or None,
                )
                handler.send_json(res, 201)
                return True
            if action == "revoke_import_delegation":
                res = revoke_partner_import_delegation(
                    conn=conn,
                    actor_user_auth=user_auth,
                    principal_cliente_id=(payload.get("principal_cliente_id") or client).strip(),
                    delegation_id=(payload.get("delegation_id") or "").strip(),
                )
                handler.send_json(res, 200)
                return True
            if not is_catalog_operator(conn, user_auth, client):
                handler.send_json({"error": "Catalog operator authority required for destination metadata", "code": "OPERATOR_REQUIRED"}, 403)
                return True
            if action == "configure_identity":
                res = configure_partner_identity(
                    conn=conn,
                    client_id=client,
                    role=(payload.get("role") or "").strip(),
                    code=(payload.get("code") or "").strip(),
                    legal_name=(payload.get("legal_name") or "").strip(),
                    dpid=(payload.get("dpid") or "").strip() or None,
                    ipi_name_number=(payload.get("ipi_name_number") or "").strip() or None,
                    cisac_society_code=(payload.get("cisac_society_code") or "").strip() or None,
                    isni=(payload.get("isni") or "").strip() or None,
                    require_real=bool(payload.get("require_real", True)),
                )
                handler.send_json(res, 201)
                return True
            if action == "add_credit":
                res = register_recording_credit(
                    conn=conn,
                    client_id=client,
                    recording_id=(payload.get("registrazione_id") or payload.get("recording_id") or "").strip(),
                    contributor_name=(payload.get("contributor_name") or "").strip(),
                    role=(payload.get("role") or "").strip(),
                    soggetto_id=(payload.get("soggetto_id") or "").strip() or None,
                    ipi_code=(payload.get("ipi_code") or "").strip() or None,
                    isni=(payload.get("isni") or "").strip() or None,
                    sequence_no=int(payload.get("sequence_no") or 1),
                )
                handler.send_json(res, 201)
                return True
            if action == "add_dsp_link":
                res = register_dsp_link(
                    conn=conn,
                    client_id=client,
                    entity_type=(payload.get("entity_type") or "release").strip(),
                    entity_id=(payload.get("entity_id") or "").strip(),
                    dsp_name=(payload.get("dsp_name") or "").strip(),
                    url=(payload.get("url") or "").strip(),
                    external_id=(payload.get("external_id") or "").strip() or None,
                )
                handler.send_json(res, 201)
                return True
            if action == "authorize_artwork":
                res = authorize_artwork(
                    conn=conn,
                    client_id=client,
                    entity_type=(payload.get("entity_type") or "release").strip(),
                    entity_id=(payload.get("entity_id") or "").strip(),
                    file_id=(payload.get("file_id") or "").strip(),
                    rights_holder_id=(payload.get("rights_holder_id") or "").strip(),
                    evidence_sha256=(payload.get("evidence_sha256") or "").strip(),
                    territories=(payload.get("territories") or "WORLDWIDE").strip(),
                )
                handler.send_json(res, 201)
                return True
            if action == "revoke_artwork":
                res = revoke_artwork_authorization(
                    conn=conn,
                    client_id=client,
                    entity_type=(payload.get("entity_type") or "release").strip(),
                    entity_id=(payload.get("entity_id") or "").strip(),
                    file_id=(payload.get("file_id") or "").strip(),
                )
                handler.send_json(res)
                return True
            handler.send_json({"error": f"Unsupported destinations action: {action}"}, 400)
            return True

        # 2. Emit Signed & Double-Checked ZAV Package (.zav / .zavlight / .zavdelta)
        if path == "/api/zav/packages/emit":
            verified_subject(premium=True)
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
            requested_profile = (payload.get("delivery_profile") or "").strip().lower()
            has_registered_partner = bool(
                _has_table(conn, "zav_partner_identities")
                and conn.execute(
                    "SELECT 1 FROM zav_partner_identities WHERE cliente_id=? AND role IN ('partner','dsp') AND code=? AND active=1 LIMIT 1",
                    (client, recipient.upper()),
                ).fetchone()
            )
            env_force_external = os.environ.get("OMA_REQUIRE_VERIFIED_EXTERNAL_PROFILE") == "1"
            is_external_verified = (
                requested_profile == "external_verified"
                or has_registered_partner
                or env_force_external
            )
            if is_external_verified and not has_registered_partner:
                handler.send_json({
                    "error": f"External verified delivery requires registered active partner identity for '{recipient}' in zav_partner_identities",
                    "code": "PARTNER_IDENTITY_REQUIRED",
                }, 422)
                return True

            # SERVER-SIDE ENFORCEMENT: for external_verified deliveries, real DPID/IPI and authorized
            # artwork checks are unconditionally mandatory and CANNOT be disabled by the client payload!
            require_real_ids = True if is_external_verified else bool(payload.get("require_real_identifiers", False))
            omit_revoked_art = bool(payload.get("omit_revoked_artwork", False))
            require_auth_art = (
                False
                if (omit_revoked_art and not is_external_verified)
                else (True if is_external_verified else bool(payload.get("require_authorized_artwork", False)))
            )
            effective_delivery_profile = "external_verified" if is_external_verified else "staging_internal"
            include_all_master_releases = bool(payload.get("include_all_master_releases", False))

            dest_ids = resolve_destination_identities(
                conn=conn,
                client_id=client,
                recipient_code=recipient,
                society_code=(payload.get("recipient_society") or "").strip() or None,
                sender_dpid_override=(payload.get("sender_dpid") or "").strip() or None,
                recipient_dpid_override=(payload.get("recipient_dpid") or "").strip() or None,
                sender_ipi_override=(payload.get("sender_ipi") or "").strip() or None,
                sender_name_override=(payload.get("sender_name") or "").strip() or None,
                require_real=require_real_ids,
                strict_configured=is_external_verified,
            )
            sender_dpid = dest_ids["sender_dpid"]
            recipient_dpid = dest_ids["recipient_dpid"]
            sender_ipi = dest_ids["sender_ipi"]
            sender_name = dest_ids["sender_name"]
            recipient_society = dest_ids["recipient_society"]
            package_id = (payload.get("package_id") or f"ZAV-{client}-{uuid.uuid4().hex[:8].upper()}").strip()

            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", package_id):
                raise ValueError("Invalid package identifier")
            conn.execute("BEGIN IMMEDIATE")
            owner = conn.execute("SELECT cliente_id FROM package_snapshots WHERE package_id=? LIMIT 1", (package_id,)).fetchone()
            if owner and owner[0] != client:
                raise PermissionError("Package belongs to a different tenant")

            # Determine next revision automatically if not explicitly provided
            prev_row = conn.execute(
                "SELECT MAX(revision) AS max_rev FROM package_snapshots WHERE package_id=?",
                (package_id,),
            ).fetchone()
            prev_rev = int(prev_row["max_rev"]) if (prev_row and prev_row["max_rev"] is not None) else None
            revision = int(payload.get("revision") or ((prev_rev or 0) + 1))

            if revision != (prev_rev or 0) + 1:
                raise RuntimeError("Revision must immediately follow the last issued revision")

            # Expand to ALL releases sharing any master recording/ISRC when requested (Single + Album -> 2 UPCs, 1 master)
            if include_all_master_releases and release_ids:
                release_ids = expand_releases_for_masters(conn, client, release_ids)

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
            if not release_ids or not work_ids:
                raise ValueError("A linked release and work are required for dual validation")
            rel_params = ",".join("?" for _ in release_ids)
            links = conn.execute(f"""SELECT DISTINCT tl.uscita_id, rw.opera_id FROM tracklist tl
                JOIN recording_works rw USING(cliente_id, registrazione_id)
                WHERE tl.cliente_id=? AND tl.uscita_id IN ({rel_params})""", [client, *release_ids]).fetchall()
            selected = [(r, w) for r, w in links if w in work_ids]
            if {r for r, w in selected} != set(release_ids) or {w for r, w in selected} != set(work_ids):
                raise ValueError("Selected releases and works must have documented catalog links")

            xsd_path = Path(os.environ.get("OMA_ERN_XSD", str(DEFAULT_ERN_XSD)))
            adapter = ZavPartnerAdapter(conn, client, recipient, xsd_path if xsd_path.exists() else None)

            # Enforce tenant ownership on all selected entities
            snapshot = adapter.get_authorized_snapshot(release_ids, work_ids)

            # Generate & Validate DDEX ERN 4.3.2 messages for ALL releases + CISAC CWR v2.2 batch
            expected_msgs = []
            delivered_payloads = {}
            receipts = []

            for rel_id in release_ids:
                ern_bytes = build_catalog_ern_432_xml(
                    conn, client, rel_id, sender_dpid, recipient_dpid, territory,
                    require_authorized_artwork=require_auth_art,
                    omit_revoked_artwork=omit_revoked_art,
                )
                mid = f"ERN-{rel_id}"
                expected_msgs.append(mid)
                delivered_payloads[mid] = ern_bytes
                receipts.append(adapter.create_ern_receipt(rel_id, ern_bytes))

            cwr_batch_id = f"{package_id}-R{revision}"
            cwr_pkg = build_cwr_v22_payload(
                conn=conn,
                client_id=client,
                work_ids=work_ids,
                sender_ipi=sender_ipi,
                sender_name=sender_name,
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
                               r.isrc_normalized, r.artista_nome, r.durata_sec, r.etichetta
                        FROM tracklist tl
                        JOIN recordings r ON tl.registrazione_id = r.registrazione_id AND tl.cliente_id = r.cliente_id
                        WHERE tl.cliente_id=? AND tl.uscita_id IN ({q_rel})
                        ORDER BY tl.uscita_id, tl.disco, tl.posizione""",
                    [client] + release_ids,
                ).fetchall()
            )
            rec_ids = sorted({t["registrazione_id"] for t in tracks_rows})
            q_rec = ",".join("?" for _ in rec_ids)
            rw_rows = _rows(
                conn.execute(
                    f"""SELECT registrazione_id, opera_id FROM recording_works
                        WHERE cliente_id=? AND registrazione_id IN ({q_rec})
                        ORDER BY registrazione_id, opera_id""",
                    [client, *rec_ids],
                ).fetchall()
            ) if rec_ids else []
            credits_rows = _rows(
                conn.execute(
                    f"""SELECT registrazione_id, contributor_name, role, ipi_code, isni, sequence_no
                        FROM zav_recording_credits
                        WHERE cliente_id=? AND registrazione_id IN ({q_rec})
                        ORDER BY registrazione_id, sequence_no""",
                    [client, *rec_ids],
                ).fetchall()
            ) if (_has_table(conn, "zav_recording_credits") and rec_ids) else []
            dsp_rows = _rows(
                conn.execute(
                    f"""SELECT entity_type, entity_id, dsp_name, url, external_id
                        FROM zav_dsp_links
                        WHERE cliente_id=? AND status='active'
                          AND ((entity_type='release' AND entity_id IN ({q_rel}))
                               OR (entity_type='recording' AND entity_id IN ({q_rec})))
                        ORDER BY entity_type, entity_id, dsp_name""",
                    [client, *release_ids, *rec_ids],
                ).fetchall()
            ) if (_has_table(conn, "zav_dsp_links") and rec_ids) else []
            authorized_covers = []
            public_files: Dict[str, bytes] = {}
            for rel_id in release_ids:
                cm = resolve_authorized_cover(
                    conn,
                    client,
                    "release",
                    rel_id,
                    territory=territory,
                    require_authorization=False,
                    omit_revoked_artwork=omit_revoked_art,
                )
                if cm:
                    is_auth_cover = bool(cm.get("authorization"))
                    cover_entry: Dict[str, Any] = {
                        "entity_type": "release",
                        "entity_id": rel_id,
                        "release_id": rel_id,
                        "file_id": cm["file_id"],
                        "sha256": cm["sha256"],
                        "bytes": cm["bytes"],
                        "mime_type": "image/jpeg",
                        "width": (cm.get("properties") or {}).get("width"),
                        "height": (cm.get("properties") or {}).get("height"),
                        "archive_entry": None,
                        "embedded": False,
                        "authorized": is_auth_cover,
                    }
                    # Embed actual public image bytes ONLY when artwork has active authorization!
                    if is_auth_cover:
                        try:
                            cover_raw = read_original(db_path, cm)
                        except FileNotFoundError:
                            cover_raw = None
                        if cover_raw:
                            actual_cover_sha = hashlib.sha256(cover_raw).hexdigest()
                            if actual_cover_sha != cm["sha256"]:
                                raise ValueError(
                                    f"Authorized cover art integrity mismatch for release {rel_id}: {actual_cover_sha} != {cm['sha256']}"
                                )
                            safe_rel = re.sub(r"[^A-Za-z0-9._-]", "_", str(rel_id))
                            arc_name = f"public/covers/{safe_rel}.jpg"
                            public_files[arc_name] = cover_raw
                            cover_entry["archive_entry"] = arc_name
                            cover_entry["embedded"] = True
                            cover_entry["bytes"] = len(cover_raw)
                    authorized_covers.append(cover_entry)
                elif omit_revoked_art:
                    authorized_covers.append({
                        "entity_type": "release",
                        "entity_id": rel_id,
                        "release_id": rel_id,
                        "file_id": None,
                        "sha256": None,
                        "bytes": 0,
                        "archive_entry": None,
                        "embedded": False,
                        "authorized": False,
                        "omitted_due_to_revocation": True,
                    })

            required_base_full = None
            if pkg_type == "delta":
                req_full_row = conn.execute(
                    """SELECT s.revision, s.package_sha256, a.byte_size
                       FROM package_snapshots s
                       JOIN zav_package_artifacts a ON s.package_id=a.package_id AND s.revision=a.revision
                       WHERE s.package_id=? AND s.cliente_id=? AND s.state='released' AND a.package_type='full'
                       ORDER BY s.revision DESC LIMIT 1""",
                    (package_id, client),
                ).fetchone()
                if req_full_row:
                    required_base_full = {
                        "revision": int(req_full_row["revision"]),
                        "package_sha256": req_full_row["package_sha256"],
                        "byte_size": int(req_full_row["byte_size"]) if req_full_row["byte_size"] is not None else None,
                    }

            public_manifest = {
                "package_id": package_id,
                "revision": revision,
                "previous_revision": prev_rev,
                "profile": f"zav-{pkg_type}",
                "delivery_profile": effective_delivery_profile,
                "issuer": "OMA Sovereign Issuer",
                "issued_at": datetime.now(timezone.utc).isoformat(),
                "required_base_full": required_base_full,
                "identities": {
                    "sender_dpid": sender_dpid,
                    "sender_ipi": sender_ipi,
                    "sender_name": sender_name,
                    "recipient_code": dest_ids["recipient_code"],
                    "recipient_name": dest_ids["recipient_name"],
                    "recipient_dpid": recipient_dpid,
                    "recipient_society": recipient_society,
                },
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
                        "etichetta": t.get("etichetta") or "",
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
                "recording_works": rw_rows,
                "credits": credits_rows,
                "dsp_links": dsp_rows,
                "authorized_covers": authorized_covers,
            }

            # Enforce formalized commercial 13-track threshold on the client's MANAGED CATALOG
            # (blocks even partial packages if managed_catalog_tracks > 13 on free plan!)
            plan_allowed, plan_info = check_commercial_track_threshold(
                conn, client, track_count=len(rec_ids)
            )
            if not plan_allowed:
                handler.send_json({
                    "error": (
                        f"Commercial 13-track threshold exceeded on managed catalog: "
                        f"{plan_info['managed_catalog_tracks']} managed / {len(rec_ids)} package tracks on "
                        f"'{plan_info['plan_tier']}' plan (limit {plan_info['max_tracks']})"
                    ),
                    "code": "PLAN_TRACK_LIMIT_EXCEEDED",
                    **plan_info,
                }, 403)
                return True

            grant_scope = f"""cliente_id=? AND ((object_type='work' AND object_id IN ({','.join('?' for _ in work_ids)}))
                OR (object_type='recording' AND object_id IN ({','.join('?' for _ in rec_ids)})))"""
            params = [client, *work_ids, *rec_ids]
            grants_rows = _rows(conn.execute(f"SELECT * FROM right_grants WHERE {grant_scope}", params))
            agreements_rows = _rows(conn.execute(f"""SELECT agreement_id, version, agreement_type, initiator_id,
                partner_id, status, effective_from, effective_to, document_sha256 FROM agreements
                WHERE cliente_id=? AND (agreement_id, version) IN
                (SELECT agreement_id, agreement_version FROM right_grants WHERE {grant_scope})""", [client, *params]))
            private_payload = {
                "recipient": recipient,
                "cliente_id": client,
                "agreements": agreements_rows,
                "territorial_grants": grants_rows,
                "partner_messages_b64": {k: base64.b64encode(v).decode("ascii") for k, v in delivered_payloads.items()},
                "validation_receipts": [asdict(r) for r in receipts],
                "cwr_v22_sha256": cwr_pkg["payload_sha256"],
            }

            # Prepare audio assets using bounded-memory file paths (0 bytes for delta; chunked WAV/FLAC for full/light)
            audio_assets = {}
            temp_audio_paths = []
            try:
                if pkg_type in ("full", "light"):
                    for rid in rec_ids:
                        if pkg_type == "full" and not permits_master(conn, user_auth["user_id"], client, rid, territory, "deliver"):
                            raise PermissionError(f"No documented delivery authority on {rid} for {territory}")
                        if pkg_type == "light" and not current(conn, "recording", rid, client, "audio"):
                            continue
                        name, fpath_a, is_tmp = _catalog_audio_path(conn, db_path, client, rid)
                        audio_assets[name] = fpath_a
                        if is_tmp:
                            temp_audio_paths.append(fpath_a)

                ext_map = {"full": ".zav", "light": ".zavlight", "delta": ".zavdelta"}
                out_dir = _get_zav_spool_dir(db_path)
                out_path = out_dir / f"{uuid.uuid4().hex}{ext_map[pkg_type]}"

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
                    commit=False,
                    public_files=public_files or None,
                )
            finally:
                for tp in temp_audio_paths:
                    tp.unlink(missing_ok=True)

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

            out_path = None
            emitted["recipient"] = recipient
            emitted["delivery_profile"] = effective_delivery_profile
            emitted["server_enforced_verified_profile"] = is_external_verified
            emitted["release_ids"] = release_ids
            emitted["work_ids"] = work_ids
            emitted["receipts"] = [asdict(r) for r in receipts]
            emitted["download_endpoint"] = f"/api/zav/packages/{urllib.parse.quote(package_id)}/{revision}/download"
            handler.send_json(emitted, 201)
            return True

        # 3. Inspect & Verify a ZAV Package (Workstation Decoder Endpoint)
        if path == "/api/zav/packages/inspect":
            if payload.get("package_b64"):
                raw_zip = base64.b64decode(payload["package_b64"], validate=True)
                verify_public_copy(handler, conn, hashlib.sha256(raw_zip).hexdigest())
                return True
            pkg_id = (payload.get("package_id") or "").strip()
            rev = int(payload.get("revision") or 1)
            snap = conn.execute("SELECT * FROM package_snapshots WHERE package_id=? AND revision=?",
                                (pkg_id, rev)).fetchone()
            if not snap:
                handler.send_json({"error": "Package artifact not found"}, 404)
            elif not has_scoped_client_access(conn, user_auth, snap["cliente_id"]):
                handler.send_json({"error": "Tenant isolation block"}, 403)
            else:
                verify_public_copy(handler, conn, snap["package_sha256"])
            return True

        # 3b. P1 Block 5 Round-Trip Import into OMA (Zero Duplicates + Distinct XSD, CWR, Partner Outcomes)
        if path == "/api/zav/packages/import":
            if not is_catalog_operator(conn, user_auth, client):
                handler.send_json({"error": "Catalog operator privileges required for round-trip import", "code": "OPERATOR_REQUIRED"}, 403)
                return True
            xsd_path = Path(os.environ.get("OMA_ERN_XSD", str(DEFAULT_ERN_XSD)))
            recipient_name = (payload.get("recipient") or client).strip()
            temp_archive = None
            try:
                if payload.get("archive_b64"):
                    raw_zip = base64.b64decode(payload["archive_b64"], validate=True)
                    tf = tempfile.NamedTemporaryFile(suffix=".zav", delete=False)
                    tf.write(raw_zip)
                    tf.close()
                    temp_archive = Path(tf.name)
                    pkg_path = temp_archive
                else:
                    pkg_id = (payload.get("package_id") or "").strip()
                    rev = int(payload.get("revision") or 1)
                    art_row = conn.execute(
                        "SELECT file_path, cliente_id FROM zav_package_artifacts WHERE package_id=? AND revision=?",
                        (pkg_id, rev),
                    ).fetchone()
                    if not art_row or not Path(art_row["file_path"]).exists():
                        handler.send_json({"error": "Package artifact not found"}, 404)
                        return True
                    pkg_path = Path(art_row["file_path"])
                res = import_zav_package_roundtrip(
                    conn=conn,
                    target_client_id=client,
                    package_path=pkg_path,
                    key_service=_get_key_service(),
                    xsd_path=xsd_path if xsd_path.exists() else None,
                    recipient=recipient_name,
                    expected_source_client=(payload.get("expected_source_client") or "").strip() or None,
                    require_verified_profile=bool(payload.get("require_verified_profile", False)),
                )
                handler.send_json(res, 200)
                return True
            finally:
                if temp_archive:
                    temp_archive.unlink(missing_ok=True)

        if path == "/api/zav/packages/partner-outcome":
            if not is_catalog_operator(conn, user_auth, client) and not has_scoped_client_access(conn, user_auth, client):
                handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                return True
            res = record_partner_acceptance(
                conn=conn,
                client_id=client,
                delivery_id=(payload.get("delivery_id") or "").strip(),
                decision=(payload.get("decision") or "").strip(),
                diagnostics=(payload.get("diagnostics") or "").strip(),
            )
            handler.send_json(res, 200)
            return True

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

        # 4b. Immutable Encrypted Contract Original Deposit & Multi-Domain Accounting Actions
        if path == "/api/zav/private/exceptions":
            action = (payload.get("action") or "grant").strip().lower()
            if action == "grant":
                res = grant_private_read_exception(
                    conn=conn,
                    approver_user_auth=user_auth,
                    client_id=client,
                    beneficiary_user_id=(payload.get("beneficiary_user_id") or "").strip(),
                    resource_type=(payload.get("resource_type") or "").strip(),
                    resource_key=(payload.get("resource_key") or "").strip(),
                    expires_at=(payload.get("expires_at") or "").strip(),
                    reason=(payload.get("reason") or "").strip(),
                    valid_from=(payload.get("valid_from") or "").strip() or None,
                )
                handler.send_json(res, 201)
                return True
            if action == "revoke":
                res = revoke_private_read_exception(
                    conn=conn,
                    approver_user_auth=user_auth,
                    client_id=client,
                    exception_id=(payload.get("exception_id") or "").strip(),
                )
                handler.send_json(res, 200)
                return True
            handler.send_json({"error": f"Unsupported private exception action: {action}"}, 400)
            return True

        if path == "/api/zav/agreements/document":
            agr_id = (payload.get("agreement_id") or "").strip()
            ver = int(payload.get("version") or 1)
            row_chk = conn.execute(
                "SELECT cliente_id, initiator_id, partner_id FROM agreements WHERE cliente_id=? AND agreement_id=? AND version=?",
                (client, agr_id, ver),
            ).fetchone()
            if not row_chk:
                handler.send_json({"error": "Agreement version not found"}, 404)
                return True
            if not is_catalog_operator(conn, user_auth, client):
                sids_doc = get_active_subject_ids(conn, user_auth, client)
                if not sids_doc.intersection({row_chk["initiator_id"], row_chk["partner_id"]}):
                    handler.send_json({"error": "Only an agreement party or operator can deposit the contract original", "code": "PERMISSION_DENIED"}, 403)
                    return True
            doc_bytes = base64.b64decode(payload.get("document_b64") or "", validate=True)
            if not doc_bytes:
                raise ValueError("document_b64 is required")
            filename = (payload.get("filename") or f"{agr_id}_v{ver}.pdf").strip()
            mime_type = (payload.get("mime_type") or "application/pdf").strip()
            deposited = deposit_agreement_document(
                conn=conn,
                db_path=db_path,
                key_service=_get_key_service(),
                client_id=client,
                agreement_id=agr_id,
                version=ver,
                filename=filename,
                raw_bytes=doc_bytes,
                deposited_by=user_auth["user_id"],
                mime_type=mime_type,
            )
            handler.send_json(deposited, 201)
            return True

        if path == "/api/zav/accounting":
            if not is_catalog_operator(conn, user_auth, client):
                handler.send_json({"error": "Catalog operator privileges required to post or mutate accounting ledger", "code": "OPERATOR_REQUIRED"}, 403)
                return True
            action = (payload.get("action") or "").strip()
            if action == "register_split":
                res = register_economic_split(
                    conn=conn,
                    client_id=client,
                    domain=(payload.get("domain") or "").strip(),
                    object_type=(payload.get("object_type") or "").strip(),
                    object_id=(payload.get("object_id") or "").strip(),
                    soggetto_id=(payload.get("soggetto_id") or "").strip(),
                    territory=(payload.get("territory") or "WORLDWIDE").strip(),
                    share_bps=int(payload.get("share_bps") or 0),
                    valid_from=(payload.get("valid_from") or "").strip(),
                    valid_to=(payload.get("valid_to") or "").strip() or None,
                    source_agreement_id=(payload.get("source_agreement_id") or "").strip() or None,
                    status=(payload.get("status") or "active").strip(),
                )
                handler.send_json(res, 201)
                return True
            if action == "post_line":
                res = post_accounting_line(
                    conn=conn,
                    client_id=client,
                    domain=(payload.get("domain") or "").strip(),
                    object_type=(payload.get("object_type") or "").strip(),
                    object_id=(payload.get("object_id") or "").strip(),
                    territory=(payload.get("territory") or "IT").strip(),
                    periodo=(payload.get("periodo") or "").strip(),
                    usage_date=(payload.get("usage_date") or "").strip(),
                    net_cents=int(payload.get("net_cents") or 0),
                    currency=(payload.get("currency") or "EUR").strip(),
                    idempotency_key=(payload.get("idempotency_key") or "").strip() or None,
                    note=(payload.get("note") or "").strip(),
                )
                handler.send_json(res, 200 if res.get("idempotent_replay") else 201)
                return True
            if action == "reverse_line":
                res = post_reversal_line(
                    conn=conn,
                    client_id=client,
                    original_line_id=(payload.get("original_line_id") or "").strip(),
                    reversal_cents=int(payload["reversal_cents"]) if payload.get("reversal_cents") is not None else None,
                    idempotency_key=(payload.get("idempotency_key") or "").strip() or None,
                    reason=(payload.get("reason") or "DSP reversal / storno").strip(),
                )
                handler.send_json(res, 200 if res.get("idempotent_replay") else 201)
                return True
            if action == "close_period":
                res = close_accounting_period(
                    conn=conn,
                    client_id=client,
                    periodo=(payload.get("periodo") or "").strip(),
                    currency=(payload.get("currency") or "EUR").strip(),
                )
                handler.send_json(res)
                return True
            if action == "reopen_period":
                res = reopen_accounting_period(
                    conn=conn,
                    client_id=client,
                    periodo=(payload.get("periodo") or "").strip(),
                    reason=(payload.get("reason") or "").strip(),
                    currency=(payload.get("currency") or "EUR").strip(),
                )
                handler.send_json(res)
                return True
            if action == "settle_contested":
                shares = payload.get("settled_bps_by_subject") if isinstance(payload.get("settled_bps_by_subject"), dict) else {}
                res = settle_contested_line(
                    conn=conn,
                    client_id=client,
                    target_line_id=(payload.get("target_line_id") or "").strip(),
                    settled_bps_by_subject={str(k): int(v) for k, v in shares.items()},
                    idempotency_key=(payload.get("idempotency_key") or "").strip() or None,
                    reason=(payload.get("reason") or "Contested share settled on reopened balance").strip(),
                )
                handler.send_json(res, 200 if res.get("idempotent_replay") else 201)
                return True
            handler.send_json({"error": f"Unsupported accounting action: {action}"}, 400)
            return True

        # 5. ZAV 7 Agreements, Territorial Grants & ERC-5192 Attestations
        if path == "/api/zav/agreements":
            action = (payload.get("action") or "propose").strip()
            id_reg = ZavIdentityRegistry(conn)
            billing_srv = ZavBillingService(conn)
            agr_engine = ZavAgreementEngine(conn, id_reg, billing_srv)
            nft_service = ZavNftAttestationService(conn)

            if action == "propose":
                agr_id = (payload.get("agreement_id") or f"AGR-{uuid.uuid4().hex[:8].upper()}").strip()
                form_type = (payload.get("form_type") or "SUB").strip().upper()
                initiator_id = verified_subject(payload.get("initiator_id"), premium=True)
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
                    actor_user_id=user_auth["user_id"],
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
                if payload.get("document_b64"):
                    doc_bytes_prop = base64.b64decode(payload["document_b64"], validate=True)
                    if doc_bytes_prop:
                        res["deposited_document"] = deposit_agreement_document(
                            conn=conn,
                            db_path=db_path,
                            key_service=_get_key_service(),
                            client_id=client,
                            agreement_id=agr_id,
                            version=1,
                            filename=(payload.get("filename") or f"{agr_id}_v1.pdf").strip(),
                            raw_bytes=doc_bytes_prop,
                            deposited_by=user_auth["user_id"],
                            mime_type=(payload.get("mime_type") or "application/pdf").strip(),
                        )
                handler.send_json(res, 201)
                return True

            if action == "update_terms":
                agr_id = (payload.get("agreement_id") or "").strip()
                row_chk = conn.execute("SELECT cliente_id, effective_from, initiator_id FROM agreements WHERE agreement_id=? ORDER BY version DESC LIMIT 1", (agr_id,)).fetchone()
                if not row_chk:
                    handler.send_json({"error": "Agreement not found"}, 404)
                    return True
                if row_chk["cliente_id"] != client or not has_scoped_client_access(conn, user_auth, client):
                    handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                    return True
                verified_subject(row_chk["initiator_id"])
                new_terms = payload.get("terms") if isinstance(payload.get("terms"), dict) else {}
                new_ver = agr_engine.update_terms(agr_id, new_terms, row_chk["initiator_id"], actor_user_id=user_auth["user_id"])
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
                resp_upd = {"agreement_id": agr_id, "version": new_ver, "status": "proposed"}
                if payload.get("document_b64"):
                    doc_bytes_upd = base64.b64decode(payload["document_b64"], validate=True)
                    if doc_bytes_upd:
                        resp_upd["deposited_document"] = deposit_agreement_document(
                            conn=conn,
                            db_path=db_path,
                            key_service=_get_key_service(),
                            client_id=client,
                            agreement_id=agr_id,
                            version=new_ver,
                            filename=(payload.get("filename") or f"{agr_id}_v{new_ver}.pdf").strip(),
                            raw_bytes=doc_bytes_upd,
                            deposited_by=user_auth["user_id"],
                            mime_type=(payload.get("mime_type") or "application/pdf").strip(),
                        )
                handler.send_json(resp_upd)
                return True

            if action == "accept":
                agr_id = (payload.get("agreement_id") or "").strip()
                ver = int(payload.get("version") or 1)
                row_chk = conn.execute("SELECT * FROM agreements WHERE agreement_id=? AND version=?", (agr_id, ver)).fetchone()
                if not row_chk:
                    handler.send_json({"error": "Agreement version not found"}, 404)
                    return True
                if row_chk["cliente_id"] != client or not has_scoped_client_access(conn, user_auth, client):
                    handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                    return True
                explicit_hdr_subj = (handler.headers.get("X-OMA-Subject") or payload.get("acting_subject_id") or "").strip()
                if explicit_hdr_subj and explicit_hdr_subj != row_chk["partner_id"]:
                    raise PermissionError(
                        f"Selected acting subject {explicit_hdr_subj} is not the designated partner {row_chk['partner_id']}"
                    )
                partner_id = verified_subject(explicit_hdr_subj or row_chk["partner_id"])
                on_date = (payload.get("on_date") or date.today().isoformat()).strip()
                res = agr_engine.accept_agreement(agr_id, ver, partner_id, on_date, actor_user_id=user_auth["user_id"])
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
                initiator_id = verified_subject(payload.get("initiator_id"), premium=True)
                partner_id = (payload.get("partner_id") or "").strip()
                eff_from = (payload.get("effective_from") or date.today().isoformat()).strip()
                eff_to = (payload.get("effective_to") or "").strip() or None
                terms = payload.get("terms") if isinstance(payload.get("terms"), dict) else {}
                doc_bytes = base64.b64decode(payload.get("document_b64") or "", validate=True)
                if not doc_bytes:
                    raise ValueError("Original signed document required")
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
                res["deposited_document"] = deposit_agreement_document(
                    conn=conn,
                    db_path=db_path,
                    key_service=_get_key_service(),
                    client_id=client,
                    agreement_id=agr_id,
                    version=1,
                    filename=(payload.get("filename") or f"{agr_id}_signed.pdf").strip(),
                    raw_bytes=doc_bytes,
                    deposited_by=user_auth["user_id"],
                    mime_type=(payload.get("mime_type") or "application/pdf").strip(),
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
                grantor_id = verified_subject(payload.get("grantor_id"), premium=True)
                grantee_id = (payload.get("grantee_id") or "").strip()
                scope = (payload.get("territory_scope") or "REGIONAL").strip().upper()
                included = (payload.get("territories_included") or "IT").strip().upper()
                excluded = (payload.get("territories_excluded") or "").strip().upper()
                share_pct = float(payload.get("share_percent", 100.0))
                exclusive = 1 if payload.get("exclusive") else 0
                valid_from = (payload.get("valid_from") or date.today().isoformat()).strip()
                valid_to = (payload.get("valid_to") or "").strip() or None
                exploitation_form = (payload.get("exploitation_form") or "").strip() or None
                parent_grant_id = (payload.get("parent_grant_id") or "").strip() or None

                validate_grant_against_accepted_mandate(
                    conn=conn,
                    client_id=client,
                    agreement_id=agr_id,
                    agreement_version=ver,
                    grantor_id=grantor_id,
                    grantee_id=grantee_id,
                    object_type=obj_type,
                    object_id=obj_id,
                    right_type=right_type,
                    territory_scope=scope,
                    territories_included=included,
                    territories_excluded=excluded,
                    share_percent=share_pct,
                    valid_from=valid_from,
                    valid_to=valid_to,
                    exploitation_form=exploitation_form,
                    parent_grant_id=parent_grant_id,
                )
                conn.execute("BEGIN IMMEDIATE")
                active = conn.execute("""SELECT * FROM right_grants
                    WHERE cliente_id=? AND object_type=? AND object_id=? AND right_type=?
                      AND (exclusive=1 OR ?=1) AND right_status IN ('declared','confirmed','disputed')
                      AND (valid_to IS NULL OR valid_to >= ?) AND (? IS NULL OR valid_from <= ?)""",
                    (client,obj_type,obj_id,right_type,exclusive,valid_from,valid_to,valid_to))
                def regions(value):
                    return {c.strip().upper() for c in value.split(",") if c.strip()}
                for other in active:
                    if parent_grant_id and other["grant_id"] == parent_grant_id:
                        continue
                    omitted = regions(excluded) | regions(other["territories_excluded"] or "")
                    left, right = regions(included), regions(other["territories_included"])
                    global_left = scope == "WORLDWIDE" or "WORLDWIDE" in left
                    global_right = other["territory_scope"] == "WORLDWIDE" or "WORLDWIDE" in right
                    common = right if global_left else left if global_right else left & right
                    if (global_left and global_right) or common - omitted:
                        raise RuntimeError(f"Overlapping exclusive grant: {other['grant_id']}")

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
                wallet = (payload.get("owner_wallet") or "").strip()
                if not re.fullmatch(r"0x[0-9a-fA-F]{40}", wallet):
                    raise ValueError("Supply the beneficiary wallet address")
                agr_row = conn.execute("SELECT cliente_id, initiator_id FROM agreements WHERE agreement_id=? AND version=?", (agr_id, ver)).fetchone()
                if not agr_row:
                    handler.send_json({"error": "Agreement not found"}, 404)
                    return True
                if agr_row["cliente_id"] != client or not has_scoped_client_access(conn, user_auth, client):
                    handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                    return True
                verified_subject(agr_row["initiator_id"])
                net_mode = (payload.get("network_mode") or "local_simulation").strip()
                rpc_url = (payload.get("rpc_url") or "").strip() or None
                chain_id_opt = int(payload["chain_id"]) if payload.get("chain_id") is not None else None
                contract_opt = (payload.get("contract_address") or "").strip() or None
                issuer_opt = (payload.get("technical_issuer") or "").strip() or None
                minted = nft_service.queue_and_mint_attestation(
                    agr_id,
                    ver,
                    wallet,
                    network_mode=net_mode,
                    rpc_url=rpc_url,
                    chain_id=chain_id_opt,
                    contract_address=contract_opt,
                    technical_issuer=issuer_opt,
                )
                handler.send_json(minted, 200 if minted.get("idempotent_replay") else 201)
                return True

            if action == "verify_nft":
                rpc_url = (payload.get("rpc_url") or "").strip() or None
                expected_owner = (payload.get("expected_owner_wallet") or "").strip() or None
                if rpc_url:
                    res_rpc = independent_rpc_verify_attestation(
                        rpc_url=rpc_url,
                        expected_chain_id=int(payload.get("chain_id", 11155111)),
                        contract_address=str(payload.get("contract_address", "")),
                        token_id=int(payload.get("token_id", 1)),
                        agreement_version=int(payload.get("agreement_version", 1)),
                        document_sha256=str(payload.get("document_sha256", "")),
                        terms_payload=payload.get("terms") if isinstance(payload.get("terms"), dict) else {},
                        private_salt=str(payload.get("private_salt", "")),
                        expected_owner_wallet=expected_owner,
                    )
                    out = res_rpc.to_dict()
                    out["network_mode"] = (payload.get("network_mode") or "local_evm_rpc").strip()
                    out["is_simulated"] = False
                    handler.send_json(out)
                    return True
                ok, msg = nft_service.independent_onchain_verify(
                    chain_id=int(payload.get("chain_id", 1337)),
                    contract_address=str(payload.get("contract_address", "")),
                    token_id=int(payload.get("token_id", 1)),
                    agreement_version=int(payload.get("agreement_version", 1)),
                    document_sha256=str(payload.get("document_sha256", "")),
                    terms_payload=payload.get("terms") if isinstance(payload.get("terms"), dict) else {},
                    private_salt=str(payload.get("private_salt", "")),
                    expected_owner_wallet=expected_owner,
                )
                handler.send_json({
                    "verified": ok,
                    "diagnostics": msg,
                    "network_mode": "local_simulation",
                    "is_simulated": True,
                    "rights_transfer_effect": False,
                })
                return True

            handler.send_json({"error": f"Unsupported agreement action: {action}"}, 400)
            return True

        # 5b. Initiator-Only Payment Charge (Local Simulation vs Sandbox Provider with Persistent Idempotency)
        if path == "/api/zav/billing/charge":
            agr_id = (payload.get("agreement_id") or "").strip()
            ver = int(payload.get("agreement_version") or payload.get("version") or 1)
            initiator_req = verified_subject(payload.get("initiator_id"))
            amount_cents = int(payload.get("amount_cents", 1500))
            currency = (payload.get("currency") or "EUR").strip().upper()
            pay_mode = (payload.get("payment_mode") or "local_simulation").strip()
            idem_key = (payload.get("idempotency_key") or "").strip() or None
            sandbox_url = (payload.get("sandbox_provider_url") or os.environ.get("OMA_SANDBOX_PSP_URL") or "").strip() or None
            if not agr_id:
                raise ValueError("agreement_id is required")
            agr_chk = conn.execute(
                "SELECT cliente_id, initiator_id FROM agreements WHERE agreement_id=? AND version=?",
                (agr_id, ver),
            ).fetchone()
            if not agr_chk:
                handler.send_json({"error": "Agreement not found"}, 404)
                return True
            if agr_chk["cliente_id"] != client or not has_scoped_client_access(conn, user_auth, client):
                handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                return True
            if agr_chk["initiator_id"] != initiator_req:
                handler.send_json({
                    "error": "Only the agreement initiator can be billed; partner/recipient is always free",
                    "code": "INITIATOR_ONLY_BILLING",
                }, 403)
                return True
            pm = OmaPaymentBillingManager(conn)
            tx = pm.initiate_charge(
                cliente_id=client,
                agreement_id=agr_id,
                agreement_version=ver,
                initiator_id=initiator_req,
                amount_cents=amount_cents,
                currency=currency,
                idempotency_key=idem_key,
                payment_mode=pay_mode,
                sandbox_provider_url=sandbox_url,
            )
            handler.send_json(tx, 200 if tx.get("idempotent_replay") else 201)
            return True

        # 6. Neutral Dispute Rooms & Ledger Settlement Adjustments
        if path == "/api/zav/disputes":
            action = (payload.get("action") or "").strip()
            dm = ZavDisputeManager(conn)
            lm = ZavLedgerSettlementManager(conn)

            if action == "consent":
                party_id = verified_subject(payload.get("party_id"), premium=True)
                ver = (payload.get("consent_version") or "v2026.1").strip()
                dm.register_premium_reachability_consent(party_id, ver, cliente_id=client, actor_user_id=user_auth["user_id"])
                handler.send_json({"ok": True, "party_id": party_id, "consent_version": ver})
                return True

            if action == "open":
                case_id = (payload.get("case_id") or f"DSP-{uuid.uuid4().hex[:8].upper()}").strip()
                initiator_id = verified_subject(payload.get("initiator_id"), premium=True)
                obj_type = (payload.get("object_type") or "work").strip()
                obj_id = (payload.get("object_id") or "").strip()
                right_type = (payload.get("right_type") or "publishing_admin").strip()
                period_from = (payload.get("period_from") or date.today().isoformat()).strip()
                period_to = (payload.get("period_to") or "").strip() or None
                territories = payload.get("territories")
                if isinstance(territories, str):
                    territories = [t.strip().upper() for t in territories.split(",") if t.strip()]
                territories = territories or ["IT"]
                participants = payload.get("participants") or []
                if isinstance(participants, str):
                    participants = [p.strip() for p in participants.split(",") if p.strip()]

                # Automatically discover ALL required participants from registered rights on this object/right/territory/period
                discovered = discover_required_dispute_participants(
                    conn, client, obj_type, obj_id, right_type, territories, period_from, period_to
                )
                merged_participants: List[str] = []
                for p in [initiator_id, *list(participants), *discovered]:
                    if p and p not in merged_participants:
                        merged_participants.append(p)

                ev_bytes = (payload.get("evidence_note") or f"Dispute evidence {case_id}").encode("utf-8")
                case = dm.open_dispute(
                    case_id=case_id,
                    client_id=client,
                    initiator_id=initiator_id,
                    is_initiator_premium=bool(payload.get("is_initiator_premium", True)),
                    object_type=obj_type,
                    object_id=obj_id,
                    right_type=right_type,
                    territories=territories,
                    period_from=period_from,
                    period_to=period_to,
                    disputed_share=float(payload.get("disputed_share", 10.0)),
                    all_interested_parties=merged_participants,
                    evidence_doc_bytes=ev_bytes,
                )
                handler.send_json({
                    "case_id": case.case_id,
                    "status": case.status,
                    "disputed_share": case.disputed_share,
                    "unfrozen_catalog_share": round(100.0 - case.disputed_share, 4),
                    "participants": case.participants,
                    "discovered_from_rights": discovered,
                }, 201)
                return True

            if action == "message":
                case_id = (payload.get("case_id") or "").strip()
                case_chk = conn.execute("SELECT cliente_id FROM zav_dispute_cases WHERE case_id=?", (case_id,)).fetchone()
                if not case_chk:
                    handler.send_json({"error": "Dispute case not found"}, 404)
                    return True
                if case_chk["cliente_id"] != client or not has_scoped_client_access(conn, user_auth, client):
                    handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                    return True
                sender_id = verified_subject(payload.get("sender_id"))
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
                if case_chk["cliente_id"] != client or not has_scoped_client_access(conn, user_auth, client):
                    handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                    return True
                proposer_id = verified_subject(payload.get("proposer_id"))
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
                if case_chk["cliente_id"] != client or not has_scoped_client_access(conn, user_auth, client):
                    handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                    return True
                ver = int(payload.get("version") or 1)
                party_id = verified_subject(payload.get("party_id"))
                res = dm.approve_proposal(case_id, ver, party_id, actor_user_id=user_auth["user_id"])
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
                if case_chk["cliente_id"] != client or not has_scoped_client_access(conn, user_auth, client):
                    handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                    return True
                ver = int(payload.get("version") or 1)
                party_id = verified_subject(payload.get("party_id"))
                reason = (payload.get("reason") or "Terms rejected").strip()
                res = dm.reject_proposal(case_id, ver, party_id, reason)
                handler.send_json(res)
                return True

            if action == "apply_adjustment":
                inst_id = (payload.get("instruction_id") or "").strip()
                riga_id = (payload.get("riga_id") or "").strip()
                accounting_line_id = (payload.get("accounting_line_id") or "").strip()
                inst_chk = conn.execute("SELECT cliente_id FROM zav_adjustment_instructions WHERE instruction_id=?", (inst_id,)).fetchone()
                if not inst_chk:
                    handler.send_json({"error": "Adjustment instruction not found"}, 404)
                    return True
                if inst_chk["cliente_id"] != client or not verify_client_access(user_auth, client, require_write=True):
                    handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                    return True
                if accounting_line_id:
                    res = apply_dispute_instruction_to_accounting_line(conn, client, inst_id, accounting_line_id)
                else:
                    res = lm.apply_adjustment_to_ledger(inst_id, riga_id)
                handler.send_json(res)
                return True

            handler.send_json({"error": f"Unsupported dispute action: {action}"}, 400)
            return True

        # ── MASTER CATALOG RECONCILIATION REVIEW DECISIONS ──
        if path == "/api/zav/reviews/decide":
            if not verify_client_access(user_auth, client, require_write=True) or not is_catalog_operator(conn, user_auth, client):
                handler.send_json({"error": "Catalog operator or Global Admin write access required", "code": "OPERATOR_REQUIRED"}, 403)
                return True
            if not _has_table(conn, "zav_catalog_reviews"):
                handler.send_json({"error": "Review queue table not initialized"}, 404)
                return True
            review_id = str(payload.get("review_id") or "").strip()
            decision = str(payload.get("decision") or "").strip()
            note = str(payload.get("note") or "").strip()[:500]
            if decision not in ("option_1", "option_2", ""):
                handler.send_json({"error": "decision must be 'option_1', 'option_2', or '' to clear"}, 422)
                return True
            row = conn.execute("SELECT * FROM zav_catalog_reviews WHERE review_id=?", (review_id,)).fetchone()
            if not row:
                handler.send_json({"error": f"Review {review_id} not found"}, 404)
                return True
            if row["cliente_id"] != client and not user_auth.get("is_global_admin"):
                handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                return True
            eff_client = row["cliente_id"]
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            with conn:
                if decision:
                    conn.execute(
                        "UPDATE zav_catalog_reviews SET decision=?, decided_by=?, decided_at=?, note=? WHERE review_id=?",
                        (decision, user_auth.get("user_id"), now_iso, note, review_id),
                    )
                else:
                    conn.execute(
                        "UPDATE zav_catalog_reviews SET decision=NULL, decided_by=NULL, decided_at=NULL, note=? WHERE review_id=?",
                        (note, review_id),
                    )
            updated = dict(conn.execute("SELECT * FROM zav_catalog_reviews WHERE review_id=?", (review_id,)).fetchone())
            tot_all = conn.execute("SELECT COUNT(*) FROM zav_catalog_reviews WHERE cliente_id=?", (eff_client,)).fetchone()[0]
            dec_all = conn.execute("SELECT COUNT(*) FROM zav_catalog_reviews WHERE cliente_id=? AND decision IS NOT NULL", (eff_client,)).fetchone()[0]
            handler.send_json({
                "review": updated,
                "summary": {"total": int(tot_all), "decided": int(dec_all), "pending": int(tot_all) - int(dec_all)},
            })
            return True

        # ── CATALOG PLAYLISTS CRUD & ZAV EXPORT ──
        if path == "/api/zav/playlists":
            if not verify_client_access(user_auth, client, require_write=True) or not is_catalog_operator(conn, user_auth, client):
                handler.send_json({"error": "Catalog operator or Global Admin write access required", "code": "OPERATOR_REQUIRED"}, 403)
                return True
            if not _has_table(conn, "zav_playlists"):
                handler.send_json({"error": "Playlists table not initialized"}, 404)
                return True
            action = str(payload.get("action") or "create").strip().lower()
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

            if action == "create":
                title = str(payload.get("title") or "").strip()[:160]
                if not title:
                    handler.send_json({"error": "Playlist title is required"}, 422)
                    return True
                desc = str(payload.get("description") or "").strip()[:1000]
                purpose = str(payload.get("purpose") or "Editorial").strip()[:60]
                rec_ids = [str(x).strip() for x in (payload.get("recording_ids") or []) if str(x).strip()]
                pl_id = "PL-" + uuid.uuid4().hex[:10].upper()
                with conn:
                    conn.execute(
                        "INSERT INTO zav_playlists (playlist_id, cliente_id, title, description, purpose, created_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (pl_id, client, title, desc, purpose, user_auth.get("user_id") or "", now_iso, now_iso),
                    )
                    pos = 1
                    seen = set()
                    for rid in rec_ids:
                        if rid in seen:
                            continue
                        chk = conn.execute("SELECT 1 FROM recordings WHERE cliente_id=? AND registrazione_id=?", (client, rid)).fetchone()
                        if chk:
                            conn.execute(
                                "INSERT INTO zav_playlist_tracks (playlist_id, cliente_id, posizione, registrazione_id) VALUES (?, ?, ?, ?)",
                                (pl_id, client, pos, rid),
                            )
                            seen.add(rid)
                            pos += 1
                created = dict(conn.execute("SELECT * FROM zav_playlists WHERE playlist_id=?", (pl_id,)).fetchone())
                created["track_count"] = pos - 1
                handler.send_json({"playlist": created}, 201)
                return True

            pl_id = str(payload.get("playlist_id") or "").strip()
            existing = conn.execute("SELECT * FROM zav_playlists WHERE playlist_id=?", (pl_id,)).fetchone()
            if not existing:
                handler.send_json({"error": "Playlist not found"}, 404)
                return True
            if existing["cliente_id"] != client and not user_auth.get("is_global_admin"):
                handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                return True
            pl_cli = existing["cliente_id"]

            if action == "update":
                title = str(payload.get("title") or existing["title"]).strip()[:160]
                if not title:
                    handler.send_json({"error": "Playlist title cannot be empty"}, 422)
                    return True
                desc = str(payload.get("description") if payload.get("description") is not None else existing["description"]).strip()[:1000]
                purpose = str(payload.get("purpose") or existing["purpose"]).strip()[:60]
                with conn:
                    conn.execute(
                        "UPDATE zav_playlists SET title=?, description=?, purpose=?, updated_at=? WHERE playlist_id=?",
                        (title, desc, purpose, now_iso, pl_id),
                    )
                    if isinstance(payload.get("recording_ids"), list):
                        conn.execute("DELETE FROM zav_playlist_tracks WHERE playlist_id=?", (pl_id,))
                        pos = 1
                        seen = set()
                        for rid in [str(x).strip() for x in payload["recording_ids"] if str(x).strip()]:
                            if rid in seen:
                                continue
                            if conn.execute("SELECT 1 FROM recordings WHERE cliente_id=? AND registrazione_id=?", (pl_cli, rid)).fetchone():
                                conn.execute(
                                    "INSERT INTO zav_playlist_tracks (playlist_id, cliente_id, posizione, registrazione_id) VALUES (?, ?, ?, ?)",
                                    (pl_id, pl_cli, pos, rid),
                                )
                                seen.add(rid)
                                pos += 1
                updated = dict(conn.execute("SELECT * FROM zav_playlists WHERE playlist_id=?", (pl_id,)).fetchone())
                updated["track_count"] = conn.execute("SELECT COUNT(*) FROM zav_playlist_tracks WHERE playlist_id=?", (pl_id,)).fetchone()[0]
                handler.send_json({"playlist": updated})
                return True

            if action == "add_tracks":
                rec_ids = [str(x).strip() for x in (payload.get("recording_ids") or []) if str(x).strip()]
                if not rec_ids:
                    handler.send_json({"error": "recording_ids is required"}, 422)
                    return True
                added = 0
                with conn:
                    cur_max = conn.execute("SELECT COALESCE(MAX(posizione), 0) FROM zav_playlist_tracks WHERE playlist_id=?", (pl_id,)).fetchone()[0]
                    already = {r[0] for r in conn.execute("SELECT registrazione_id FROM zav_playlist_tracks WHERE playlist_id=?", (pl_id,)).fetchall()}
                    pos = int(cur_max) + 1
                    for rid in rec_ids:
                        if rid in already:
                            continue
                        if conn.execute("SELECT 1 FROM recordings WHERE cliente_id=? AND registrazione_id=?", (pl_cli, rid)).fetchone():
                            conn.execute(
                                "INSERT INTO zav_playlist_tracks (playlist_id, cliente_id, posizione, registrazione_id) VALUES (?, ?, ?, ?)",
                                (pl_id, pl_cli, pos, rid),
                            )
                            already.add(rid)
                            pos += 1
                            added += 1
                    conn.execute("UPDATE zav_playlists SET updated_at=? WHERE playlist_id=?", (now_iso, pl_id))
                tot_trks = conn.execute("SELECT COUNT(*) FROM zav_playlist_tracks WHERE playlist_id=?", (pl_id,)).fetchone()[0]
                handler.send_json({"playlist_id": pl_id, "added": added, "track_count": int(tot_trks)})
                return True

            if action == "remove_track":
                rid = str(payload.get("registrazione_id") or "").strip()
                with conn:
                    conn.execute("DELETE FROM zav_playlist_tracks WHERE playlist_id=? AND registrazione_id=?", (pl_id, rid))
                    rem = [r[0] for r in conn.execute("SELECT registrazione_id FROM zav_playlist_tracks WHERE playlist_id=? ORDER BY posizione", (pl_id,)).fetchall()]
                    conn.execute("DELETE FROM zav_playlist_tracks WHERE playlist_id=?", (pl_id,))
                    for i, xrid in enumerate(rem, 1):
                        conn.execute(
                            "INSERT INTO zav_playlist_tracks (playlist_id, cliente_id, posizione, registrazione_id) VALUES (?, ?, ?, ?)",
                            (pl_id, pl_cli, i, xrid),
                        )
                    conn.execute("UPDATE zav_playlists SET updated_at=? WHERE playlist_id=?", (now_iso, pl_id))
                handler.send_json({"playlist_id": pl_id, "track_count": len(rem)})
                return True

            if action == "reorder":
                rec_ids = [str(x).strip() for x in (payload.get("recording_ids") or []) if str(x).strip()]
                with conn:
                    notes_map = {
                        r[0]: r[1]
                        for r in conn.execute("SELECT registrazione_id, note FROM zav_playlist_tracks WHERE playlist_id=?", (pl_id,)).fetchall()
                    }
                    conn.execute("DELETE FROM zav_playlist_tracks WHERE playlist_id=?", (pl_id,))
                    pos = 1
                    seen = set()
                    for rid in rec_ids:
                        if rid in seen or rid not in notes_map:
                            continue
                        conn.execute(
                            "INSERT INTO zav_playlist_tracks (playlist_id, cliente_id, posizione, registrazione_id, note) VALUES (?, ?, ?, ?, ?)",
                            (pl_id, pl_cli, pos, rid, notes_map[rid]),
                        )
                        seen.add(rid)
                        pos += 1
                    conn.execute("UPDATE zav_playlists SET updated_at=? WHERE playlist_id=?", (now_iso, pl_id))
                handler.send_json({"playlist_id": pl_id, "track_count": pos - 1})
                return True

            if action == "delete":
                with conn:
                    conn.execute("DELETE FROM zav_playlist_tracks WHERE playlist_id=?", (pl_id,))
                    conn.execute("DELETE FROM zav_playlists WHERE playlist_id=?", (pl_id,))
                handler.send_json({"deleted": True, "playlist_id": pl_id})
                return True

            handler.send_json({"error": f"Unsupported playlist action: {action}"}, 400)
            return True

        if path == "/api/zav/playlists/export-zav":
            if not verify_client_access(user_auth, client, require_write=True) or not is_catalog_operator(conn, user_auth, client):
                handler.send_json({"error": "Catalog operator or Global Admin write access required", "code": "OPERATOR_REQUIRED"}, 403)
                return True
            pl_id = str(payload.get("playlist_id") or "").strip()
            pkg_type = str(payload.get("package_type") or "light").strip().lower()
            if pkg_type not in ("light", "full"):
                handler.send_json({"error": "Playlist ZAV export supports package_type 'light' (.zavlight) or 'full' (.zav)"}, 422)
                return True
            recipient = str(payload.get("recipient") or "PARTNER-PLAYLIST").strip()[:80]
            territory = str(payload.get("territory") or "WW").strip().upper()[:5]
            pl = conn.execute("SELECT * FROM zav_playlists WHERE playlist_id=?", (pl_id,)).fetchone()
            if not pl:
                handler.send_json({"error": "Playlist not found"}, 404)
                return True
            if pl["cliente_id"] != client and not user_auth.get("is_global_admin"):
                handler.send_json({"error": "Tenant isolation block", "code": "TENANT_ISOLATION_BLOCK"}, 403)
                return True
            pl_cli = pl["cliente_id"]
            trks = _rows(conn.execute(
                """SELECT pt.posizione, pt.note, r.*
                   FROM zav_playlist_tracks pt
                   JOIN recordings r ON r.registrazione_id = pt.registrazione_id AND r.cliente_id = pt.cliente_id
                   WHERE pt.playlist_id = ?
                   ORDER BY pt.posizione""",
                (pl_id,),
            ))
            if not trks:
                handler.send_json({"error": "Cannot export an empty playlist. Add at least one track first."}, 422)
                return True

            rec_ids = [t["registrazione_id"] for t in trks]
            q_r = ",".join("?" for _ in rec_ids)
            works_rows = _rows(conn.execute(
                f"""SELECT DISTINCT w.*
                    FROM recording_works rw
                    JOIN works w ON w.opera_id = rw.opera_id AND w.cliente_id = rw.cliente_id
                    WHERE rw.cliente_id = ? AND rw.registrazione_id IN ({q_r})""",
                [pl_cli, *rec_ids],
            ))
            rel_rows = _rows(conn.execute(
                f"""SELECT DISTINCT u.*
                    FROM tracklist tl
                    JOIN releases u ON u.uscita_id = tl.uscita_id AND u.cliente_id = tl.cliente_id
                    WHERE tl.cliente_id = ? AND tl.registrazione_id IN ({q_r})""",
                [pl_cli, *rec_ids],
            ))
            dsp_rows = _rows(conn.execute(
                f"""SELECT entity_type, entity_id, dsp_name, url, external_id
                    FROM zav_dsp_links
                    WHERE cliente_id = ? AND entity_type = 'recording' AND entity_id IN ({q_r}) AND status = 'active'""",
                [pl_cli, *rec_ids],
            )) if _has_table(conn, "zav_dsp_links") else []
            cred_rows = _rows(conn.execute(
                f"""SELECT registrazione_id, contributor_name, role, ipi_code, sequence_no
                    FROM zav_recording_credits
                    WHERE cliente_id = ? AND registrazione_id IN ({q_r})
                    ORDER BY registrazione_id, sequence_no""",
                [pl_cli, *rec_ids],
            )) if _has_table(conn, "zav_recording_credits") else []

            work_ids = [w["opera_id"] for w in works_rows]
            cwr_shares = []
            cwr_payload_txt = ""
            if work_ids:
                q_w = ",".join("?" for _ in work_ids)
                cwr_shares = _rows(conn.execute(
                    f"""SELECT ci.opera_id, ci.soggetto_id, s.nome_fittizio AS party_name, s.ipi_code AS ipi,
                               ci.role, ci.basis, ci.territory, ci.pr, ci.mr, ci.sr
                        FROM cwr_interests ci
                        LEFT JOIN subjects s ON s.soggetto_id = ci.soggetto_id
                        WHERE ci.cliente_id = ? AND ci.opera_id IN ({q_w})
                        ORDER BY ci.opera_id, ci.id""",
                    [pl_cli, *work_ids],
                ))
                try:
                    cwr_res = build_cwr_v22_payload(
                        conn, pl_cli, work_ids, sender_ipi="01003544217", sender_name="OMA CATALOG", recipient_society="SIAE"
                    )
                    cwr_payload_txt = cwr_res.get("content") or ""
                except Exception:
                    cwr_payload_txt = ""

            # Resolve optional audio masters for Full .zav export and cover art for offline public display
            audio_assets = {}
            temp_audio_paths = []
            tracks_without_master = []
            public_files = {}
            authorized_covers = []
            seen_cover_ids = set()
            for t in trks:
                rid = t["registrazione_id"]
                if pkg_type == "full":
                    try:
                        ename, fpath, is_tmp = _catalog_audio_path(conn, db_path, pl_cli, rid)
                        audio_assets[ename] = fpath
                        if is_tmp:
                            temp_audio_paths.append(fpath)
                    except Exception:
                        tracks_without_master.append(rid)
                # Collect track artwork into public/covers/ when available
                art = current(conn, "recording", rid, pl_cli, "artwork")
                if art and art["file_id"] not in seen_cover_ids:
                    try:
                        cpath, c_tmp = resolve_original_file(db_path, art)
                        try:
                            cbytes = cpath.read_bytes()
                        finally:
                            if c_tmp:
                                cpath.unlink(missing_ok=True)
                        arc_name = f"public/covers/{art['file_id']}.jpg"
                        public_files[arc_name] = cbytes
                        authorized_covers.append({
                            "entity_type": "recording",
                            "entity_id": rid,
                            "file_id": art["file_id"],
                            "archive_path": arc_name,
                            "sha256": hashlib.sha256(cbytes).hexdigest(),
                            "bytes": len(cbytes),
                        })
                        seen_cover_ids.add(art["file_id"])
                    except Exception:
                        pass

            if pkg_type == "full" and not audio_assets:
                handler.send_json({
                    "error": "No uploaded WAV/FLAC master audio files found for tracks in this playlist. Use .zavlight for metadata-only playlist delivery.",
                    "code": "NO_MASTERS_FOR_FULL_PLAYLIST",
                }, 409)
                return True

            pkg_id = f"ZAV-PL-{pl_id.replace('PL-', '')}"
            prev_row = conn.execute(
                "SELECT MAX(revision) FROM package_snapshots WHERE package_id=?", (pkg_id,)
            ).fetchone()
            prev_rev = int(prev_row[0]) if prev_row and prev_row[0] is not None else None
            rev = (prev_rev + 1) if prev_rev is not None else 1

            public_manifest = {
                "format": "oma-zav-playlist-v1",
                "playlist": {
                    "playlist_id": pl_id,
                    "title": pl["title"],
                    "description": pl["description"],
                    "purpose": pl["purpose"],
                    "track_count": len(trks),
                    "total_duration_sec": sum(int(t.get("durata_sec") or 0) for t in trks),
                },
                "recipient": recipient,
                "territory": territory,
                "recordings": [
                    {
                        "disco": 1,
                        "posizione": int(t["posizione"]),
                        "registrazione_id": t["registrazione_id"],
                        "isrc": t["isrc_normalized"],
                        "titolo": t["titolo"],
                        "artista": t["artista_nome"],
                        "durata_sec": int(t["durata_sec"] or 0),
                        "etichetta": t["etichetta"],
                        "anno": t["anno"],
                        "note": t["note"],
                    }
                    for t in trks
                ],
                "releases": [
                    {"uscita_id": u["uscita_id"], "titolo": u["titolo"], "upc_ean": u["upc_ean"], "formato": u["formato"], "data_uscita": u["data_uscita"]}
                    for u in rel_rows
                ],
                "works": [
                    {"opera_id": w["opera_id"], "titolo": w["titolo"], "iswc_test": w["iswc_test"]}
                    for w in works_rows
                ],
                "authorized_covers": authorized_covers,
                "dsp_links": dsp_rows,
            }
            private_payload = {
                "playlist_id": pl_id,
                "playlist_title": pl["title"],
                "recording_credits": cred_rows,
                "cwr_interests": cwr_shares,
                "cwr_v22_batch": cwr_payload_txt,
                "masters_embedded": sorted(audio_assets.keys()),
                "tracks_without_master": tracks_without_master,
            }

            spool_dir = _get_zav_spool_dir(db_path)
            ext = ".zav" if pkg_type == "full" else ".zavlight"
            final_path = spool_dir / f"{pkg_id}_rev{rev}{ext}"
            out_path = spool_dir / f".{pkg_id}_rev{rev}.tmp{ext}"
            try:
                packager = ZavPackager(_get_key_service(), conn)
                emitted = packager.emit_package(
                    package_id=pkg_id,
                    revision=rev,
                    previous_revision=prev_rev,
                    client_id=pl_cli,
                    package_type=pkg_type,
                    public_manifest=public_manifest,
                    private_payload=private_payload,
                    audio_assets=audio_assets,
                    output_path=out_path,
                    public_files=public_files or None,
                )
                os.replace(out_path, final_path)
                out_path = None
            finally:
                for tp in temp_audio_paths:
                    try:
                        tp.unlink(missing_ok=True)
                    except Exception:
                        pass

            pkg_sha = hash_file_chunked(final_path)
            bsize = final_path.stat().st_size
            with conn:
                conn.execute(
                    """INSERT OR REPLACE INTO zav_package_artifacts (
                        package_id, revision, cliente_id, package_type, recipient,
                        release_ids_json, work_ids_json, public_manifest_json, receipts_json,
                        file_path, byte_size
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        pkg_id,
                        rev,
                        pl_cli,
                        pkg_type,
                        recipient,
                        json.dumps([u["uscita_id"] for u in rel_rows]),
                        json.dumps(work_ids),
                        json.dumps(public_manifest),
                        json.dumps([]),
                        str(final_path),
                        bsize,
                    ),
                )
            handler.send_json({
                "package_id": pkg_id,
                "revision": rev,
                "package_type": pkg_type,
                "playlist_id": pl_id,
                "byte_size": bsize,
                "package_sha256": pkg_sha,
                "key_id": emitted.get("key_id"),
                "masters_embedded": len(audio_assets),
                "tracks_without_master": len(tracks_without_master),
                "download_endpoint": f"/api/zav/packages/{urllib.parse.quote(pkg_id)}/{rev}/download",
            }, 201)
            return True

    except MainnetForbiddenError as exc:
        handler.send_json({"error": str(exc), "code": "MAINNET_FORBIDDEN"}, 403)
        return True
    except EvmRpcRevertError as exc:
        handler.send_json({"error": str(exc), "code": "EVM_RPC_REVERT"}, 422)
        return True
    except EvmRpcError as exc:
        handler.send_json({"error": str(exc), "code": "EVM_RPC_ERROR"}, 502)
        return True
    except PermissionError as exc:
        handler.send_json({"error": str(exc), "code": "PERMISSION_DENIED"}, 403)
        return True
    except (ValueError, KeyError, BadZipFile) as exc:
        handler.send_json({"error": str(exc), "code": "VALIDATION_ERROR"}, 422)
        return True
    except sqlite3.IntegrityError as exc:
        handler.send_json({"error": f"Database constraint check failed: {exc}", "code": "INTEGRITY_ERROR"}, 409)
        return True
    except FileExistsError as exc:
        handler.send_json({"error": str(exc), "code": "IMMUTABLE_CONFLICT"}, 409)
        return True
    except RuntimeError as exc:
        handler.send_json({"error": str(exc), "code": "CONFLICT_ERROR"}, 409)
        return True
    finally:
        conn.close()
        if out_path is not None:
            out_path.unlink(missing_ok=True)

    return False


def handle_sandbox_payment_webhook(handler, raw_body: bytes, db_path: str) -> bool:
    """HMAC-SHA256 authenticated webhook receiver for Sandbox Payment Provider callbacks."""
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=rw", uri=True)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    try:
        sig = handler.headers.get("X-OMA-Sandbox-Signature", "")
        pm = OmaPaymentBillingManager(conn)
        code, resp = pm.receive_webhook(raw_body, sig)
        handler.send_json(resp, code)
        return True
    except Exception as exc:
        handler.send_json({"ok": False, "error": f"Webhook processing error: {exc}", "code": "WEBHOOK_ERROR"}, 500)
        return True
    finally:
        conn.close()
