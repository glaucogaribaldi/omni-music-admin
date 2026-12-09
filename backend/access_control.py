"""
P0 Block 2: Rightsholders, Free Identity Verification, Multi-Representation Accounts,
External Partner Access (without general catalog membership), Documented Delegations &
Revocations, Subject-Scoped Economic/Contract Filtering, and 13-Track Commercial Threshold.
"""
from datetime import date, datetime, timezone
import hashlib
import json
import re
import sqlite3
import struct
from typing import Any, Dict, List, Optional, Set, Tuple
import uuid

FREE_PLAN_MAX_TRACKS = 12  # Free plan up to 12 tracks; commercial Pro plan required starting at track 13 ("dalle 13 in su")
CAPABILITY_RANK = {"preview_listen": 1, "deliver": 2, "download_original": 3}

VALID_IDENTITY_DOC_TYPES = ("national_id", "passport", "driving_license", "tax_id_certificate")
VALID_LEGAL_REP_PROOF_TYPES = (
    "visura_camerale",
    "power_of_attorney",
    "board_resolution",
    "articles_of_association",
)
PLACEHOLDER_IPI_VALUES = {"00000000000", "99999999999"}


def _is_valid_sha256(val: Optional[str]) -> bool:
    s = (val or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", s):
        return False
    return s != ("0" * 64)


def _normalize_ipi(val: Optional[str]) -> Optional[str]:
    digits = re.sub(r"[^0-9]", "", (val or "").strip())
    return digits or None


def _is_valid_ipi_code(val: Optional[str]) -> bool:
    digits = _normalize_ipi(val)
    if not digits or not re.fullmatch(r"[0-9]{11}", digits):
        return False
    return digits not in PLACEHOLDER_IPI_VALUES


def is_independent_identity_reviewer(conn: sqlite3.Connection, user_auth: dict, client_id: Optional[str]) -> bool:
    """True only for Global Admin or an authorized identity reviewer / catalog manager for client_id."""
    if not user_auth:
        return False
    if user_auth.get("is_global_admin"):
        return True
    if not client_id or client_id == "ALL":
        return False
    row = conn.execute(
        "SELECT role FROM client_access WHERE cliente_id=? AND user_id=?",
        (client_id, user_auth["user_id"]),
    ).fetchone()
    if not row:
        return False
    return str(row[0]).lower() in ("catalog_manager", "identity_reviewer", "compliance_officer", "admin", "owner")


def _validate_company_five_works_and_splits(
    sample_titles: Optional[List[Dict[str, Any]]],
    company_soggetto_id: str,
    company_name: str,
    representative_soggetto_id: str,
) -> List[Dict[str, Any]]:
    """Validates that a company application supplies at least 5 DISTINCT works with coherent splits
    summing to 100.00% and referencing the company (or its legal representative) in every work."""
    works = sample_titles or []
    if not isinstance(works, list) or len(works) < 5:
        raise ValueError("Company verification requires at least 5 distinct works with coherent splits")

    seen_titles: Set[str] = set()
    seen_work_ids: Set[str] = set()
    seen_iswcs: Set[str] = set()
    normalized_works: List[Dict[str, Any]] = []
    company_tokens = {
        company_soggetto_id.strip().lower(),
        company_name.strip().lower(),
        representative_soggetto_id.strip().lower(),
    }

    for idx, item in enumerate(works, 1):
        if not isinstance(item, dict):
            raise ValueError(f"Work #{idx} must be an object with title and splits")
        title = str(item.get("title") or "").strip()
        if len(title) < 2:
            raise ValueError(f"Work #{idx} must have a valid title")
        norm_title = re.sub(r"\s+", " ", title.lower())
        if norm_title in seen_titles:
            raise ValueError(f"Duplicate work title '{title}': 5 distinct works are required")
        seen_titles.add(norm_title)

        wid = str(item.get("opera_id") or item.get("work_id") or "").strip()
        if wid:
            if wid.lower() in seen_work_ids:
                raise ValueError(f"Duplicate work identifier '{wid}': 5 distinct works are required")
            seen_work_ids.add(wid.lower())

        iswc = re.sub(r"[^A-Za-z0-9]", "", str(item.get("iswc") or "").strip()).upper()
        if iswc:
            if not re.fullmatch(r"T[0-9]{10}", iswc):
                raise ValueError(f"Work #{idx} has invalid ISWC '{item.get('iswc')}'")
            if iswc in seen_iswcs:
                raise ValueError(f"Duplicate ISWC '{iswc}': 5 distinct works are required")
            seen_iswcs.add(iswc)

        raw_splits = item.get("splits")
        parsed_splits: List[Tuple[str, float]] = []
        if isinstance(raw_splits, dict):
            for party, pct in raw_splits.items():
                p_name = str(party or "").strip()
                if not p_name:
                    raise ValueError(f"Work '{title}' has empty split party name")
                try:
                    val = float(pct)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"Work '{title}' has non-numeric split for '{p_name}'") from exc
                parsed_splits.append((p_name, val))
        elif isinstance(raw_splits, list):
            for entry in raw_splits:
                if not isinstance(entry, dict):
                    raise ValueError(f"Work '{title}' split entries must be objects")
                p_name = str(entry.get("soggetto_id") or entry.get("party") or "").strip()
                if not p_name:
                    raise ValueError(f"Work '{title}' has empty split party")
                try:
                    val = float(entry.get("share_percent", entry.get("share")))
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"Work '{title}' has non-numeric split for '{p_name}'") from exc
                parsed_splits.append((p_name, val))
        else:
            raise ValueError(f"Work '{title}' must include a structured splits breakdown")

        if not parsed_splits:
            raise ValueError(f"Work '{title}' has empty splits")

        seen_parties: Set[str] = set()
        total_pct = 0.0
        involves_company = False
        for p_name, val in parsed_splits:
            p_low = p_name.lower()
            if p_low in seen_parties:
                raise ValueError(f"Work '{title}' repeats party '{p_name}' in splits")
            seen_parties.add(p_low)
            if val <= 0.0 or val > 100.0:
                raise ValueError(f"Work '{title}' has out-of-range split {val}% for '{p_name}' (must be in (0, 100])")
            total_pct += val
            if p_low in company_tokens:
                involves_company = True

        if abs(total_pct - 100.0) > 0.001:
            raise ValueError(
                f"Work '{title}' splits sum to {total_pct:.3f}%, must equal exactly 100.00%"
            )
        if not involves_company:
            raise ValueError(
                f"Work '{title}' splits must include the applying company ({company_soggetto_id}) or its legal representative"
            )

        normalized_works.append({
            "title": title,
            "opera_id": wid or None,
            "iswc": iswc or None,
            "splits": {p: round(v, 4) for p, v in parsed_splits},
            "total_percent": round(total_pct, 4),
        })

    return normalized_works


def _has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        ).fetchone()
    )


def _today(on_date: Optional[str] = None) -> str:
    if on_date:
        date.fromisoformat(on_date)
        return on_date
    return date.today().isoformat()


def get_user_representations(
    conn: sqlite3.Connection,
    user_id: str,
    client_id: Optional[str] = None,
    on_date: Optional[str] = None,
    include_inactive: bool = False,
) -> List[Dict[str, Any]]:
    """Returns all verified subject representations for user_id (supports multiple representations per account,
    including external_partner and rightsholder access without general client_access membership)."""
    eff_date = _today(on_date)
    reps: Dict[Tuple[str, str], Dict[str, Any]] = {}

    if _has_table(conn, "zav_account_representations"):
        conds = ["r.user_id = ?"]
        params: List[Any] = [user_id]
        if client_id and client_id != "ALL":
            conds.append("r.cliente_id = ?")
            params.append(client_id)
        if not include_inactive:
            conds.append("r.status = 'active'")
            conds.append("r.revoked_at IS NULL")
            conds.append("r.valid_from <= ?")
            conds.append("(r.valid_to IS NULL OR r.valid_to >= ?)")
            params.extend([eff_date, eff_date])
        rows = conn.execute(
            f"""SELECT r.*, s.nome_fittizio AS subject_name, s.ipi_code
                FROM zav_account_representations r
                JOIN subjects s ON s.cliente_id = r.cliente_id AND s.soggetto_id = r.soggetto_id
                WHERE {' AND '.join(conds)}
                ORDER BY r.cliente_id, r.soggetto_id""",
            params,
        ).fetchall()
        for r in rows:
            d = dict(r)
            # If the underlying subject verification was revoked, treat representation as revoked
            if not include_inactive and _has_table(conn, "zav_subject_verifications"):
                rev = conn.execute(
                    """SELECT 1 FROM zav_subject_verifications
                       WHERE cliente_id=? AND soggetto_id=? AND status='revoked'
                       ORDER BY created_at DESC LIMIT 1""",
                    (d["cliente_id"], d["soggetto_id"]),
                ).fetchone()
                if rev:
                    continue
            reps[(d["cliente_id"], d["soggetto_id"])] = {
                "rep_id": d["rep_id"],
                "cliente_id": d["cliente_id"],
                "user_id": d["user_id"],
                "soggetto_id": d["soggetto_id"],
                "subject_name": d["subject_name"],
                "ipi_code": d["ipi_code"],
                "access_scope": d["access_scope"],
                "premium": bool(d["premium"]),
                "status": d["status"],
                "valid_from": d["valid_from"],
                "valid_to": d["valid_to"],
                "source": "zav_account_representations",
            }

    if _has_table(conn, "zav_verified_accounts"):
        conds = ["a.user_id = ?"]
        params = [user_id]
        if client_id and client_id != "ALL":
            conds.append("a.cliente_id = ?")
            params.append(client_id)
        rows = conn.execute(
            f"""SELECT a.cliente_id, a.user_id, a.soggetto_id, a.premium,
                       s.nome_fittizio AS subject_name, s.ipi_code
                FROM zav_verified_accounts a
                JOIN subjects s ON s.cliente_id = a.cliente_id AND s.soggetto_id = a.soggetto_id
                WHERE {' AND '.join(conds)}""",
            params,
        ).fetchall()
        for r in rows:
            d = dict(r)
            key = (d["cliente_id"], d["soggetto_id"])
            if key not in reps:
                # Check if explicitly revoked in zav_account_representations
                if not include_inactive and _has_table(conn, "zav_account_representations"):
                    rev_rep = conn.execute(
                        """SELECT 1 FROM zav_account_representations
                           WHERE cliente_id=? AND user_id=? AND soggetto_id=? AND (status='revoked' OR revoked_at IS NOT NULL)""",
                        (d["cliente_id"], user_id, d["soggetto_id"]),
                    ).fetchone()
                    if rev_rep:
                        continue
                reps[key] = {
                    "rep_id": f"LEGACY-{d['cliente_id']}-{d['soggetto_id']}",
                    "cliente_id": d["cliente_id"],
                    "user_id": d["user_id"],
                    "soggetto_id": d["soggetto_id"],
                    "subject_name": d["subject_name"],
                    "ipi_code": d["ipi_code"],
                    "access_scope": "rightsholder",
                    "premium": bool(d["premium"]),
                    "status": "active",
                    "valid_from": "2020-01-01",
                    "valid_to": None,
                    "source": "zav_verified_accounts",
                }

    return list(reps.values())


def is_catalog_operator(conn: sqlite3.Connection, user_auth: dict, client_id: Optional[str]) -> bool:
    """True only for Global Admin or explicit catalog_manager/admin/operator member in client_access."""
    if not user_auth:
        return False
    if user_auth.get("is_global_admin"):
        return True
    if not client_id or client_id == "ALL":
        return False
    if client_id not in (user_auth.get("accessible_clients") or []):
        return False
    row = conn.execute(
        "SELECT role FROM client_access WHERE cliente_id=? AND user_id=?",
        (client_id, user_auth["user_id"]),
    ).fetchone()
    if not row:
        return False
    return str(row[0]).lower() in ("catalog_manager", "operator", "admin", "owner")


def has_scoped_client_access(
    conn: sqlite3.Connection,
    user_auth: dict,
    client_id: Optional[str],
    require_operator: bool = False,
) -> bool:
    """Authorizes either full catalog operators OR external partners / verified rightsholders
    who hold an active representation in client_id without requiring general client_access membership."""
    if not user_auth:
        return False
    if user_auth.get("is_global_admin"):
        return True
    if not client_id or client_id == "ALL":
        if require_operator:
            return False
        return bool(user_auth.get("accessible_clients")) or bool(
            get_user_representations(conn, user_auth["user_id"])
        )
    if is_catalog_operator(conn, user_auth, client_id):
        return True
    if require_operator:
        return False
    return len(get_user_representations(conn, user_auth["user_id"], client_id)) > 0


def resolve_acting_subject(
    conn: sqlite3.Connection,
    user_auth: dict,
    client_id: str,
    claimed_subject: Optional[str] = None,
    require_premium: bool = False,
    on_date: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolves the verified acting subject for user_auth in client_id.
    Supports accounts with multiple verified representations: if claimed_subject is given,
    it must match one of the user's active representations; otherwise if exactly one representation
    exists it is selected automatically (or the matching premium one when require_premium=True)."""
    reps = get_user_representations(conn, user_auth["user_id"], client_id, on_date=on_date)
    if claimed_subject:
        reps = [r for r in reps if r["soggetto_id"] == claimed_subject]
    if require_premium:
        reps = [r for r in reps if r["premium"]]
    if not reps:
        raise PermissionError("Verified catalog representation required for this action")
    if len(reps) > 1 and not claimed_subject:
        raise ValueError(
            "Multiple verified representations found for this account; specify acting subject_id explicitly"
        )
    return reps[0]


def get_active_subject_ids(
    conn: sqlite3.Connection,
    user_auth: dict,
    client_id: Optional[str] = None,
    on_date: Optional[str] = None,
) -> Set[str]:
    reps = get_user_representations(conn, user_auth["user_id"], client_id, on_date=on_date)
    return {r["soggetto_id"] for r in reps}


def get_active_subject_identifiers(
    conn: sqlite3.Connection, user_auth: dict, client_id: Optional[str] = None
) -> Tuple[Set[str], Set[str]]:
    """Returns (subject_ids, lowercase_names) for subject-scoped economic and legacy contract filtering."""
    reps = get_user_representations(conn, user_auth["user_id"], client_id)
    sids = {r["soggetto_id"] for r in reps}
    names = {str(r["subject_name"]).strip().lower() for r in reps if r.get("subject_name")}
    return sids, names


def subject_linked_recordings(
    conn: sqlite3.Connection, client_id: str, subject_ids: Set[str], on_date: Optional[str] = None
) -> Set[str]:
    """Returns all recording_ids in client_id where any of subject_ids holds a documented link or active grant."""
    if not subject_ids:
        return set()
    eff_date = _today(on_date)
    q = ",".join("?" for _ in subject_ids)
    s_list = sorted(subject_ids)
    found: Set[str] = set()

    for r in conn.execute(
        f"SELECT registrazione_id FROM recordings WHERE cliente_id=? AND artista_id IN ({q})",
        [client_id, *s_list],
    ):
        found.add(r[0])

    if _has_table(conn, "work_shares"):
        for r in conn.execute(
            f"""SELECT DISTINCT rw.registrazione_id
                FROM work_shares ws
                JOIN recording_works rw ON rw.opera_id = ws.opera_id AND rw.cliente_id = ws.cliente_id
                WHERE ws.cliente_id=? AND ws.soggetto_id IN ({q})""",
            [client_id, *s_list],
        ):
            found.add(r[0])

    if _has_table(conn, "cwr_interests"):
        for r in conn.execute(
            f"""SELECT DISTINCT rw.registrazione_id
                FROM cwr_interests ci
                JOIN recording_works rw ON rw.opera_id = ci.opera_id AND rw.cliente_id = ci.cliente_id
                WHERE ci.cliente_id=? AND ci.soggetto_id IN ({q})""",
            [client_id, *s_list],
        ):
            found.add(r[0])

    if _has_table(conn, "neighboring_rights"):
        for r in conn.execute(
            f"SELECT DISTINCT registrazione_id FROM neighboring_rights WHERE cliente_id=? AND soggetto_id IN ({q})",
            [client_id, *s_list],
        ):
            found.add(r[0])

    if _has_table(conn, "right_grants"):
        for r in conn.execute(
            f"""SELECT DISTINCT object_id FROM right_grants
                WHERE cliente_id=? AND object_type='recording'
                  AND (grantor_id IN ({q}) OR grantee_id IN ({q}))""",
            [client_id, *s_list, *s_list],
        ):
            found.add(r[0])

    if _has_table(conn, "zav_master_permissions"):
        for r in conn.execute(
            f"""SELECT DISTINCT registrazione_id FROM zav_master_permissions
                WHERE cliente_id=? AND soggetto_id IN ({q})
                  AND valid_from <= ? AND (valid_to IS NULL OR valid_to >= ?)""",
            [client_id, *s_list, eff_date, eff_date],
        ):
            found.add(r[0])

    if _has_table(conn, "zav_master_delegations"):
        for r in conn.execute(
            f"""SELECT DISTINCT registrazione_id FROM zav_master_delegations
                WHERE cliente_id=? AND (grantor_id_unused IS NULL OR 1=1)"""
            if False
            else f"""SELECT DISTINCT registrazione_id FROM zav_master_delegations
                WHERE cliente_id=? AND (grantee_soggetto_id IN ({q}) OR grantor_soggetto_id IN ({q}))
                  AND status='active' AND revoked_at IS NULL
                  AND valid_from <= ? AND (valid_to IS NULL OR valid_to >= ?)""",
            [client_id, *s_list, *s_list, eff_date, eff_date],
        ):
            found.add(r[0])

    return found


def subject_linked_works(conn: sqlite3.Connection, client_id: str, subject_ids: Set[str]) -> Set[str]:
    if not subject_ids:
        return set()
    q = ",".join("?" for _ in subject_ids)
    s_list = sorted(subject_ids)
    found: Set[str] = set()
    if _has_table(conn, "work_shares"):
        for r in conn.execute(
            f"SELECT DISTINCT opera_id FROM work_shares WHERE cliente_id=? AND soggetto_id IN ({q})",
            [client_id, *s_list],
        ):
            found.add(r[0])
    if _has_table(conn, "cwr_interests"):
        for r in conn.execute(
            f"SELECT DISTINCT opera_id FROM cwr_interests WHERE cliente_id=? AND soggetto_id IN ({q})",
            [client_id, *s_list],
        ):
            found.add(r[0])
    if _has_table(conn, "right_grants"):
        for r in conn.execute(
            f"""SELECT DISTINCT object_id FROM right_grants
                WHERE cliente_id=? AND object_type='work'
                  AND (grantor_id IN ({q}) OR grantee_id IN ({q}))""",
            [client_id, *s_list, *s_list],
        ):
            found.add(r[0])
    return found


def filter_royalties_for_subject(
    conn: sqlite3.Connection,
    client_id: str,
    user_auth: dict,
    imports: List[dict],
    lines: List[dict],
    allocations: List[dict],
    rules: List[dict],
) -> Tuple[List[dict], List[dict], List[dict], List[dict]]:
    """Filters economic royalty data strictly to the caller's verified subjects when not a catalog operator.
    Redacts other beneficiaries' expected/calculated columns from royalty_lines."""
    if is_catalog_operator(conn, user_auth, client_id):
        return imports, lines, allocations, rules

    sids, names = get_active_subject_identifiers(conn, user_auth, client_id)
    if not sids:
        raise PermissionError("Verified subject representation required to access economic data")

    def _matches_beneficiary(val: Any) -> bool:
        if not val:
            return False
        s = str(val).strip()
        return (s in sids) or (s.lower() in names)

    scoped_allocs = [a for a in allocations if _matches_beneficiary(a.get("beneficiario"))]
    allowed_line_ids = {a["riga_id"] for a in scoped_allocs}
    allowed_import_ids = {a["import_id"] for a in scoped_allocs if a.get("import_id")}

    scoped_lines = []
    for ln in lines:
        if ln.get("riga_id") in allowed_line_ids:
            clean = dict(ln)
            # Redact comparative columns belonging to other beneficiaries
            for k in ("atteso_A", "atteso_B", "calcolato_A", "calcolato_B"):
                clean.pop(k, None)
            scoped_lines.append(clean)

    scoped_imports = [im for im in imports if im.get("import_id") in allowed_import_ids]
    scoped_rules = [r for r in rules if _matches_beneficiary(r.get("beneficiario_test"))]
    return scoped_imports, scoped_lines, scoped_allocs, scoped_rules


def filter_legacy_contracts_for_subject(
    conn: sqlite3.Connection,
    client_id: str,
    user_auth: dict,
    contracts: List[dict],
    events: List[dict],
    approvals: List[dict],
    tasks: List[dict],
) -> Tuple[List[dict], List[dict], List[dict], List[dict]]:
    """Filters legacy contracts & live events to only those involving the caller's verified subjects.
    Hides global admin approvals and worker tasks from non-operator rightsholders."""
    if is_catalog_operator(conn, user_auth, client_id):
        return contracts, events, approvals, tasks

    sids, names = get_active_subject_identifiers(conn, user_auth, client_id)
    if not sids:
        raise PermissionError("Verified subject representation required to access contract details")

    signer_contracts: Set[str] = set()
    if _has_table(conn, "signers") and _has_table(conn, "signing_envelopes"):
        q = ",".join("?" for _ in sids)
        for r in conn.execute(
            f"""SELECT DISTINCT se.contratto_id
                FROM signers sg
                JOIN signing_envelopes se ON se.envelope_id = sg.envelope_id AND se.cliente_id = sg.cliente_id
                WHERE sg.cliente_id=? AND sg.soggetto_id IN ({q})""",
            [client_id, *sorted(sids)],
        ):
            signer_contracts.add(r[0])

    scoped_contracts = []
    for c in contracts:
        cid = c.get("contratto_id")
        parti = str(c.get("parti") or "")
        parti_l = parti.lower()
        if (
            cid in signer_contracts
            or any(sid in parti for sid in sids)
            or any(nm and nm in parti_l for nm in names)
        ):
            scoped_contracts.append(c)

    scoped_events = [ev for ev in events if ev.get("artista_id") in sids]
    return scoped_contracts, scoped_events, [], []


def submit_identity_application(
    conn: sqlite3.Connection,
    client_id: str,
    applicant_user_id: str,
    soggetto_id: str,
    subject_type: str,
    document_type: str,
    document_number: str,
    document_sha256: str,
    full_name: Optional[str] = None,
    ipi_code: Optional[str] = None,
    access_scope: str = "rightsholder",
    representative_soggetto_id: Optional[str] = None,
    legal_rep_proof_type: Optional[str] = None,
    legal_rep_proof_sha256: Optional[str] = None,
    company_registration_number: Optional[str] = None,
    sample_titles: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """STAGE 1 — Free identity verification application (0,00 EUR).
    Validates identity dossier (ID document, IPI consistency, legal representation, 5 distinct works
    with 100% coherent splits for companies) and persists status='submitted' / verification='pending'.
    STRICT INVARIANT: NEVER activates rights or writes to zav_account_representations!"""
    if subject_type not in ("individual", "company"):
        raise ValueError("subject_type must be 'individual' or 'company'")
    if access_scope not in ("operator", "rightsholder", "external_partner"):
        raise ValueError("Invalid access_scope")
    if document_type not in VALID_IDENTITY_DOC_TYPES:
        raise ValueError(f"document_type must be one of {VALID_IDENTITY_DOC_TYPES}")
    doc_num = (document_number or "").strip()
    if len(doc_num) < 4:
        raise ValueError("Valid identity document_number (>= 4 chars) is required")
    if not _is_valid_sha256(document_sha256):
        raise ValueError("Valid non-zero 64-char SHA-256 identity document digest is required")

    sub = conn.execute(
        "SELECT soggetto_id, nome_fittizio, ipi_code FROM subjects WHERE cliente_id=? AND soggetto_id=?",
        (client_id, soggetto_id),
    ).fetchone()
    if not sub:
        raise ValueError(f"Subject {soggetto_id} not found in client {client_id}")

    applicant_name = (full_name or sub["nome_fittizio"] or "").strip()
    if len(applicant_name) < 2:
        raise ValueError("full_name is required")

    # IPI consistency check against subject register
    claimed_ipi = _normalize_ipi(ipi_code)
    registered_ipi = _normalize_ipi(sub["ipi_code"])
    if claimed_ipi is not None and not _is_valid_ipi_code(claimed_ipi):
        raise ValueError(f"Invalid 11-digit CISAC IPI code: '{ipi_code}'")
    if registered_ipi and _is_valid_ipi_code(registered_ipi):
        if not claimed_ipi or claimed_ipi != registered_ipi:
            raise ValueError(
                f"IPI mismatch: subject {soggetto_id} requires matching registered 11-digit IPI"
            )
    effective_ipi = claimed_ipi or (registered_ipi if _is_valid_ipi_code(registered_ipi) else None)

    normalized_works: List[Dict[str, Any]] = []
    rep_proof_type = None
    rep_proof_sha = None
    comp_reg = None

    if subject_type == "company":
        if not representative_soggetto_id:
            raise ValueError("Company verification requires a verified natural-person legal representative")
        rep_ver = conn.execute(
            """SELECT verification_id, status FROM zav_subject_verifications
               WHERE cliente_id=? AND soggetto_id=? AND subject_type='individual'
                 AND status='verified' AND revoked_at IS NULL
               ORDER BY verified_at DESC LIMIT 1""",
            (client_id, representative_soggetto_id),
        ).fetchone()
        if not rep_ver:
            raise PermissionError(
                f"Legal representative {representative_soggetto_id} must hold an approved, non-revoked individual verification"
            )
        comp_reg = (company_registration_number or "").strip()
        if len(comp_reg) < 4:
            raise ValueError("Company registration number (REA / VAT / company registry ID) is required")
        rep_proof_type = (legal_rep_proof_type or "").strip()
        if rep_proof_type not in VALID_LEGAL_REP_PROOF_TYPES:
            raise ValueError(f"legal_rep_proof_type must be one of {VALID_LEGAL_REP_PROOF_TYPES}")
        if not _is_valid_sha256(legal_rep_proof_sha256):
            raise ValueError("Valid non-zero 64-char SHA-256 legal representation proof digest is required")
        rep_proof_sha = legal_rep_proof_sha256.strip().lower()
        normalized_works = _validate_company_five_works_and_splits(
            sample_titles, soggetto_id, sub["nome_fittizio"], representative_soggetto_id
        )

    app_id = f"IDAPP-{uuid.uuid4().hex[:10].upper()}"
    ver_id = f"VER-{uuid.uuid4().hex[:10].upper()}"
    now_iso = datetime.now(timezone.utc).isoformat()

    with conn:
        conn.execute(
            """INSERT INTO zav_subject_verifications (
                verification_id, cliente_id, soggetto_id, subject_type, status,
                proof_type, proof_sha256, representative_soggetto_id, verified_at
            ) VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, NULL)""",
            (
                ver_id,
                client_id,
                soggetto_id,
                subject_type,
                document_type,
                document_sha256.strip().lower(),
                representative_soggetto_id,
            ),
        )
        conn.execute(
            """INSERT INTO zav_identity_applications (
                application_id, verification_id, cliente_id, applicant_user_id, soggetto_id,
                subject_type, access_scope, full_name, ipi_code, document_type, document_number,
                document_sha256, representative_soggetto_id, legal_rep_proof_type,
                legal_rep_proof_sha256, company_registration_number, sample_works_json,
                status, cost_eur, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'submitted', 0.0, ?, ?)""",
            (
                app_id,
                ver_id,
                client_id,
                applicant_user_id,
                soggetto_id,
                subject_type,
                access_scope,
                applicant_name,
                effective_ipi,
                document_type,
                doc_num,
                document_sha256.strip().lower(),
                representative_soggetto_id,
                rep_proof_type,
                rep_proof_sha,
                comp_reg,
                json.dumps(normalized_works, sort_keys=True),
                now_iso,
                now_iso,
            ),
        )

    return {
        "application_id": app_id,
        "verification_id": ver_id,
        "cliente_id": client_id,
        "applicant_user_id": applicant_user_id,
        "soggetto_id": soggetto_id,
        "subject_type": subject_type,
        "access_scope": access_scope,
        "ipi_code": effective_ipi,
        "status": "submitted",
        "verification_status": "pending",
        "rights_enabled": False,
        "free_tier_cost_eur": 0.0,
        "sample_works_count": len(normalized_works),
    }


def review_identity_application(
    conn: sqlite3.Connection,
    reviewer_user_auth: dict,
    application_id: str,
    checklist: Dict[str, Any],
    notes: str = "",
) -> Dict[str, Any]:
    """STAGE 2 — Independent istruttoria (submitted -> under_review).
    Strictly forbids self-review (reviewer_user_id != applicant_user_id)."""
    app = conn.execute(
        "SELECT * FROM zav_identity_applications WHERE application_id=?", (application_id,)
    ).fetchone()
    if not app:
        raise ValueError(f"Identity application {application_id} not found")
    if not is_independent_identity_reviewer(conn, reviewer_user_auth, app["cliente_id"]):
        raise PermissionError("Independent reviewer authority required for identity istruttoria")
    if reviewer_user_auth["user_id"] == app["applicant_user_id"]:
        raise PermissionError("SELF_REVIEW_FORBIDDEN: applicant cannot conduct istruttoria on own application")
    if app["status"] != "submitted":
        raise RuntimeError(f"Application {application_id} cannot enter review from status '{app['status']}'")

    clean_checklist = {
        "document_checked": bool(checklist.get("document_checked", False)),
        "ipi_checked": bool(checklist.get("ipi_checked", False)),
        "legal_rep_checked": bool(checklist.get("legal_rep_checked", False)),
        "five_works_checked": bool(checklist.get("five_works_checked", False)),
        "splits_coherent_checked": bool(checklist.get("splits_coherent_checked", False)),
    }
    now_iso = datetime.now(timezone.utc).isoformat()
    with conn:
        conn.execute(
            """UPDATE zav_identity_applications
               SET status='under_review', reviewer_user_id=?, review_checklist_json=?,
                   review_notes=?, reviewed_at=?, updated_at=?
               WHERE application_id=?""",
            (
                reviewer_user_auth["user_id"],
                json.dumps(clean_checklist, sort_keys=True),
                (notes or "").strip(),
                now_iso,
                now_iso,
                application_id,
            ),
        )
    return {
        "application_id": application_id,
        "status": "under_review",
        "reviewer_user_id": reviewer_user_auth["user_id"],
        "checklist": clean_checklist,
        "review_notes": (notes or "").strip(),
        "reviewed_at": now_iso,
        "rights_enabled": False,
    }


def decide_identity_application(
    conn: sqlite3.Connection,
    decider_user_auth: dict,
    application_id: str,
    decision: str,
    reason: str = "",
) -> Dict[str, Any]:
    """STAGE 3 — Independent decision (under_review -> approved | rejected).
    Requires prior istruttoria (under_review), forbids self-approval, verifies checklist completeness,
    and updates zav_subject_verifications. Does NOT activate rights yet (Stage 4 is separate)."""
    dec = (decision or "").strip().lower()
    if dec not in ("approved", "rejected"):
        raise ValueError("decision must be 'approved' or 'rejected'")
    app = conn.execute(
        "SELECT * FROM zav_identity_applications WHERE application_id=?", (application_id,)
    ).fetchone()
    if not app:
        raise ValueError(f"Identity application {application_id} not found")
    if not is_independent_identity_reviewer(conn, decider_user_auth, app["cliente_id"]):
        raise PermissionError("Independent reviewer authority required to decide identity application")
    if decider_user_auth["user_id"] == app["applicant_user_id"]:
        raise PermissionError("SELF_APPROVAL_FORBIDDEN: applicant cannot approve own identity application")
    if app["status"] != "under_review":
        raise RuntimeError(
            f"REVIEW_REQUIRED: application {application_id} is '{app['status']}'; must complete istruttoria (under_review) first"
        )

    checklist = json.loads(app["review_checklist_json"] or "{}")
    if dec == "approved":
        required_flags = ["document_checked", "ipi_checked"]
        if app["subject_type"] == "company":
            required_flags.extend(["legal_rep_checked", "five_works_checked", "splits_coherent_checked"])
        missing = [f for f in required_flags if not checklist.get(f)]
        if missing:
            raise ValueError(f"Cannot approve application: incomplete istruttoria checklist {missing}")
        if app["subject_type"] == "company":
            rep_ok = conn.execute(
                """SELECT 1 FROM zav_subject_verifications
                   WHERE cliente_id=? AND soggetto_id=? AND subject_type='individual'
                     AND status='verified' AND revoked_at IS NULL""",
                (app["cliente_id"], app["representative_soggetto_id"]),
            ).fetchone()
            if not rep_ok:
                raise PermissionError(
                    f"Cannot approve company: legal representative {app['representative_soggetto_id']} is no longer verified"
                )

    now_iso = datetime.now(timezone.utc).isoformat()
    proof = hashlib.sha256(
        f"OMA-ID-DECISION-V1:{application_id}:{dec}:{decider_user_auth['user_id']}:{app['document_sha256']}:{now_iso}".encode("utf-8")
    ).hexdigest()
    ver_status = "verified" if dec == "approved" else "rejected"
    with conn:
        conn.execute(
            """UPDATE zav_identity_applications
               SET status=?, decided_by_user_id=?, decision_reason=?, decision_proof_sha256=?,
                   decided_at=?, updated_at=?
               WHERE application_id=?""",
            (dec, decider_user_auth["user_id"], (reason or "").strip(), proof, now_iso, now_iso, application_id),
        )
        conn.execute(
            """UPDATE zav_subject_verifications
               SET status=?, verified_at=?
               WHERE verification_id=?""",
            (ver_status, now_iso if dec == "approved" else None, app["verification_id"]),
        )
    return {
        "application_id": application_id,
        "verification_id": app["verification_id"],
        "status": dec,
        "verification_status": ver_status,
        "decided_by_user_id": decider_user_auth["user_id"],
        "decision_proof_sha256": proof,
        "decided_at": now_iso,
        "rights_enabled": False,
    }


def enable_identity_rights(
    conn: sqlite3.Connection,
    operator_user_auth: dict,
    application_id: str,
    access_scope: Optional[str] = None,
    premium: bool = False,
    valid_from: Optional[str] = None,
    valid_to: Optional[str] = None,
) -> Dict[str, Any]:
    """STAGE 4 — Enable representation rights ONLY after independent Stage 3 approval.
    Strictly blocks enabling rights for submitted, under_review, rejected, or revoked applications."""
    app = conn.execute(
        "SELECT * FROM zav_identity_applications WHERE application_id=?", (application_id,)
    ).fetchone()
    if not app:
        raise ValueError(f"Identity application {application_id} not found")
    if not is_independent_identity_reviewer(conn, operator_user_auth, app["cliente_id"]):
        raise PermissionError("Authorized operator/admin required to enable rights")
    if operator_user_auth["user_id"] == app["applicant_user_id"] and not operator_user_auth.get("is_global_admin"):
        raise PermissionError("SELF_ENABLE_FORBIDDEN: applicant cannot self-enable rights")
    if app["status"] != "approved":
        raise RuntimeError(
            f"APPROVAL_REQUIRED: cannot enable rights while application {application_id} status is '{app['status']}'"
        )
    if not app["decided_by_user_id"] or app["decided_by_user_id"] == app["applicant_user_id"]:
        raise PermissionError("Independent approval record missing")

    ver = conn.execute(
        "SELECT status, revoked_at FROM zav_subject_verifications WHERE verification_id=?",
        (app["verification_id"],),
    ).fetchone()
    if not ver or ver["status"] != "verified" or ver["revoked_at"] is not None:
        raise PermissionError("Underlying subject verification is not active/verified")

    if app["subject_type"] == "company":
        rep_ok = conn.execute(
            """SELECT 1 FROM zav_subject_verifications
               WHERE cliente_id=? AND soggetto_id=? AND subject_type='individual'
                 AND status='verified' AND revoked_at IS NULL""",
            (app["cliente_id"], app["representative_soggetto_id"]),
        ).fetchone()
        if not rep_ok:
            raise PermissionError("Company legal representative verification is no longer active")

    scope = (access_scope or app["access_scope"] or "rightsholder").strip()
    if scope not in ("operator", "rightsholder", "external_partner"):
        raise ValueError("Invalid access_scope")
    eff_from = _today(valid_from)
    if valid_to and date.fromisoformat(valid_to) < date.fromisoformat(eff_from):
        raise ValueError("valid_to cannot precede valid_from")

    rep_id = f"REP-{uuid.uuid4().hex[:10].upper()}"
    now_iso = datetime.now(timezone.utc).isoformat()
    with conn:
        conn.execute(
            """INSERT INTO zav_account_representations (
                rep_id, cliente_id, user_id, soggetto_id, access_scope, premium,
                status, evidence_sha256, valid_from, valid_to
            ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)
            ON CONFLICT(cliente_id, user_id, soggetto_id) DO UPDATE SET
                access_scope=excluded.access_scope,
                premium=excluded.premium,
                status='active',
                evidence_sha256=excluded.evidence_sha256,
                valid_from=excluded.valid_from,
                valid_to=excluded.valid_to,
                revoked_at=NULL,
                revocation_reason=NULL""",
            (
                rep_id,
                app["cliente_id"],
                app["applicant_user_id"],
                app["soggetto_id"],
                scope,
                1 if premium else 0,
                app["decision_proof_sha256"] or app["document_sha256"],
                eff_from,
                valid_to,
            ),
        )
        actual_rep_id = conn.execute(
            "SELECT rep_id FROM zav_account_representations WHERE cliente_id=? AND user_id=? AND soggetto_id=?",
            (app["cliente_id"], app["applicant_user_id"], app["soggetto_id"]),
        ).fetchone()[0]
        conn.execute(
            """UPDATE zav_identity_applications
               SET status='rights_enabled', access_scope=?, rights_enabled_by_user_id=?,
                   rights_enabled_at=?, rep_id=?, updated_at=?
               WHERE application_id=?""",
            (scope, operator_user_auth["user_id"], now_iso, actual_rep_id, now_iso, application_id),
        )
    return {
        "application_id": application_id,
        "verification_id": app["verification_id"],
        "rep_id": actual_rep_id,
        "cliente_id": app["cliente_id"],
        "user_id": app["applicant_user_id"],
        "soggetto_id": app["soggetto_id"],
        "access_scope": scope,
        "premium": bool(premium),
        "status": "rights_enabled",
        "rights_enabled": True,
        "rights_enabled_by_user_id": operator_user_auth["user_id"],
        "rights_enabled_at": now_iso,
    }


def verify_and_register_subject(
    conn: sqlite3.Connection,
    client_id: str,
    user_id: str,
    soggetto_id: str,
    subject_type: str,
    proof_type: str,
    proof_sha256: str,
    access_scope: str = "rightsholder",
    premium: bool = False,
    representative_soggetto_id: Optional[str] = None,
    sample_titles: Optional[List[Dict[str, Any]]] = None,
    valid_from: Optional[str] = None,
    valid_to: Optional[str] = None,
    document_number: Optional[str] = None,
    full_name: Optional[str] = None,
    ipi_code: Optional[str] = None,
    legal_rep_proof_type: Optional[str] = None,
    legal_rep_proof_sha256: Optional[str] = None,
    company_registration_number: Optional[str] = None,
) -> Dict[str, Any]:
    """Compatibility wrapper: routes strictly to Stage 1 submit_identity_application (0,00 EUR).
    Self-verification NEVER grants verified status or active rights without independent review/decision."""
    doc_type_map = {
        "ipn_performer": "national_id",
        "ipi_registry": "national_id",
        "company_registry_5_titles": "tax_id_certificate",
    }
    eff_doc_type = doc_type_map.get(proof_type, proof_type if proof_type in VALID_IDENTITY_DOC_TYPES else "national_id")
    return submit_identity_application(
        conn=conn,
        client_id=client_id,
        applicant_user_id=user_id,
        soggetto_id=soggetto_id,
        subject_type=subject_type,
        document_type=eff_doc_type,
        document_number=document_number or f"DOC-{soggetto_id}",
        document_sha256=proof_sha256,
        full_name=full_name,
        ipi_code=ipi_code,
        access_scope=access_scope,
        representative_soggetto_id=representative_soggetto_id,
        legal_rep_proof_type=legal_rep_proof_type,
        legal_rep_proof_sha256=legal_rep_proof_sha256,
        company_registration_number=company_registration_number,
        sample_titles=sample_titles,
    )


def revoke_representation_or_verification(
    conn: sqlite3.Connection,
    client_id: str,
    user_id: Optional[str],
    soggetto_id: str,
    reason: str,
) -> Dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat()
    cascaded_companies: List[str] = []
    with conn:
        if user_id:
            conn.execute(
                """UPDATE zav_account_representations
                   SET status='revoked', revoked_at=?, revocation_reason=?
                   WHERE cliente_id=? AND user_id=? AND soggetto_id=?""",
                (now_iso, reason, client_id, user_id, soggetto_id),
            )
            conn.execute(
                "DELETE FROM zav_verified_accounts WHERE cliente_id=? AND user_id=? AND soggetto_id=?",
                (client_id, user_id, soggetto_id),
            )
            if _has_table(conn, "zav_identity_applications"):
                conn.execute(
                    """UPDATE zav_identity_applications
                       SET status='revoked', revoked_at=?, revocation_reason=?, updated_at=?
                       WHERE cliente_id=? AND applicant_user_id=? AND soggetto_id=?
                         AND status IN ('submitted','under_review','approved','rights_enabled')""",
                    (now_iso, reason, now_iso, client_id, user_id, soggetto_id),
                )
        else:
            conn.execute(
                """UPDATE zav_subject_verifications
                   SET status='revoked', revoked_at=?, revocation_reason=?
                   WHERE cliente_id=? AND soggetto_id=? AND status IN ('pending','verified')""",
                (now_iso, reason, client_id, soggetto_id),
            )
            conn.execute(
                """UPDATE zav_account_representations
                   SET status='revoked', revoked_at=?, revocation_reason=?
                   WHERE cliente_id=? AND soggetto_id=?""",
                (now_iso, reason, client_id, soggetto_id),
            )
            conn.execute(
                "DELETE FROM zav_verified_accounts WHERE cliente_id=? AND soggetto_id=?",
                (client_id, soggetto_id),
            )
            if _has_table(conn, "zav_identity_applications"):
                conn.execute(
                    """UPDATE zav_identity_applications
                       SET status='revoked', revoked_at=?, revocation_reason=?, updated_at=?
                       WHERE cliente_id=? AND soggetto_id=?
                         AND status IN ('submitted','under_review','approved','rights_enabled')""",
                    (now_iso, reason, now_iso, client_id, soggetto_id),
                )
            # Cascade: revoking an individual legal representative also revokes dependent company verifications!
            dep_rows = conn.execute(
                """SELECT DISTINCT soggetto_id FROM zav_subject_verifications
                   WHERE cliente_id=? AND subject_type='company' AND representative_soggetto_id=?
                     AND status IN ('pending','verified')""",
                (client_id, soggetto_id),
            ).fetchall()
            casc_reason = f"Legal representative {soggetto_id} revoked: {reason}"
            for dr in dep_rows:
                comp_sid = dr[0]
                cascaded_companies.append(comp_sid)
                conn.execute(
                    """UPDATE zav_subject_verifications
                       SET status='revoked', revoked_at=?, revocation_reason=?
                       WHERE cliente_id=? AND soggetto_id=? AND status IN ('pending','verified')""",
                    (now_iso, casc_reason, client_id, comp_sid),
                )
                conn.execute(
                    """UPDATE zav_account_representations
                       SET status='revoked', revoked_at=?, revocation_reason=?
                       WHERE cliente_id=? AND soggetto_id=?""",
                    (now_iso, casc_reason, client_id, comp_sid),
                )
                conn.execute(
                    "DELETE FROM zav_verified_accounts WHERE cliente_id=? AND soggetto_id=?",
                    (client_id, comp_sid),
                )
                if _has_table(conn, "zav_identity_applications"):
                    conn.execute(
                        """UPDATE zav_identity_applications
                           SET status='revoked', revoked_at=?, revocation_reason=?, updated_at=?
                           WHERE cliente_id=? AND soggetto_id=?
                             AND status IN ('submitted','under_review','approved','rights_enabled')""",
                        (now_iso, casc_reason, now_iso, client_id, comp_sid),
                    )
    return {
        "revoked": True,
        "cliente_id": client_id,
        "user_id": user_id,
        "soggetto_id": soggetto_id,
        "reason": reason,
        "cascaded_company_subjects": cascaded_companies,
    }


def _grantor_authority_for_delegation(
    conn: sqlite3.Connection,
    client_id: str,
    grantor_soggetto_id: str,
    recording_id: str,
    target_territory: str,
    target_capability: str,
    valid_from: str,
    valid_to: Optional[str],
    on_date: Optional[str] = None,
) -> Tuple[bool, Optional[str], str]:
    """Verifies that grantor holds active authority on recording_id covering target_territory,
    target_capability, and date window. Guarantees a FR delegate CANNOT grant IT, and a
    preview_listen delegate CANNOT grant download_original/deliver."""
    eff_date = _today(on_date)
    req_terr = target_territory.strip().upper()
    req_rank = CAPABILITY_RANK[target_capability]

    # 1. Check root master permissions (zav_master_permissions)
    root_rows = conn.execute(
        """SELECT territory, capability, valid_from, valid_to
           FROM zav_master_permissions
           WHERE cliente_id=? AND soggetto_id=? AND registrazione_id=?
             AND valid_from <= ? AND (valid_to IS NULL OR valid_to >= ?)""",
        (client_id, grantor_soggetto_id, recording_id, eff_date, eff_date),
    ).fetchall()
    for r in root_rows:
        terr = str(r["territory"]).upper()
        cap = str(r["capability"])
        terr_ok = (terr == "WORLDWIDE") or (terr == req_terr)
        cap_ok = (cap == target_capability) or (cap == "download_original" and target_capability == "preview_listen") or (cap == "deliver" and target_capability == "preview_listen")
        window_ok = (r["valid_from"] <= valid_from) and (
            r["valid_to"] is None or (valid_to is not None and valid_to <= r["valid_to"])
        )
        if terr_ok and cap_ok and window_ok:
            return True, None, "root_master_permission"

    # 2. Check active sub-delegatable delegations (zav_master_delegations)
    if _has_table(conn, "zav_master_delegations"):
        del_rows = conn.execute(
            """SELECT delegation_id, territory, capability, can_subdelegate, valid_from, valid_to
               FROM zav_master_delegations
               WHERE cliente_id=? AND grantee_soggetto_id=? AND registrazione_id=?
                 AND status='active' AND revoked_at IS NULL
                 AND valid_from <= ? AND (valid_to IS NULL OR valid_to >= ?)""",
            (client_id, grantor_soggetto_id, recording_id, eff_date, eff_date),
        ).fetchall()
        for d in del_rows:
            if not d["can_subdelegate"]:
                continue
            terr = str(d["territory"]).upper()
            cap = str(d["capability"])
            terr_ok = (terr == "WORLDWIDE") or (terr == req_terr)
            cap_ok = (cap == target_capability) or (CAPABILITY_RANK.get(cap, 0) >= req_rank and target_capability == "preview_listen")
            window_ok = (d["valid_from"] <= valid_from) and (
                d["valid_to"] is None or (valid_to is not None and valid_to <= d["valid_to"])
            )
            if terr_ok and cap_ok and window_ok:
                return True, d["delegation_id"], "subdelegation"

    return False, None, (
        f"Grantor {grantor_soggetto_id} lacks active authority to delegate '{target_capability}' "
        f"on {recording_id} for territory {req_terr} ({valid_from}..{valid_to or 'open'})"
    )


def grant_master_delegation(
    conn: sqlite3.Connection,
    client_id: str,
    grantor_user_auth: dict,
    grantor_soggetto_id: Optional[str],
    grantee_soggetto_id: str,
    recording_id: str,
    territory: str,
    capability: str,
    valid_from: str,
    valid_to: Optional[str],
    evidence_sha256: str,
    can_subdelegate: bool = False,
    on_date: Optional[str] = None,
) -> Dict[str, Any]:
    """Grants a documented territorial master delegation after verifying Premium status and
    grantor's exact territorial + capability scope."""
    if capability not in CAPABILITY_RANK:
        raise ValueError(f"Unsupported capability: {capability}")
    terr = territory.strip().upper()
    if terr != "WORLDWIDE" and not re.fullmatch(r"[A-Z]{2}", terr):
        raise ValueError("Territory must be ISO-2 code or WORLDWIDE")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", evidence_sha256 or ""):
        raise ValueError("64-char SHA-256 evidence digest required for delegation")
    date.fromisoformat(valid_from)
    if valid_to:
        if date.fromisoformat(valid_to) < date.fromisoformat(valid_from):
            raise ValueError("valid_to cannot precede valid_from")

    # Grantor must have a verified Premium representation
    grantor_rep = resolve_acting_subject(
        conn, grantor_user_auth, client_id, claimed_subject=grantor_soggetto_id, require_premium=True, on_date=on_date
    )
    grantor_sid = grantor_rep["soggetto_id"]

    ok, parent_id, diag = _grantor_authority_for_delegation(
        conn, client_id, grantor_sid, recording_id, terr, capability, valid_from, valid_to, on_date=on_date
    )
    if not ok:
        raise PermissionError(diag)

    del_id = f"DEL-{uuid.uuid4().hex[:10].upper()}"
    with conn:
        conn.execute(
            """INSERT INTO zav_master_delegations (
                delegation_id, cliente_id, grantor_soggetto_id, grantee_soggetto_id,
                registrazione_id, territory, capability, can_subdelegate,
                parent_delegation_id, evidence_sha256, valid_from, valid_to, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')""",
            (
                del_id,
                client_id,
                grantor_sid,
                grantee_soggetto_id,
                recording_id,
                terr,
                capability,
                1 if can_subdelegate else 0,
                parent_id,
                evidence_sha256.lower(),
                valid_from,
                valid_to,
            ),
        )
    return {
        "delegation_id": del_id,
        "cliente_id": client_id,
        "grantor_soggetto_id": grantor_sid,
        "grantee_soggetto_id": grantee_soggetto_id,
        "registrazione_id": recording_id,
        "territory": terr,
        "capability": capability,
        "can_subdelegate": bool(can_subdelegate),
        "parent_delegation_id": parent_id,
        "valid_from": valid_from,
        "valid_to": valid_to,
        "status": "active",
    }


def revoke_master_delegation(
    conn: sqlite3.Connection,
    client_id: str,
    user_auth: dict,
    delegation_id: str,
    reason: str = "Revoked by grantor",
) -> Dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM zav_master_delegations WHERE cliente_id=? AND delegation_id=?",
        (client_id, delegation_id),
    ).fetchone()
    if not row:
        raise ValueError(f"Delegation {delegation_id} not found")
    sids = get_active_subject_ids(conn, user_auth, client_id)
    if not user_auth.get("is_global_admin") and row["grantor_soggetto_id"] not in sids:
        raise PermissionError("Only the original grantor or Global Admin can revoke this delegation")
    now_iso = datetime.now(timezone.utc).isoformat()
    with conn:
        conn.execute(
            """UPDATE zav_master_delegations
               SET status='revoked', revoked_at=?, revocation_reason=?
               WHERE cliente_id=? AND (delegation_id=? OR parent_delegation_id=?)""",
            (now_iso, reason, client_id, delegation_id, delegation_id),
        )
    return {"delegation_id": delegation_id, "status": "revoked", "revoked_at": now_iso, "reason": reason}


def count_managed_catalog_tracks(conn: sqlite3.Connection, client_id: str) -> int:
    """Counts unique managed master recordings in client_id's catalog (deduplicated by ISRC when present)."""
    row = conn.execute(
        """SELECT COUNT(DISTINCT COALESCE(NULLIF(TRIM(isrc_normalized), ''), registrazione_id))
           FROM recordings WHERE cliente_id=?""",
        (client_id,),
    ).fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def check_commercial_track_threshold(
    conn: sqlite3.Connection,
    client_id: str,
    track_count: int = 0,
    user_is_premium: bool = False,
    adding_new_tracks: int = 0,
) -> Tuple[bool, Dict[str, Any]]:
    """Formalized commercial threshold ("dalle 13 in su") evaluated on the CLIENT'S MANAGED CATALOG.
    - Plan tier lives in zav_client_plans (defaults to 'free' with max_tracks=12; paid plan required from track 13+).
    - Representation 'premium' NEVER bypasses a 'free' client's managed catalog limit.
    - Partial packages (e.g. 1-track emit) are STILL blocked if managed_catalog_tracks >= 13 (> 12) on 'free'.
    - Paid plans ('pro', 'enterprise') have no track limit."""
    plan_tier = "free"
    max_tracks = FREE_PLAN_MAX_TRACKS
    if _has_table(conn, "zav_client_plans"):
        row = conn.execute(
            "SELECT plan_tier, max_tracks FROM zav_client_plans WHERE cliente_id=?",
            (client_id,),
        ).fetchone()
        if row:
            plan_tier = str(row[0])
            max_tracks = int(row[1])

    managed_tracks = count_managed_catalog_tracks(conn, client_id)
    projected_tracks = managed_tracks + max(0, int(adding_new_tracks or 0))
    req_tracks = max(0, int(track_count or 0))
    effective_tracks = max(projected_tracks, req_tracks)

    allowed = (plan_tier in ("pro", "enterprise")) or (effective_tracks <= max_tracks)
    return allowed, {
        "cliente_id": client_id,
        "plan_tier": plan_tier,
        "enforcement_basis": "managed_catalog_tracks",
        "managed_catalog_tracks": managed_tracks,
        "projected_catalog_tracks": projected_tracks,
        "package_track_count": req_tracks,
        "track_count": effective_tracks,
        "max_tracks": None if plan_tier in ("pro", "enterprise") else max_tracks,
        "paid_from_tracks": None if plan_tier in ("pro", "enterprise") else (max_tracks + 1),
        "allowed": allowed,
    }


def _pure_python_wav_excerpt_8khz_u8(original_bytes: bytes, max_seconds: float = 5.0) -> Optional[bytes]:
    """Pure-Python fallback: decodes real PCM/Float WAV frames and downsamples to an 8 kHz
    8-bit unsigned mono excerpt (<= max_seconds), preserving the actual audio signal."""
    if not (original_bytes.startswith(b"RIFF") and len(original_bytes) > 44 and original_bytes[8:12] == b"WAVE"):
        return None
    idx = 12
    fmt_tag = channels = sample_rate = bits = None
    data_bytes = None
    while idx + 8 <= len(original_bytes):
        cid = original_bytes[idx:idx + 4]
        csz = struct.unpack("<I", original_bytes[idx + 4:idx + 8])[0]
        cstart = idx + 8
        cend = min(len(original_bytes), cstart + csz)
        if cid == b"fmt " and csz >= 16:
            fmt_tag, channels, sample_rate, _, _, bits = struct.unpack("<HHIIHH", original_bytes[cstart:cstart + 16])
        elif cid == b"data":
            data_bytes = original_bytes[cstart:cend]
        idx = cstart + csz + (csz % 2)
    if not data_bytes or not sample_rate or not channels or not bits:
        return None
    bytes_per_sample = bits // 8
    frame_size = channels * bytes_per_sample
    if frame_size <= 0:
        return None
    total_frames = len(data_bytes) // frame_size
    if total_frames <= 0:
        return None

    target_sr = 8000
    max_in_frames = min(total_frames, int(sample_rate * max_seconds))
    out_count = max(1, int(round(max_in_frames * target_sr / sample_rate)))
    step = max_in_frames / float(out_count)
    out = bytearray(out_count)
    for oi in range(out_count):
        fi = min(max_in_frames - 1, int(oi * step))
        base = fi * frame_size
        # Mix channels to mono in [-1.0, 1.0]
        acc = 0.0
        for ch in range(channels):
            off = base + ch * bytes_per_sample
            if fmt_tag == 1 and bits == 16:
                val = struct.unpack("<h", data_bytes[off:off + 2])[0] / 32768.0
            elif fmt_tag == 1 and bits == 24:
                b0, b1, b2 = data_bytes[off], data_bytes[off + 1], data_bytes[off + 2]
                raw = b0 | (b1 << 8) | (b2 << 16)
                if raw & 0x800000:
                    raw -= 0x1000000
                val = raw / 8388608.0
            elif fmt_tag == 1 and bits == 32:
                val = struct.unpack("<i", data_bytes[off:off + 4])[0] / 2147483648.0
            elif fmt_tag == 3 and bits == 32:
                val = max(-1.0, min(1.0, struct.unpack("<f", data_bytes[off:off + 4])[0]))
            elif fmt_tag == 1 and bits == 8:
                val = (data_bytes[off] - 128) / 128.0
            else:
                return None
            acc += val
        mono = max(-1.0, min(1.0, acc / channels))
        out[oi] = max(0, min(255, int(round((mono + 1.0) * 127.5))))
    return bytes(out)


def build_distinct_audio_preview(
    original_bytes: bytes,
    recording_id: str,
    territory: str,
    max_seconds: float = 5.0,
) -> bytes:
    """Produces a genuine low-fidelity 8 kHz 8-bit unsigned mono WAV excerpt transcoded directly
    from the authorized master track (capped at max_seconds). Never returns lossless original bytes,
    never matches the original master SHA-256, and contains real audio from the track (not hash noise)."""
    import subprocess
    import tempfile
    from pathlib import Path

    pcm_u8 = None
    # 1. Primary path: genuine FFmpeg transcoding supporting WAV (PCM/Float) and FLAC masters
    try:
        with tempfile.NamedTemporaryFile(prefix="oma-prev-in-", delete=True) as src_tmp:
            src_tmp.write(original_bytes)
            src_tmp.flush()
            proc = subprocess.run(
                [
                    "ffmpeg",
                    "-v", "error",
                    "-nostdin",
                    "-i", src_tmp.name,
                    "-t", str(max_seconds),
                    "-ac", "1",
                    "-ar", "8000",
                    "-f", "u8",
                    "-c:a", "pcm_u8",
                    "pipe:1",
                ],
                capture_output=True,
                timeout=15,
                check=True,
            )
            if proc.stdout:
                pcm_u8 = proc.stdout
    except (OSError, subprocess.SubprocessError):
        pcm_u8 = None

    # 2. Pure-Python real WAV PCM/Float decimation fallback when ffmpeg is absent
    if not pcm_u8:
        pcm_u8 = _pure_python_wav_excerpt_8khz_u8(original_bytes, max_seconds=max_seconds)

    if not pcm_u8:
        raise ValueError(f"Unable to transcode genuine audio preview excerpt for {recording_id}")

    sample_rate = 8000
    num_channels = 1
    bits_per_sample = 8
    byte_rate = sample_rate * num_channels * (bits_per_sample // 8)
    block_align = num_channels * (bits_per_sample // 8)
    fmt_chunk = struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, num_channels, sample_rate, byte_rate, block_align, bits_per_sample)
    pad = b"\x00" if (len(pcm_u8) % 2 == 1) else b""
    data_chunk = struct.pack("<4sI", b"data", len(pcm_u8)) + pcm_u8 + pad
    info_tag = f"OMA-PREVIEW-EXCERPT:{recording_id}:{territory}".encode("ascii", errors="ignore")
    if len(info_tag) % 2 == 1:
        info_tag += b"\x00"
    note_chunk = struct.pack("<4sI", b"INFO", len(info_tag)) + info_tag
    riff = struct.pack("<4sI4s", b"RIFF", 4 + len(fmt_chunk) + len(data_chunk) + len(note_chunk), b"WAVE")
    preview = riff + fmt_chunk + data_chunk + note_chunk
    assert hashlib.sha256(preview).hexdigest() != hashlib.sha256(original_bytes).hexdigest()
    return preview
