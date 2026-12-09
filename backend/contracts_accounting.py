"""
P0 Block 3: Immutable Encrypted Contract Originals (7 ZAV Forms),
Single Unified Private Online Read Gateway, and Multi-Domain Cent-Exact Accounting Engine
(Master, NR Producer / SCF, NR AIE / Nuovo IMAIE, Publishing) with Mid-Period Split Changes,
Reversals (Storni), Surgical Contested-Share Suspension, and Closed-Period Balance Reopening.
"""
from datetime import date, datetime, timezone
from decimal import Decimal
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Dict, List, Optional, Set, Tuple
import uuid
from zipfile import ZipFile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from access_control import (
    get_active_subject_ids,
    get_user_representations,
    is_catalog_operator,
    resolve_acting_subject,
)
from distribution import current
from master_media import permits_master, read_original
from migrate_catalog import publish_new
from zav.agreements import VALID_FORMS
from zav.packager import ZavKeyService, ZavPackager, verify_archive

VALID_DOMAINS = ("master", "nr_producer", "nr_aie", "publishing")


def _docs_root(db_path: str) -> Path:
    d = Path(db_path).resolve().parent / "spool" / "zav_docs"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d


def _doc_aad(client_id: str, agreement_id: str, version: int, form_type: str, original_sha256: str) -> bytes:
    return f"OMA-DOC-V1:{client_id}:{agreement_id}:{version}:{form_type}:{original_sha256}".encode("utf-8")


def deposit_agreement_document(
    conn: sqlite3.Connection,
    db_path: str,
    key_service: ZavKeyService,
    client_id: str,
    agreement_id: str,
    version: int,
    filename: str,
    raw_bytes: bytes,
    deposited_by: str,
    mime_type: str = "application/pdf",
) -> Dict[str, Any]:
    """Deposits an immutable KEK-wrapped AES-256-GCM encrypted contract original for (agreement_id, version).
    Supports all 7 ZAV forms (ROY, DST, LIC, OWN, PUB, SUB, NR). Refuses overwrite of any existing version."""
    if not raw_bytes:
        raise ValueError("Original contract document bytes cannot be empty")
    clean_name = Path(filename.replace("\\", "/")).name.strip()
    if not clean_name or len(clean_name) > 250:
        raise ValueError("Invalid contract document filename")

    agr = conn.execute(
        "SELECT cliente_id, agreement_type, document_sha256 FROM agreements WHERE cliente_id=? AND agreement_id=? AND version=?",
        (client_id, agreement_id, version),
    ).fetchone()
    if not agr:
        raise ValueError(f"Agreement {agreement_id} v{version} not found in client {client_id}")
    form_type = agr["agreement_type"]
    if form_type not in VALID_FORMS:
        raise ValueError(f"Unsupported agreement form type: {form_type}")

    existing = conn.execute(
        "SELECT original_sha256 FROM zav_agreement_documents WHERE cliente_id=? AND agreement_id=? AND agreement_version=?",
        (client_id, agreement_id, version),
    ).fetchone()
    if existing:
        raise FileExistsError(
            f"Contract original for {agreement_id} v{version} is immutable and already deposited"
        )

    orig_sha = hashlib.sha256(raw_bytes).hexdigest()
    dek = AESGCM.generate_key(bit_length=256)
    doc_nonce = os.urandom(12)
    aad = _doc_aad(client_id, agreement_id, version, form_type, orig_sha)
    ciphertext = AESGCM(dek).encrypt(doc_nonce, raw_bytes, aad)
    ct_sha = hashlib.sha256(ciphertext).hexdigest()

    wrap_nonce = os.urandom(12)
    wrapped_dek = AESGCM(key_service._wrapping_key).encrypt(wrap_nonce, dek, aad)

    rel_path = f"{client_id}/{uuid.uuid4().hex}.doc.enc"
    abs_path = _docs_root(db_path) / rel_path
    abs_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    def _write_blob(staged: Path):
        staged.write_bytes(ciphertext)
        os.chmod(staged, 0o600)

    publish_new(abs_path, _write_blob)

    import base64

    try:
        with conn:
            conn.execute(
                """INSERT INTO zav_agreement_documents (
                    cliente_id, agreement_id, agreement_version, form_type, filename, mime_type,
                    original_sha256, byte_size, storage_relpath, wrapped_key_b64, doc_nonce_b64,
                    ciphertext_sha256, deposited_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    client_id,
                    agreement_id,
                    version,
                    form_type,
                    clean_name,
                    mime_type,
                    orig_sha,
                    len(raw_bytes),
                    rel_path,
                    base64.b64encode(wrap_nonce + wrapped_dek).decode("ascii"),
                    base64.b64encode(doc_nonce).decode("ascii"),
                    ct_sha,
                    deposited_by,
                ),
            )
    except Exception:
        abs_path.unlink(missing_ok=True)
        raise

    return {
        "cliente_id": client_id,
        "agreement_id": agreement_id,
        "agreement_version": version,
        "form_type": form_type,
        "filename": clean_name,
        "mime_type": mime_type,
        "original_sha256": orig_sha,
        "ciphertext_sha256": ct_sha,
        "byte_size": len(raw_bytes),
        "immutable": True,
    }


def _decrypt_agreement_document_row(
    db_path: str, key_service: ZavKeyService, row: sqlite3.Row
) -> Tuple[bytes, Dict[str, Any]]:
    import base64

    abs_path = _docs_root(db_path) / row["storage_relpath"]
    if not abs_path.is_file():
        raise FileNotFoundError(f"Encrypted document missing for {row['agreement_id']} v{row['agreement_version']}")
    ciphertext = abs_path.read_bytes()
    if hashlib.sha256(ciphertext).hexdigest() != row["ciphertext_sha256"]:
        raise ValueError("Encrypted contract object failed ciphertext integrity check")

    aad = _doc_aad(
        row["cliente_id"],
        row["agreement_id"],
        int(row["agreement_version"]),
        row["form_type"],
        row["original_sha256"],
    )
    wrapped_blob = base64.b64decode(row["wrapped_key_b64"], validate=True)
    doc_nonce = base64.b64decode(row["doc_nonce_b64"], validate=True)
    if len(wrapped_blob) <= 12 or len(doc_nonce) != 12:
        raise ValueError("Corrupt wrapped key or nonce")

    try:
        dek = AESGCM(key_service._wrapping_key).decrypt(wrapped_blob[:12], wrapped_blob[12:], aad)
        plaintext = AESGCM(dek).decrypt(doc_nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise PermissionError("Failed to authenticate/decrypt contract object with active KEK") from exc

    if len(plaintext) != int(row["byte_size"]) or hashlib.sha256(plaintext).hexdigest() != row["original_sha256"]:
        raise ValueError("Decrypted contract original failed SHA-256 verification")

    meta = {
        "cliente_id": row["cliente_id"],
        "agreement_id": row["agreement_id"],
        "agreement_version": int(row["agreement_version"]),
        "form_type": row["form_type"],
        "filename": row["filename"],
        "mime_type": row["mime_type"],
        "original_sha256": row["original_sha256"],
        "byte_size": int(row["byte_size"]),
    }
    return plaintext, meta


def _record_private_read_audit(
    db_path: str,
    client_id: str,
    user_id: str,
    soggetto_id: Optional[str],
    resource_type: str,
    resource_id: str,
    territory: Optional[str],
    decision: str,
    reason: str,
):
    """Secret-free access decision audit log (never stores protected payload/keys)."""
    try:
        wconn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=rw", uri=True)
        try:
            with wconn:
                wconn.execute(
                    """INSERT INTO zav_private_read_audit (
                        audit_id, cliente_id, user_id, soggetto_id, resource_type, resource_id, territory, decision, reason
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        f"AUD-{uuid.uuid4().hex[:12].upper()}",
                        client_id or "UNKNOWN",
                        user_id,
                        soggetto_id,
                        resource_type,
                        resource_id,
                        territory,
                        decision,
                        reason[:240],
                    ),
                )
        finally:
            wconn.close()
    except sqlite3.Error:
        pass


# =============================================================================
# Multi-Domain Cent-Exact Accounting Engine
# (master | nr_producer | nr_aie | publishing)
# =============================================================================
def register_economic_split(
    conn: sqlite3.Connection,
    client_id: str,
    domain: str,
    object_type: str,
    object_id: str,
    soggetto_id: str,
    territory: str,
    share_bps: int,
    valid_from: str,
    valid_to: Optional[str] = None,
    source_agreement_id: Optional[str] = None,
    status: str = "active",
    split_id: Optional[str] = None,
) -> Dict[str, Any]:
    if domain not in VALID_DOMAINS:
        raise ValueError(f"Unsupported accounting domain: {domain}")
    if object_type not in ("recording", "work"):
        raise ValueError("object_type must be 'recording' or 'work'")
    if status not in ("active", "disputed"):
        raise ValueError("status must be 'active' or 'disputed'")
    terr = territory.strip().upper()
    if terr != "WORLDWIDE" and not re.fullmatch(r"[A-Z]{2}", terr):
        raise ValueError("territory must be ISO-2 or WORLDWIDE")
    bps = int(share_bps)
    if bps <= 0 or bps > 10000:
        raise ValueError("share_bps must be between 1 and 10000 (100.00%)")
    date.fromisoformat(valid_from)
    if valid_to and date.fromisoformat(valid_to) < date.fromisoformat(valid_from):
        raise ValueError("valid_to cannot precede valid_from")

    sid = split_id or f"SPL-{uuid.uuid4().hex[:10].upper()}"
    with conn:
        conn.execute(
            """INSERT INTO zav_economic_splits (
                split_id, cliente_id, domain, object_type, object_id, soggetto_id,
                territory, share_bps, valid_from, valid_to, source_agreement_id, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (sid, client_id, domain, object_type, object_id, soggetto_id, terr, bps, valid_from, valid_to, source_agreement_id, status),
        )
    return {
        "split_id": sid,
        "cliente_id": client_id,
        "domain": domain,
        "object_type": object_type,
        "object_id": object_id,
        "soggetto_id": soggetto_id,
        "territory": terr,
        "share_bps": bps,
        "valid_from": valid_from,
        "valid_to": valid_to,
        "status": status,
    }


def _ensure_period_open(conn: sqlite3.Connection, client_id: str, periodo: str, currency: str):
    date.fromisoformat(periodo + "-01")
    row = conn.execute(
        "SELECT status FROM zav_accounting_periods WHERE cliente_id=? AND periodo=? AND currency=?",
        (client_id, periodo, currency),
    ).fetchone()
    if not row:
        with conn:
            conn.execute(
                "INSERT INTO zav_accounting_periods (cliente_id, periodo, currency, status) VALUES (?, ?, ?, 'open')",
                (client_id, periodo, currency),
            )
        return "open"
    if row["status"] == "closed":
        raise RuntimeError(f"Accounting period {periodo} ({currency}) is closed; reopen balance before posting adjustments or reversals")
    return row["status"]


def _allocate_cents_largest_remainder(net_cents: int, weighted_items: List[Tuple[str, int]]) -> Dict[str, int]:
    """Deterministic cent-exact largest-remainder allocation (sum of BPS <= 10000).
    Supports positive and negative (reversal) amounts cleanly with stable tie-break by key."""
    sign = 1 if net_cents >= 0 else -1
    abs_net = abs(net_cents)
    total_bps = sum(bps for _, bps in weighted_items)
    if total_bps < 0 or total_bps > 10000:
        raise ValueError(f"Invalid total split basis points: {total_bps}")
    if total_bps == 0 or abs_net == 0:
        return {k: 0 for k, _ in weighted_items}

    # Exact total target cents for the weighted portion (rounded half-to-even or floor+remainder against full 10000)
    # Include an explicit '__UNALLOCATED__' bucket when total_bps < 10000 so active + suspended == net_cents EXACTLY!
    buckets = list(weighted_items)
    if total_bps < 10000:
        buckets.append(("__SUSPENDED__", 10000 - total_bps))

    raw = {k: Fraction(abs_net * bps, 10000) for k, bps in buckets}
    parts = {k: int(v) for k, v in raw.items()}
    remainder = abs_net - sum(parts.values())
    for k in sorted(parts.keys(), key=lambda name: (-(raw[name] - parts[name]), name))[:remainder]:
        parts[k] += 1
    return {k: sign * v for k, v in parts.items()}


def _select_applicable_splits(
    conn: sqlite3.Connection,
    client_id: str,
    domain: str,
    object_type: str,
    object_id: str,
    territory: str,
    usage_date: str,
) -> List[sqlite3.Row]:
    terr = territory.strip().upper()
    specific = conn.execute(
        """SELECT * FROM zav_economic_splits
           WHERE cliente_id=? AND domain=? AND object_type=? AND object_id=?
             AND territory=? AND valid_from <= ? AND (valid_to IS NULL OR valid_to >= ?)
           ORDER BY soggetto_id, split_id""",
        (client_id, domain, object_type, object_id, terr, usage_date, usage_date),
    ).fetchall()
    if specific:
        return specific
    return conn.execute(
        """SELECT * FROM zav_economic_splits
           WHERE cliente_id=? AND domain=? AND object_type=? AND object_id=?
             AND territory='WORLDWIDE' AND valid_from <= ? AND (valid_to IS NULL OR valid_to >= ?)
           ORDER BY soggetto_id, split_id""",
        (client_id, domain, object_type, object_id, usage_date, usage_date),
    ).fetchall()


def post_accounting_line(
    conn: sqlite3.Connection,
    client_id: str,
    domain: str,
    object_type: str,
    object_id: str,
    territory: str,
    periodo: str,
    usage_date: str,
    net_cents: int,
    currency: str = "EUR",
    idempotency_key: Optional[str] = None,
    note: str = "",
) -> Dict[str, Any]:
    """Posts a multi-domain usage line using exact usage_date (supporting mid-period split changes)
    and surgical contested-share suspension (zero-cent variance invariant)."""
    if domain not in VALID_DOMAINS:
        raise ValueError(f"Unsupported domain: {domain}")
    if object_type not in ("recording", "work"):
        raise ValueError("object_type must be 'recording' or 'work'")
    if not usage_date.startswith(periodo + "-"):
        raise ValueError(f"usage_date {usage_date} must fall within period {periodo}")
    date.fromisoformat(usage_date)
    terr = territory.strip().upper()
    cur = currency.strip().upper()
    idem = idempotency_key or f"line:{client_id}:{domain}:{object_id}:{terr}:{usage_date}:{net_cents}:{uuid.uuid4().hex[:8]}"

    existing = conn.execute(
        "SELECT * FROM zav_accounting_lines WHERE idempotency_key=?", (idem,)
    ).fetchone()
    if existing:
        allocs = [dict(r) for r in conn.execute("SELECT * FROM zav_accounting_allocations WHERE line_id=?", (existing["line_id"],))]
        return {"line": dict(existing), "allocations": allocs, "idempotent_replay": True}

    _ensure_period_open(conn, client_id, periodo, cur)

    splits = _select_applicable_splits(conn, client_id, domain, object_type, object_id, terr, usage_date)
    active_splits = [s for s in splits if s["status"] == "active"]
    disputed_splits = [s for s in splits if s["status"] == "disputed"]
    total_all_bps = sum(int(s["share_bps"]) for s in splits)
    if total_all_bps > 10000:
        raise ValueError(f"Over-allocated split schedule ({total_all_bps} bps > 10000 bps)")

    # Check active surgical dispute suspension for THIS exact (object, domain, territory, usage_date)
    from mandate_dispute_governance import active_dispute_suspension_bps

    case_susp_bps, case_susp_id = active_dispute_suspension_bps(
        conn, client_id, domain, object_type, object_id, terr, usage_date
    )

    line_id = f"ACC-{uuid.uuid4().hex[:10].upper()}"
    alloc_rows = []
    if not active_splits:
        allocated_cents = 0
        suspended_cents = int(net_cents)
        status = "suspended"
    else:
        # Aggregate active bps per soggetto_id
        by_subj: Dict[str, int] = {}
        for s in active_splits:
            by_subj[s["soggetto_id"]] = by_subj.get(s["soggetto_id"], 0) + int(s["share_bps"])
        # If an open dispute targets THIS exact territory & period and wasn't already deducted via disputed_splits,
        # surgically carve out ONLY case_susp_bps so the remaining (100 - disputed_share)% keeps allocating!
        already_carved_bps = max(0, 10000 - sum(by_subj.values()))
        extra_susp_bps = max(0, case_susp_bps - already_carved_bps)
        if extra_susp_bps > 0 and sum(by_subj.values()) > 0:
            active_sum = sum(by_subj.values())
            remaining_active = max(0, active_sum - extra_susp_bps)
            # Pro-rate active bps deterministically into remaining_active
            raw_scaled = {k: Fraction(v * remaining_active, active_sum) for k, v in by_subj.items()}
            scaled = {k: int(v) for k, v in raw_scaled.items()}
            rem_bps = remaining_active - sum(scaled.values())
            for k in sorted(scaled.keys(), key=lambda nm: (-(raw_scaled[nm] - scaled[nm]), nm))[:rem_bps]:
                scaled[k] += 1
            by_subj = {k: v for k, v in scaled.items() if v > 0}

        dist = _allocate_cents_largest_remainder(int(net_cents), sorted(by_subj.items()))
        suspended_cents = dist.pop("__SUSPENDED__", 0)
        allocated_cents = sum(dist.values())
        assert allocated_cents + suspended_cents == int(net_cents), "Cent reconciliation invariant violated"
        status = "allocated" if suspended_cents == 0 else "partial_suspended"
        for subj_id, amt in sorted(dist.items()):
            alloc_rows.append((
                f"ALC-{uuid.uuid4().hex[:10].upper()}",
                line_id,
                client_id,
                domain,
                object_type,
                object_id,
                subj_id,
                terr,
                periodo,
                usage_date,
                cur,
                by_subj[subj_id],
                amt,
                "standard",
            ))

    note_final = note or (
        f"Contested share suspended by {case_susp_id} ({case_susp_bps} bps)" if case_susp_id else
        (f"Contested share suspended ({sum(int(s['share_bps']) for s in disputed_splits)} bps)" if disputed_splits else "")
    )

    with conn:
        conn.execute(
            """INSERT INTO zav_accounting_lines (
                line_id, idempotency_key, cliente_id, domain, line_type, original_line_id,
                object_type, object_id, territory, periodo, usage_date, currency,
                net_cents, allocated_cents, suspended_cents, status, note
            ) VALUES (?, ?, ?, ?, 'usage', NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                line_id,
                idem,
                client_id,
                domain,
                object_type,
                object_id,
                terr,
                periodo,
                usage_date,
                cur,
                int(net_cents),
                allocated_cents,
                suspended_cents,
                status,
                note_final,
            ),
        )
        if alloc_rows:
            conn.executemany(
                """INSERT INTO zav_accounting_allocations (
                    alloc_id, line_id, cliente_id, domain, object_type, object_id, soggetto_id,
                    territory, periodo, usage_date, currency, share_bps, amount_cents, allocation_kind
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                alloc_rows,
            )

    line_d = dict(conn.execute("SELECT * FROM zav_accounting_lines WHERE line_id=?", (line_id,)).fetchone())
    allocs_d = [dict(r) for r in conn.execute("SELECT * FROM zav_accounting_allocations WHERE line_id=? ORDER BY soggetto_id", (line_id,))]
    return {"line": line_d, "allocations": allocs_d, "idempotent_replay": False}


def post_reversal_line(
    conn: sqlite3.Connection,
    client_id: str,
    original_line_id: str,
    reversal_cents: Optional[int] = None,
    idempotency_key: Optional[str] = None,
    reason: str = "DSP reversal / storno",
) -> Dict[str, Any]:
    """Posts an immutable negative reversal (storno) referencing original_line_id using the exact
    historical split active on original_line_id. Fails closed if the period is closed."""
    orig = conn.execute(
        "SELECT * FROM zav_accounting_lines WHERE cliente_id=? AND line_id=?",
        (client_id, original_line_id),
    ).fetchone()
    if not orig:
        raise ValueError(f"Original accounting line {original_line_id} not found")
    if orig["line_type"] != "usage":
        raise ValueError("Reversal must reference a source 'usage' line")

    rev_cents = -abs(int(reversal_cents if reversal_cents is not None else orig["net_cents"]))
    if abs(rev_cents) > abs(int(orig["net_cents"])):
        raise ValueError("Reversal amount cannot exceed original line net amount")

    idem = idempotency_key or f"rev:{client_id}:{original_line_id}:{rev_cents}"
    existing = conn.execute("SELECT * FROM zav_accounting_lines WHERE idempotency_key=?", (idem,)).fetchone()
    if existing:
        allocs = [dict(r) for r in conn.execute("SELECT * FROM zav_accounting_allocations WHERE line_id=?", (existing["line_id"],))]
        return {"line": dict(existing), "allocations": allocs, "idempotent_replay": True}

    _ensure_period_open(conn, client_id, orig["periodo"], orig["currency"])

    orig_allocs = conn.execute(
        "SELECT soggetto_id, share_bps, amount_cents FROM zav_accounting_allocations WHERE line_id=? ORDER BY soggetto_id",
        (original_line_id,),
    ).fetchall()

    rev_line_id = f"REV-{uuid.uuid4().hex[:10].upper()}"
    alloc_rows = []
    if not orig_allocs:
        allocated_cents = 0
        suspended_cents = rev_cents
    else:
        weighted = [(r["soggetto_id"], int(r["share_bps"])) for r in orig_allocs]
        dist = _allocate_cents_largest_remainder(rev_cents, weighted)
        suspended_cents = dist.pop("__SUSPENDED__", 0)
        allocated_cents = sum(dist.values())
        assert allocated_cents + suspended_cents == rev_cents
        bps_map = {r["soggetto_id"]: int(r["share_bps"]) for r in orig_allocs}
        for subj_id, amt in sorted(dist.items()):
            alloc_rows.append((
                f"ALC-{uuid.uuid4().hex[:10].upper()}",
                rev_line_id,
                client_id,
                orig["domain"],
                orig["object_type"],
                orig["object_id"],
                subj_id,
                orig["territory"],
                orig["periodo"],
                orig["usage_date"],
                orig["currency"],
                bps_map[subj_id],
                amt,
                "reversal",
            ))

    with conn:
        conn.execute(
            """INSERT INTO zav_accounting_lines (
                line_id, idempotency_key, cliente_id, domain, line_type, original_line_id,
                object_type, object_id, territory, periodo, usage_date, currency,
                net_cents, allocated_cents, suspended_cents, status, note
            ) VALUES (?, ?, ?, ?, 'reversal', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'reversed', ?)""",
            (
                rev_line_id,
                idem,
                client_id,
                orig["domain"],
                original_line_id,
                orig["object_type"],
                orig["object_id"],
                orig["territory"],
                orig["periodo"],
                orig["usage_date"],
                orig["currency"],
                rev_cents,
                allocated_cents,
                suspended_cents,
                reason,
            ),
        )
        if alloc_rows:
            conn.executemany(
                """INSERT INTO zav_accounting_allocations (
                    alloc_id, line_id, cliente_id, domain, object_type, object_id, soggetto_id,
                    territory, periodo, usage_date, currency, share_bps, amount_cents, allocation_kind
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                alloc_rows,
            )

    line_d = dict(conn.execute("SELECT * FROM zav_accounting_lines WHERE line_id=?", (rev_line_id,)).fetchone())
    allocs_d = [dict(r) for r in conn.execute("SELECT * FROM zav_accounting_allocations WHERE line_id=? ORDER BY soggetto_id", (rev_line_id,))]
    return {"line": line_d, "allocations": allocs_d, "idempotent_replay": False}


def close_accounting_period(conn: sqlite3.Connection, client_id: str, periodo: str, currency: str = "EUR") -> Dict[str, Any]:
    cur = currency.strip().upper()
    rec = get_period_reconciliation(conn, client_id, periodo, cur)
    if rec["variance_cents"] != 0:
        raise ValueError(f"Cannot close period with non-zero cent variance: {rec['variance_cents']}")
    now_iso = datetime.now(timezone.utc).isoformat()
    with conn:
        conn.execute(
            """INSERT INTO zav_accounting_periods (cliente_id, periodo, currency, status, close_count, closed_at)
               VALUES (?, ?, ?, 'closed', 1, ?)
               ON CONFLICT(cliente_id, periodo, currency) DO UPDATE SET
                 status='closed', close_count=close_count+1, closed_at=excluded.closed_at""",
            (client_id, periodo, cur, now_iso),
        )
    return get_period_reconciliation(conn, client_id, periodo, cur)


def reopen_accounting_period(
    conn: sqlite3.Connection, client_id: str, periodo: str, reason: str, currency: str = "EUR"
) -> Dict[str, Any]:
    if not reason or len(reason.strip()) < 5:
        raise ValueError("A documented reopening reason is required")
    cur = currency.strip().upper()
    row = conn.execute(
        "SELECT status FROM zav_accounting_periods WHERE cliente_id=? AND periodo=? AND currency=?",
        (client_id, periodo, cur),
    ).fetchone()
    if not row or row["status"] != "closed":
        raise ValueError(f"Period {periodo} ({cur}) is not closed")
    now_iso = datetime.now(timezone.utc).isoformat()
    with conn:
        conn.execute(
            """UPDATE zav_accounting_periods
               SET status='reopened', reopen_count=reopen_count+1, reopened_at=?, reopen_reason=?
               WHERE cliente_id=? AND periodo=? AND currency=?""",
            (now_iso, reason.strip(), client_id, periodo, cur),
        )
    return get_period_reconciliation(conn, client_id, periodo, cur)


def settle_contested_line(
    conn: sqlite3.Connection,
    client_id: str,
    target_line_id: str,
    settled_bps_by_subject: Dict[str, int],
    idempotency_key: Optional[str] = None,
    reason: str = "Contested share settled on reopened balance",
) -> Dict[str, Any]:
    """Releases suspended_cents from a partial_suspended/suspended line by posting immutable
    reopening_adjustment allocations without overwriting historical rows."""
    orig = conn.execute(
        "SELECT * FROM zav_accounting_lines WHERE cliente_id=? AND line_id=?",
        (client_id, target_line_id),
    ).fetchone()
    if not orig:
        raise ValueError(f"Line {target_line_id} not found")
    susp_cents = int(orig["suspended_cents"])
    if susp_cents == 0:
        return {"status": "already_settled", "line_id": target_line_id, "released_cents": 0}

    _ensure_period_open(conn, client_id, orig["periodo"], orig["currency"])

    idem = idempotency_key or f"settle:{client_id}:{target_line_id}:{json.dumps(settled_bps_by_subject, sort_keys=True)}"
    existing = conn.execute("SELECT * FROM zav_accounting_lines WHERE idempotency_key=?", (idem,)).fetchone()
    if existing:
        allocs = [dict(r) for r in conn.execute("SELECT * FROM zav_accounting_allocations WHERE line_id=?", (existing["line_id"],))]
        return {"line": dict(existing), "allocations": allocs, "idempotent_replay": True}

    total_settled_bps = sum(int(v) for v in settled_bps_by_subject.values())
    if total_settled_bps <= 0:
        raise ValueError("Settled split shares must be positive")

    # Normalize settled_bps_by_subject across the suspended slice (exact cent distribution of susp_cents)
    abs_s = abs(susp_cents)
    sign = 1 if susp_cents >= 0 else -1
    raw = {subj: Fraction(abs_s * int(bps), total_settled_bps) for subj, bps in settled_bps_by_subject.items()}
    parts = {subj: int(val) for subj, val in raw.items()}
    rem = abs_s - sum(parts.values())
    for subj in sorted(parts.keys(), key=lambda s: (-(raw[s] - parts[s]), s))[:rem]:
        parts[subj] += 1
    distributed = {subj: sign * v for subj, v in parts.items()}
    assert sum(distributed.values()) == susp_cents

    adj_line_id = f"ADJ-{uuid.uuid4().hex[:10].upper()}"
    alloc_rows = [
        (
            f"ALC-{uuid.uuid4().hex[:10].upper()}",
            adj_line_id,
            client_id,
            orig["domain"],
            orig["object_type"],
            orig["object_id"],
            subj_id,
            orig["territory"],
            orig["periodo"],
            orig["usage_date"],
            orig["currency"],
            int(settled_bps_by_subject[subj_id]),
            amt,
            "reopening_adjustment",
        )
        for subj_id, amt in sorted(distributed.items())
    ]

    with conn:
        # Net-zero cash-line (net_cents=0) that moves +susp_cents from suspended into allocated!
        conn.execute(
            """INSERT INTO zav_accounting_lines (
                line_id, idempotency_key, cliente_id, domain, line_type, original_line_id,
                object_type, object_id, territory, periodo, usage_date, currency,
                net_cents, allocated_cents, suspended_cents, status, note
            ) VALUES (?, ?, ?, ?, 'reopening_adjustment', ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, 'allocated', ?)""",
            (
                adj_line_id,
                idem,
                client_id,
                orig["domain"],
                target_line_id,
                orig["object_type"],
                orig["object_id"],
                orig["territory"],
                orig["periodo"],
                orig["usage_date"],
                orig["currency"],
                susp_cents,
                -susp_cents,
                reason,
            ),
        )
        conn.executemany(
            """INSERT INTO zav_accounting_allocations (
                alloc_id, line_id, cliente_id, domain, object_type, object_id, soggetto_id,
                territory, periodo, usage_date, currency, share_bps, amount_cents, allocation_kind
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            alloc_rows,
        )

    return {
        "line": dict(conn.execute("SELECT * FROM zav_accounting_lines WHERE line_id=?", (adj_line_id,)).fetchone()),
        "allocations": [dict(r) for r in conn.execute("SELECT * FROM zav_accounting_allocations WHERE line_id=? ORDER BY soggetto_id", (adj_line_id,))],
        "released_cents": susp_cents,
        "idempotent_replay": False,
    }


def get_period_reconciliation(
    conn: sqlite3.Connection, client_id: str, periodo: str, currency: str = "EUR"
) -> Dict[str, Any]:
    cur = currency.strip().upper()
    per_row = conn.execute(
        "SELECT * FROM zav_accounting_periods WHERE cliente_id=? AND periodo=? AND currency=?",
        (client_id, periodo, cur),
    ).fetchone()
    line_sums = conn.execute(
        """SELECT COALESCE(SUM(net_cents), 0) AS net_cents,
                  COALESCE(SUM(allocated_cents), 0) AS allocated_cents,
                  COALESCE(SUM(suspended_cents), 0) AS suspended_cents,
                  COUNT(*) AS lines_count
           FROM zav_accounting_lines
           WHERE cliente_id=? AND periodo=? AND currency=?""",
        (client_id, periodo, cur),
    ).fetchone()
    alloc_sum = conn.execute(
        """SELECT COALESCE(SUM(amount_cents), 0)
           FROM zav_accounting_allocations
           WHERE cliente_id=? AND periodo=? AND currency=?""",
        (client_id, periodo, cur),
    ).fetchone()[0]
    by_domain = [
        dict(r)
        for r in conn.execute(
            """SELECT domain,
                      COALESCE(SUM(net_cents), 0) AS net_cents,
                      COALESCE(SUM(allocated_cents), 0) AS allocated_cents,
                      COALESCE(SUM(suspended_cents), 0) AS suspended_cents
               FROM zav_accounting_lines
               WHERE cliente_id=? AND periodo=? AND currency=?
               GROUP BY domain ORDER BY domain""",
            (client_id, periodo, cur),
        ).fetchall()
    ]
    by_subject = [
        dict(r)
        for r in conn.execute(
            """SELECT soggetto_id, domain, territory,
                      COALESCE(SUM(amount_cents), 0) AS amount_cents
               FROM zav_accounting_allocations
               WHERE cliente_id=? AND periodo=? AND currency=?
               GROUP BY soggetto_id, domain, territory
               ORDER BY soggetto_id, domain, territory""",
            (client_id, periodo, cur),
        ).fetchall()
    ]
    net_c = int(line_sums["net_cents"])
    alloc_c = int(alloc_sum)
    susp_c = int(line_sums["suspended_cents"])
    variance_c = net_c - (alloc_c + susp_c)
    return {
        "cliente_id": client_id,
        "periodo": periodo,
        "currency": cur,
        "period_status": per_row["status"] if per_row else "open",
        "close_count": int(per_row["close_count"]) if per_row else 0,
        "reopen_count": int(per_row["reopen_count"]) if per_row else 0,
        "lines_count": int(line_sums["lines_count"]),
        "total_net_cents": net_c,
        "total_allocated_cents": alloc_c,
        "total_suspended_cents": susp_c,
        "variance_cents": variance_c,
        "balanced_to_the_cent": (variance_c == 0 and int(line_sums["allocated_cents"]) == alloc_c),
        "by_domain": by_domain,
        "by_subject": by_subject,
    }


def build_isolated_statement_extract(
    conn: sqlite3.Connection,
    client_id: str,
    subject_ids: Set[str],
    periodo: Optional[str] = None,
    domain: Optional[str] = None,
    territory: Optional[str] = None,
    currency: str = "EUR",
) -> Dict[str, Any]:
    """Builds a strictly subject-isolated economic statement extract across all 4 domains."""
    if not subject_ids:
        raise PermissionError("Verified subject representation required for statement extract")
    q = ",".join("?" for _ in subject_ids)
    conds = ["a.cliente_id = ?", f"a.soggetto_id IN ({q})", "a.currency = ?"]
    params: List[Any] = [client_id, *sorted(subject_ids), currency.strip().upper()]
    if periodo:
        conds.append("a.periodo = ?")
        params.append(periodo)
    if domain:
        conds.append("a.domain = ?")
        params.append(domain)
    if territory:
        conds.append("a.territory = ?")
        params.append(territory.strip().upper())

    rows = [
        dict(r)
        for r in conn.execute(
            f"""SELECT a.alloc_id, a.line_id, a.domain, a.object_type, a.object_id,
                       a.soggetto_id, a.territory, a.periodo, a.usage_date, a.currency,
                       a.share_bps, a.amount_cents, a.allocation_kind, l.line_type, l.original_line_id
                FROM zav_accounting_allocations a
                JOIN zav_accounting_lines l ON l.line_id = a.line_id
                WHERE {' AND '.join(conds)}
                ORDER BY a.periodo, a.usage_date, a.domain, a.alloc_id""",
            params,
        ).fetchall()
    ]
    total_cents = sum(int(r["amount_cents"]) for r in rows)
    by_domain: Dict[str, int] = {}
    for r in rows:
        by_domain[r["domain"]] = by_domain.get(r["domain"], 0) + int(r["amount_cents"])

    payload = {
        "cliente_id": client_id,
        "subjects": sorted(subject_ids),
        "periodo": periodo or "ALL",
        "domain_filter": domain or "ALL",
        "territory_filter": (territory.strip().upper() if territory else "ALL"),
        "currency": currency.strip().upper(),
        "total_cents": total_cents,
        "total_formatted": f"{Decimal(total_cents) / Decimal(100):.2f}",
        "by_domain_cents": by_domain,
        "allocations_count": len(rows),
        "allocations": rows,
    }
    payload["extract_sha256"] = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return payload


def _has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        ).fetchone()
    )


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


def _norm_upper_set(val: Any) -> Set[str]:
    if val is None:
        return set()
    if isinstance(val, str):
        return {x.strip().upper() for x in val.split(",") if x.strip()}
    if isinstance(val, (list, tuple, set)):
        out: Set[str] = set()
        for item in val:
            out.update(_norm_upper_set(item))
        return out
    return set()


def _norm_str_set(val: Any) -> Set[str]:
    if val is None:
        return set()
    if isinstance(val, str):
        return {x.strip() for x in val.split(",") if x.strip()}
    if isinstance(val, (list, tuple, set)):
        out: Set[str] = set()
        for item in val:
            out.update(_norm_str_set(item))
        return out
    return set()


def _dates_overlap(start_a: str, end_a: Optional[str], start_b: str, end_b: Optional[str]) -> bool:
    if end_a and end_a < start_b:
        return False
    if end_b and end_b < start_a:
        return False
    return True


def _territory_covered_by_grant(
    req_terrs: Set[str],
    grant_scope: str,
    grant_inc: Set[str],
    grant_exc: Set[str],
) -> bool:
    """True iff EVERY territory in req_terrs is covered by the grant and NOT excluded."""
    if not req_terrs:
        return False
    g_global = (grant_scope.upper() == "WORLDWIDE") or ("WORLDWIDE" in grant_inc)
    if "WORLDWIDE" in req_terrs:
        return g_global and not bool(grant_exc)
    if req_terrs.intersection(grant_exc):
        return False
    if g_global:
        return True
    return req_terrs.issubset(grant_inc)


RIGHT_TYPE_TO_ACCOUNTING_DOMAINS = {
    "publishing_admin": ("publishing",),
    "mechanical": ("publishing",),
    "synchronization": ("publishing", "master"),
    "master_license": ("master",),
    "neighboring_rights": ("nr_producer", "nr_aie"),
}


def grant_private_read_exception(
    conn: sqlite3.Connection,
    approver_user_auth: dict,
    client_id: str,
    beneficiary_user_id: str,
    resource_type: str,
    resource_key: str,
    expires_at: str,
    reason: str,
    valid_from: Optional[str] = None,
) -> Dict[str, Any]:
    """Grants a time-bounded, single-resource, operator-specific private read exception.
    STRICT INVARIANTS:
      - Only Global Admin (Owner) may grant an exception.
      - Bound to one exact beneficiary_user_id (no shared/role-wide exception).
      - Bound to one exact resource_key (no 'ALL' wildcard).
      - Mandatory expires_at >= valid_from."""
    if not approver_user_auth or not approver_user_auth.get("is_global_admin"):
        raise PermissionError("Global Admin (Owner) authority required to grant private read exception")
    if resource_type not in ("agreement_document", "package_private", "statement_extract"):
        raise ValueError(f"Unsupported resource_type for exception: {resource_type}")
    rkey = (resource_key or "").strip()
    if not rkey or rkey.upper() == "ALL" or "*" in rkey or rkey.upper().endswith(":ALL"):
        raise ValueError("Wildcard resource_key is forbidden; specify one exact resource identifier")
    beneficiary = (beneficiary_user_id or "").strip()
    if not beneficiary:
        raise ValueError("beneficiary_user_id is required")
    if not conn.execute("SELECT 1 FROM users WHERE user_id=?", (beneficiary,)).fetchone():
        raise ValueError(f"Unknown beneficiary user {beneficiary}")
    reason_clean = (reason or "").strip()
    if len(reason_clean) < 3:
        raise ValueError("Explicit reason is required for private read exception")
    if not (expires_at or "").strip():
        raise ValueError("Mandatory expires_at timestamp/date is required")

    now_utc = datetime.now(timezone.utc)
    vf_str = (valid_from or now_utc.isoformat()).strip()
    exp_str = expires_at.strip()
    vf_dt = _parse_iso_utc(vf_str)
    exp_dt = _parse_expiry_utc(exp_str)
    if exp_dt < vf_dt:
        raise ValueError("expires_at cannot precede valid_from")

    exc_id = f"PEXC-{uuid.uuid4().hex[:10].upper()}"
    proof = hashlib.sha256(
        f"OMA-PRIV-EXC-V1:{exc_id}:{client_id}:{beneficiary}:{resource_type}:{rkey}:{vf_str}:{exp_str}:{approver_user_auth['user_id']}".encode("utf-8")
    ).hexdigest()
    with conn:
        conn.execute(
            """INSERT INTO zav_private_read_exceptions (
                exception_id, cliente_id, beneficiary_user_id, resource_type, resource_key,
                approved_by_user_id, reason, valid_from, expires_at, status, approval_proof_sha256
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)""",
            (
                exc_id, client_id, beneficiary, resource_type, rkey,
                approver_user_auth["user_id"], reason_clean, vf_str, exp_str, proof,
            ),
        )
    return {
        "exception_id": exc_id,
        "cliente_id": client_id,
        "beneficiary_user_id": beneficiary,
        "resource_type": resource_type,
        "resource_key": rkey,
        "approved_by_user_id": approver_user_auth["user_id"],
        "valid_from": vf_str,
        "expires_at": exp_str,
        "status": "active",
        "approval_proof_sha256": proof,
    }


def revoke_private_read_exception(
    conn: sqlite3.Connection,
    approver_user_auth: dict,
    client_id: str,
    exception_id: str,
) -> Dict[str, Any]:
    if not approver_user_auth or not approver_user_auth.get("is_global_admin"):
        raise PermissionError("Global Admin (Owner) authority required to revoke private read exception")
    row = conn.execute(
        "SELECT * FROM zav_private_read_exceptions WHERE cliente_id=? AND exception_id=?",
        (client_id, exception_id),
    ).fetchone()
    if not row:
        raise ValueError(f"Private read exception {exception_id} not found")
    now_iso = datetime.now(timezone.utc).isoformat()
    with conn:
        conn.execute(
            """UPDATE zav_private_read_exceptions
               SET status='revoked', revoked_at=?, revoked_by_user_id=?
               WHERE exception_id=?""",
            (now_iso, approver_user_auth["user_id"], exception_id),
        )
    return {"exception_id": exception_id, "status": "revoked", "revoked_at": now_iso}


def _has_explicit_owner_private_read_approval(
    conn: sqlite3.Connection,
    client_id: str,
    beneficiary_user_id: str,
    resource_type: str,
    resource_key: str,
    on_time: Optional[str] = None,
) -> bool:
    """Checks for an active, non-expired, non-revoked Global Admin / Owner exception in
    zav_private_read_exceptions bound STRICTLY to (cliente_id, beneficiary_user_id, resource_type, resource_key).
    NEVER honors wildcard 'ALL' or exceptions granted to another operator or past expires_at."""
    if not beneficiary_user_id or not resource_key or not _has_table(conn, "zav_private_read_exceptions"):
        return False
    ref_dt = _parse_iso_utc(on_time) if on_time else datetime.now(timezone.utc)
    rows = conn.execute(
        """SELECT valid_from, expires_at FROM zav_private_read_exceptions
           WHERE cliente_id=? AND beneficiary_user_id=? AND resource_type=? AND resource_key=?
             AND status='active' AND revoked_at IS NULL""",
        (client_id, beneficiary_user_id, resource_type, resource_key),
    ).fetchall()
    for r in rows:
        try:
            vf_dt = _parse_iso_utc(r["valid_from"])
            exp_dt = _parse_expiry_utc(r["expires_at"])
        except ValueError:
            continue
        if vf_dt <= ref_dt <= exp_dt:
            return True
    return False


def _extract_agreement_scope(
    conn: sqlite3.Connection,
    client_id: str,
    doc_row: sqlite3.Row,
) -> Tuple[Set[Tuple[str, str]], Set[str], Set[str], str, Optional[str]]:
    """Extracts the exact (objects, right_types, territories, effective_from, effective_to)
    of a target agreement version from its confirmed right_grants and terms_json."""
    agr_id = doc_row["agreement_id"]
    ver = int(doc_row["agreement_version"])
    eff_from = str(doc_row["effective_from"])
    eff_to = str(doc_row["effective_to"]) if doc_row["effective_to"] else None

    objects: Set[Tuple[str, str]] = set()
    rights: Set[str] = set()
    territories: Set[str] = set()

    if _has_table(conn, "right_grants"):
        for gr in conn.execute(
            """SELECT object_type, object_id, right_type, territory_scope, territories_included, territories_excluded
               FROM right_grants
               WHERE cliente_id=? AND agreement_id=? AND agreement_version=?""",
            (client_id, agr_id, ver),
        ):
            objects.add((str(gr["object_type"]), str(gr["object_id"])))
            rights.add(str(gr["right_type"]))
            inc = _norm_upper_set(gr["territories_included"])
            exc = _norm_upper_set(gr["territories_excluded"])
            if str(gr["territory_scope"]).upper() == "WORLDWIDE" or "WORLDWIDE" in inc:
                territories.add("WORLDWIDE")
            else:
                territories.update(inc - exc)

    terms_raw = doc_row["terms_json"] if "terms_json" in doc_row.keys() else None
    terms = {}
    if terms_raw:
        try:
            terms = json.loads(terms_raw) or {}
        except Exception:
            terms = {}

    if isinstance(terms, dict):
        default_otype = str(terms.get("object_type") or "work").strip()
        for oid in (
            _norm_str_set(terms.get("objects"))
            | _norm_str_set(terms.get("object_id"))
            | _norm_str_set(terms.get("object_ids"))
            | _norm_str_set(terms.get("scheduled_objects"))
        ):
            objects.add((default_otype, oid))
        for wid in _norm_str_set(terms.get("works")):
            objects.add(("work", wid))
        for rid in _norm_str_set(terms.get("recordings")):
            objects.add(("recording", rid))

        for rt in _norm_str_set(terms.get("right_types")) | _norm_str_set(terms.get("right_type")):
            rights.add(rt)

        t_inc = _norm_upper_set(terms.get("territories")) | _norm_upper_set(terms.get("territories_included"))
        t_exc = _norm_upper_set(terms.get("territories_excluded"))
        t_scope = str(terms.get("territory_scope") or "").strip().upper()
        if t_scope == "WORLDWIDE" or "WORLDWIDE" in t_inc:
            territories.add("WORLDWIDE")
        elif t_inc:
            territories.update(t_inc - t_exc)

    return objects, rights, territories, eff_from, eff_to


def _has_scoped_mandate_for_agreement(
    conn: sqlite3.Connection,
    client_id: str,
    scoped_sids: Set[str],
    doc_row: sqlite3.Row,
    party_set: Set[str],
    req_territory: str,
    on_date: str,
) -> bool:
    """Strictly verifies whether caller's verified subject holds an active, confirmed administrative
    mandate (right_grants joined with accepted agreements) granted by a party of the target agreement
    that explicitly covers ALL of:
      1) exact object(s) (work / recording),
      2) exact right_type(s),
      3) exact territory (respecting territories_excluded), AND
      4) active date window (active on on_date AND overlapping the target agreement's effective window).
    An unrelated agreement between the same two parties on another work/right/territory/period ALWAYS returns False."""
    if not scoped_sids or not party_set or not _has_table(conn, "right_grants"):
        return False

    target_objects, target_rights, target_terrs, target_from, target_to = _extract_agreement_scope(conn, client_id, doc_row)
    # Fail closed if the target agreement's object, right_type, or territory scope is undocumented
    if not target_objects or not target_rights or not target_terrs:
        return False

    req_t = (req_territory or "WORLDWIDE").strip().upper()
    if req_t != "WORLDWIDE":
        # Requested territory must be part of the agreement's own territories if non-worldwide
        if "WORLDWIDE" not in target_terrs and req_t not in target_terrs:
            return False
        required_terrs = {req_t}
    else:
        required_terrs = set(target_terrs)

    q_s = ",".join("?" for _ in scoped_sids)
    q_p = ",".join("?" for _ in party_set)
    mandate_rows = conn.execute(
        f"""SELECT g.object_type, g.object_id, g.right_type, g.territory_scope,
                   g.territories_included, g.territories_excluded, g.valid_from, g.valid_to
            FROM right_grants g
            JOIN agreements a ON a.cliente_id=g.cliente_id AND a.agreement_id=g.agreement_id AND a.version=g.agreement_version
            WHERE g.cliente_id=? AND g.right_status='confirmed' AND a.status='accepted'
              AND g.grantee_id IN ({q_s})
              AND g.grantor_id IN ({q_p})
              AND g.valid_from <= ? AND (g.valid_to IS NULL OR g.valid_to >= ?)""",
        (client_id, *sorted(scoped_sids), *sorted(party_set), on_date, on_date),
    ).fetchall()
    if not mandate_rows:
        return False

    # Every (object, right_type) in the target agreement MUST be covered for required_terrs & overlapping window
    for obj_type, obj_id in target_objects:
        for rt in target_rights:
            covered = False
            for m in mandate_rows:
                if m["object_type"] != obj_type or m["object_id"] != obj_id:
                    continue
                if m["right_type"] != rt:
                    continue
                if not _dates_overlap(m["valid_from"], m["valid_to"], target_from, target_to):
                    continue
                if not _territory_covered_by_grant(
                    required_terrs,
                    str(m["territory_scope"]),
                    _norm_upper_set(m["territories_included"]),
                    _norm_upper_set(m["territories_excluded"]),
                ):
                    continue
                covered = True
                break
            if not covered:
                return False
    return True


def _active_mandate_grants_for_subject(
    conn: sqlite3.Connection,
    client_id: str,
    scoped_sids: Set[str],
    target_subject_id: str,
    on_date: str,
) -> List[Dict[str, Any]]:
    """Returns active, confirmed mandate grants granted by target_subject_id to scoped_sids on on_date."""
    if not scoped_sids or not _has_table(conn, "right_grants"):
        return []
    q_s = ",".join("?" for _ in scoped_sids)
    rows = conn.execute(
        f"""SELECT g.grant_id, g.object_type, g.object_id, g.right_type, g.territory_scope,
                   g.territories_included, g.territories_excluded, g.valid_from, g.valid_to
            FROM right_grants g
            JOIN agreements a ON a.cliente_id=g.cliente_id AND a.agreement_id=g.agreement_id AND a.version=g.agreement_version
            WHERE g.cliente_id=? AND g.right_status='confirmed' AND a.status='accepted'
              AND g.grantee_id IN ({q_s}) AND g.grantor_id = ?
              AND g.valid_from <= ? AND (g.valid_to IS NULL OR g.valid_to >= ?)""",
        (client_id, *sorted(scoped_sids), target_subject_id, on_date, on_date),
    ).fetchall()
    out = []
    for r in rows:
        out.append({
            "grant_id": r["grant_id"],
            "object_type": r["object_type"],
            "object_id": r["object_id"],
            "domains": set(RIGHT_TYPE_TO_ACCOUNTING_DOMAINS.get(r["right_type"], ())),
            "territory_scope": str(r["territory_scope"]),
            "territories_included": _norm_upper_set(r["territories_included"]),
            "territories_excluded": _norm_upper_set(r["territories_excluded"]),
            "valid_from": str(r["valid_from"]),
            "valid_to": str(r["valid_to"]) if r["valid_to"] else None,
        })
    return out


def _mandate_matches_allocation(mandates: List[Dict[str, Any]], alloc: Dict[str, Any]) -> bool:
    for m in mandates:
        if m["object_type"] != alloc["object_type"] or m["object_id"] != alloc["object_id"]:
            continue
        if alloc["domain"] not in m["domains"]:
            continue
        u_date = str(alloc["usage_date"])
        if u_date < m["valid_from"] or (m["valid_to"] and u_date > m["valid_to"]):
            continue
        if not _territory_covered_by_grant(
            {str(alloc["territory"]).upper()},
            m["territory_scope"],
            m["territories_included"],
            m["territories_excluded"],
        ):
            continue
        return True
    return False


def _mandate_covers_statement_query(
    mandates: List[Dict[str, Any]],
    req_domain: Optional[str],
    req_territory: Optional[str],
    req_periodo: Optional[str],
) -> bool:
    """Checks that at least one active mandate covers any explicitly requested domain/territory/periodo."""
    if not mandates:
        return False
    p_start = f"{req_periodo}-01" if req_periodo else None
    p_end = f"{req_periodo}-31" if req_periodo else None
    for m in mandates:
        if req_domain and req_domain not in m["domains"]:
            continue
        if req_territory and req_territory != "WORLDWIDE":
            if not _territory_covered_by_grant(
                {req_territory.upper()},
                m["territory_scope"],
                m["territories_included"],
                m["territories_excluded"],
            ):
                continue
        if p_start and p_end and not _dates_overlap(m["valid_from"], m["valid_to"], p_start, p_end):
            continue
        return True
    return False


# =============================================================================
# Single Unified Private Online Read Gateway
# =============================================================================
def authorize_and_read_private_resource(
    conn: sqlite3.Connection,
    db_path: str,
    key_service: ZavKeyService,
    user_auth: dict,
    client_id: str,
    resource_type: str,
    resource_id: str,
    version: Optional[int] = None,
    territory: str = "WORLDWIDE",
    periodo: Optional[str] = None,
    domain: Optional[str] = None,
    currency: str = "EUR",
    claimed_subject: Optional[str] = None,
    on_date: Optional[str] = None,
) -> Tuple[str, Any, Dict[str, Any]]:
    """Single online authorization gateway for EVERY private document & export:
      - 'agreement_document': decrypts KEK-wrapped original contract ONLY if caller is:
          (a) Global Admin (Owner), OR
          (b) direct party to THAT exact (agreement_id, version), OR
          (c) holds an active, confirmed administrative mandate explicitly covering THAT exact
              agreement's object(s), right_type(s), territory, and effective period, OR
          (d) is the exact named operator beneficiary of an active, non-expired single-resource
              Owner exception in zav_private_read_exceptions.
      - 'package_private': decrypts v2 ZAV private section filtered strictly to caller's verified subjects
        (including deterministic attachment_refs). Unfiltered override requires Global Admin or exact
        active beneficiary-bound Owner exception.
      - 'statement_extract': returns multi-domain extract for caller's own subjects, OR strictly
        mandate-filtered rows for another subject when covered by an active confirmed mandate on
        object/domain/territory/period, OR full extract for Global Admin / active Owner exception.
      - 'master_original': returns verified lossless original master ONLY with active download_original grant.
    Returns (response_kind: 'binary'|'json', content, headers_or_meta). Audits every allow/deny decision."""
    user_id = user_auth["user_id"]
    is_owner_admin = bool(user_auth.get("is_global_admin"))
    eff_date = on_date.strip()[:10] if (on_date and on_date.strip()) else date.today().isoformat()
    date.fromisoformat(eff_date)
    active_sids = get_active_subject_ids(conn, user_auth, client_id)
    if claimed_subject:
        if claimed_subject not in active_sids:
            _record_private_read_audit(db_path, client_id, user_id, claimed_subject, resource_type, resource_id, territory, "deny", "Claimed subject not verified for account")
            raise PermissionError("Claimed subject is not an active verified representation for this account")
        scoped_sids = {claimed_subject}
    else:
        scoped_sids = active_sids
    audit_subj = next(iter(sorted(scoped_sids)), None)
    operator = is_catalog_operator(conn, user_auth, client_id)

    # 1. Immutable Encrypted Agreement Original Document
    if resource_type == "agreement_document":
        ver = int(version or 1)
        res_key = f"{resource_id}@v{ver}"
        doc_row = conn.execute(
            """SELECT d.*, a.initiator_id, a.partner_id, a.effective_from, a.effective_to, a.terms_json
               FROM zav_agreement_documents d
               JOIN agreements a ON a.cliente_id=d.cliente_id AND a.agreement_id=d.agreement_id AND a.version=d.agreement_version
               WHERE d.cliente_id=? AND d.agreement_id=? AND d.agreement_version=?""",
            (client_id, resource_id, ver),
        ).fetchone()
        if not doc_row:
            _record_private_read_audit(db_path, client_id, user_id, audit_subj, resource_type, res_key, territory, "deny", "Document not found")
            raise FileNotFoundError(f"Agreement document {resource_id} v{ver} not found")

        party_set = {doc_row["initiator_id"], doc_row["partner_id"]}
        is_party = bool(scoped_sids.intersection(party_set))
        has_mandate = (
            not is_party
            and _has_scoped_mandate_for_agreement(conn, client_id, scoped_sids, doc_row, party_set, territory, eff_date)
        )
        has_owner_exc = operator and _has_explicit_owner_private_read_approval(
            conn, client_id, user_id, "agreement_document", res_key, on_time=on_date
        )
        if not (is_party or has_mandate or is_owner_admin or has_owner_exc):
            reason_d = (
                "Operator read exception requires active beneficiary-bound owner approval or scoped mandate"
                if operator
                else "Subject is not a party and holds no active scoped mandate for this contract's work/right/territory/period"
            )
            _record_private_read_audit(db_path, client_id, user_id, audit_subj, resource_type, res_key, territory, "deny", reason_d)
            raise PermissionError(f"Access denied: {reason_d} ({res_key})")

        raw_doc, meta = _decrypt_agreement_document_row(db_path, key_service, doc_row)
        _record_private_read_audit(db_path, client_id, user_id, audit_subj, resource_type, res_key, territory, "allow", "Decrypted verified contract original")
        return "binary", raw_doc, meta

    # 2. Private Section of an Issued ZAV v2 Package
    if resource_type == "package_private":
        ver = int(version or 1)
        res_key = f"{resource_id}@r{ver}"
        snap = conn.execute(
            """SELECT s.*, a.file_path
               FROM package_snapshots s
               JOIN zav_package_artifacts a USING(package_id, revision, cliente_id)
               WHERE s.cliente_id=? AND s.package_id=? AND s.revision=?""",
            (client_id, resource_id, ver),
        ).fetchone()
        if not snap:
            _record_private_read_audit(db_path, client_id, user_id, audit_subj, resource_type, res_key, territory, "deny", "Package snapshot not found")
            raise FileNotFoundError(f"Package {resource_id} rev {ver} not found")
        if snap["state"] != "released":
            _record_private_read_audit(db_path, client_id, user_id, audit_subj, resource_type, res_key, territory, "deny", "Package revision withdrawn")
            raise PermissionError("Package revision is withdrawn")

        has_owner_exc = operator and _has_explicit_owner_private_read_approval(
            conn, client_id, user_id, "package_private", res_key, on_time=on_date
        )
        unrestricted = is_owner_admin or has_owner_exc
        if not unrestricted and not scoped_sids:
            _record_private_read_audit(db_path, client_id, user_id, audit_subj, resource_type, res_key, territory, "deny", "Verified representation or explicit owner approval required")
            raise PermissionError("Verified representation (or active beneficiary-bound owner approval) required to inspect private package section")

        pkg_path = Path(snap["file_path"])
        with ZipFile(pkg_path, "r") as zf:
            check = verify_archive(zf, key_service.verify_manifest)
            if not check["is_valid"]:
                _record_private_read_audit(db_path, client_id, user_id, audit_subj, resource_type, res_key, territory, "deny", "Invalid v2 envelope")
                raise ValueError(check["diagnostics"])
            wrapped = zf.read("private/wrapped-key.bin")
            dek = key_service.decrypt_private_payload(key_service._wrapping_key, wrapped[:12], wrapped[12:])
            priv_nonce = zf.read("private/nonce.bin")
            priv_ct = zf.read("private/payload.bin")
            priv_obj = json.loads(key_service.decrypt_private_payload(dek, priv_nonce, priv_ct).decode("utf-8"))

        if not unrestricted:
            agrs = [
                a for a in priv_obj.get("agreements", [])
                if a.get("initiator_id") in scoped_sids or a.get("partner_id") in scoped_sids
            ]
            grants = [
                g for g in priv_obj.get("territorial_grants", [])
                if g.get("grantor_id") in scoped_sids or g.get("grantee_id") in scoped_sids
            ]
            if not agrs and not grants:
                reason_p = (
                    "Operator unfiltered package_private read requires active beneficiary-bound owner approval"
                    if operator
                    else "Caller holds no verified rights inside this package's private payload"
                )
                _record_private_read_audit(db_path, client_id, user_id, audit_subj, resource_type, res_key, territory, "deny", reason_p)
                raise PermissionError(reason_p)
            priv_obj = {
                "recipient": priv_obj.get("recipient"),
                "cliente_id": client_id,
                "agreements": agrs,
                "territorial_grants": grants,
                "validation_receipts": priv_obj.get("validation_receipts", []),
            }

        # Attach deterministic per-(agreement_id, version) resolution metadata for online private gateway
        attachment_refs = []
        for a in priv_obj.get("agreements", []):
            aid = a.get("agreement_id")
            aver = int(a.get("version") or 1)
            doc_meta = conn.execute(
                """SELECT filename, mime_type, original_sha256, byte_size
                   FROM zav_agreement_documents
                   WHERE cliente_id=? AND agreement_id=? AND agreement_version=?""",
                (client_id, aid, aver),
            ).fetchone()
            attachment_refs.append({
                "agreement_id": aid,
                "version": aver,
                "form_type": a.get("agreement_type"),
                "has_encrypted_original": bool(doc_meta),
                "filename": doc_meta["filename"] if doc_meta else None,
                "original_sha256": doc_meta["original_sha256"] if doc_meta else a.get("document_sha256"),
                "resolve_url": f"/api/zav/private/read?resource_type=agreement_document&resource_id={aid}&version={aver}",
            })
        priv_obj["attachment_refs"] = attachment_refs
        _record_private_read_audit(db_path, client_id, user_id, audit_subj, resource_type, res_key, territory, "allow", "Authorized private package read")
        return "json", {"package_id": resource_id, "revision": ver, "private_payload": priv_obj}, {}

    # 3. Isolated Multi-Domain Statement Extract
    if resource_type == "statement_extract":
        req_target = (resource_id or "").strip()
        mandate_filters: Optional[List[Dict[str, Any]]] = None
        if not req_target or req_target == "self":
            if not scoped_sids:
                _record_private_read_audit(db_path, client_id, user_id, audit_subj, resource_type, "self", territory, "deny", "No verified subject for extract")
                raise PermissionError("Verified subject representation required for statement extract")
            target_sids = scoped_sids
        else:
            if req_target in scoped_sids:
                target_sids = {req_target}
            else:
                has_owner_exc = operator and _has_explicit_owner_private_read_approval(
                    conn, client_id, user_id, "statement_extract", req_target, on_time=on_date
                )
                if is_owner_admin or has_owner_exc:
                    target_sids = {req_target}
                else:
                    mandates = _active_mandate_grants_for_subject(conn, client_id, scoped_sids, req_target, eff_date)
                    if not _mandate_covers_statement_query(mandates, domain, territory, periodo):
                        reason_s = (
                            f"Operator cross-subject statement read for {req_target} requires active beneficiary-bound owner approval or scoped mandate"
                            if operator
                            else f"Access denied: no active mandate covering requested domain/territory/period for subject {req_target}"
                        )
                        _record_private_read_audit(db_path, client_id, user_id, audit_subj, resource_type, req_target, territory, "deny", reason_s)
                        raise PermissionError(reason_s)
                    target_sids = {req_target}
                    mandate_filters = mandates

        extract = build_isolated_statement_extract(
            conn,
            client_id=client_id,
            subject_ids=target_sids,
            periodo=periodo,
            domain=domain,
            territory=None if territory == "WORLDWIDE" else territory,
            currency=currency,
        )
        if mandate_filters is not None:
            # Restrict returned allocations strictly to objects/domains/territories/dates covered by active mandate(s)!
            filtered_allocs = [a for a in extract["allocations"] if _mandate_matches_allocation(mandate_filters, a)]
            total_cents = sum(int(r["amount_cents"]) for r in filtered_allocs)
            by_domain: Dict[str, int] = {}
            for r in filtered_allocs:
                by_domain[r["domain"]] = by_domain.get(r["domain"], 0) + int(r["amount_cents"])
            extract["allocations"] = filtered_allocs
            extract["allocations_count"] = len(filtered_allocs)
            extract["total_cents"] = total_cents
            extract["total_formatted"] = f"{Decimal(total_cents) / Decimal(100):.2f}"
            extract["by_domain_cents"] = by_domain
            extract["mandate_scoped"] = True
            extract["mandate_grant_ids"] = sorted({m["grant_id"] for m in mandate_filters})
            extract.pop("extract_sha256", None)
            extract["extract_sha256"] = hashlib.sha256(
                json.dumps(extract, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()

        _record_private_read_audit(db_path, client_id, user_id, next(iter(sorted(target_sids))), resource_type, ",".join(sorted(target_sids)), territory, "allow", "Issued isolated statement extract")
        return "json", extract, {"X-Payload-SHA256": extract["extract_sha256"]}

    # 4. Lossless Master Original Download
    if resource_type == "master_original":
        req_terr = (territory or "WORLDWIDE").strip().upper()
        if not permits_master(conn, user_id, client_id, resource_id, req_terr, "download_original"):
            _record_private_read_audit(db_path, client_id, user_id, audit_subj, resource_type, resource_id, req_terr, "deny", "Missing download_original permission")
            raise PermissionError(f"Missing download_original master permission on {resource_id} in {req_terr}")
        asset = current(conn, "recording", resource_id, client_id, "audio")
        if not asset:
            _record_private_read_audit(db_path, client_id, user_id, audit_subj, resource_type, resource_id, req_terr, "deny", "No uploaded original master")
            raise FileNotFoundError(f"No original master uploaded for {resource_id}")
        raw_audio = read_original(db_path, asset)
        _record_private_read_audit(db_path, client_id, user_id, audit_subj, resource_type, resource_id, req_terr, "allow", "Authorized original master download")
        return "binary", raw_audio, {
            "filename": asset["name"],
            "mime_type": "audio/flac" if raw_audio.startswith(b"fLaC") else "audio/wav",
            "original_sha256": asset["sha256"],
            "byte_size": len(raw_audio),
        }

    _record_private_read_audit(db_path, client_id, user_id, audit_subj, resource_type, resource_id, territory, "deny", "Unknown resource_type")
    raise ValueError(f"Unsupported private resource_type: {resource_type}")
