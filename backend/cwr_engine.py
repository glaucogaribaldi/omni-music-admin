"""Real CWR v2.2 Generator (.V22) and ACK parser engine for OMA.
Rules & Requirements (from Issue #3 and Google Doc Map):
1. Canonical shares format: PR/MR/SR in hundredths of a percent (5-char numeric with leading zeros).
   e.g. 50.00% = 05000, 16.67% = 01667, 33.33% = 03333, 100.00% = 10000.
   NEVER use 24ths as canonical model. Ownership and Collection basis strictly separated.
2. Target delivery validation: Recipient collecting societies (e.g. SIAE, GEMA, SACEM, BMI, ASCAP).
   CWR .V22 generation creates standard fixed-width records:
   HDR, GRH, NWR, SPU/SPT (publishers), SWR/SWT (writers), PWR (publisher for writer), OPU/OPT, GRT, TRL.
3. Real ACK parser: Parses CISAC CWR Acknowledgement (.ACK) records (HDR, AGR, ACK, EXC, MSG, TRL),
   extracts work-level status (RA = Registration Accepted, AS = Accepted with Specifics, NP = Not Processed,
   CO = Conflict, RE = Rejected), assigned society work code (e.g. SIAE code), and updates database state.
4. Admin Approval Gate: Real external transmission requires Giacomo's explicit approval
   with exact payload SHA-256 and recipient society.
"""
from datetime import datetime, timezone, date
import hashlib
import os
import re
import sqlite3
import uuid
from pathlib import Path
from decimal import Decimal, ROUND_HALF_UP

SOCIETY_CODES = {
    "SIAE": "044",
    "GEMA": "035",
    "SACEM": "058",
    "PRS": "052",
    "BMI": "010",
    "ASCAP": "011",
    "COLLECTING_DEMO": "999"
}


def compute_cwr_share(pct_decimal):
    """Convert float/Decimal percentage (0.00 - 100.00) to 5-char CWR numeric string (e.g. 50.00 -> 05000)."""
    if pct_decimal is None:
        return "00000"
    dec = Decimal(str(pct_decimal))
    cents = int((dec * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if cents < 0 or cents > 10000:
        raise ValueError(f"Share {pct_decimal}% exceeds valid CWR range (0-10000 cents).")
    return f"{cents:05d}"


def parse_cwr_share(share_5char):
    """Convert 5-char CWR string (05000) to Decimal percentage (50.00)."""
    cents = int(share_5char)
    return Decimal(cents) / Decimal("100")


def generate_cwr_filename(sender_code, recipient_code, sequence_num=1, year=None):
    """Standard CWR filename convention: CWyyssss_rrr.V22 (e.g. CW260001_044.V22)."""
    y = year or datetime.now().year
    yy = str(y)[-2:]
    seq_str = f"{sequence_num:04d}"
    recip = SOCIETY_CODES.get(recipient_code, recipient_code)[:3].zfill(3)
    return f"CW{yy}{seq_str}_{recip}.V22"


def build_cwr_v22_payload(conn, client_id, work_ids, sender_ipi, sender_name, recipient_society):
    """Generate fixed-width CWR 2.2 file content for specified works."""
    recipient_code = SOCIETY_CODES.get(recipient_society, recipient_society)[:3].zfill(3)
    now = datetime.now()
    creation_date = now.strftime("%Y%m%d")
    creation_time = now.strftime("%H%M%S")
    
    lines = []
    
    # 1. HDR (Header Record) - 80 chars
    sender_name_padded = f"{sender_name[:45]:<45s}"
    sender_code_padded = f"{SOCIETY_CODES.get('SIAE', '044'):<3s}"
    sender_ipi_padded = f"{sender_ipi:<11s}"
    hdr = f"HDR{sender_code_padded}{sender_ipi_padded}{sender_name_padded}02.20{creation_date}{creation_time}{creation_date}"
    lines.append(f"{hdr:<80s}")
    
    # 2. GRH (Group Header Record)
    grh = f"GRH010000102.200000000000"
    lines.append(f"{grh:<80s}")
    
    transaction_seq = 1
    record_seq = 1
    
    for wid in work_ids:
        work = conn.execute("SELECT * FROM works WHERE opera_id=? AND cliente_id=?", (wid, client_id)).fetchone()
        if not work:
            continue
        
        title = work["titolo"][:60]
        iswc = (work["iswc_test"] or "").replace(".", "").replace("-", "")[:11]
        
        # NWR (New Work Registration)
        # NWR + Work Title (60) + Language (2) + Submitter Work # (14) + ISWC (11) + ...
        nwr = f"NWR{transaction_seq:08d}{record_seq:08d}{title:<60s}IT{wid:<14s}{iswc:<11s}00000000Y"
        lines.append(f"{nwr:<80s}")
        record_seq += 1
        
        # SPU / SWR Interests
        # Query cwr_interests for this work
        interests = conn.execute("""
            SELECT ci.*, s.nome_fittizio, s.ipi_code
            FROM cwr_interests ci
            LEFT JOIN subjects s ON ci.soggetto_id = s.soggetto_id AND ci.cliente_id = s.cliente_id
            WHERE ci.opera_id=? AND ci.cliente_id=?
            ORDER BY ci.basis, ci.id
        """, (wid, client_id)).fetchall()
        
        # If no cwr_interests populated yet, fallback to legacy_work_share_import / work_shares
        if not interests:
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
                name = (sh["nome_fittizio"] or "")[:45]
                ipi = (sh["ipi_code"] or "")[:11]
                # SWR (Writer Record)
                swr = f"SWR{transaction_seq:08d}{record_seq:08d}{sh['soggetto_id']:<9s}{name:<45s} {role}000000000{ipi:<11s}{dem_str}{drm_str}{drm_str}N"
                lines.append(f"{swr:<80s}")
                record_seq += 1
                # SWT (Writer Territory of Collection)
                swt = f"SWT{transaction_seq:08d}{record_seq:08d}{sh['soggetto_id']:<9s}{dem_str}{drm_str}{drm_str}I2136N001"
                lines.append(f"{swt:<80s}")
                record_seq += 1
        else:
            for idx, inter in enumerate(interests, start=1):
                name = (inter["nome_fittizio"] or "")[:45]
                ipi = (inter["ipi_code"] or "")[:11]
                role = inter["role"][:2].ljust(2)
                pr_str = f"{inter['pr']:05d}" if inter["pr"] is not None else "00000"
                mr_str = f"{inter['mr']:05d}" if inter["mr"] is not None else "00000"
                sr_str = f"{inter['sr']:05d}" if inter["sr"] is not None else "00000"
                
                if inter["basis"] == "ownership":
                    # Writer ownership (SWR)
                    swr = f"SWR{transaction_seq:08d}{record_seq:08d}{inter['soggetto_id']:<9s}{name:<45s} {role}000000000{ipi:<11s}{pr_str}{mr_str}{sr_str}N"
                    lines.append(f"{swr:<80s}")
                    record_seq += 1
                elif inter["basis"] == "collection":
                    # Territory collection (SWT)
                    terr = (inter["territory"] or "2136")[:4].zfill(4)
                    swt = f"SWT{transaction_seq:08d}{record_seq:08d}{inter['soggetto_id']:<9s}{pr_str}{mr_str}{sr_str}I{terr}N001"
                    lines.append(f"{swt:<80s}")
                    record_seq += 1
        
        transaction_seq += 1

    # 3. GRT (Group Trailer)
    total_transactions = transaction_seq - 1
    total_records = len(lines) - 1 # excludes HDR
    grt = f"GRT01{total_transactions:08d}{total_records:08d}0000000000"
    lines.append(f"{grt:<80s}")
    
    # 4. TRL (Trailer Record)
    trl = f"TRL01{total_transactions:08d}{len(lines)+1:08d}"
    lines.append(f"{trl:<80s}")
    
    content = "\r\n".join(lines) + "\r\n"
    filename = generate_cwr_filename(sender_code="044", recipient_code=recipient_society)
    payload_bytes = content.encode("ascii", errors="replace")
    payload_sha256 = hashlib.sha256(payload_bytes).hexdigest()
    
    return {
        "filename": filename,
        "content": content,
        "payload_bytes": payload_bytes,
        "payload_sha256": payload_sha256,
        "total_transactions": total_transactions,
        "total_records": len(lines)
    }


def parse_cwr_ack(ack_text):
    """Parse real CISAC CWR Acknowledgement (.ACK) file.
    Extracts transaction statuses, error codes, and society assigned work codes.
    """
    results = {
        "header": {},
        "transactions": [],
        "summary": {"accepted": 0, "rejected": 0, "total": 0}
    }
    
    current_tx = None
    
    for line in ack_text.splitlines():
        line = line.strip()
        if not line:
            continue
        rec_type = line[:3]
        
        if rec_type == "HDR":
            results["header"] = {
                "society_code": line[3:6].strip(),
                "sender_ipi": line[6:17].strip(),
                "sender_name": line[17:62].strip(),
                "date": line[67:75].strip()
            }
        elif rec_type == "ACK":
            # Standard CISAC CWR 2.x ACK transaction record
            # Pos 1-3: ACK, Pos 4-11: TransSeq (8), Pos 12-25: SubmitterWorkID (14), Pos 26-27: Status (2), Pos 28-41: SocietyWorkCode (14), Pos 42-52: ISWC (11)
            raw = line.ljust(80)
            submitter_work_id = ""
            status_code = ""
            society_assigned_code = ""
            iswc = ""
            import re
            # 1. Match standard fixed-width or padded CISAC ACK line
            # Example: ACK00000001O-00001        RA12345678      T-000.000.001-0
            m = re.match(r"^ACK\d{8}([A-Za-z0-9_-]{1,14})\s+(RA|AS|NP|CO|RE)([A-Za-z0-9_-]{0,14})\s*([T0-9.-]{0,15})?", line)
            if m:
                submitter_work_id = m.group(1).strip()
                status_code = m.group(2).strip()
                society_assigned_code = (m.group(3) or "").strip()
                iswc = (m.group(4) or "").strip()
            elif len(line) >= 35 and line[3:11].isdigit() and line[11:19].isdigit():
                submitter_work_id = raw[19:33].strip()
                status_code = raw[33:35].strip()
                society_assigned_code = raw[35:49].strip()
                iswc = raw[49:60].strip()
            else:
                parts = line[3:].split()
                submitter_work_id = parts[0] if len(parts) > 0 else "UNKNOWN"
                raw_cand = parts[1] if len(parts) > 1 else ""
                if raw_cand in ("RA", "AS", "NP", "CO", "RE"):
                    status_code = raw_cand
                    society_assigned_code = parts[2] if len(parts) > 2 else ""
                    iswc = parts[3] if len(parts) > 3 else ""
                else:
                    # Fail-closed: unrecognised status is treated strictly as RE (Rejected)
                    status_code = "RE"
                    society_assigned_code = ""
                    iswc = ""
            status_desc = {
                "RA": "Registration Accepted",
                "AS": "Accepted with Specifics",
                "NP": "Not Processed",
                "CO": "Conflict Detected",
                "RE": "Rejected"
            }.get(status_code, f"Status {status_code}")
            
            tx = {
                "work_id": submitter_work_id,
                "status_code": status_code,
                "status_desc": status_desc,
                "society_code": society_assigned_code,
                "iswc": iswc,
                "errors": []
            }
            results["transactions"].append(tx)
            current_tx = tx
            
            if status_code in ("RA", "AS"):
                results["summary"]["accepted"] += 1
            else:
                results["summary"]["rejected"] += 1
            results["summary"]["total"] += 1
            
        elif rec_type in ("EXC", "MSG") and current_tx:
            # Error / Message record
            err_code = line[3:8].strip() if rec_type == "EXC" else ""
            err_msg = line[8:].strip() if rec_type == "EXC" else line[3:].strip()
            current_tx["errors"].append({"code": err_code, "message": err_msg})
            
    return results


def apply_ack_to_database(conn, ack_results, client_id, approver="Giacomo Zavattoni (Global Admin)"):
    """Update work records, society codes and publishing queue from verified ACK."""
    updated_works = []
    with conn:
        for tx in ack_results["transactions"]:
            wid = tx["work_id"]
            stat_code = tx["status_code"]
            soc_code = tx["society_code"]
            new_iswc = tx["iswc"]
            
            if stat_code in ("RA", "AS"):
                new_state = "Accettata (SIAE)" if "SIAE" in tx["status_desc"] else f"Accettata ({tx['status_desc']})"
                conn.execute("""
                    UPDATE works
                    SET stato_deposito = ?,
                        codice_collecting_test = CASE WHEN ? != '' THEN ? ELSE codice_collecting_test END,
                        iswc_test = CASE WHEN ? != '' THEN ? ELSE iswc_test END,
                        version = version + 1
                    WHERE opera_id = ? AND cliente_id = ?
                """, (new_state, soc_code, soc_code, new_iswc, new_iswc, wid, client_id))
                
                # Add to work_codes table
                if soc_code:
                    conn.execute("""
                        INSERT OR REPLACE INTO work_codes (opera_id, ente, codice, tipo)
                        VALUES (?, 'SIAE', ?, 'Codice Opera Collecting')
                    """, (wid, soc_code))
                updated_works.append({"work_id": wid, "status": "updated", "society_code": soc_code})
            else:
                conn.execute("""
                    UPDATE works
                    SET stato_deposito = 'Da correggere (ACK respinto)',
                        version = version + 1
                    WHERE opera_id = ? AND cliente_id = ?
                """, (wid, client_id))
                updated_works.append({"work_id": wid, "status": "rejected", "errors": tx["errors"]})
                
    return updated_works
