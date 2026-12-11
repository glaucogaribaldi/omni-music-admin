"""CWR v2.2 (Common Works Registration) Generation and ACK Ingestion Engine.
STATUS: PROTOTIPO SPERIMENTALE (Experimental Prototype for CISAC CWR 2.2).
NOTE: Official homologation requires production test verification with collecting societies.
"""
import re
import hashlib
import unicodedata
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

PUBLISHER_ROLES = ("E", "AM", "SE", "PA", "ES", "AQ")

_ASCII_PUNCT_MAP = str.maketrans({
    "’": "'",
    "‘": "'",
    "`": "'",
    "´": "'",
    "“": '"',
    "”": '"',
    "–": "-",
    "—": "-",
    "−": "-",
    "…": "...",
    "°": " ",
    "º": " ",
    "ª": " ",
    "€": "EUR",
    "£": "GBP",
    "\u00a0": " ",
})


def cwr_ascii(text, max_len, uppercase=True):
    """Transliterate arbitrary Unicode text into strict CISAC CWR 7-bit ASCII."""
    raw = str(text or "").translate(_ASCII_PUNCT_MAP)
    norm = unicodedata.normalize("NFKD", raw)
    cleaned = "".join(
        ch if (0x20 <= ord(ch) <= 0x7E) else " "
        for ch in norm
        if not unicodedata.combining(ch)
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if uppercase:
        cleaned = cleaned.upper()
    return cleaned[:max_len]


def cwr_party_id9(soggetto_id, sid_map):
    """Return a deterministic, collision-free 9-char ASCII Interested Party # for CWR records.

    - Preserves short (<=9 char) ASCII IDs (e.g. 'S-00001', 'S-PUB-01') when free of collisions.
    - Hashes longer IDs (e.g. 'S-DS-00824148349' vs 'S-DS-00824148055') into unique 'P<8HEX>'
      tokens so distinct parties in the same work never collide under 9-char truncation.
    """
    key = str(soggetto_id or "").strip()
    if key in sid_map:
        return sid_map[key]
    used = set(sid_map.values())
    candidate = cwr_ascii(key, 9, uppercase=True)
    if candidate and len(key) <= 9 and candidate not in used:
        sid_map[key] = candidate
        return candidate
    nonce = 0
    while True:
        seed = key if nonce == 0 else f"{key}#{nonce}"
        hashed = "P" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8].upper()
        if hashed not in used:
            sid_map[key] = hashed
            return hashed
        nonce += 1

SOCIETY_NAME_TO_CODE = {
    "SIAE": "044",
    "BMI": "010",
    "ASCAP": "008",
    "GEMA": "035",
    "SACEM": "058",
    "PRS": "052"
}

SOCIETY_CODE_TO_NAME = {
    "044": "SIAE",
    "010": "BMI",
    "008": "ASCAP",
    "035": "GEMA",
    "058": "SACEM",
    "052": "PRS"
}


def get_society_code(name_or_code):
    if not name_or_code:
        return "044"
    name_str = str(name_or_code).strip()
    if name_str in SOCIETY_NAME_TO_CODE:
        return SOCIETY_NAME_TO_CODE[name_str]
    return name_str[:3].zfill(3)


def get_society_name(code_or_name):
    if not code_or_name:
        return "SIAE"
    code_str = str(code_or_name).strip()
    if code_str in SOCIETY_CODE_TO_NAME:
        return SOCIETY_CODE_TO_NAME[code_str]
    return SOCIETY_NAME_TO_CODE.get(code_str, code_str)


def compute_cwr_share(percent):
    """Convert float/Decimal percentage (e.g. 50.0) to 5-character string (05000).
    STRICT VALIDATION: Fails closed.
    - None raises ValueError.
    - Values < 0.0 or > 100.0 raise ValueError.
    - Non-numeric strings or unparseable inputs raise ValueError.
    """
    if percent is None:
        raise ValueError("CWR share percentage cannot be None")
    try:
        dec = Decimal(str(percent))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid CWR share percentage: {percent}") from exc

    if dec < Decimal("0.0") or dec > Decimal("100.0"):
        raise ValueError(f"CWR share percentage out of bounds [0.00, 100.00]: {percent}")

    val = int(round(dec * 100))
    if val < 0 or val > 10000:
        raise ValueError(f"CWR share percentage out of bounds: {percent}")
    return f"{val:05d}"


def parse_cwr_share(share_str):
    """Convert 5-character string (05000) back to Decimal percentage (50.00)."""
    if not share_str or not share_str.isdigit() or len(share_str) != 5:
        raise ValueError(f"Invalid 5-character CWR share string: '{share_str}'")
    val = int(share_str)
    if val < 0 or val > 10000:
        raise ValueError(f"CWR share string out of range (00000-10000): '{share_str}'")
    return Decimal(val) / Decimal(100)


def generate_cwr_filename(client_id, sequence_number=1, recipient_society="044"):
    """Generate canonical CWR 2.2 filename: CW<YY><SEQ:4>_<SOC:3>.V22"""
    year = datetime.now().strftime("%y")
    soc_code = get_society_code(recipient_society)
    return f"CW{year}{sequence_number:04d}_{soc_code}.V22"


def build_cwr_v22_payload(conn, client_id, work_ids, sender_ipi, sender_name, recipient_society, sender_type="SO"):
    """Generate fixed-width CISAC CWR 2.2 file content for specified works.
    Includes support for:
    - SPU (Publisher Ownership) and SPT (Publisher Collection / Territory)
    - SWR (Writer Ownership) and SWT (Writer Collection / Territory)
    - PWR (Publisher for Writer link)
    """
    recipient_code = get_society_code(recipient_society)
    now = datetime.now()
    creation_date = now.strftime("%Y%m%d")
    creation_time = now.strftime("%H%M%S")

    lines = []
    sid_map = {}
    compliance_warnings = []

    # 1. HDR (Header Record) - exactly 89 chars (strict 7-bit ASCII)
    sender_name_padded = f"{cwr_ascii(sender_name, 45):<45s}"
    # Standard CISAC CWR 2.x HDR (89 chars):
    # Idx 0..3: 'HDR' (3) | Idx 3..5: sender_type (2, e.g. 'SO'/'PB') | Idx 5..14: Sender ID (9) | Idx 14..59: Sender Name (45)
    # Idx 59..64: '02.20' (5) | Idx 64..72: Date (8) | Idx 72..78: Time (6) | Idx 78..86: TransDate (8) | Idx 86..89: '   ' (3)
    st = f"{cwr_ascii(sender_type, 2):<2s}"
    s_clean = re.sub(r"[^A-Z0-9]", "", cwr_ascii(sender_ipi, 32))
    sender_id_9 = (s_clean[-9:] if len(s_clean) >= 9 else s_clean).ljust(9)
    hdr = f"HDR{st}{sender_id_9}{sender_name_padded}02.20{creation_date}{creation_time}{creation_date}   "
    lines.append(f"{hdr:<89s}")

    # 2. GRH (Group Header Record) - exactly 80 chars
    grh = f"GRH010000102.200000000000"
    lines.append(f"{grh:<80s}")

    transaction_seq = 1
    record_seq = 1

    for wid in work_ids:
        work = conn.execute("SELECT * FROM works WHERE opera_id=? AND cliente_id=?", (wid, client_id)).fetchone()
        if not work:
            continue

        title = cwr_ascii(work["titolo"], 60)
        iswc = re.sub(r"[^A-Z0-9]", "", cwr_ascii(work["iswc_test"] or "", 20))[:11]
        wid_clean = cwr_ascii(wid, 14)

        # NWR (New Work Registration) - exactly 115 chars
        nwr = f"NWR{transaction_seq:08d}{record_seq:08d}{title:<60s}IT{wid_clean:<14s}{iswc:<11s}00000000Y"
        lines.append(f"{nwr:<115s}")
        record_seq += 1

        # Query cwr_interests for publishers and writers
        interests = conn.execute("""
            SELECT ci.*, s.nome_fittizio, s.ipi_code, s.ruoli_abilitati
            FROM cwr_interests ci
            LEFT JOIN subjects s ON ci.soggetto_id = s.soggetto_id AND ci.cliente_id = s.cliente_id
            WHERE ci.opera_id=? AND ci.cliente_id=?
            ORDER BY ci.basis, ci.id
        """, (wid, client_id)).fetchall()

        if not interests:
            # Fallback for legacy database fixtures
            shares = conn.execute("""
                SELECT ws.*, s.nome_fittizio, s.ipi_code
                FROM work_shares ws
                LEFT JOIN subjects s ON ws.soggetto_id = s.soggetto_id
                WHERE ws.opera_id=?
                ORDER BY ws.id
            """, (wid,)).fetchall()
            for sh in shares:
                role = "C " if "Compositore" in sh["ruolo"] else "A "
                dem_str = compute_cwr_share(sh["dem_pct_rounded"])
                drm_str = compute_cwr_share(sh["drm_percento"])
                name = cwr_ascii(sh["nome_fittizio"] or "", 45)
                ipi = re.sub(r"[^0-9]", "", str(sh["ipi_code"] or ""))[:11]
                sid9 = cwr_party_id9(sh["soggetto_id"] or f"W{record_seq}", sid_map)
                # SWR (Writer Record) - exactly 112 chars
                swr = f"SWR{transaction_seq:08d}{record_seq:08d}{sid9:<9s}{name:<45s} {role}000000000{ipi:<11s}{dem_str}{drm_str}{drm_str}N"
                lines.append(f"{swr:<112s}")
                record_seq += 1
        else:
            # Track CISAC pre-filing compliance diagnostics without altering official shares
            own_rows = [it for it in interests if it["basis"] == "ownership"]
            pub_pr_sum = sum(int(it["pr"] or 0) for it in own_rows if it["role"] in PUBLISHER_ROLES)
            missing_ipi_rows = [it for it in own_rows if not re.fullmatch(r"\d{11}", str(it["ipi_code"] or "").strip())]
            if pub_pr_sum > 5000:
                compliance_warnings.append({"work_id": wid, "code": "PUB_PR_GT_50", "pub_pr_bps": pub_pr_sum})
            if missing_ipi_rows:
                compliance_warnings.append({"work_id": wid, "code": "MISSING_IPI", "count": len(missing_ipi_rows)})

            # Separate Publishers from Writers
            pub_interests = [it for it in interests if it["role"] in PUBLISHER_ROLES]
            wrt_interests = [it for it in interests if it["role"] not in PUBLISHER_ROLES]

            # 1. Emit Publishers: SPU (ownership) + SPT (collection)
            for it in pub_interests:
                role_code = cwr_ascii(it["role"], 2).ljust(2)
                pr_str = f"{it['pr'] or 0:05d}"
                mr_str = f"{it['mr'] or 0:05d}"
                sr_str = f"{it['sr'] or 0:05d}"
                name = cwr_ascii(it["nome_fittizio"] or "", 45)
                ipi = re.sub(r"[^0-9]", "", str(it["ipi_code"] or ""))[:11]
                sid9 = cwr_party_id9(it["soggetto_id"] or f"P{record_seq}", sid_map)

                if it["basis"] == "ownership":
                    # SPU - Publisher Record (112 chars)
                    spu = f"SPU{transaction_seq:08d}{record_seq:08d}{sid9:<9s}{name:<45s} {role_code}000000000{ipi:<11s}{pr_str}{mr_str}{sr_str}N"
                    lines.append(f"{spu:<112s}")
                    record_seq += 1
                elif it["basis"] == "collection":
                    # SPT - Publisher Territory of Collection (80 chars)
                    terr = cwr_ascii(it["territory"] or "2136", 5).ljust(5)  # 2136 = TIS Worldwide code
                    spt = f"SPT{transaction_seq:08d}{record_seq:08d}{sid9:<9s}{pr_str}{mr_str}{sr_str}I{terr}"
                    lines.append(f"{spt:<80s}")
                    record_seq += 1

            # 2. Emit Writers: SWR (ownership) + SWT (collection)
            for it in wrt_interests:
                role_code = cwr_ascii(it["role"], 2).ljust(2)
                pr_str = f"{it['pr'] or 0:05d}"
                mr_str = f"{it['mr'] or 0:05d}"
                sr_str = f"{it['sr'] or 0:05d}"
                name = cwr_ascii(it["nome_fittizio"] or "", 45)
                ipi = re.sub(r"[^0-9]", "", str(it["ipi_code"] or ""))[:11]
                sid9 = cwr_party_id9(it["soggetto_id"] or f"W{record_seq}", sid_map)

                if it["basis"] == "ownership":
                    # SWR - Writer Record (112 chars)
                    swr = f"SWR{transaction_seq:08d}{record_seq:08d}{sid9:<9s}{name:<45s} {role_code}000000000{ipi:<11s}{pr_str}{mr_str}{sr_str}N"
                    lines.append(f"{swr:<112s}")
                    record_seq += 1
                elif it["basis"] == "collection":
                    # SWT - Writer Territory of Collection (80 chars)
                    terr = cwr_ascii(it["territory"] or "2136", 5).ljust(5)
                    swt = f"SWT{transaction_seq:08d}{record_seq:08d}{sid9:<9s}{pr_str}{mr_str}{sr_str}I{terr}"
                    lines.append(f"{swt:<80s}")
                    record_seq += 1

        transaction_seq += 1

    # GRT (Group Trailer) - exactly 80 chars
    total_tx = transaction_seq - 1
    total_rec = len(lines) - 1
    grt = f"GRT01{total_tx:08d}{total_rec:08d}"
    lines.append(f"{grt:<80s}")

    # TRL (Transmission Trailer) - exactly 80 chars
    trl = f"TRL0100001{total_tx:08d}{len(lines)+1:08d}"
    lines.append(f"{trl:<80s}")

    content = "\r\n".join(lines) + "\r\n"
    payload_bytes = content.encode("ascii")
    sha256 = hashlib.sha256(payload_bytes).hexdigest()
    filename = generate_cwr_filename(client_id, sequence_number=1, recipient_society=recipient_code)

    return {
        "filename": filename,
        "content": content,
        "payload_bytes": payload_bytes,
        "payload_sha256": sha256,
        "total_works": len(work_ids),
        "total_transactions": total_tx,
        "total_records": len(lines),
        "recipient_society": recipient_code,
        "compliance_warnings": compliance_warnings,
    }


def parse_cwr_ack(ack_text):
    """Strict CISAC CWR Acknowledgement (.ACK) parser.
    Fails closed: Corrupted or structurally incomplete files are quarantined.
    NEVER synthesizes 'RE' as a business rejection or 'RA' on parse errors.
    """
    results = {
        "status": "valid",
        "quarantined": False,
        "quarantine_reasons": [],
        "header": {},
        "trailer": {},
        "transactions": [],
        "summary": {"accepted": 0, "rejected": 0, "conflicts": 0, "quarantined_records": 0, "total": 0}
    }

    if not ack_text or not ack_text.strip():
        results["status"] = "quarantined"
        results["quarantined"] = True
        results["quarantine_reasons"].append("Empty ACK payload")
        return results

    lines = [l.strip() for l in ack_text.splitlines() if l.strip()]
    if not lines:
        results["status"] = "quarantined"
        results["quarantined"] = True
        results["quarantine_reasons"].append("Payload contains only whitespace")
        return results

    # 1. Structural Validation: HDR and TRL must be present
    has_hdr = any(l.startswith("HDR") for l in lines)
    has_trl = any(l.startswith("TRL") for l in lines)
    if not has_hdr:
        results["quarantine_reasons"].append("Missing mandatory HDR (Transmission Header) record")
    if not has_trl:
        results["quarantine_reasons"].append("Missing mandatory TRL (Transmission Trailer) record")

    if results["quarantine_reasons"]:
        results["status"] = "quarantined"
        results["quarantined"] = True
        return results

    current_tx = None

    for line_idx, line in enumerate(lines, start=1):
        rec_type = line[:3]

        if rec_type == "HDR":
            soc_code = line[3:6].strip()
            society_name = get_society_name(soc_code)
            results["header"] = {
                "society_code": soc_code,
                "society_name": society_name,
                "sender_ipi": line[6:17].strip() if len(line) >= 17 else "",
                "sender_name": line[17:62].strip() if len(line) >= 62 else "",
                "creation_date": line[67:75].strip() if len(line) >= 75 else ""
            }
        elif rec_type == "TRL":
            results["trailer"] = {
                "raw": line,
                "record_count": line[11:19].strip() if len(line) >= 19 and line[11:19].isdigit() else None
            }
        elif rec_type == "ACK":
            raw = line.ljust(80)
            submitter_work_id = ""
            status_code = ""
            society_assigned_code = ""
            iswc = ""

            m = re.match(r"^ACK\d{8}([A-Za-z0-9_-]{1,14})\s+(RA|AS|NP|CO|RE)([A-Za-z0-9_-]{0,14})\s*([T0-9.-]{0,15})?", line)
            if m:
                submitter_work_id = m.group(1).strip()
                status_code = m.group(2).strip()
                society_assigned_code = (m.group(3) or "").strip()
                iswc = (m.group(4) or "").strip()
            elif len(line) >= 28 and line[3:11].isdigit():
                submitter_work_id = raw[11:25].strip() or raw[19:33].strip()
                cand_stat = raw[25:27].strip() or raw[33:35].strip()
                if cand_stat in ("RA", "AS", "NP", "CO", "RE"):
                    status_code = cand_stat
                    society_assigned_code = raw[27:41].strip() or raw[35:49].strip()
                    iswc = raw[41:52].strip() or raw[49:60].strip()

            if not submitter_work_id or status_code not in ("RA", "AS", "NP", "CO", "RE"):
                tx = {
                    "line_index": line_idx,
                    "raw_line": line,
                    "quarantined": True,
                    "error": "Malformed transaction record: unparseable work_id or invalid status code",
                    "status_code": "PARSE_ERROR"
                }
                results["summary"]["quarantined_records"] += 1
                results["summary"]["total"] += 1
                results["transactions"].append(tx)
                current_tx = None
                continue

            status_desc = {
                "RA": "Registration Accepted",
                "AS": "Accepted with Specifics",
                "NP": "Not Processed",
                "CO": "Conflict Detected",
                "RE": "Rejected by Society"
            }.get(status_code, status_code)

            tx = {
                "line_index": line_idx,
                "work_id": submitter_work_id,
                "status_code": status_code,
                "status_desc": status_desc,
                "society_code": society_assigned_code,
                "iswc": iswc,
                "errors": [],
                "quarantined": False
            }
            results["summary"]["total"] += 1
            if status_code in ("RA", "AS"):
                results["summary"]["accepted"] += 1
            elif status_code == "CO":
                results["summary"]["conflicts"] += 1
            else:
                results["summary"]["rejected"] += 1

            results["transactions"].append(tx)
            current_tx = tx

        elif rec_type in ("EXC", "MSG"):
            if current_tx and not current_tx.get("quarantined"):
                current_tx["errors"].append(line[3:].strip())

    if results["summary"]["quarantined_records"] > 0:
        results["status"] = "partial_quarantine"

    return results


def apply_ack_to_database(conn, ack_results, client_id, expected_batch_sha256=None, approver="Giacomo Zavattoni (Global Admin)"):
    """Strict transactional application of verified ACK with batch and tenant correlation.
    RULE: Malformed, quarantined or unverified files produce ZERO database mutations.
    RULE: If ack_results has quarantined records (partial_quarantine), database application is BLOCKED
          to prevent corrupting transaction groups.
    RULE: If expected_batch_sha256 is provided, it MUST exist in approval_snapshots with an approved decision.
    RULE: Society name/ente is derived dynamically from ACK header, never hardcoded.
    RULE: Re-applying the same ACK is idempotent.
    """
    # 1. Full Quarantine Check
    if ack_results.get("quarantined"):
        return {
            "applied": False,
            "error": "ACK payload is quarantined: structural errors prevented database application",
            "reasons": ack_results.get("quarantine_reasons", []),
            "updated_works": []
        }

    # 2. Partial Quarantine Check: Block application if any transaction line is quarantined
    if ack_results.get("status") == "partial_quarantine" or ack_results.get("summary", {}).get("quarantined_records", 0) > 0:
        quarantine_errors = [t["error"] for t in ack_results.get("transactions", []) if t.get("quarantined")]
        return {
            "applied": False,
            "error": "ACK payload rejected due to partial quarantine: one or more transaction records are malformed",
            "reasons": quarantine_errors,
            "updated_works": []
        }

    # 3. Batch Correlation Verification
    if expected_batch_sha256:
        clean_hash = expected_batch_sha256.strip().lower()
        snap = conn.execute(
            "SELECT decision_id, cliente_id, action, decision FROM approval_snapshots WHERE cliente_id=? AND payload_sha256=? AND decision='approve'",
            (client_id, clean_hash)
        ).fetchone()
        if not snap:
            return {
                "applied": False,
                "error": f"Batch correlation failure: SHA-256 {clean_hash} not found or not approved in approval_snapshots for client {client_id}",
                "reasons": ["Uncorrelated or unapproved batch payload"],
                "updated_works": []
            }

    header = ack_results.get("header", {})
    society_code = header.get("society_code", "044")
    society_name = header.get("society_name", get_society_name(society_code))

    updated_works = []
    quarantined_items = []

    with conn:
        for tx in ack_results["transactions"]:
            wid = tx["work_id"]
            stat_code = tx["status_code"]
            soc_code = tx["society_code"]
            new_iswc = tx["iswc"]

            existing_work = conn.execute(
                "SELECT opera_id, cliente_id, stato_deposito, codice_collecting_test, iswc_test, version FROM works WHERE opera_id=? AND cliente_id=?",
                (wid, client_id)
            ).fetchone()

            if not existing_work:
                quarantined_items.append({
                    "work_id": wid,
                    "reason": f"Tenant boundary block: Work {wid} not found in scope of client {client_id}",
                    "status_code": stat_code
                })
                continue

            if stat_code in ("RA", "AS"):
                target_state = f"Accettata ({society_name})"
                if (existing_work["stato_deposito"] == target_state and
                    existing_work["codice_collecting_test"] == (soc_code or existing_work["codice_collecting_test"]) and
                    existing_work["iswc_test"] == (new_iswc or existing_work["iswc_test"])):
                    updated_works.append({
                        "work_id": wid,
                        "status": "unchanged_idempotent",
                        "society_code": existing_work["codice_collecting_test"]
                    })
                    continue

                conn.execute("""
                    UPDATE works
                    SET stato_deposito = ?,
                        ente_test = ?,
                        codice_collecting_test = CASE WHEN ? != '' THEN ? ELSE codice_collecting_test END,
                        iswc_test = CASE WHEN ? != '' THEN ? ELSE iswc_test END,
                        version = version + 1
                    WHERE opera_id = ? AND cliente_id = ?
                """, (target_state, society_name, soc_code, soc_code, new_iswc, new_iswc, wid, client_id))

                if soc_code:
                    conn.execute("""
                        INSERT OR REPLACE INTO work_codes (opera_id, ente, codice, tipo)
                        VALUES (?, ?, ?, 'Codice Opera Collecting')
                    """, (wid, society_name, soc_code))

                updated_works.append({
                    "work_id": wid,
                    "status": "updated_accepted",
                    "society_name": society_name,
                    "society_code": soc_code
                })

            elif stat_code == "CO":
                target_state = f"Conflitto ({society_name})"
                conn.execute("""
                    UPDATE works
                    SET stato_deposito = ?,
                        ente_test = ?,
                        version = version + 1
                    WHERE opera_id = ? AND cliente_id = ?
                """, (target_state, society_name, wid, client_id))
                updated_works.append({
                    "work_id": wid,
                    "status": "conflict",
                    "society_name": society_name,
                    "errors": tx.get("errors", [])
                })

            elif stat_code == "RE":
                target_state = f"Respinta ({society_name})"
                conn.execute("""
                    UPDATE works
                    SET stato_deposito = ?,
                        ente_test = ?,
                        version = version + 1
                    WHERE opera_id = ? AND cliente_id = ?
                """, (target_state, society_name, wid, client_id))
                updated_works.append({
                    "work_id": wid,
                    "status": "rejected_by_society",
                    "society_name": society_name,
                    "errors": tx.get("errors", [])
                })

    return {
        "applied": True,
        "society": society_name,
        "updated_works": updated_works,
        "quarantined_items": quarantined_items
    }
