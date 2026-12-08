"""
P0 Block 4: Mandate Scope Validation, Sub-Delegation Authority Enforcement,
Superseded-Version Rejection, Durable Signature/Billing/Consent Proofs (Restart-Safe),
Rights-Driven Dispute Participant Discovery, Surgical Period/Territory Suspension,
and Case/Client/Line-Bound Accounting Settlement.
"""
from datetime import date, datetime, timezone
import hashlib
import json
import sqlite3
from typing import Any, Dict, List, Optional, Set, Tuple

DOMAIN_TO_RIGHT_TYPE = {
    "publishing": "publishing_admin",
    "master": "master_license",
    "nr_producer": "neighboring_rights",
    "nr_aie": "neighboring_rights",
}

RIGHT_TYPE_TO_DOMAINS = {
    "publishing_admin": ("publishing",),
    "mechanical": ("publishing",),
    "synchronization": ("publishing", "master"),
    "master_license": ("master",),
    "neighboring_rights": ("nr_producer", "nr_aie"),
}


def _has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        ).fetchone()
    )


def _norm_set(value: Any) -> Set[str]:
    if value is None:
        return set()
    if isinstance(value, str):
        return {x.strip().upper() for x in value.split(",") if x.strip()}
    if isinstance(value, (list, tuple, set)):
        out: Set[str] = set()
        for item in value:
            out.update(_norm_set(item))
        return out
    return set()


def _norm_id_set(value: Any) -> Set[str]:
    if value is None:
        return set()
    if isinstance(value, str):
        return {x.strip() for x in value.split(",") if x.strip()}
    if isinstance(value, (list, tuple, set)):
        out: Set[str] = set()
        for item in value:
            out.update(_norm_id_set(item))
        return out
    return set()


def _dates_overlap(start_a: str, end_a: Optional[str], start_b: str, end_b: Optional[str]) -> bool:
    if end_a and end_a < start_b:
        return False
    if end_b and end_b < start_a:
        return False
    return True


def _territories_subset(
    child_scope: str,
    child_included: Set[str],
    parent_scope: str,
    parent_included: Set[str],
    parent_excluded: Set[str],
) -> Tuple[bool, str]:
    parent_global = (parent_scope.upper() == "WORLDWIDE") or ("WORLDWIDE" in parent_included)
    child_global = (child_scope.upper() == "WORLDWIDE") or ("WORLDWIDE" in child_included)
    if child_global and not parent_global:
        return False, "Cannot grant WORLDWIDE scope from a regional mandate"
    if child_global and parent_excluded:
        return False, f"Cannot grant WORLDWIDE when parent excludes {sorted(parent_excluded)}"
    if child_included.intersection(parent_excluded):
        bad = sorted(child_included.intersection(parent_excluded))
        return False, f"Requested territories {bad} are explicitly excluded by the mandate"
    if not parent_global:
        outside = sorted(child_included - parent_included)
        if outside:
            return False, f"Requested territories {outside} exceed mandate territories {sorted(parent_included)}"
    return True, "ok"


def validate_grant_against_accepted_mandate(
    conn: sqlite3.Connection,
    client_id: str,
    agreement_id: str,
    agreement_version: int,
    grantor_id: str,
    grantee_id: str,
    object_type: str,
    object_id: str,
    right_type: str,
    territory_scope: str,
    territories_included: str,
    territories_excluded: str,
    share_percent: float,
    valid_from: str,
    valid_to: Optional[str],
    exploitation_form: Optional[str] = None,
    parent_grant_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Strictly validates that object, share, exploitation form/right, territories, dates,
    and sub-delegation authority are ALL covered by the latest accepted mandate version."""
    # 1. Agreement must exist, match tenant/parties, be accepted, AND be the latest version
    latest_row = conn.execute(
        "SELECT MAX(version) FROM agreements WHERE cliente_id=? AND agreement_id=?",
        (client_id, agreement_id),
    ).fetchone()
    if not latest_row or latest_row[0] is None:
        raise ValueError(f"Agreement {agreement_id} not found in client {client_id}")
    latest_ver = int(latest_row[0])
    if int(agreement_version) < latest_ver:
        raise RuntimeError(
            f"Agreement {agreement_id} v{agreement_version} is superseded by v{latest_ver}; cannot issue grant from superseded version"
        )

    agr = conn.execute(
        """SELECT * FROM agreements
           WHERE cliente_id=? AND agreement_id=? AND version=? AND status='accepted'""",
        (client_id, agreement_id, agreement_version),
    ).fetchone()
    if not agr:
        raise PermissionError(f"Grant requires accepted agreement {agreement_id} v{agreement_version}")
    if (agr["initiator_id"], agr["partner_id"]) != (grantor_id, grantee_id):
        raise PermissionError("Grant parties must match accepted agreement initiator (grantor) and partner (grantee)")

    terms = json.loads(agr["terms_json"]) if agr["terms_json"] else {}

    # 2. Dates must fall strictly inside agreement [effective_from, effective_to]
    date.fromisoformat(valid_from)
    if valid_to:
        if date.fromisoformat(valid_to) < date.fromisoformat(valid_from):
            raise ValueError("Grant valid_to cannot precede valid_from")
    if valid_from < agr["effective_from"]:
        raise ValueError(
            f"Grant valid_from ({valid_from}) precedes accepted mandate effective_from ({agr['effective_from']})"
        )
    if agr["effective_to"]:
        if not valid_to or valid_to > agr["effective_to"]:
            raise ValueError(
                f"Grant valid_to ({valid_to or 'open'}) exceeds accepted mandate effective_to ({agr['effective_to']})"
            )

    # 3. Object scope validation (when mandate specifies scheduled objects)
    mandate_objects = (
        _norm_id_set(terms.get("objects"))
        | _norm_id_set(terms.get("object_id"))
        | _norm_id_set(terms.get("object_ids"))
        | _norm_id_set(terms.get("scheduled_objects"))
        | _norm_id_set(terms.get("works"))
        | _norm_id_set(terms.get("recordings"))
    )
    if mandate_objects and object_id not in mandate_objects:
        raise ValueError(
            f"Object {object_id} is outside accepted mandate scheduled objects {sorted(mandate_objects)}"
        )
    if terms.get("object_type") and str(terms["object_type"]).strip() != object_type:
        raise ValueError(
            f"Object type '{object_type}' does not match accepted mandate object_type '{terms['object_type']}'"
        )

    # 4. Share / Quota ceiling validation
    max_share = None
    for key in ("max_share_percent", "share_percent", "share_pct", "rate_pct"):
        if terms.get(key) is not None and terms.get(key) != "":
            max_share = float(terms[key])
            break
    if max_share is None and terms.get("share_bps") is not None:
        max_share = float(terms["share_bps"]) / 100.0
    if float(share_percent) <= 0 or float(share_percent) > 100.0:
        raise ValueError(f"Invalid share_percent: {share_percent}")
    if max_share is not None and float(share_percent) > max_share + 1e-6:
        raise ValueError(
            f"Grant share {share_percent}% exceeds accepted mandate share ceiling {max_share}%"
        )

    # 5. Right type & exploitation form validation
    mandate_rights = _norm_id_set(terms.get("right_types")) | _norm_id_set(terms.get("right_type"))
    if mandate_rights and right_type not in mandate_rights:
        raise ValueError(
            f"Right type '{right_type}' is not authorized by accepted mandate rights {sorted(mandate_rights)}"
        )
    mandate_uses = _norm_id_set(terms.get("exploitation_forms")) | _norm_id_set(terms.get("permitted_uses"))
    if mandate_uses:
        if not exploitation_form:
            raise ValueError(
                f"Exploitation form required by mandate (allowed: {sorted(mandate_uses)})"
            )
        if exploitation_form not in mandate_uses:
            raise ValueError(
                f"Exploitation form '{exploitation_form}' is outside accepted mandate forms {sorted(mandate_uses)}"
            )

    # 6. Territory scope validation
    grant_inc = _norm_set(territories_included)
    mandate_inc = _norm_set(terms.get("territories")) | _norm_set(terms.get("territories_included"))
    mandate_exc = _norm_set(terms.get("territories_excluded"))
    mandate_scope = str(terms.get("territory_scope") or ("WORLDWIDE" if "WORLDWIDE" in mandate_inc else "REGIONAL")).upper()
    if mandate_inc or mandate_exc or terms.get("territory_scope"):
        ok_t, msg_t = _territories_subset(territory_scope, grant_inc, mandate_scope, mandate_inc, mandate_exc)
        if not ok_t:
            raise ValueError(msg_t)

    # 7. Sub-delegation power validation (when parent_grant_id is referenced or upstream mandate exists)
    if parent_grant_id:
        pgrant = conn.execute(
            """SELECT g.*, a.terms_json AS parent_terms_json, a.status AS parent_agr_status
               FROM right_grants g
               JOIN agreements a ON a.agreement_id=g.agreement_id AND a.version=g.agreement_version
               WHERE g.cliente_id=? AND g.grant_id=?""",
            (client_id, parent_grant_id),
        ).fetchone()
        if not pgrant:
            raise ValueError(f"Parent grant {parent_grant_id} not found")
        if pgrant["right_status"] != "confirmed" or pgrant["parent_agr_status"] != "accepted":
            raise PermissionError(f"Parent grant {parent_grant_id} is not confirmed/accepted")
        if pgrant["grantee_id"] != grantor_id:
            raise PermissionError(
                f"Grantor {grantor_id} is not the grantee of parent grant {parent_grant_id}"
            )
        p_terms = json.loads(pgrant["parent_terms_json"]) if pgrant["parent_terms_json"] else {}
        if not bool(p_terms.get("can_subdelegate", False)):
            raise PermissionError(
                f"Parent mandate {pgrant['agreement_id']} v{pgrant['agreement_version']} does not authorize sub-delegation"
            )
        if pgrant["object_type"] != object_type or pgrant["object_id"] != object_id or pgrant["right_type"] != right_type:
            raise ValueError("Sub-delegated grant must match parent grant object and right_type")
        if float(share_percent) > float(pgrant["share_percent"]) + 1e-6:
            raise ValueError(
                f"Sub-delegated share {share_percent}% exceeds parent grant share {pgrant['share_percent']}%"
            )
        ok_pt, msg_pt = _territories_subset(
            territory_scope,
            grant_inc,
            pgrant["territory_scope"],
            _norm_set(pgrant["territories_included"]),
            _norm_set(pgrant["territories_excluded"] or ""),
        )
        if not ok_pt:
            raise PermissionError(f"Sub-delegation territory exceeds parent grant: {msg_pt}")
        if valid_from < pgrant["valid_from"] or (pgrant["valid_to"] and (not valid_to or valid_to > pgrant["valid_to"])):
            raise PermissionError("Sub-delegation date window exceeds parent grant validity")

    return {"valid": True, "agreement_id": agreement_id, "agreement_version": agreement_version}


def discover_required_dispute_participants(
    conn: sqlite3.Connection,
    client_id: str,
    object_type: str,
    object_id: str,
    right_type: str,
    territories: List[str],
    period_from: str,
    period_to: Optional[str],
) -> List[str]:
    """Deterministically discovers ALL registered rightsholders/claimants affected by a dispute
    scope across right_grants, zav_economic_splits, work_shares, cwr_interests, and neighboring_rights."""
    req_terrs = {t.strip().upper() for t in (territories or []) if t.strip()}
    participants: Set[str] = set()

    # 1. Registered territorial right_grants overlapping territories and period
    if _has_table(conn, "right_grants"):
        rows = conn.execute(
            """SELECT grantor_id, grantee_id, territory_scope, territories_included, territories_excluded, valid_from, valid_to
               FROM right_grants
               WHERE cliente_id=? AND object_type=? AND object_id=? AND right_type=?
                 AND right_status IN ('declared', 'confirmed', 'disputed')""",
            (client_id, object_type, object_id, right_type),
        ).fetchall()
        for r in rows:
            if not _dates_overlap(r["valid_from"], r["valid_to"], period_from, period_to):
                continue
            g_inc = _norm_set(r["territories_included"])
            g_exc = _norm_set(r["territories_excluded"] or "")
            g_global = (r["territory_scope"] == "WORLDWIDE") or ("WORLDWIDE" in g_inc)
            if not req_terrs or (g_global and bool(req_terrs - g_exc)) or bool((req_terrs & g_inc) - g_exc):
                participants.add(r["grantor_id"])
                participants.add(r["grantee_id"])

    # 2. Multi-domain economic splits overlapping domain, object, territory, and period
    if _has_table(conn, "zav_economic_splits"):
        domains = RIGHT_TYPE_TO_DOMAINS.get(right_type, ())
        if domains:
            dq = ",".join("?" for _ in domains)
            rows = conn.execute(
                f"""SELECT soggetto_id, territory, valid_from, valid_to
                    FROM zav_economic_splits
                    WHERE cliente_id=? AND object_type=? AND object_id=? AND domain IN ({dq})""",
                [client_id, object_type, object_id, *domains],
            ).fetchall()
            for r in rows:
                if not _dates_overlap(r["valid_from"], r["valid_to"], period_from, period_to):
                    continue
                t = str(r["territory"]).upper()
                if not req_terrs or t == "WORLDWIDE" or t in req_terrs:
                    participants.add(r["soggetto_id"])

    # 3. Publishing registers for works (cwr_interests + work_shares)
    if object_type == "work":
        if _has_table(conn, "cwr_interests"):
            for r in conn.execute(
                "SELECT DISTINCT soggetto_id FROM cwr_interests WHERE cliente_id=? AND opera_id=?",
                (client_id, object_id),
            ):
                participants.add(r[0])
        if _has_table(conn, "work_shares"):
            for r in conn.execute(
                "SELECT DISTINCT soggetto_id FROM work_shares WHERE cliente_id=? AND opera_id=?",
                (client_id, object_id),
            ):
                participants.add(r[0])

    # 4. Neighbouring rights for recordings
    if object_type == "recording" and _has_table(conn, "neighboring_rights"):
        for r in conn.execute(
            "SELECT soggetto_id, territorio, dal, al FROM neighboring_rights WHERE cliente_id=? AND registrazione_id=?",
            (client_id, object_id),
        ):
            if _dates_overlap(r["dal"], r["al"], period_from, period_to):
                t = str(r["territorio"]).upper()
                if not req_terrs or t in ("WORLDWIDE", "ALL") or t in req_terrs:
                    participants.add(r["soggetto_id"])

    return sorted(participants)


def active_dispute_suspension_bps(
    conn: sqlite3.Connection,
    client_id: str,
    domain: str,
    object_type: str,
    object_id: str,
    territory: str,
    usage_date: str,
) -> Tuple[int, Optional[str]]:
    """Returns (suspended_bps, case_id) if an open/in_negotiation dispute actively suspends a
    share slice for THIS exact (object, right domain, territory, usage_date).
    Lines in other territories or outside the contested period return (0, None)."""
    if not _has_table(conn, "zav_dispute_cases"):
        return 0, None
    right_type = DOMAIN_TO_RIGHT_TYPE.get(domain)
    if not right_type:
        return 0, None
    terr = territory.strip().upper()
    rows = conn.execute(
        """SELECT case_id, territories_json, period_from, period_to, disputed_share
           FROM zav_dispute_cases
           WHERE cliente_id=? AND object_type=? AND object_id=? AND right_type=?
             AND suspension_active=1 AND status IN ('open', 'in_negotiation')""",
        (client_id, object_type, object_id, right_type),
    ).fetchall()
    total_bps = 0
    matched_case = None
    for r in rows:
        if usage_date < r["period_from"]:
            continue
        if r["period_to"] and usage_date > r["period_to"]:
            continue
        terrs = {t.strip().upper() for t in json.loads(r["territories_json"])}
        if "WORLDWIDE" in terrs or terr in terrs:
            total_bps += int(round(float(r["disputed_share"]) * 100))
            matched_case = r["case_id"]
    return min(10000, total_bps), matched_case


def apply_dispute_instruction_to_accounting_line(
    conn: sqlite3.Connection,
    client_id: str,
    instruction_id: str,
    target_accounting_line_id: str,
) -> Dict[str, Any]:
    """Strictly binds a durable dispute adjustment instruction to the exact (case, client, object,
    territory, period) of a suspended multi-domain accounting line before settling it."""
    from contracts_accounting import settle_contested_line

    inst = conn.execute(
        "SELECT * FROM zav_adjustment_instructions WHERE instruction_id=?",
        (instruction_id,),
    ).fetchone()
    if not inst:
        raise ValueError(f"Adjustment instruction {instruction_id} not found")
    if inst["cliente_id"] != client_id:
        raise PermissionError(
            f"Instruction {instruction_id} belongs to client {inst['cliente_id']}, not {client_id}"
        )

    case_row = conn.execute(
        "SELECT * FROM zav_dispute_cases WHERE case_id=?",
        (inst["case_id"],),
    ).fetchone()
    if not case_row or case_row["cliente_id"] != client_id:
        raise PermissionError(f"Dispute case {inst['case_id']} does not belong to client {client_id}")
    if case_row["status"] != "settled":
        raise PermissionError(f"Cannot apply accounting adjustment: dispute {inst['case_id']} is not settled")

    line = conn.execute(
        "SELECT * FROM zav_accounting_lines WHERE line_id=?",
        (target_accounting_line_id,),
    ).fetchone()
    if not line:
        raise ValueError(f"Accounting line {target_accounting_line_id} not found")
    if line["cliente_id"] != client_id:
        raise PermissionError(
            f"Accounting line {target_accounting_line_id} belongs to client {line['cliente_id']}, not {client_id}"
        )
    if line["object_id"] != inst["object_id"]:
        raise ValueError(
            f"Line object {line['object_id']} does not match dispute case object {inst['object_id']}"
        )
    allowed_domains = RIGHT_TYPE_TO_DOMAINS.get(inst["right_type"], ())
    if allowed_domains and line["domain"] not in allowed_domains:
        raise ValueError(
            f"Line domain '{line['domain']}' does not match dispute right '{inst['right_type']}'"
        )
    inst_terrs = {t.strip().upper() for t in (inst["territory"] or "").split(",") if t.strip()}
    if inst_terrs and "WORLDWIDE" not in inst_terrs and line["territory"].upper() not in inst_terrs:
        raise ValueError(
            f"Line territory {line['territory']} is outside dispute territories {sorted(inst_terrs)}"
        )
    if line["usage_date"] < inst["retroactive_from"] or (inst["period_to"] and line["usage_date"] > inst["period_to"]):
        raise ValueError(
            f"Line usage_date {line['usage_date']} is outside dispute contested period {inst['retroactive_from']}..{inst['period_to'] or 'open'}"
        )
    if int(line["suspended_cents"]) == 0:
        raise ValueError(f"Accounting line {target_accounting_line_id} has zero suspended cents to settle")

    settled_pct = json.loads(inst["settled_shares_json"])
    settled_bps = {str(k): int(round(float(v) * 100)) for k, v in settled_pct.items()}
    res = settle_contested_line(
        conn=conn,
        client_id=client_id,
        target_line_id=target_accounting_line_id,
        settled_bps_by_subject=settled_bps,
        idempotency_key=f"dispute_inst:{instruction_id}:{target_accounting_line_id}",
        reason=f"Bound settlement from dispute {inst['case_id']} ({instruction_id})",
    )
    with conn:
        conn.execute(
            "UPDATE zav_adjustment_instructions SET status='applied', applied_at=datetime('now') WHERE instruction_id=?",
            (instruction_id,),
        )
    res["instruction_id"] = instruction_id
    res["case_id"] = inst["case_id"]
    return res
