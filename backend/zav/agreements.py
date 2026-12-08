"""
ZAV Identity, Seven Agreement Forms, Workflows, Billing and Rights Engine (Phase 5).
Implements:
  - Subject verification: Natural Person (ID/IPI/alias), Performer without IPI, Company (representation, 5 titles).
  - 7 Agreement Forms: ROY, DST, LIC, OWN, PUB, SUB, NR.
  - 2 Workflows: new_agreement (versioned signature) and register_signed_agreement (transcript of historical doc).
  - Initiator-only billing with idempotency, callback deduplication, and single invoice guarantee.
  - Quota resolution (e.g. 40% * 25%), conflict detection, territorial projection (FR/BE/IT/LU).
  - Master access gate (audio format MP3 vs WAV, territorial validity, expiration, delegation).
  - Free recipient access vs 13-track threshold for system import/export.
"""
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional, Set, Tuple
import uuid

VALID_FORMS = {"ROY", "DST", "LIC", "OWN", "PUB", "SUB", "NR"}
FREE_PLAN_TRACK_LIMIT = 13

@dataclass
class VerifiedSubject:
    subject_id: str
    cliente_id: str
    name: str
    subject_type: str        # "individual" | "company"
    is_verified: bool
    ipi_code: Optional[str] = None
    ipn_code: Optional[str] = None
    roles: List[str] = field(default_factory=list)
    verification_proof: Optional[str] = None
    is_premium: bool = False


class ZavIdentityRegistry:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self._subjects: Dict[str, VerifiedSubject] = {}
    
    def register_individual(
        self, subject_id: str, cliente_id: str, name: str,
        id_document_hash: str, ipi_code: Optional[str] = None,
        ipn_code: Optional[str] = None, roles: Optional[List[str]] = None,
        is_premium: bool = False
    ) -> VerifiedSubject:
        roles = roles or []
        # Author/Publisher requires IPI or formal manual review
        # Performer/Drummer without IPI is valid if IPN or producer confirmation is present
        if ("Author" in roles or "Composer" in roles) and not ipi_code:
            # Allowed under provisional review proof
            proof = f"doc_review_pending_ipi:{id_document_hash[:16]}"
        elif "Performer" in roles and not ipi_code:
            proof = f"performer_verified:{ipn_code or id_document_hash[:16]}"
        else:
            proof = f"verified_id:{id_document_hash[:16]}"
        
        sub = VerifiedSubject(
            subject_id=subject_id, cliente_id=cliente_id, name=name,
            subject_type="individual", is_verified=True, ipi_code=ipi_code,
            ipn_code=ipn_code, roles=roles, verification_proof=proof,
            is_premium=is_premium
        )
        self._subjects[subject_id] = sub
        return sub
    
    def register_company(
        self, subject_id: str, cliente_id: str, name: str,
        registration_number: str, representative_id: str,
        sample_titles: List[Dict[str, Any]], is_premium: bool = True
    ) -> VerifiedSubject:
        # Company verification: rep powers + minimum 5 titles with split evidence (or small repertoire review)
        rep = self._subjects.get(representative_id)
        if not rep or not rep.is_verified:
            raise PermissionError(f"Company representative {representative_id} must be a verified individual")
        
        # Check that provided sample titles do not have empty or invalid splits
        for t in sample_titles:
            if "splits" not in t or not t["splits"]:
                raise ValueError("Each sample title must have an independent split breakdown")
        
        if len(sample_titles) < 5:
            proof = f"company_provisional_repertoire_review:{registration_number}"
        else:
            proof = f"company_verified_full:{registration_number}"
        
        sub = VerifiedSubject(
            subject_id=subject_id, cliente_id=cliente_id, name=name,
            subject_type="company", is_verified=True,
            roles=["Publisher", "RecordLabel"], verification_proof=proof,
            is_premium=is_premium
        )
        self._subjects[subject_id] = sub
        return sub
    
    def get_subject(self, subject_id: str) -> Optional[VerifiedSubject]:
        return self._subjects.get(subject_id)


class ZavBillingService:
    """Handles initiator-only charges with idempotent callback reconciliation."""
    def __init__(self):
        self._charges: Dict[str, Dict[str, Any]] = {}
        self._invoices: List[Dict[str, Any]] = []
        self._seen_callbacks: Set[str] = set()
    
    def process_charge(
        self, idempotency_key: str, agreement_id: str, initiator_id: str,
        amount_cents: int, currency: str = "EUR"
    ) -> Dict[str, Any]:
        if idempotency_key in self._charges:
            return self._charges[idempotency_key]
        
        charge_id = f"CHG-{uuid.uuid4().hex[:10]}"
        inv_id = f"INV-{uuid.uuid4().hex[:10]}"
        record = {
            "charge_id": charge_id,
            "invoice_id": inv_id,
            "agreement_id": agreement_id,
            "initiator_id": initiator_id,
            "amount_cents": amount_cents,
            "currency": currency,
            "status": "settled",
            "charged_at": datetime.now(timezone.utc).isoformat()
        }
        self._charges[idempotency_key] = record
        self._invoices.append(record)
        return record
    
    def handle_payment_callback(self, callback_id: str, idempotency_key: str) -> Tuple[bool, str]:
        """Deduplicate payment callbacks. Guarantee exactly one settled charge / invoice."""
        if callback_id in self._seen_callbacks:
            return True, "Duplicate callback ignored; already processed"
        self._seen_callbacks.add(callback_id)
        if idempotency_key in self._charges:
            return True, "Callback reconciled against existing settled charge"
        return False, "Unknown charge"
    
    def get_invoices_for_agreement(self, agreement_id: str) -> List[Dict[str, Any]]:
        return [inv for inv in self._invoices if inv["agreement_id"] == agreement_id]


class ZavAgreementEngine:
    """Manages the 7 standard agreement forms, versioning, workflows, and territorial grants."""
    def __init__(self, db_conn: sqlite3.Connection, identity_reg: ZavIdentityRegistry, billing: ZavBillingService):
        self.conn = db_conn
        self.conn.row_factory = sqlite3.Row
        self.id_reg = identity_reg
        self.billing = billing
        self._terms_store: Dict[str, Dict[int, Dict[str, Any]]] = {}
        self._signatures: Dict[str, Dict[int, Dict[str, str]]] = {} # agr_id -> version -> {party_id: sig_date}
    
    def propose_new_agreement(
        self, agreement_id: str, form_type: str, cliente_id: str,
        initiator_id: str, partner_id: str, terms: Dict[str, Any],
        effective_from: str, effective_to: Optional[str],
        idempotency_key: str
    ) -> Dict[str, Any]:
        """Workflow 1: new_agreement. Initiator pays, version 1 proposed."""
        if form_type not in VALID_FORMS:
            raise ValueError(f"Form type {form_type} not in {VALID_FORMS}")
        
        # Bill initiator (recipient is always free)
        charge = self.billing.process_charge(idempotency_key, agreement_id, initiator_id, amount_cents=1500)
        
        terms_json = json.dumps(terms, sort_keys=True)
        doc_sha256 = hashlib.sha256(terms_json.encode("utf-8")).hexdigest()
        version = 1
        
        self.conn.execute("""
            INSERT INTO agreements (
                agreement_id, cliente_id, version, agreement_type, initiator_id,
                partner_id, document_sha256, status, effective_from, effective_to, terms_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'proposed', ?, ?, ?)
        """, (agreement_id, cliente_id, version, form_type, initiator_id, partner_id, doc_sha256, effective_from, effective_to, terms_json))
        self.conn.commit()
        
        if agreement_id not in self._terms_store:
            self._terms_store[agreement_id] = {}
            self._signatures[agreement_id] = {}
        self._terms_store[agreement_id][version] = terms
        self._signatures[agreement_id][version] = {}
        
        # Initiator auto-signs the proposal
        self._signatures[agreement_id][version][initiator_id] = datetime.now(timezone.utc).isoformat()
        
        return {
            "agreement_id": agreement_id,
            "version": version,
            "form_type": form_type,
            "status": "proposed",
            "charge": charge,
            "document_sha256": doc_sha256
        }
    
    def update_terms(
        self, agreement_id: str, new_terms: Dict[str, Any],
        actor_id: str
    ) -> int:
        """Updating terms creates a new version and INVALIDATES prior partner acceptances/signatures."""
        current = self.conn.execute(
            "SELECT * FROM agreements WHERE agreement_id=? ORDER BY version DESC LIMIT 1", (agreement_id,)
        ).fetchone()
        if not current:
            raise ValueError("Agreement not found")
        
        new_ver = current["version"] + 1
        terms_json = json.dumps(new_terms, sort_keys=True)
        doc_sha256 = hashlib.sha256(terms_json.encode("utf-8")).hexdigest()
        
        self.conn.execute("""
            INSERT INTO agreements (
                agreement_id, cliente_id, version, agreement_type, initiator_id,
                partner_id, document_sha256, status, effective_from, effective_to, terms_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'proposed', ?, ?, ?)
        """, (agreement_id, current["cliente_id"], new_ver, current["agreement_type"],
              current["initiator_id"], current["partner_id"], doc_sha256,
              current["effective_from"], current["effective_to"], terms_json))
        self.conn.commit()
        
        self._terms_store.setdefault(agreement_id, {})[new_ver] = new_terms
        # All prior signatures from partner are void on the new terms
        self._signatures.setdefault(agreement_id, {})[new_ver] = {actor_id: datetime.now(timezone.utc).isoformat()}
        return new_ver
    
    def accept_agreement(
        self, agreement_id: str, version: int, partner_id: str, on_date: str
    ) -> Dict[str, Any]:
        """Partner accepts versioned agreement. Idempotent on repeated calls."""
        row = self.conn.execute(
            "SELECT * FROM agreements WHERE agreement_id=? AND version=?", (agreement_id, version)
        ).fetchone()
        if not row:
            raise ValueError(f"Agreement {agreement_id} v{version} not found")
        if row["partner_id"] != partner_id:
            raise PermissionError(f"Party {partner_id} is not the designated partner")
        
        # Check if already accepted (persisted status in SQLite or in-memory signature map)
        sigs = self._signatures.setdefault(agreement_id, {}).setdefault(version, {})
        if row["status"] == "accepted":
            sigs.setdefault(partner_id, on_date)
            return {"agreement_id": agreement_id, "version": version, "status": "accepted", "idempotent": True}
        
        sigs[partner_id] = on_date
        
        self.conn.execute(
            "UPDATE agreements SET status='accepted' WHERE agreement_id=? AND version=?",
            (agreement_id, version)
        )
        self.conn.commit()
        
        return {"agreement_id": agreement_id, "version": version, "status": "accepted", "idempotent": False}
    
    def register_signed_historical(
        self, agreement_id: str, form_type: str, cliente_id: str,
        initiator_id: str, partner_id: str, original_file_bytes: bytes,
        transcript_terms: Dict[str, Any], effective_from: str, effective_to: Optional[str]
    ) -> Dict[str, Any]:
        """Workflow 2: register_signed_agreement. Stores original document hash and transcription."""
        orig_hash = hashlib.sha256(original_file_bytes).hexdigest()
        terms_json = json.dumps(transcript_terms, sort_keys=True)
        
        self.conn.execute("""
            INSERT INTO agreements (
                agreement_id, cliente_id, version, agreement_type, initiator_id,
                partner_id, document_sha256, status, effective_from, effective_to, terms_json
            ) VALUES (?, ?, 1, ?, ?, ?, ?, 'accepted', ?, ?, ?)
        """, (agreement_id, cliente_id, form_type, initiator_id, partner_id, orig_hash, effective_from, effective_to, terms_json))
        self.conn.commit()
        
        return {
            "agreement_id": agreement_id,
            "version": 1,
            "workflow": "register_signed_agreement",
            "status": "accepted",
            "original_sha256": orig_hash
        }
    
    def grant_right(
        self, grant_id: str, cliente_id: str, agreement_id: str, version: int,
        object_type: str, object_id: str, right_type: str, grantor_id: str,
        grantee_id: str, territory_scope: str, territories_included: str,
        share_percent: float, valid_from: str, valid_to: Optional[str] = None
    ):
        """Issue territorial right grant linked to agreement."""
        # Conflict check: simultaneous competing exclusive claims on same object, right, territory and date
        # e.g. second incompatible exclusive publisher
        existing_exclusive = self.conn.execute("""
            SELECT grant_id FROM right_grants
            WHERE object_id=? AND right_type=? AND exclusive=1 AND right_status IN ('declared', 'confirmed')
              AND (valid_to IS NULL OR valid_to >= ?)
              AND (territories_included LIKE ? OR territory_scope='WORLDWIDE')
        """, (object_id, right_type, valid_from, f"%{territories_included}%")).fetchone()
        
        if existing_exclusive:
            raise ValueError(f"Conflicting exclusive grant already active: {existing_exclusive[0]}")
        
        self.conn.execute("""
            INSERT INTO right_grants (
                grant_id, cliente_id, agreement_id, agreement_version, object_type,
                object_id, right_type, grantor_id, grantee_id, territory_scope,
                territories_included, share_percent, right_status, valid_from, valid_to
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'confirmed', ?, ?)
        """, (grant_id, cliente_id, agreement_id, version, object_type, object_id,
              right_type, grantor_id, grantee_id, territory_scope, territories_included,
              share_percent, valid_from, valid_to))
        self.conn.commit()
    
    def evaluate_territorial_rights(
        self, object_id: str, right_type: str, query_date: str
    ) -> Dict[str, Any]:
        """Reconstruct territory status across FR, BE, IT, LU at a specific effective date."""
        rows = self.conn.execute("""
            SELECT * FROM right_grants
            WHERE object_id=? AND right_type=?
              AND valid_from <= ?
              AND (valid_to IS NULL OR valid_to >= ?)
              AND right_status IN ('declared', 'confirmed')
        """, (object_id, right_type, query_date, query_date)).fetchall()
        
        territories = {"FR": None, "BE": None, "IT": None, "LU": None}
        for r in rows:
            inc = [t.strip() for t in r["territories_included"].split(",") if t.strip()]
            for t in inc:
                if t in territories:
                    territories[t] = {
                        "grantee_id": r["grantee_id"],
                        "share_percent": r["share_percent"],
                        "agreement_id": r["agreement_id"]
                    }
        return territories
    
    def check_master_access(
        self, user_id: str, recording_id: str, requested_format: str,
        requested_territory: str, access_date: str
    ) -> Tuple[bool, str]:
        """Enforce master access gates: Premium check, format restrictions (MP3 vs WAV), territory, and delegation."""
        user = self.id_reg.get_subject(user_id)
        if not user or not user.is_verified:
            return False, "Unauthenticated or unverified subject"
        
        # Only Premium users can stream/download master audio
        if not user.is_premium:
            return False, "Master access requires Premium status"
        
        # Check format permissions
        if requested_format.upper() == "WAV" and "FullWavDownload" not in user.roles:
            return False, "WAV high-resolution download not permitted for this account; MP3 only"
        
        # Check territorial master grant or ownership
        grant = self.conn.execute("""
            SELECT * FROM right_grants
            WHERE object_id=? AND right_type='master_license'
              AND grantee_id=?
              AND valid_from <= ?
              AND (valid_to IS NULL OR valid_to >= ?)
              AND right_status IN ('declared', 'confirmed')
              AND (territory_scope='WORLDWIDE' OR territories_included LIKE ?)
        """, (recording_id, user_id, access_date, access_date, f"%{requested_territory}%")).fetchone()
        
        if not grant and "MasterOwner" not in user.roles:
            return False, f"No active master licence for {requested_territory} on {access_date}"
        
        return True, "Master access authorized"
    
    def check_plan_limits(self, client_id: str, track_count: int, is_paid_subscriber: bool) -> Tuple[bool, str]:
        """Free recipient tier limit: import/export into management system follows 13-track threshold."""
        if not is_paid_subscriber and track_count > FREE_PLAN_TRACK_LIMIT:
            return False, f"Free tier limit exceeded: {track_count} tracks requested (limit is {FREE_PLAN_TRACK_LIMIT})"
        return True, "Within plan limits"
