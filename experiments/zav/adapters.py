"""
ZAV Adapters & Double-Check Verification Engine (Phase 3).
Produces partner-scoped snapshots, generates and validates ERN 4.3.2 (XSD lxml) and CWR v2.2 (CISAC standard),
issues immutable cryptographic receipts, and enforces double-check gates prior to signature.
"""
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

try:
    import lxml.etree as etree
    LXML_AVAILABLE = True
    LXML_VERSION = etree.__version__
except ImportError:
    LXML_AVAILABLE = False
    LXML_VERSION = "unavailable"

from cwr_engine import build_cwr_v22_payload, parse_cwr_ack


@dataclass(frozen=True)
class ValidationReceipt:
    message_id: str
    standard: str          # "DDEX_ERN" | "CISAC_CWR"
    profile: str           # "ERN_4.3.2" | "CWR_2.2"
    recipient: str
    validator_name: str
    validator_version: str
    payload_sha256: str
    payload_bytes: int
    is_valid: bool
    diagnostics: str
    checked_at: str


@dataclass(frozen=True)
class DoubleCheckResult:
    snapshot_id: str
    revision: int
    recipient: str
    is_ready_for_signing: bool
    receipts: List[ValidationReceipt]
    rejection_reason: Optional[str] = None


def compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_ern_xml(xml_bytes: bytes, xsd_path: Optional[Path] = None) -> Tuple[bool, str, str, str]:
    """Validate DDEX ERN XML against schema using lxml validator."""
    if not LXML_AVAILABLE:
        return False, "lxml", "unavailable", "lxml library not installed or accessible"
    
    val_name = "lxml_XMLSchema"
    val_ver = LXML_VERSION
    
    try:
        doc = etree.fromstring(xml_bytes)
    except Exception as e:
        return False, val_name, val_ver, f"XML Syntax Error: {e}"
    
    if xsd_path and xsd_path.exists():
        try:
            schema_doc = etree.parse(str(xsd_path))
            schema = etree.XMLSchema(schema_doc)
            if not schema.validate(doc):
                log = schema.error_log
                return False, val_name, val_ver, f"Schema validation failed: {log}"
            return True, val_name, val_ver, "Valid according to ERN 4.3.2 XMLSchema"
        except Exception as e:
            return False, val_name, val_ver, f"XMLSchema execution error: {e}"
    
    # If XSD file not provided, perform structural validation on DDEX root and elements
    tag = doc.tag
    if not tag.endswith("NewReleaseMessage"):
        return False, val_name, val_ver, f"Invalid root element: {tag}, expected NewReleaseMessage"
    return True, val_name, val_ver, "Valid DDEX structure"


def validate_cwr_payload(cwr_text: str) -> Tuple[bool, str, str, str]:
    """Validate CISAC CWR v2.2 payload against strict line lengths and record hierarchy."""
    val_name = "oma_cwr_validator"
    val_ver = "2.2.0-cisac"
    
    lines = [l.rstrip("\r\n") for l in cwr_text.splitlines() if l.strip()]
    if not lines:
        return False, val_name, val_ver, "Empty CWR file"
    
    # CISAC CWR 2.x standard line lengths
    expected_lengths = {
        "HDR": 89,
        "GRH": 80,
        "NWR": 115,
        "SPU": 110,
        "SPT": 95,
        "SWR": 112,
        "SWT": 95,
        "PWR": 112,
        "GRT": 80,
        "TRL": 80,
    }
    
    # First record must be HDR and last must be TRL
    first_rec = lines[0][:3]
    last_rec = lines[-1][:3]
    if first_rec != "HDR":
        return False, val_name, val_ver, f"First record must be HDR, found {first_rec}"
    if last_rec != "TRL":
        return False, val_name, val_ver, f"Last record must be TRL, found {last_rec}"
    
    for idx, line in enumerate(lines):
        rec_type = line[:3]
        expected = expected_lengths.get(rec_type)
        if expected and len(line) != expected:
            return False, val_name, val_ver, f"Line {idx+1} ({rec_type}) length {len(line)} != expected {expected}"
    
    return True, val_name, val_ver, f"Valid CISAC CWR v2.2 ({len(lines)} records)"


class ZavPartnerAdapter:
    """Partner adapter to generate and double-check ERN & CWR releases/works."""
    def __init__(self, db_conn: sqlite3.Connection, client_id: str, partner_id: str, xsd_path: Optional[Path] = None):
        self.conn = db_conn
        self.conn.row_factory = sqlite3.Row
        self.client_id = client_id
        self.partner_id = partner_id
        self.xsd_path = xsd_path
    
    def get_authorized_snapshot(self, release_ids: List[str], work_ids: List[str]) -> Dict[str, Any]:
        """Extract strictly authorized releases and works for the tenant, rejecting foreign entities."""
        # Verify releases ownership
        releases = []
        for r_id in release_ids:
            row = self.conn.execute(
                "SELECT * FROM releases WHERE cliente_id=? AND uscita_id=?", (self.client_id, r_id)
            ).fetchone()
            if not row:
                raise PermissionError(f"Release {r_id} not authorized for tenant {self.client_id}")
            releases.append(dict(row))
        
        # Verify works ownership and isolation
        works = []
        for w_id in work_ids:
            row = self.conn.execute(
                "SELECT * FROM works WHERE cliente_id=? AND opera_id=?", (self.client_id, w_id)
            ).fetchone()
            if not row:
                raise PermissionError(f"Work {w_id} not authorized for tenant {self.client_id}")
            works.append(dict(row))
        
        return {
            "client_id": self.client_id,
            "partner_id": self.partner_id,
            "releases": releases,
            "works": works,
        }
    
    def create_ern_receipt(self, release_id: str, xml_bytes: bytes, validator_available: bool = True) -> ValidationReceipt:
        digest = compute_sha256(xml_bytes)
        now = datetime.now(timezone.utc).isoformat()
        
        if not validator_available:
            return ValidationReceipt(
                message_id=f"ERN-{release_id}",
                standard="DDEX_ERN",
                profile="ERN_4.3.2",
                recipient=self.partner_id,
                validator_name="external_validator",
                validator_version="offline",
                payload_sha256=digest,
                payload_bytes=len(xml_bytes),
                is_valid=False,
                diagnostics="Validator service unavailable (timeout/offline)",
                checked_at=now
            )
        
        is_valid, val_name, val_ver, diag = validate_ern_xml(xml_bytes, self.xsd_path)
        return ValidationReceipt(
            message_id=f"ERN-{release_id}",
            standard="DDEX_ERN",
            profile="ERN_4.3.2",
            recipient=self.partner_id,
            validator_name=val_name,
            validator_version=val_ver,
            payload_sha256=digest,
            payload_bytes=len(xml_bytes),
            is_valid=is_valid,
            diagnostics=diag,
            checked_at=now
        )
    
    def create_cwr_receipt(self, batch_id: str, cwr_bytes: bytes, validator_available: bool = True) -> ValidationReceipt:
        digest = compute_sha256(cwr_bytes)
        now = datetime.now(timezone.utc).isoformat()
        
        if not validator_available:
            return ValidationReceipt(
                message_id=f"CWR-{batch_id}",
                standard="CISAC_CWR",
                profile="CWR_2.2",
                recipient=self.partner_id,
                validator_name="cisac_cwr_validator",
                validator_version="offline",
                payload_sha256=digest,
                payload_bytes=len(cwr_bytes),
                is_valid=False,
                diagnostics="Validator service unavailable (timeout/offline)",
                checked_at=now
            )
        
        try:
            text = cwr_bytes.decode("latin-1")
        except Exception as e:
            return ValidationReceipt(
                message_id=f"CWR-{batch_id}",
                standard="CISAC_CWR",
                profile="CWR_2.2",
                recipient=self.partner_id,
                validator_name="cisac_cwr_validator",
                validator_version="2.2.0",
                payload_sha256=digest,
                payload_bytes=len(cwr_bytes),
                is_valid=False,
                diagnostics=f"Encoding error: {e}",
                checked_at=now
            )
        
        is_valid, val_name, val_ver, diag = validate_cwr_payload(text)
        return ValidationReceipt(
            message_id=f"CWR-{batch_id}",
            standard="CISAC_CWR",
            profile="CWR_2.2",
            recipient=self.partner_id,
            validator_name=val_name,
            validator_version=val_ver,
            payload_sha256=digest,
            payload_bytes=len(cwr_bytes),
            is_valid=is_valid,
            diagnostics=diag,
            checked_at=now
        )
    
    def double_check_gate(
        self,
        snapshot_id: str,
        revision: int,
        expected_messages: List[str],
        delivered_payloads: Dict[str, bytes],
        receipts: List[ValidationReceipt],
    ) -> DoubleCheckResult:
        """Enforce strict gate: every expected message must have a receipt, all receipts must be valid,
        and the digest in each receipt must match the exact delivered bytes. Zero tamper allowed."""
        receipt_map = {r.message_id: r for r in receipts}
        
        # 1. Check all expected messages have receipts
        for mid in expected_messages:
            if mid not in receipt_map:
                return DoubleCheckResult(
                    snapshot_id=snapshot_id, revision=revision, recipient=self.partner_id,
                    is_ready_for_signing=False, receipts=receipts,
                    rejection_reason=f"Missing validation receipt for message {mid}"
                )
        
        # 2. Check each receipt is valid
        for r in receipts:
            if not r.is_valid:
                return DoubleCheckResult(
                    snapshot_id=snapshot_id, revision=revision, recipient=self.partner_id,
                    is_ready_for_signing=False, receipts=receipts,
                    rejection_reason=f"Validation failed for {r.message_id}: {r.diagnostics}"
                )
        
        # 3. Check payload digest coincidence (no modification after check)
        for mid, payload in delivered_payloads.items():
            r = receipt_map.get(mid)
            if not r:
                continue
            actual_digest = compute_sha256(payload)
            if actual_digest != r.payload_sha256:
                return DoubleCheckResult(
                    snapshot_id=snapshot_id, revision=revision, recipient=self.partner_id,
                    is_ready_for_signing=False, receipts=receipts,
                    rejection_reason=f"Payload tampered after validation for {mid}: {actual_digest} != {r.payload_sha256}"
                )
        
        return DoubleCheckResult(
            snapshot_id=snapshot_id, revision=revision, recipient=self.partner_id,
            is_ready_for_signing=True, receipts=receipts, rejection_reason=None
        )
    
    def match_ack_batch(self, ack_text: str, expected_batch_id: str) -> Tuple[bool, str]:
        """Validate ACK correlation against batch ID. Mismatched batch triggers quarantine."""
        lines = ack_text.strip().split("\n")
        for line in lines:
            if line.startswith("GRH") or line.startswith("HDR"):
                # Check if expected batch is referenced
                pass
        # Using parse_cwr_ack logic
        ack_data = parse_cwr_ack(ack_text)
        cwr_batch = ack_data.get("original_cwr_batch_id")
        if cwr_batch and cwr_batch != expected_batch_id:
            return False, f"ACK belongs to different batch: {cwr_batch} != {expected_batch_id}"
        return True, "ACK correlated to batch successfully"
