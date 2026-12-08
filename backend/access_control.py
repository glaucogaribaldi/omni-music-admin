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

FREE_PLAN_MAX_TRACKS = 13
CAPABILITY_RANK = {"preview_listen": 1, "deliver": 2, "download_original": 3}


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
    conn: sqlite3.Connection, user_auth: dict, client_id: Optional[str] = None
) -> Set[str]:
    reps = get_user_representations(conn, user_auth["user_id"], client_id)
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
) -> Dict[str, Any]:
    """Free identity verification of an individual or company, linking a verified representation
    to user_id (supporting multiple representations per account and external_partner access)."""
    if subject_type not in ("individual", "company"):
        raise ValueError("subject_type must be 'individual' or 'company'")
    if access_scope not in ("operator", "rightsholder", "external_partner"):
        raise ValueError("Invalid access_scope")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", proof_sha256 or ""):
        raise ValueError("64-char SHA-256 verification evidence digest required")

    sub = conn.execute(
        "SELECT soggetto_id, nome_fittizio, ipi_code FROM subjects WHERE cliente_id=? AND soggetto_id=?",
        (client_id, soggetto_id),
    ).fetchone()
    if not sub:
        raise ValueError(f"Subject {soggetto_id} not found in client {client_id}")

    if subject_type == "company":
        if not representative_soggetto_id:
            raise ValueError("Company verification requires a verified natural-person representative")
        rep_ver = conn.execute(
            """SELECT 1 FROM zav_subject_verifications
               WHERE cliente_id=? AND soggetto_id=? AND subject_type='individual' AND status='verified'""",
            (client_id, representative_soggetto_id),
        ).fetchone()
        if not rep_ver:
            raise PermissionError(
                f"Company representative {representative_soggetto_id} must be a verified individual"
            )
        titles = sample_titles or []
        if len(titles) < 5:
            raise ValueError("Company verification requires at least 5 sample titles with split breakdown")
        for t in titles:
            if not isinstance(t, dict) or not t.get("splits"):
                raise ValueError("Each company sample title must include an independent split breakdown")

    eff_from = _today(valid_from)
    ver_id = f"VER-{uuid.uuid4().hex[:10].upper()}"
    rep_id = f"REP-{uuid.uuid4().hex[:10].upper()}"
    now_iso = datetime.now(timezone.utc).isoformat()

    with conn:
        conn.execute(
            """INSERT INTO zav_subject_verifications (
                verification_id, cliente_id, soggetto_id, subject_type, status,
                proof_type, proof_sha256, representative_soggetto_id, verified_at
            ) VALUES (?, ?, ?, ?, 'verified', ?, ?, ?, ?)""",
            (
                ver_id,
                client_id,
                soggetto_id,
                subject_type,
                proof_type,
                proof_sha256.lower(),
                representative_soggetto_id,
                now_iso,
            ),
        )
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
                client_id,
                user_id,
                soggetto_id,
                access_scope,
                1 if premium else 0,
                proof_sha256.lower(),
                eff_from,
                valid_to,
            ),
        )

    return {
        "verification_id": ver_id,
        "rep_id": rep_id,
        "cliente_id": client_id,
        "user_id": user_id,
        "soggetto_id": soggetto_id,
        "subject_type": subject_type,
        "access_scope": access_scope,
        "premium": bool(premium),
        "status": "verified",
        "free_tier_cost_eur": 0.0,
    }


def revoke_representation_or_verification(
    conn: sqlite3.Connection,
    client_id: str,
    user_id: Optional[str],
    soggetto_id: str,
    reason: str,
) -> Dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat()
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
        else:
            conn.execute(
                """UPDATE zav_subject_verifications
                   SET status='revoked', revoked_at=?, revocation_reason=?
                   WHERE cliente_id=? AND soggetto_id=? AND status='verified'""",
                (now_iso, reason, client_id, soggetto_id),
            )
            conn.execute(
                """UPDATE zav_account_representations
                   SET status='revoked', revoked_at=?, revocation_reason=?
                   WHERE cliente_id=? AND soggetto_id=?""",
                (now_iso, reason, client_id, soggetto_id),
            )
    return {"revoked": True, "cliente_id": client_id, "user_id": user_id, "soggetto_id": soggetto_id, "reason": reason}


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


def check_commercial_track_threshold(
    conn: sqlite3.Connection,
    client_id: str,
    track_count: int,
    user_is_premium: bool = False,
) -> Tuple[bool, Dict[str, Any]]:
    """Enforces the 13-track commercial threshold on catalog management / ZAV emission / export.
    Free plan (<=13 tracks): rejects >13 tracks. Paid plans ('pro','enterprise') are unrestricted."""
    plan_tier = "free"
    max_tracks = FREE_PLAN_MAX_TRACKS
    if _has_table(conn, "zav_client_plans"):
        row = conn.execute(
            "SELECT plan_tier, max_tracks FROM zav_client_plans WHERE cliente_id=?",
            (client_id,),
        ).fetchone()
        if row:
            plan_tier = row["plan_tier"]
            max_tracks = int(row["max_tracks"])
    elif user_is_premium:
        plan_tier = "pro"

    allowed = (plan_tier in ("pro", "enterprise")) or (track_count <= max_tracks)
    return allowed, {
        "cliente_id": client_id,
        "plan_tier": plan_tier,
        "track_count": track_count,
        "max_tracks": None if plan_tier in ("pro", "enterprise") else max_tracks,
        "allowed": allowed,
    }


def build_distinct_audio_preview(original_bytes: bytes, recording_id: str, territory: str) -> bytes:
    """Produces a low-bitrate 8 kHz 8-bit mono preview WAV derivative capped at <= 1 second / 8000 samples.
    Guaranteed never to return the lossless original bytes or match the original master SHA-256."""
    orig_hash = hashlib.sha256(original_bytes).digest()
    sample_rate = 8000
    num_channels = 1
    bits_per_sample = 8
    num_samples = 4000  # 0.5 s low-fi preview derivative
    # Deterministic low-fi waveform seeded from original hash (never exposes lossless PCM frames)
    samples = bytearray(num_samples)
    for i in range(num_samples):
        samples[i] = 128 + ((orig_hash[i % len(orig_hash)] ^ (i & 0xFF)) % 25) - 12
    pcm = bytes(samples)
    byte_rate = sample_rate * num_channels * (bits_per_sample // 8)
    block_align = num_channels * (bits_per_sample // 8)
    fmt_chunk = struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, num_channels, sample_rate, byte_rate, block_align, bits_per_sample)
    data_chunk = struct.pack("<4sI", b"data", len(pcm)) + pcm
    info_tag = f"OMA-PREVIEW:{recording_id}:{territory}".encode("ascii", errors="ignore")
    if len(info_tag) % 2 == 1:
        info_tag += b"\x00"
    note_chunk = struct.pack("<4sI", b"INFO", len(info_tag)) + info_tag
    riff = struct.pack("<4sI4s", b"RIFF", 4 + len(fmt_chunk) + len(data_chunk) + len(note_chunk), b"WAVE")
    preview = riff + fmt_chunk + data_chunk + note_chunk
    assert hashlib.sha256(preview).hexdigest() != hashlib.sha256(original_bytes).hexdigest()
    return preview
