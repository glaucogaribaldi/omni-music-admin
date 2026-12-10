"""
P1 Block 5: Real Partner/Society DPID & IPI Identities, Recording Credits, Authorized Cover Art,
DSP Links, Multi-Release Master Sharing (2 UPCs -> 1 Master), and Idempotent Round-Trip ZAV Import
with Distinct XSD, CWR, and Partner Acceptance Outcomes.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Dict, List, Optional, Set, Tuple
import uuid
from zipfile import ZipFile

from access_control import is_catalog_operator
from contracts_accounting import get_server_utc_now
from distribution import current
from zav.adapters import (
    compute_sha256,
    validate_cwr_payload,
    validate_ern_xml,
)
from zav.packager import ZavKeyService, verify_archive

REAL_DPID_RE = re.compile(r"^PADPIDA[0-9A-Z]{10,18}$")
REAL_IPI_RE = re.compile(r"^[0-9]{11}$")
PLACEHOLDER_DPID_TOKENS = ("TEST", "DUMMY", "EXAMPLE", "PLACEHOLDER", "00000000")
PLACEHOLDER_IPIS = {"00123456789", "00000000000", "12345678901", "99999999999"}

DDEX_AVS_CONTRIBUTOR_ROLES = {
    "Arranger",
    "Composer",
    "Lyricist",
    "MasteringEngineer",
    "MixingEngineer",
    "Performer",
    "AssociatedPerformer",
    "StudioPersonnel",
    "MusicPublisher",
    "Author",
    "Adapter",
    "Translator",
}


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
    )


def is_real_dpid(dpid: str) -> bool:
    val = (dpid or "").strip().upper()
    if not REAL_DPID_RE.fullmatch(val):
        return False
    return not any(tok in val for tok in PLACEHOLDER_DPID_TOKENS)


def is_real_ipi(ipi: str) -> bool:
    val = re.sub(r"[^0-9]", "", (ipi or "").strip())
    if not REAL_IPI_RE.fullmatch(val):
        return False
    return val not in PLACEHOLDER_IPIS


def map_ddex_contributor_role(role: str) -> Tuple[str, Optional[str]]:
    clean = (role or "").strip()
    if clean in DDEX_AVS_CONTRIBUTOR_ROLES:
        return clean, None
    aliases = {
        "mixer": ("MixingEngineer", None),
        "mixing": ("MixingEngineer", None),
        "mastering": ("MasteringEngineer", None),
        "composer": ("Composer", None),
        "lyricist": ("Lyricist", None),
        "arranger": ("Arranger", None),
        "performer": ("Performer", None),
    }
    if clean.lower() in aliases:
        return aliases[clean.lower()]
    return "UserDefined", clean or "Contributor"


def configure_partner_identity(
    conn: sqlite3.Connection,
    client_id: str,
    role: str,
    code: str,
    legal_name: str,
    dpid: Optional[str] = None,
    ipi_name_number: Optional[str] = None,
    cisac_society_code: Optional[str] = None,
    isni: Optional[str] = None,
    require_real: bool = True,
) -> Dict[str, Any]:
    role_clean = (role or "").strip().lower()
    if role_clean not in ("sender", "society", "partner", "dsp"):
        raise ValueError("role must be sender, society, partner, or dsp")
    code_clean = (code or "").strip().upper()
    name_clean = (legal_name or "").strip()
    if not code_clean or not name_clean:
        raise ValueError("code and legal_name are required")

    dpid_clean = (dpid or "").strip().upper() or None
    ipi_clean = re.sub(r"[^0-9]", "", (ipi_name_number or "").strip()) or None
    soc_clean = (cisac_society_code or "").strip().zfill(3) if cisac_society_code else None
    isni_clean = re.sub(r"[^0-9X]", "", (isni or "").strip().upper()) or None

    if require_real:
        if role_clean in ("sender", "partner", "dsp"):
            if not dpid_clean or not is_real_dpid(dpid_clean):
                raise ValueError(
                    f"Real DDEX DPID required for {role_clean} '{code_clean}' (e.g. PADPIDA2026010101A; test placeholders forbidden)"
                )
        if role_clean in ("sender", "society"):
            if role_clean == "sender" and (not ipi_clean or not is_real_ipi(ipi_clean)):
                raise ValueError(
                    f"Real 11-digit CISAC IPI required for sender '{code_clean}' (placeholder IPIs forbidden)"
                )
            if role_clean == "society" and (not soc_clean or not re.fullmatch(r"\d{3}", soc_clean)):
                raise ValueError(f"Real 3-digit CISAC society code required for society '{code_clean}'")
        if ipi_clean and not is_real_ipi(ipi_clean):
            raise ValueError(f"Invalid or placeholder IPI: {ipi_clean}")
        if dpid_clean and not is_real_dpid(dpid_clean):
            raise ValueError(f"Invalid or placeholder DPID: {dpid_clean}")

    identity_id = f"PID-{uuid.uuid4().hex[:10].upper()}"
    with conn:
        existing = conn.execute(
            "SELECT identity_id FROM zav_partner_identities WHERE cliente_id=? AND role=? AND code=?",
            (client_id, role_clean, code_clean),
        ).fetchone()
        if existing:
            identity_id = existing["identity_id"]
            conn.execute(
                """UPDATE zav_partner_identities
                   SET legal_name=?, dpid=?, ipi_name_number=?, cisac_society_code=?, isni=?, active=1
                   WHERE identity_id=?""",
                (name_clean, dpid_clean, ipi_clean, soc_clean, isni_clean, identity_id),
            )
        else:
            conn.execute(
                """INSERT INTO zav_partner_identities (
                    identity_id, cliente_id, role, code, legal_name,
                    dpid, ipi_name_number, cisac_society_code, isni, active
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)""",
                (identity_id, client_id, role_clean, code_clean, name_clean, dpid_clean, ipi_clean, soc_clean, isni_clean),
            )
    return dict(
        conn.execute("SELECT * FROM zav_partner_identities WHERE identity_id=?", (identity_id,)).fetchone()
    )


def resolve_destination_identities(
    conn: sqlite3.Connection,
    client_id: str,
    recipient_code: Optional[str] = None,
    society_code: Optional[str] = None,
    sender_dpid_override: Optional[str] = None,
    recipient_dpid_override: Optional[str] = None,
    sender_ipi_override: Optional[str] = None,
    sender_name_override: Optional[str] = None,
    require_real: bool = False,
    strict_configured: bool = False,
) -> Dict[str, Any]:
    sender_row = None
    partner_row = None
    society_row = None
    if _has_table(conn, "zav_partner_identities"):
        sender_row = conn.execute(
            "SELECT * FROM zav_partner_identities WHERE cliente_id=? AND role='sender' AND active=1 ORDER BY created_at DESC LIMIT 1",
            (client_id,),
        ).fetchone()
        if recipient_code:
            partner_row = conn.execute(
                "SELECT * FROM zav_partner_identities WHERE cliente_id=? AND role IN ('partner','dsp') AND code=? AND active=1 LIMIT 1",
                (client_id, recipient_code.strip().upper()),
            ).fetchone()
        if society_code:
            society_row = conn.execute(
                "SELECT * FROM zav_partner_identities WHERE cliente_id=? AND role='society' AND (code=? OR cisac_society_code=?) AND active=1 LIMIT 1",
                (client_id, society_code.strip().upper(), society_code.strip().zfill(3)),
            ).fetchone()

    if strict_configured:
        # EXTERNAL_VERIFIED BINDING: Messages MUST use configured active identities in zav_partner_identities.
        # Request-level DPID/IPI/name overrides CANNOT supersede configured values!
        if not sender_row:
            raise ValueError("Configured active sender identity required in zav_partner_identities for external_verified")
        if not partner_row:
            raise ValueError(
                f"Configured active partner/DSP identity required in zav_partner_identities for '{recipient_code or ''}'"
            )
        cfg_sender_dpid = (sender_row["dpid"] or "").strip().upper()
        cfg_sender_ipi = (sender_row["ipi_name_number"] or "").strip()
        cfg_sender_name = (sender_row["legal_name"] or "").strip()
        cfg_partner_dpid = (partner_row["dpid"] or "").strip().upper()

        if sender_dpid_override and sender_dpid_override.strip().upper() != cfg_sender_dpid:
            raise ValueError(
                f"IDENTITY_OVERRIDE_FORBIDDEN: sender_dpid override '{sender_dpid_override}' does not match configured sender DPID '{cfg_sender_dpid}'"
            )
        if recipient_dpid_override and recipient_dpid_override.strip().upper() != cfg_partner_dpid:
            raise ValueError(
                f"IDENTITY_OVERRIDE_FORBIDDEN: recipient_dpid override '{recipient_dpid_override}' does not match configured partner DPID '{cfg_partner_dpid}'"
            )
        if sender_ipi_override and sender_ipi_override.strip() != cfg_sender_ipi:
            raise ValueError(
                f"IDENTITY_OVERRIDE_FORBIDDEN: sender_ipi override '{sender_ipi_override}' does not match configured sender IPI '{cfg_sender_ipi}'"
            )
        if sender_name_override and sender_name_override.strip() != cfg_sender_name:
            raise ValueError(
                f"IDENTITY_OVERRIDE_FORBIDDEN: sender_name override '{sender_name_override}' does not match configured sender legal_name '{cfg_sender_name}'"
            )

        sender_dpid = cfg_sender_dpid
        sender_ipi = cfg_sender_ipi
        sender_name = cfg_sender_name
        recipient_dpid = cfg_partner_dpid
        recipient_ipi = (partner_row["ipi_name_number"] or "").strip() or None
        recipient_name = (partner_row["legal_name"] or "").strip() or (recipient_code or "PARTNER-DEFAULT")
    else:
        sender_dpid = (sender_dpid_override or (sender_row["dpid"] if sender_row else None) or "PADPIDAOMATEST").strip().upper()
        sender_ipi = (sender_ipi_override or (sender_row["ipi_name_number"] if sender_row else None) or "00123456789").strip()
        sender_name = (sender_name_override or (sender_row["legal_name"] if sender_row else None) or "OMA SOVEREIGN PUBLISHING").strip()
        recipient_dpid = (recipient_dpid_override or (partner_row["dpid"] if partner_row else None) or "PADPIDADSPTEST").strip().upper()
        recipient_ipi = (partner_row["ipi_name_number"] if partner_row else None) or None
        recipient_name = (partner_row["legal_name"] if partner_row else None) or (recipient_code or "PARTNER-DEFAULT")

    soc_code = (
        (society_row["cisac_society_code"] if society_row else None)
        or (society_code or "SIAE")
    ).strip().upper()
    soc_name = (society_row["legal_name"] if society_row else None) or (society_code or "SIAE")

    if require_real or strict_configured:
        if not is_real_dpid(sender_dpid):
            raise ValueError(f"Real sender DPID required (got '{sender_dpid}')")
        if not is_real_dpid(recipient_dpid):
            raise ValueError(f"Real partner/recipient DPID required (got '{recipient_dpid}')")
        if not is_real_ipi(sender_ipi):
            raise ValueError(f"Real 11-digit sender IPI required (got '{sender_ipi}')")

    return {
        "sender_dpid": sender_dpid,
        "sender_ipi": sender_ipi,
        "sender_name": sender_name,
        "sender_isni": sender_row["isni"] if sender_row else None,
        "recipient_code": (recipient_code or "PARTNER-DEFAULT").strip(),
        "recipient_dpid": recipient_dpid,
        "recipient_ipi": recipient_ipi,
        "recipient_name": recipient_name,
        "recipient_society": soc_code,
        "recipient_society_name": soc_name,
    }


def register_recording_credit(
    conn: sqlite3.Connection,
    client_id: str,
    recording_id: str,
    contributor_name: str,
    role: str,
    soggetto_id: Optional[str] = None,
    ipi_code: Optional[str] = None,
    isni: Optional[str] = None,
    sequence_no: int = 1,
) -> Dict[str, Any]:
    if not conn.execute(
        "SELECT 1 FROM recordings WHERE cliente_id=? AND registrazione_id=?", (client_id, recording_id)
    ).fetchone():
        raise ValueError(f"Recording {recording_id} not found in client {client_id}")
    name = (contributor_name or "").strip()
    role_clean = (role or "").strip()
    if not name or not role_clean:
        raise ValueError("contributor_name and role are required")
    ipi_clean = re.sub(r"[^0-9]", "", (ipi_code or "").strip()) or None
    if ipi_clean and not REAL_IPI_RE.fullmatch(ipi_clean):
        raise ValueError(f"IPI must be 11 digits (got '{ipi_code}')")
    isni_clean = re.sub(r"[^0-9X]", "", (isni or "").strip().upper()) or None

    with conn:
        existing = conn.execute(
            """SELECT credit_id FROM zav_recording_credits
               WHERE cliente_id=? AND registrazione_id=? AND contributor_name=? AND role=?""",
            (client_id, recording_id, name, role_clean),
        ).fetchone()
        if existing:
            cid = existing["credit_id"]
            conn.execute(
                """UPDATE zav_recording_credits
                   SET soggetto_id=?, ipi_code=?, isni=?, sequence_no=?
                   WHERE credit_id=?""",
                (soggetto_id, ipi_clean, isni_clean, int(sequence_no), cid),
            )
        else:
            cid = f"CRD-{uuid.uuid4().hex[:10].upper()}"
            conn.execute(
                """INSERT INTO zav_recording_credits (
                    credit_id, cliente_id, registrazione_id, soggetto_id,
                    contributor_name, role, ipi_code, isni, sequence_no
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (cid, client_id, recording_id, soggetto_id, name, role_clean, ipi_clean, isni_clean, int(sequence_no)),
            )
    return dict(conn.execute("SELECT * FROM zav_recording_credits WHERE credit_id=?", (cid,)).fetchone())


def register_dsp_link(
    conn: sqlite3.Connection,
    client_id: str,
    entity_type: str,
    entity_id: str,
    dsp_name: str,
    url: str,
    external_id: Optional[str] = None,
) -> Dict[str, Any]:
    et = (entity_type or "").strip().lower()
    if et not in ("release", "recording"):
        raise ValueError("entity_type must be 'release' or 'recording'")
    table, col = ("releases", "uscita_id") if et == "release" else ("recordings", "registrazione_id")
    if not conn.execute(f"SELECT 1 FROM {table} WHERE cliente_id=? AND {col}=?", (client_id, entity_id)).fetchone():
        raise ValueError(f"{et} {entity_id} not found in client {client_id}")
    dsp = (dsp_name or "").strip()
    u = (url or "").strip()
    if not dsp or not u.startswith("https://"):
        raise ValueError("dsp_name and an https:// URL are required")
    with conn:
        existing = conn.execute(
            """SELECT link_id FROM zav_dsp_links
               WHERE cliente_id=? AND entity_type=? AND entity_id=? AND dsp_name=?""",
            (client_id, et, entity_id, dsp),
        ).fetchone()
        if existing:
            lid = existing["link_id"]
            conn.execute(
                "UPDATE zav_dsp_links SET url=?, external_id=?, status='active' WHERE link_id=?",
                (u, external_id, lid),
            )
        else:
            lid = f"DSP-{uuid.uuid4().hex[:10].upper()}"
            conn.execute(
                """INSERT INTO zav_dsp_links (
                    link_id, cliente_id, entity_type, entity_id, dsp_name, url, external_id, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'active')""",
                (lid, client_id, et, entity_id, dsp, u, external_id),
            )
    return dict(conn.execute("SELECT * FROM zav_dsp_links WHERE link_id=?", (lid,)).fetchone())


def authorize_artwork(
    conn: sqlite3.Connection,
    client_id: str,
    entity_type: str,
    entity_id: str,
    file_id: str,
    rights_holder_id: str,
    evidence_sha256: str,
    territories: str = "WORLDWIDE",
) -> Dict[str, Any]:
    et = (entity_type or "").strip().lower()
    if et not in ("release", "recording"):
        raise ValueError("entity_type must be 'release' or 'recording'")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", (evidence_sha256 or "").strip()):
        raise ValueError("Valid 64-hex evidence_sha256 required for artwork authorization")
    mf = conn.execute(
        "SELECT file_id, kind FROM media_files WHERE cliente_id=? AND file_id=? AND kind='artwork'",
        (client_id, file_id),
    ).fetchone()
    if not mf:
        raise ValueError(f"Artwork file {file_id} not found in client {client_id}")
    terr_clean = (territories or "WORLDWIDE").strip().upper()
    with conn:
        existing = conn.execute(
            """SELECT auth_id FROM zav_artwork_authorizations
               WHERE cliente_id=? AND entity_type=? AND entity_id=? AND file_id=?""",
            (client_id, et, entity_id, file_id),
        ).fetchone()
        if existing:
            aid = existing["auth_id"]
            conn.execute(
                """UPDATE zav_artwork_authorizations
                   SET rights_holder_id=?, territories=?, status='authorized', evidence_sha256=?,
                       authorized_at=datetime('now')
                   WHERE auth_id=?""",
                (rights_holder_id, terr_clean, evidence_sha256.lower(), aid),
            )
        else:
            aid = f"ARTAUTH-{uuid.uuid4().hex[:10].upper()}"
            conn.execute(
                """INSERT INTO zav_artwork_authorizations (
                    auth_id, cliente_id, entity_type, entity_id, file_id,
                    rights_holder_id, territories, status, evidence_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'authorized', ?)""",
                (aid, client_id, et, entity_id, file_id, rights_holder_id, terr_clean, evidence_sha256.lower()),
            )
    return dict(conn.execute("SELECT * FROM zav_artwork_authorizations WHERE auth_id=?", (aid,)).fetchone())


def revoke_artwork_authorization(
    conn: sqlite3.Connection,
    client_id: str,
    entity_type: str,
    entity_id: str,
    file_id: str,
) -> Dict[str, Any]:
    with conn:
        cur = conn.execute(
            """UPDATE zav_artwork_authorizations
               SET status='revoked'
               WHERE cliente_id=? AND entity_type=? AND entity_id=? AND file_id=?""",
            (client_id, entity_type, entity_id, file_id),
        )
    if cur.rowcount == 0:
        raise ValueError("Artwork authorization record not found")
    return {
        "revoked": True,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "file_id": file_id,
        "package_revoked": False,
        "historical_archives_preserved": True,
        "next_action": "New public distribution of revisions embedding this artwork is halted; emit a replacement revision with omit_revoked_artwork=true or with newly authorized artwork.",
    }


def resolve_authorized_cover(
    conn: sqlite3.Connection,
    client_id: str,
    entity_type: str,
    entity_id: str,
    territory: str = "IT",
    require_authorization: bool = False,
    omit_revoked_artwork: bool = False,
) -> Optional[Dict[str, Any]]:
    """Checks current uploaded cover art and verifies artwork authorization when required or recorded.
    When omit_revoked_artwork=True, returns None if the current cover is revoked so the issuer can
    emit a clean replacement revision without image while preserving fail-closed 403 by default."""
    if not _has_table(conn, "media_files"):
        if require_authorization:
            raise PermissionError(f"ARTWORK_NOT_AUTHORIZED: no authorized cover art for {entity_type} {entity_id}")
        return None
    art = current(conn, entity_type, entity_id, client_id, "artwork")
    if not art:
        if require_authorization:
            raise PermissionError(f"ARTWORK_NOT_AUTHORIZED: missing cover art for {entity_type} {entity_id}")
        return None

    terr = (territory or "IT").strip().upper()
    if _has_table(conn, "zav_artwork_authorizations"):
        auth_row = conn.execute(
            """SELECT * FROM zav_artwork_authorizations
               WHERE cliente_id=? AND entity_type=? AND entity_id=? AND file_id=?""",
            (client_id, entity_type, entity_id, art["file_id"]),
        ).fetchone()
        if auth_row:
            if auth_row["status"] != "authorized":
                if omit_revoked_artwork and auth_row["status"] == "revoked":
                    return None
                raise PermissionError(
                    f"ARTWORK_NOT_AUTHORIZED: cover art {art['file_id']} for {entity_type} {entity_id} is {auth_row['status']}"
                )
            terrs = {t.strip().upper() for t in (auth_row["territories"] or "").split(",") if t.strip()}
            if "WORLDWIDE" not in terrs and terr not in terrs:
                raise PermissionError(
                    f"ARTWORK_NOT_AUTHORIZED: cover art {art['file_id']} not authorized for territory {terr}"
                )
            art["authorization"] = dict(auth_row)
            return art
        elif require_authorization:
            raise PermissionError(
                f"ARTWORK_NOT_AUTHORIZED: cover art {art['file_id']} for {entity_type} {entity_id} lacks explicit authorization"
            )
    elif require_authorization:
        raise PermissionError(f"ARTWORK_NOT_AUTHORIZED: authorization registry unavailable for {entity_id}")
    return art


def find_revoked_artwork_for_manifest(
    conn: sqlite3.Connection,
    client_id: str,
    public_manifest: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Inspects authorized_covers recorded in a package's public_manifest against live
    zav_artwork_authorizations. Keeps artwork revocation strictly distinct from whole-package
    withdrawal while detecting embedded images whose authorization was subsequently revoked."""
    empty = {
        "artwork_revoked": False,
        "revoked_file_ids": [],
        "revoked_sha256s": [],
        "revoked_release_ids": [],
        "has_embedded_revoked_artwork": False,
    }
    if not public_manifest or not _has_table(conn, "zav_artwork_authorizations"):
        return empty
    covers = list(public_manifest.get("authorized_covers") or [])
    if not covers:
        return empty

    rev_fids: List[str] = []
    rev_shas: List[str] = []
    rev_rels: List[str] = []
    has_embedded_revoked = False

    for cov in covers:
        fid = (cov.get("file_id") or "").strip()
        rel_id = (cov.get("release_id") or cov.get("entity_id") or "").strip()
        ent_type = (cov.get("entity_type") or "release").strip()
        sha = (cov.get("sha256") or "").strip().lower()
        if not fid or not rel_id:
            continue
        row = conn.execute(
            """SELECT status FROM zav_artwork_authorizations
               WHERE cliente_id=? AND entity_type=? AND entity_id=? AND file_id=?""",
            (client_id, ent_type, rel_id, fid),
        ).fetchone()
        if row and row["status"] == "revoked":
            if fid not in rev_fids:
                rev_fids.append(fid)
            if sha and sha not in rev_shas:
                rev_shas.append(sha)
            if rel_id not in rev_rels:
                rev_rels.append(rel_id)
            if cov.get("embedded") or cov.get("archive_entry"):
                has_embedded_revoked = True

    return {
        "artwork_revoked": bool(rev_fids),
        "revoked_file_ids": rev_fids,
        "revoked_sha256s": rev_shas,
        "revoked_release_ids": rev_rels,
        "has_embedded_revoked_artwork": has_embedded_revoked,
    }


def expand_releases_for_masters(
    conn: sqlite3.Connection,
    client_id: str,
    release_ids: List[str],
) -> List[str]:
    """Discovers ALL releases in the client catalog sharing any master recording (ISRC)
    from the initial release_ids (e.g. Single + Album sharing the same ISRC)."""
    if not release_ids:
        return []
    q = ",".join("?" for _ in release_ids)
    rec_rows = conn.execute(
        f"""SELECT DISTINCT r.registrazione_id, r.isrc_normalized
            FROM tracklist tl
            JOIN recordings r ON r.cliente_id=tl.cliente_id AND r.registrazione_id=tl.registrazione_id
            WHERE tl.cliente_id=? AND tl.uscita_id IN ({q})""",
        [client_id, *release_ids],
    ).fetchall()
    rec_ids = sorted({r["registrazione_id"] for r in rec_rows})
    isrcs = sorted({r["isrc_normalized"] for r in rec_rows if r["isrc_normalized"]})
    if not rec_ids:
        return list(release_ids)

    qr = ",".join("?" for _ in rec_ids)
    all_rels = {r for r in release_ids}
    for row in conn.execute(
        f"SELECT DISTINCT uscita_id FROM tracklist WHERE cliente_id=? AND registrazione_id IN ({qr})",
        [client_id, *rec_ids],
    ):
        all_rels.add(row["uscita_id"])
    if isrcs:
        qi = ",".join("?" for _ in isrcs)
        for row in conn.execute(
            f"""SELECT DISTINCT tl.uscita_id
                FROM tracklist tl
                JOIN recordings r ON r.cliente_id=tl.cliente_id AND r.registrazione_id=tl.registrazione_id
                WHERE tl.cliente_id=? AND r.isrc_normalized IN ({qi})""",
            [client_id, *isrcs],
        ):
            all_rels.add(row["uscita_id"])
    # Preserve initial order first, then newly discovered releases deterministically
    ordered = list(release_ids)
    for rel_id in sorted(all_rels):
        if rel_id not in ordered:
            ordered.append(rel_id)
    return ordered


def _reconstruct_or_reuse_catalog(
    conn: sqlite3.Connection,
    target_client_id: str,
    public_manifest: Dict[str, Any],
    private_payload: Dict[str, Any],
) -> Dict[str, Any]:
    """Idempotently imports works, recordings, releases, tracklists, links, credits, DSP links,
    agreements, and right grants into target_client_id with ZERO duplicates."""
    counts = {
        "works_created": 0,
        "works_reused": 0,
        "recordings_created": 0,
        "recordings_reused": 0,
        "releases_created": 0,
        "releases_reused": 0,
        "tracklist_links": 0,
        "recording_work_links": 0,
        "credits_upserted": 0,
        "dsp_links_upserted": 0,
        "agreements_created": 0,
        "agreements_reused": 0,
        "grants_created": 0,
        "grants_reused": 0,
    }

    work_id_map: Dict[str, str] = {}
    rec_id_map: Dict[str, str] = {}
    rel_id_map: Dict[str, str] = {}
    local_id_collisions: Dict[str, Dict[str, str]] = {"works": {}, "recordings": {}, "releases": {}}
    distinct_upcs: Set[str] = set()
    distinct_isrcs: Set[str] = set()

    # Ensure a default catalog exists for target_client_id if importing into a clean partner tenant
    cat_row = conn.execute(
        "SELECT catalogo_id FROM catalogs WHERE cliente_id=? ORDER BY catalogo_id LIMIT 1",
        (target_client_id,),
    ).fetchone()
    if not cat_row:
        default_cat_id = f"CAT-{target_client_id}"
        conn.execute(
            "INSERT OR IGNORE INTO catalogs (catalogo_id, cliente_id, cliente_fittizio, rapporto_amministrazione, valido_dal, version) VALUES (?, ?, ?, 'Importato', '2026-01-01', 1)",
            (default_cat_id, target_client_id, f"Catalogo {target_client_id}"),
        )
    else:
        default_cat_id = cat_row["catalogo_id"]

    # 1. Works (deduplicate by canonical ISWC first; NEVER merge distinct works that only collide on local opera_id!)
    for w in public_manifest.get("works", []):
        src_wid = (w.get("opera_id") or "").strip()
        iswc = (w.get("iswc") or "").strip() or None
        w_title = (w.get("titolo") or "Untitled Work").strip()
        existing = None
        if iswc:
            existing = conn.execute(
                "SELECT opera_id, iswc_test, titolo FROM works WHERE cliente_id=? AND iswc_test=?",
                (target_client_id, iswc),
            ).fetchone()
        if not existing and src_wid:
            cand = conn.execute(
                "SELECT opera_id, iswc_test, titolo FROM works WHERE cliente_id=? AND opera_id=?",
                (target_client_id, src_wid),
            ).fetchone()
            if cand:
                cand_iswc = (cand["iswc_test"] or "").strip() or None
                # Reuse only when canonical ISWC agrees (or both lack ISWC and titles match)
                if (iswc and cand_iswc == iswc) or (not iswc and not cand_iswc and (cand["titolo"] or "").strip().lower() == w_title.lower()):
                    existing = cand
        # Also check deterministic remapped ID for idempotent replays after local-ID collision
        det_wid = f"W-IMP-{hashlib.sha256(f'{target_client_id}:{iswc or src_wid}:{w_title.lower()}'.encode('utf-8')).hexdigest()[:10].upper()}"
        if not existing:
            existing = conn.execute(
                "SELECT opera_id FROM works WHERE cliente_id=? AND opera_id=?",
                (target_client_id, det_wid),
            ).fetchone()

        if existing:
            work_id_map[src_wid] = existing["opera_id"]
            if src_wid and existing["opera_id"] != src_wid:
                local_id_collisions["works"][src_wid] = existing["opera_id"]
            counts["works_reused"] += 1
        else:
            # Avoid PK collision if target or any other tenant already owns src_wid
            pk_taken = conn.execute("SELECT 1 FROM works WHERE opera_id=?", (src_wid,)).fetchone()
            target_wid = src_wid if (src_wid and not pk_taken) else det_wid
            if pk_taken and src_wid:
                local_id_collisions["works"][src_wid] = target_wid
            conn.execute(
                """INSERT INTO works (
                    opera_id, cliente_id, titolo, iswc_test, codice_collecting_test,
                    ente_test, lingua, stato_deposito, version
                ) VALUES (?, ?, ?, ?, ?, 'SIAE', 'IT', 'Importata', 1)""",
                (target_wid, target_client_id, w_title, iswc or "", f"IMP-{target_wid}"),
            )
            work_id_map[src_wid] = target_wid
            counts["works_created"] += 1

    # 2. Recordings (deduplicate strictly by canonical ISRC; NEVER merge distinct recordings colliding on local registrazione_id!)
    seen_rec_isrcs: Dict[str, str] = {}
    for rec in public_manifest.get("recordings", []):
        src_rid = (rec.get("registrazione_id") or "").strip()
        isrc = (rec.get("isrc") or "").strip().upper()
        r_title = (rec.get("titolo") or "Untitled Recording").strip()
        if isrc:
            distinct_isrcs.add(isrc)
        if src_rid in rec_id_map:
            continue
        if isrc and isrc in seen_rec_isrcs:
            rec_id_map[src_rid] = seen_rec_isrcs[isrc]
            continue

        existing = None
        if isrc:
            existing = conn.execute(
                "SELECT registrazione_id, isrc_normalized, titolo FROM recordings WHERE cliente_id=? AND isrc_normalized=?",
                (target_client_id, isrc),
            ).fetchone()
        if not existing and src_rid:
            cand = conn.execute(
                "SELECT registrazione_id, isrc_normalized, titolo FROM recordings WHERE cliente_id=? AND registrazione_id=?",
                (target_client_id, src_rid),
            ).fetchone()
            if cand:
                cand_isrc = (cand["isrc_normalized"] or "").strip().upper()
                if (isrc and cand_isrc == isrc) or (not isrc and not cand_isrc and (cand["titolo"] or "").strip().lower() == r_title.lower()):
                    existing = cand
        det_rid = f"R-IMP-{hashlib.sha256(f'{target_client_id}:{isrc or src_rid}:{r_title.lower()}'.encode('utf-8')).hexdigest()[:10].upper()}"
        if not existing:
            existing = conn.execute(
                "SELECT registrazione_id FROM recordings WHERE cliente_id=? AND registrazione_id=?",
                (target_client_id, det_rid),
            ).fetchone()

        if existing:
            target_rid = existing["registrazione_id"]
            rec_id_map[src_rid] = target_rid
            if src_rid and target_rid != src_rid:
                local_id_collisions["recordings"][src_rid] = target_rid
            if isrc:
                seen_rec_isrcs[isrc] = target_rid
            counts["recordings_reused"] += 1
        else:
            pk_taken = conn.execute("SELECT 1 FROM recordings WHERE registrazione_id=?", (src_rid,)).fetchone()
            target_rid = src_rid if (src_rid and not pk_taken) else det_rid
            if pk_taken and src_rid:
                local_id_collisions["recordings"][src_rid] = target_rid
            art_name = rec.get("artista") or "OMA Artist"
            subj = conn.execute(
                "SELECT soggetto_id FROM subjects WHERE cliente_id=? AND nome_fittizio=? LIMIT 1",
                (target_client_id, art_name),
            ).fetchone()
            if subj:
                art_sid = subj["soggetto_id"]
            else:
                art_sid = f"S-IMP-{hashlib.sha256(f'{target_client_id}:{art_name}'.encode()).hexdigest()[:8].upper()}"
                conn.execute(
                    "INSERT OR IGNORE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ruoli_abilitati, version) VALUES (?, ?, ?, 'Artista', 1)",
                    (art_sid, target_client_id, art_name),
                )
            conn.execute(
                """INSERT INTO recordings (
                    registrazione_id, catalogo_id, cliente_id, isrc_original, isrc_normalized,
                    titolo, versione, artista_id, artista_nome, durata_sec, tipo_media, lingua,
                    etichetta, anno, p_line, stato_file, has_work_linked, has_conflict, version
                ) VALUES (?, ?, ?, ?, ?, ?, 'Original', ?, ?, ?, 'Audio', 'IT', ?, 2026, ?, 'Pronto', 1, 0, 1)""",
                (
                    target_rid, default_cat_id, target_client_id, isrc, isrc,
                    r_title, art_sid, art_name,
                    int(rec.get("durata_sec") or 180),
                    rec.get("etichetta") or "OMA Label",
                    f"2026 {rec.get('etichetta') or 'OMA Label'}",
                ),
            )
            rec_id_map[src_rid] = target_rid
            if isrc:
                seen_rec_isrcs[isrc] = target_rid
            counts["recordings_created"] += 1

    # 3. Releases (deduplicate by canonical UPC/EAN; NEVER merge distinct releases colliding on local uscita_id!)
    for rel in public_manifest.get("releases", []):
        src_uid = (rel.get("uscita_id") or "").strip()
        upc = (rel.get("upc_ean") or "").strip()
        rel_title = (rel.get("titolo") or "Untitled Release").strip()
        if upc:
            distinct_upcs.add(upc)
        existing = None
        if upc:
            existing = conn.execute(
                "SELECT uscita_id, upc_ean, titolo FROM releases WHERE cliente_id=? AND upc_ean=?",
                (target_client_id, upc),
            ).fetchone()
        if not existing and src_uid:
            cand = conn.execute(
                "SELECT uscita_id, upc_ean, titolo FROM releases WHERE cliente_id=? AND uscita_id=?",
                (target_client_id, src_uid),
            ).fetchone()
            if cand:
                cand_upc = (cand["upc_ean"] or "").strip()
                if (upc and cand_upc == upc) or (not upc and not cand_upc and (cand["titolo"] or "").strip().lower() == rel_title.lower()):
                    existing = cand
        det_uid = f"U-IMP-{hashlib.sha256(f'{target_client_id}:{upc or src_uid}:{rel_title.lower()}'.encode('utf-8')).hexdigest()[:10].upper()}"
        if not existing:
            existing = conn.execute(
                "SELECT uscita_id FROM releases WHERE cliente_id=? AND uscita_id=?",
                (target_client_id, det_uid),
            ).fetchone()

        if existing:
            rel_id_map[src_uid] = existing["uscita_id"]
            if src_uid and existing["uscita_id"] != src_uid:
                local_id_collisions["releases"][src_uid] = existing["uscita_id"]
            counts["releases_reused"] += 1
        else:
            pk_taken = conn.execute("SELECT 1 FROM releases WHERE uscita_id=?", (src_uid,)).fetchone()
            target_uid = src_uid if (src_uid and not pk_taken) else det_uid
            if pk_taken and src_uid:
                local_id_collisions["releases"][src_uid] = target_uid
            conn.execute(
                """INSERT INTO releases (
                    uscita_id, cliente_id, titolo, formato, upc_ean,
                    data_uscita, etichetta, stato_ddex, version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'Importato', 1)""",
                (
                    target_uid, target_client_id, rel_title,
                    rel.get("formato") or "Album", upc or None,
                    rel.get("data_uscita") or "2026-12-08", rel.get("etichetta") or "OMA Label",
                ),
            )
            rel_id_map[src_uid] = target_uid
            counts["releases_created"] += 1

    # 4. Tracklist associations (Single -> master, Album -> SAME master) without duplicating
    for rec in public_manifest.get("recordings", []):
        target_uid = rel_id_map.get((rec.get("uscita_id") or "").strip())
        target_rid = rec_id_map.get((rec.get("registrazione_id") or "").strip())
        if target_uid and target_rid:
            disc = int(rec.get("disco") or 1)
            pos = int(rec.get("posizione") or 1)
            exists_tl = conn.execute(
                "SELECT 1 FROM tracklist WHERE cliente_id=? AND uscita_id=? AND disco=? AND posizione=?",
                (target_client_id, target_uid, disc, pos),
            ).fetchone()
            if not exists_tl:
                conn.execute(
                    "INSERT INTO tracklist (cliente_id, uscita_id, disco, posizione, registrazione_id) VALUES (?, ?, ?, ?, ?)",
                    (target_client_id, target_uid, disc, pos, target_rid),
                )
                counts["tracklist_links"] += 1

    # 5. Recording <-> Work associations (without duplicating)
    for rw in public_manifest.get("recording_works", []):
        target_rid = rec_id_map.get((rw.get("registrazione_id") or "").strip())
        target_wid = work_id_map.get((rw.get("opera_id") or "").strip())
        if target_rid and target_wid:
            exists_rw = conn.execute(
                "SELECT 1 FROM recording_works WHERE cliente_id=? AND registrazione_id=? AND opera_id=?",
                (target_client_id, target_rid, target_wid),
            ).fetchone()
            if not exists_rw:
                next_ord = int(
                    conn.execute(
                        "SELECT COALESCE(MAX(ordine), 0) + 1 FROM recording_works WHERE cliente_id=? AND registrazione_id=?",
                        (target_client_id, target_rid),
                    ).fetchone()[0]
                )
                conn.execute(
                    """INSERT INTO recording_works (
                        cliente_id, registrazione_id, opera_id, ordine, relazione, fonte, stato, verificatore
                    ) VALUES (?, ?, ?, ?, 'Incisione', 'ZAV Round-Trip Import', 'Verificato', 'OMA Import')""",
                    (target_client_id, target_rid, target_wid, next_ord),
                )
                counts["recording_work_links"] += 1

    # 6. Credits & DSP links (idempotent)
    if _has_table(conn, "zav_recording_credits"):
        for cr in public_manifest.get("credits", []):
            target_rid = rec_id_map.get((cr.get("registrazione_id") or "").strip())
            if target_rid:
                register_recording_credit(
                    conn, target_client_id, target_rid,
                    cr.get("contributor_name") or "", cr.get("role") or "Performer",
                    ipi_code=cr.get("ipi_code"), isni=cr.get("isni"),
                    sequence_no=int(cr.get("sequence_no") or 1),
                )
                counts["credits_upserted"] += 1

    if _has_table(conn, "zav_dsp_links"):
        for dl in public_manifest.get("dsp_links", []):
            et = (dl.get("entity_type") or "").strip().lower()
            src_eid = (dl.get("entity_id") or "").strip()
            target_eid = rel_id_map.get(src_eid) if et == "release" else rec_id_map.get(src_eid)
            if target_eid and (dl.get("url") or "").startswith("https://"):
                register_dsp_link(
                    conn, target_client_id, et, target_eid,
                    dl.get("dsp_name") or "DSP", dl.get("url"),
                    external_id=dl.get("external_id"),
                )
                counts["dsp_links_upserted"] += 1

    # Helper: resolve or create subject in target_client_id deterministically (zero duplicates, FK-safe)
    subject_id_map: Dict[str, str] = {}

    def _ensure_subject(src_sid: str) -> str:
        s_clean = (src_sid or "").strip()
        if not s_clean:
            return s_clean
        if s_clean in subject_id_map:
            return subject_id_map[s_clean]
        own = conn.execute(
            "SELECT soggetto_id FROM subjects WHERE cliente_id=? AND soggetto_id=?",
            (target_client_id, s_clean),
        ).fetchone()
        if own:
            subject_id_map[s_clean] = own["soggetto_id"]
            return own["soggetto_id"]
        scoped = f"{s_clean}@{target_client_id}"
        own_scoped = conn.execute(
            "SELECT soggetto_id FROM subjects WHERE cliente_id=? AND soggetto_id=?",
            (target_client_id, scoped),
        ).fetchone()
        if own_scoped:
            subject_id_map[s_clean] = own_scoped["soggetto_id"]
            return own_scoped["soggetto_id"]
        src_meta = conn.execute(
            "SELECT nome_fittizio, ipi_code, ruoli_abilitati FROM subjects WHERE soggetto_id=?",
            (s_clean,),
        ).fetchone()
        taken = conn.execute("SELECT 1 FROM subjects WHERE soggetto_id=?", (s_clean,)).fetchone()
        target_sid = scoped if taken else s_clean
        conn.execute(
            "INSERT OR IGNORE INTO subjects (soggetto_id, cliente_id, nome_fittizio, ipi_code, ruoli_abilitati, version) VALUES (?, ?, ?, ?, ?, 1)",
            (
                target_sid,
                target_client_id,
                src_meta["nome_fittizio"] if src_meta else s_clean,
                src_meta["ipi_code"] if src_meta else None,
                src_meta["ruoli_abilitati"] if src_meta else "Partner",
            ),
        )
        subject_id_map[s_clean] = target_sid
        return target_sid

    # 7. Agreements & Territorial Right Grants (idempotent, zero duplication)
    same_tenant_agreements: Dict[Tuple[str, int], Tuple[str, int]] = {}
    for agr in private_payload.get("agreements", []):
        src_aid = agr["agreement_id"]
        ver = int(agr["version"])
        existing_a = conn.execute(
            "SELECT agreement_id, version, cliente_id FROM agreements WHERE agreement_id=? AND version=?",
            (src_aid, ver),
        ).fetchone()
        if existing_a and existing_a["cliente_id"] == target_client_id:
            same_tenant_agreements[(src_aid, ver)] = (src_aid, ver)
            counts["agreements_reused"] += 1
        else:
            scoped_aid = src_aid if not existing_a else f"{src_aid}@{target_client_id}"
            already_scoped = conn.execute(
                "SELECT 1 FROM agreements WHERE agreement_id=? AND version=? AND cliente_id=?",
                (scoped_aid, ver, target_client_id),
            ).fetchone()
            if already_scoped:
                same_tenant_agreements[(src_aid, ver)] = (scoped_aid, ver)
                counts["agreements_reused"] += 1
            else:
                tgt_init = _ensure_subject(agr["initiator_id"])
                tgt_part = _ensure_subject(agr["partner_id"])
                conn.execute(
                    """INSERT INTO agreements (
                        agreement_id, cliente_id, version, agreement_type, initiator_id,
                        partner_id, document_sha256, status, effective_from, effective_to, terms_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        scoped_aid, target_client_id, ver, agr["agreement_type"],
                        tgt_init, tgt_part, agr["document_sha256"],
                        agr["status"], agr["effective_from"], agr.get("effective_to"),
                        agr.get("terms_json") or "{}",
                    ),
                )
                same_tenant_agreements[(src_aid, ver)] = (scoped_aid, ver)
                counts["agreements_created"] += 1

    for gr in private_payload.get("territorial_grants", []):
        src_gid = gr["grant_id"]
        mapped_obj_id = (
            work_id_map.get(gr["object_id"], gr["object_id"])
            if gr["object_type"] == "work"
            else rec_id_map.get(gr["object_id"], gr["object_id"])
        )
        mapped_aid, mapped_ver = same_tenant_agreements.get(
            (gr["agreement_id"], int(gr["agreement_version"])),
            (gr["agreement_id"], int(gr["agreement_version"])),
        )
        existing_g = conn.execute(
            "SELECT grant_id, cliente_id FROM right_grants WHERE grant_id=?",
            (src_gid,),
        ).fetchone()
        if existing_g and existing_g["cliente_id"] == target_client_id:
            counts["grants_reused"] += 1
            continue
        scoped_gid = src_gid if not existing_g else f"{src_gid}@{target_client_id}"
        if conn.execute("SELECT 1 FROM right_grants WHERE grant_id=? AND cliente_id=?", (scoped_gid, target_client_id)).fetchone():
            counts["grants_reused"] += 1
            continue
        # Ensure agreement FK exists in target tenant before inserting
        if conn.execute(
            "SELECT 1 FROM agreements WHERE agreement_id=? AND version=?", (mapped_aid, mapped_ver)
        ).fetchone():
            tgt_grantor = _ensure_subject(gr["grantor_id"])
            tgt_grantee = _ensure_subject(gr["grantee_id"])
            conn.execute(
                """INSERT INTO right_grants (
                    grant_id, cliente_id, agreement_id, agreement_version, object_type,
                    object_id, right_type, grantor_id, grantee_id, exclusive,
                    territory_scope, territories_included, territories_excluded,
                    share_percent, right_status, valid_from, valid_to
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    scoped_gid, target_client_id, mapped_aid, mapped_ver,
                    gr["object_type"], mapped_obj_id, gr["right_type"],
                    tgt_grantor, tgt_grantee, int(gr.get("exclusive") or 0),
                    gr["territory_scope"], gr["territories_included"], gr.get("territories_excluded") or "",
                    float(gr["share_percent"]), gr["right_status"], gr["valid_from"], gr.get("valid_to"),
                ),
            )
            counts["grants_created"] += 1

    return {
        "counts": counts,
        "work_id_map": work_id_map,
        "recording_id_map": rec_id_map,
        "release_id_map": rel_id_map,
        "local_id_collisions_remapped": local_id_collisions,
        "distinct_upcs": sorted(distinct_upcs),
        "distinct_isrcs": sorted(distinct_isrcs),
    }


def _parse_iso_utc(ts_str: str) -> datetime:
    s = (ts_str or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return datetime.fromisoformat(s + "T00:00:00+00:00")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_expiry_utc(ts_str: str) -> datetime:
    s = (ts_str or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return datetime.fromisoformat(s + "T23:59:59+00:00")
    return _parse_iso_utc(s)


def bind_tenant_partner_identity(
    conn: sqlite3.Connection,
    actor_user_auth: dict,
    target_cliente_id: str,
    organization_code: str,
    legal_name: str,
    dpid: str,
    ipi_name_number: Optional[str] = None,
) -> Dict[str, Any]:
    """Server-side Owner/Global-Admin attestation binding a receiving tenant (target_cliente_id)
    to an official real partner DPID in zav_tenant_identities.
    INVARIANT:
      - Only Global Admin (Owner) can attest tenant <-> DPID bindings.
      - No two active tenants can hold the same DPID (prevents partner hijacking)."""
    if not actor_user_auth or not actor_user_auth.get("is_global_admin"):
        raise PermissionError("Global Admin (Owner) authority required to bind tenant partner identity")
    tcli = (target_cliente_id or "").strip()
    org_code = (organization_code or "").strip().upper()
    lname = (legal_name or "").strip()
    dpid_clean = (dpid or "").strip().upper()
    ipi_clean = re.sub(r"[^0-9]", "", (ipi_name_number or "").strip()) or None

    if not tcli or not conn.execute("SELECT 1 FROM clients WHERE cliente_id=?", (tcli,)).fetchone():
        raise ValueError(f"Unknown target tenant cliente_id '{tcli}'")
    if not org_code or not lname:
        raise ValueError("organization_code and legal_name are required")
    if not is_real_dpid(dpid_clean):
        raise ValueError(f"Real DDEX DPID required for tenant binding (got '{dpid_clean}')")
    if ipi_clean and not is_real_ipi(ipi_clean):
        raise ValueError(f"Real 11-digit IPI required when provided (got '{ipi_clean}')")

    conflict = conn.execute(
        "SELECT cliente_id FROM zav_tenant_identities WHERE dpid=? AND active=1 AND cliente_id<>?",
        (dpid_clean, tcli),
    ).fetchone()
    if conflict:
        raise ValueError(
            f"DPID_ALREADY_BOUND_TO_ANOTHER_TENANT: DPID '{dpid_clean}' is already actively bound to tenant '{conflict['cliente_id']}'"
        )

    existing = conn.execute(
        "SELECT binding_id FROM zav_tenant_identities WHERE cliente_id=? AND dpid=?",
        (tcli, dpid_clean),
    ).fetchone()
    bid = existing["binding_id"] if existing else f"TBND-{uuid.uuid4().hex[:10].upper()}"
    with conn:
        if existing:
            conn.execute(
                """UPDATE zav_tenant_identities
                   SET organization_code=?, legal_name=?, ipi_name_number=?, active=1, attested_by_user_id=?
                   WHERE binding_id=?""",
                (org_code, lname, ipi_clean, actor_user_auth["user_id"], bid),
            )
        else:
            conn.execute(
                """INSERT INTO zav_tenant_identities (
                    binding_id, cliente_id, organization_code, legal_name, dpid, ipi_name_number, active, attested_by_user_id
                ) VALUES (?, ?, ?, ?, ?, ?, 1, ?)""",
                (bid, tcli, org_code, lname, dpid_clean, ipi_clean, actor_user_auth["user_id"]),
            )
    return dict(conn.execute("SELECT * FROM zav_tenant_identities WHERE binding_id=?", (bid,)).fetchone())


def grant_partner_import_delegation(
    conn: sqlite3.Connection,
    actor_user_auth: dict,
    principal_cliente_id: str,
    delegate_cliente_id: str,
    expires_at: str,
    reason: str,
    valid_from: Optional[str] = None,
    scope_package_id: Optional[str] = None,
    scope_source_cliente_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Explicitly delegates receiving/import authority for packages addressed to principal_cliente_id's
    attested DPID to delegate_cliente_id within a bounded UTC time window.
    ONLY Global Admin or an authorized catalog operator of principal_cliente_id may grant."""
    pcli = (principal_cliente_id or "").strip()
    dcli = (delegate_cliente_id or "").strip()
    if not actor_user_auth or (
        not actor_user_auth.get("is_global_admin") and not is_catalog_operator(conn, actor_user_auth, pcli)
    ):
        raise PermissionError(f"Principal tenant '{pcli}' operator or Global Admin required to grant import delegation")
    if not dcli or dcli == pcli:
        raise ValueError("delegate_cliente_id must be a distinct valid tenant")
    if not conn.execute("SELECT 1 FROM clients WHERE cliente_id=?", (dcli,)).fetchone():
        raise ValueError(f"Unknown delegate tenant '{dcli}'")

    binding = conn.execute(
        "SELECT dpid FROM zav_tenant_identities WHERE cliente_id=? AND active=1 ORDER BY created_at DESC LIMIT 1",
        (pcli,),
    ).fetchone()
    if not binding:
        raise ValueError(f"Principal tenant '{pcli}' has no active attested DPID binding in zav_tenant_identities")
    principal_dpid = binding["dpid"]

    reason_clean = (reason or "").strip()
    if len(reason_clean) < 3:
        raise ValueError("Explicit reason is required for partner import delegation")
    if not (expires_at or "").strip():
        raise ValueError("Mandatory expires_at is required for partner import delegation")

    now_utc = get_server_utc_now()
    vf_str = (valid_from or now_utc.isoformat()).strip()
    exp_str = expires_at.strip()
    if _parse_expiry_utc(exp_str) < _parse_iso_utc(vf_str):
        raise ValueError("expires_at cannot precede valid_from")

    spkg = (scope_package_id or "").strip() or None
    ssrc = (scope_source_cliente_id or "").strip() or None
    if ssrc and not conn.execute("SELECT 1 FROM clients WHERE cliente_id=?", (ssrc,)).fetchone():
        raise ValueError(f"Unknown scope_source_cliente_id '{ssrc}'")

    del_id = f"IDEL-{uuid.uuid4().hex[:10].upper()}"
    proof = hashlib.sha256(
        f"OMA-IMP-DEL-V1:{del_id}:{pcli}:{principal_dpid}:{dcli}:{spkg or '*'}:{ssrc or '*'}:{vf_str}:{exp_str}:{actor_user_auth['user_id']}".encode("utf-8")
    ).hexdigest()
    with conn:
        conn.execute(
            """INSERT INTO zav_import_delegations (
                delegation_id, principal_cliente_id, principal_dpid, delegate_cliente_id,
                scope_package_id, scope_source_cliente_id, granted_by_user_id, reason,
                valid_from, expires_at, status, delegation_proof_sha256
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)""",
            (
                del_id, pcli, principal_dpid, dcli,
                spkg, ssrc, actor_user_auth["user_id"], reason_clean,
                vf_str, exp_str, proof,
            ),
        )
    return dict(conn.execute("SELECT * FROM zav_import_delegations WHERE delegation_id=?", (del_id,)).fetchone())


def revoke_partner_import_delegation(
    conn: sqlite3.Connection,
    actor_user_auth: dict,
    principal_cliente_id: str,
    delegation_id: str,
) -> Dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM zav_import_delegations WHERE delegation_id=?",
        ((delegation_id or "").strip(),),
    ).fetchone()
    if not row:
        raise ValueError(f"Import delegation '{delegation_id}' not found")
    pcli = row["principal_cliente_id"]
    if not actor_user_auth or (
        not actor_user_auth.get("is_global_admin")
        and not (pcli == (principal_cliente_id or "").strip() and is_catalog_operator(conn, actor_user_auth, pcli))
    ):
        raise PermissionError("Only principal tenant operator or Global Admin may revoke this import delegation")
    now_iso = get_server_utc_now().isoformat()
    with conn:
        conn.execute(
            """UPDATE zav_import_delegations
               SET status='revoked', revoked_at=?, revoked_by_user_id=?
               WHERE delegation_id=?""",
            (now_iso, actor_user_auth["user_id"], row["delegation_id"]),
        )
    return {"delegation_id": row["delegation_id"], "status": "revoked", "revoked_at": now_iso}


def verify_recipient_tenant_authorization(
    conn: sqlite3.Connection,
    target_client_id: str,
    attested_recipient_dpid: str,
    package_id: str,
    source_client_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Mandatory pre-reconstruction counterparty check:
    Verifies target_client_id is EITHER:
      1) the tenant actively bound server-side to attested_recipient_dpid in zav_tenant_identities, OR
      2) the explicit delegate_cliente_id of an active, non-expired (server UTC clock), non-revoked
         import delegation from the active principal owning attested_recipient_dpid.
    Fails closed with PermissionError(RECIPIENT_TENANT_MISMATCH) before any write occurs."""
    dpid = (attested_recipient_dpid or "").strip().upper()
    if not is_real_dpid(dpid):
        raise PermissionError(
            f"RECIPIENT_IDENTITY_UNATTESTED: signed package manifest lacks a real attested recipient_dpid (got '{dpid}')"
        )
    if not _has_table(conn, "zav_tenant_identities"):
        raise PermissionError("RECIPIENT_TENANT_MISMATCH: server-side tenant partner binding registry is unavailable")

    direct = conn.execute(
        """SELECT binding_id, cliente_id, organization_code, legal_name, dpid
           FROM zav_tenant_identities
           WHERE cliente_id=? AND dpid=? AND active=1
           LIMIT 1""",
        (target_client_id, dpid),
    ).fetchone()
    if direct:
        return {
            "authorized": True,
            "binding_mode": "direct_tenant_binding",
            "binding_id": direct["binding_id"],
            "attested_recipient_dpid": dpid,
            "organization_code": direct["organization_code"],
            "delegation_id": None,
        }

    if _has_table(conn, "zav_import_delegations"):
        now_utc = get_server_utc_now()
        dels = conn.execute(
            """SELECT d.*
               FROM zav_import_delegations d
               JOIN zav_tenant_identities t
                 ON t.cliente_id=d.principal_cliente_id AND t.dpid=d.principal_dpid AND t.active=1
               WHERE d.delegate_cliente_id=? AND d.principal_dpid=?
                 AND d.status='active' AND d.revoked_at IS NULL""",
            (target_client_id, dpid),
        ).fetchall()
        for d in dels:
            try:
                vf = _parse_iso_utc(d["valid_from"])
                exp = _parse_expiry_utc(d["expires_at"])
            except ValueError:
                continue
            if not (vf <= now_utc <= exp):
                continue
            if d["scope_package_id"] and d["scope_package_id"] != package_id:
                continue
            if d["scope_source_cliente_id"] and d["scope_source_cliente_id"] != source_client_id:
                continue
            return {
                "authorized": True,
                "binding_mode": "explicit_delegation",
                "binding_id": None,
                "attested_recipient_dpid": dpid,
                "principal_cliente_id": d["principal_cliente_id"],
                "delegation_id": d["delegation_id"],
            }

    raise PermissionError(
        f"RECIPIENT_TENANT_MISMATCH: tenant '{target_client_id}' is neither bound to attested recipient DPID '{dpid}' nor holds an active explicit import delegation"
    )


def import_zav_package_roundtrip(
    conn: sqlite3.Connection,
    target_client_id: str,
    package_path: Path,
    key_service: ZavKeyService,
    xsd_path: Optional[Path],
    recipient: str,
    expected_source_client: Optional[str] = None,
    require_verified_profile: bool = False,
) -> Dict[str, Any]:
    """Verifies a ZAV archive, enforces delivery_profile='external_verified' AND server-side
    attested recipient-to-tenant authorization (or explicit delegation) BEFORE any validation
    or catalog reconstruction, independently validates ERN (XSD) & CWR (v2.2), reconstructs all
    catalog entities and rights idempotently with zero duplicates, and records DISTINCT outcomes
    for XSD, CWR, and partner acceptance."""
    pkg_bytes = Path(package_path).read_bytes()
    pkg_sha = compute_sha256(pkg_bytes)

    with ZipFile(package_path, "r") as zf:
        ver = verify_archive(zf, key_service.verify_manifest)
        if not ver["is_valid"]:
            raise ValueError(f"Package cryptographic/integrity verification failed: {ver['diagnostics']}")
        manifest = ver["manifest"]
        meta = ver["meta"]
        package_id = manifest["package_id"]
        revision = int(manifest["revision"])
        delivery_profile = (manifest.get("delivery_profile") or "staging_internal").strip().lower()

        wrapped = zf.read("private/wrapped-key.bin")
        data_key = key_service.decrypt_private_payload(key_service._wrapping_key, wrapped[:12], wrapped[12:])
        priv_raw = key_service.decrypt_private_payload(
            data_key, zf.read("private/nonce.bin"), zf.read("private/payload.bin")
        )
        private_payload = json.loads(priv_raw.decode("utf-8"))

        source_client = private_payload.get("cliente_id")
        if expected_source_client and source_client != expected_source_client:
            raise PermissionError("Cross-tenant package source mismatch")

        # Require external_verified + attested recipient-tenant binding at external partner delivery boundaries!
        is_cross_tenant = bool(source_client and source_client != target_client_id)
        recipient_auth: Optional[Dict[str, Any]] = None
        if require_verified_profile or is_cross_tenant or delivery_profile == "external_verified":
            if delivery_profile != "external_verified":
                raise PermissionError(
                    f"EXTERNAL_VERIFIED_PROFILE_REQUIRED: external partner delivery requires delivery_profile='external_verified' (got '{delivery_profile}')"
                )
            attested_recipient_dpid = ((manifest.get("identities") or {}).get("recipient_dpid") or "").strip().upper()
            recipient_auth = verify_recipient_tenant_authorization(
                conn=conn,
                target_client_id=target_client_id,
                attested_recipient_dpid=attested_recipient_dpid,
                package_id=package_id,
                source_client_id=source_client,
            )

        # Count unique master assets actually packaged inside the archive
        master_entries = [n for n in zf.namelist() if n.startswith("masters/") and n.endswith(".enc")]
        master_refs = {}
        if "masters/asset_references.json" in zf.namelist():
            master_refs = json.loads(zf.read("masters/asset_references.json").decode("utf-8"))

    # Independent re-validation of EVERY ERN 4.3.2 XML and CWR v2.2 payload -> DISTINCT outcomes!
    partner_msgs_b64 = private_payload.get("partner_messages_b64") or {}
    ern_results = []
    cwr_results = []
    import base64

    for mid, b64_val in sorted(partner_msgs_b64.items()):
        raw_msg = base64.b64decode(b64_val.encode("ascii"))
        if mid.startswith("ERN-"):
            ok, vname, vver, diag = validate_ern_xml(raw_msg, xsd_path)
            ern_results.append({
                "message_id": mid,
                "status": "PASS" if ok else "FAIL",
                "validator": f"{vname}/{vver}",
                "sha256": compute_sha256(raw_msg),
                "diagnostics": diag,
            })
        elif mid.startswith("CWR-"):
            try:
                text = raw_msg.decode("latin-1")
                ok, vname, vver, diag = validate_cwr_payload(text)
            except Exception as exc:
                ok, vname, vver, diag = False, "oma_cwr_validator", "2.2.0", str(exc)
            cwr_results.append({
                "message_id": mid,
                "status": "PASS" if ok else "FAIL",
                "validator": f"{vname}/{vver}",
                "sha256": compute_sha256(raw_msg),
                "diagnostics": diag,
            })

    xsd_status = "PASS" if (ern_results and all(r["status"] == "PASS" for r in ern_results)) else "FAIL"
    xsd_diag = "; ".join(f"{r['message_id']}:{r['status']}({r['diagnostics']})" for r in ern_results) or "No ERN messages present"

    cwr_status = "PASS" if (cwr_results and all(r["status"] == "PASS" for r in cwr_results)) else "FAIL"
    cwr_diag = "; ".join(f"{r['message_id']}:{r['status']}({r['diagnostics']})" for r in cwr_results) or "No CWR messages present"

    # Reconstruct catalog ONLY if both XSD and CWR pass; if either fails, preserve distinct FAIL outcomes without corrupting target catalog!
    reconstructed = None
    with conn:
        if xsd_status == "PASS" and cwr_status == "PASS":
            reconstructed = _reconstruct_or_reuse_catalog(conn, target_client_id, manifest, private_payload)
        else:
            reconstructed = {
                "counts": {},
                "distinct_upcs": [],
                "distinct_isrcs": [],
                "skipped_due_to_validation_failure": True,
            }

        unique_master_count = len(master_entries) if master_entries else len(master_refs)
        reconstructed["delivery_profile"] = delivery_profile
        if recipient_auth:
            reconstructed["attested_recipient_dpid"] = recipient_auth["attested_recipient_dpid"]
            reconstructed["recipient_binding_mode"] = recipient_auth["binding_mode"]
            if recipient_auth.get("delegation_id"):
                reconstructed["delegation_id"] = recipient_auth["delegation_id"]
        reconstructed["unique_master_count"] = unique_master_count
        reconstructed["master_entries"] = master_entries or sorted(master_refs.keys())
        reconstructed["ern_messages_validated"] = len(ern_results)
        reconstructed["cwr_messages_validated"] = len(cwr_results)

        existing_deliv = conn.execute(
            """SELECT delivery_id, partner_status FROM zav_package_deliveries
               WHERE cliente_id=? AND package_id=? AND revision=? AND recipient=?""",
            (target_client_id, package_id, revision, recipient),
        ).fetchone()
        if existing_deliv:
            delivery_id = existing_deliv["delivery_id"]
            partner_status = existing_deliv["partner_status"]
            conn.execute(
                """UPDATE zav_package_deliveries
                   SET source_package_sha256=?, xsd_status=?, xsd_diagnostics=?,
                       cwr_status=?, cwr_diagnostics=?, reconstructed_summary_json=?,
                       updated_at=datetime('now')
                   WHERE delivery_id=?""",
                (
                    pkg_sha, xsd_status, xsd_diag, cwr_status, cwr_diag,
                    json.dumps(reconstructed, sort_keys=True), delivery_id,
                ),
            )
        else:
            delivery_id = f"DLV-{uuid.uuid4().hex[:10].upper()}"
            partner_status = "pending"
            conn.execute(
                """INSERT INTO zav_package_deliveries (
                    delivery_id, cliente_id, package_id, revision, recipient,
                    source_package_sha256, xsd_status, xsd_diagnostics,
                    cwr_status, cwr_diagnostics, partner_status, partner_diagnostics,
                    reconstructed_summary_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 'Awaiting explicit partner acceptance', ?)""",
                (
                    delivery_id, target_client_id, package_id, revision, recipient,
                    pkg_sha, xsd_status, xsd_diag, cwr_status, cwr_diag,
                    json.dumps(reconstructed, sort_keys=True),
                ),
            )

    return {
        "delivery_id": delivery_id,
        "package_id": package_id,
        "revision": revision,
        "package_type": meta["package_type"],
        "delivery_profile": delivery_profile,
        "attested_recipient_dpid": recipient_auth["attested_recipient_dpid"] if recipient_auth else None,
        "recipient_binding_mode": recipient_auth["binding_mode"] if recipient_auth else "internal_same_tenant",
        "delegation_id": recipient_auth.get("delegation_id") if recipient_auth else None,
        "source_package_sha256": pkg_sha,
        "outcomes": {
            "xsd": {"status": xsd_status, "diagnostics": xsd_diag, "details": ern_results},
            "cwr": {"status": cwr_status, "diagnostics": cwr_diag, "details": cwr_results},
            "partner_acceptance": {
                "status": partner_status,
                "diagnostics": "Awaiting explicit partner acceptance" if partner_status == "pending" else partner_status,
            },
        },
        "reconstructed": reconstructed,
    }


def record_partner_acceptance(
    conn: sqlite3.Connection,
    client_id: str,
    delivery_id: str,
    decision: str,
    diagnostics: str = "",
) -> Dict[str, Any]:
    dec = (decision or "").strip().lower()
    if dec not in ("accepted", "rejected"):
        raise ValueError("Partner decision must be 'accepted' or 'rejected'")
    row = conn.execute(
        "SELECT * FROM zav_package_deliveries WHERE delivery_id=? AND cliente_id=?",
        (delivery_id, client_id),
    ).fetchone()
    if not row:
        raise ValueError(f"Delivery {delivery_id} not found for client {client_id}")
    if dec == "accepted" and (row["xsd_status"] != "PASS" or row["cwr_status"] != "PASS"):
        raise RuntimeError(
            f"Partner cannot mark delivery {delivery_id} accepted while XSD={row['xsd_status']} or CWR={row['cwr_status']}"
        )
    with conn:
        conn.execute(
            """UPDATE zav_package_deliveries
               SET partner_status=?, partner_diagnostics=?, updated_at=datetime('now')
               WHERE delivery_id=?""",
            (dec, diagnostics or f"Partner marked {dec}", delivery_id),
        )
    updated = dict(conn.execute("SELECT * FROM zav_package_deliveries WHERE delivery_id=?", (delivery_id,)).fetchone())
    return {
        "delivery_id": delivery_id,
        "package_id": updated["package_id"],
        "revision": updated["revision"],
        "outcomes": {
            "xsd": {"status": updated["xsd_status"], "diagnostics": updated["xsd_diagnostics"]},
            "cwr": {"status": updated["cwr_status"], "diagnostics": updated["cwr_diagnostics"]},
            "partner_acceptance": {"status": updated["partner_status"], "diagnostics": updated["partner_diagnostics"]},
        },
    }
