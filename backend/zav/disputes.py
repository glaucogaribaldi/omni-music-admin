"""
ZAV Neutral Dispute Rooms, Negotiation Lifecycle and Settlement Engine (Phase 6).
Implements durable SQLite persistence + in-memory index for:
  - Premium reachability consent enforcement and free counterparty onboarding.
  - Targeted perimeter isolation (suspends only disputed points without freezing catalog).
  - Neutral dispute rooms, chat audit log (no transfer of rights via chat), versioned settlement proposals.
  - Counterproposals invalidating prior approvals, rejection tracking, missing co-claimant block.
  - Future vs retroactive settlement effects (generating adjustment instructions for ledger BT07).
  - No unilateral decision by platform or AI agents.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import sqlite3
from typing import Any, Dict, List, Optional, Set
import uuid


@dataclass
class DisputeCase:
    case_id: str
    client_id: str
    initiator_id: str
    object_type: str        # "work" | "recording"
    object_id: str
    right_type: str
    territories: List[str]
    period_from: str
    period_to: Optional[str]
    disputed_share: float
    participants: List[str]
    status: str = "open"
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    current_proposal_version: int = 1
    suspension_active: bool = True


@dataclass
class DisputeProposal:
    case_id: str
    version: int
    proposer_id: str
    shares_breakdown: Dict[str, float]
    effective_mode: str     # "future" | "retroactive"
    effective_date: str
    proposal_sha256: str
    approvals: Set[str] = field(default_factory=set)
    status: str = "pending" # "pending" | "accepted" | "superseded" | "rejected"


class ZavDisputeManager:
    """Neutral room orchestrator ensuring multi-party consent and verifiable dispute resolution."""
    def __init__(self, db_conn: sqlite3.Connection):
        self.conn = db_conn
        self.conn.row_factory = sqlite3.Row
        self._cases: Dict[str, DisputeCase] = {}
        self._proposals: Dict[str, Dict[int, DisputeProposal]] = {}
        self._messages: Dict[str, List[Dict[str, Any]]] = {}
        self._premium_consents: Dict[str, str] = {}
        self._action_logs: List[Dict[str, Any]] = []
        self._adjustment_instructions: List[Dict[str, Any]] = []
        self._ensure_tables()
        self._reload_from_db()

    def _ensure_tables(self):
        with self.conn:
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS zav_reachability_consents (
                    user_id TEXT PRIMARY KEY NOT NULL,
                    consent_version TEXT NOT NULL,
                    consented_at TEXT NOT NULL DEFAULT (datetime('now'))
                );
            """)
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS zav_dispute_cases (
                    case_id TEXT PRIMARY KEY NOT NULL,
                    cliente_id TEXT NOT NULL,
                    initiator_id TEXT NOT NULL,
                    object_type TEXT NOT NULL CHECK(object_type IN ('work', 'recording')),
                    object_id TEXT NOT NULL,
                    right_type TEXT NOT NULL,
                    territories_json TEXT NOT NULL,
                    period_from TEXT NOT NULL,
                    period_to TEXT,
                    disputed_share REAL NOT NULL CHECK(disputed_share > 0 AND disputed_share <= 100.0),
                    participants_json TEXT NOT NULL,
                    evidence_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open', 'in_negotiation', 'settled', 'rejected', 'closed')),
                    current_proposal_version INTEGER NOT NULL DEFAULT 0,
                    suspension_active INTEGER NOT NULL DEFAULT 1 CHECK(suspension_active IN (0, 1)),
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                );
            """)
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS zav_dispute_proposals (
                    case_id TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version >= 1),
                    proposer_id TEXT NOT NULL,
                    shares_breakdown_json TEXT NOT NULL,
                    effective_mode TEXT NOT NULL CHECK(effective_mode IN ('future', 'retroactive')),
                    effective_date TEXT NOT NULL,
                    proposal_sha256 TEXT NOT NULL,
                    approvals_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'accepted', 'superseded', 'rejected')),
                    rejection_reason TEXT,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    PRIMARY KEY(case_id, version)
                );
            """)
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS zav_dispute_messages (
                    message_id TEXT PRIMARY KEY NOT NULL,
                    case_id TEXT NOT NULL,
                    sender_id TEXT NOT NULL,
                    message_text TEXT NOT NULL,
                    attachment_sha256 TEXT,
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                );
            """)
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS zav_consent_proofs (
                    party_id TEXT NOT NULL,
                    cliente_id TEXT,
                    consent_version TEXT NOT NULL,
                    actor_user_id TEXT,
                    consent_proof_sha256 TEXT NOT NULL CHECK(length(consent_proof_sha256)=64),
                    consented_at TEXT NOT NULL DEFAULT (datetime('now')),
                    PRIMARY KEY(party_id, consent_version)
                );
            """)
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS zav_dispute_approval_proofs (
                    case_id TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version >= 1),
                    party_id TEXT NOT NULL,
                    actor_user_id TEXT,
                    proposal_sha256 TEXT NOT NULL CHECK(length(proposal_sha256)=64),
                    approval_proof_sha256 TEXT NOT NULL CHECK(length(approval_proof_sha256)=64),
                    approved_at TEXT NOT NULL DEFAULT (datetime('now')),
                    PRIMARY KEY(case_id, version, party_id)
                );
            """)

    def _reload_from_db(self):
        for r in self.conn.execute("SELECT user_id, consent_version FROM zav_reachability_consents").fetchall():
            self._premium_consents[r["user_id"]] = r["consent_version"]
        for r in self.conn.execute("SELECT * FROM zav_dispute_cases ORDER BY created_at").fetchall():
            cid = r["case_id"]
            self._cases[cid] = DisputeCase(
                case_id=cid,
                client_id=r["cliente_id"],
                initiator_id=r["initiator_id"],
                object_type=r["object_type"],
                object_id=r["object_id"],
                right_type=r["right_type"],
                territories=json.loads(r["territories_json"]),
                period_from=r["period_from"],
                period_to=r["period_to"],
                disputed_share=float(r["disputed_share"]),
                participants=json.loads(r["participants_json"]),
                status=r["status"],
                created_at=r["created_at"],
                current_proposal_version=int(r["current_proposal_version"] or 1),
                suspension_active=bool(r["suspension_active"]),
            )
            self._proposals[cid] = {}
            self._messages[cid] = []
        for r in self.conn.execute("SELECT * FROM zav_dispute_proposals ORDER BY case_id, version").fetchall():
            cid = r["case_id"]
            if cid not in self._proposals:
                self._proposals[cid] = {}
            self._proposals[cid][int(r["version"])] = DisputeProposal(
                case_id=cid,
                version=int(r["version"]),
                proposer_id=r["proposer_id"],
                shares_breakdown=json.loads(r["shares_breakdown_json"]),
                effective_mode=r["effective_mode"],
                effective_date=r["effective_date"],
                proposal_sha256=r["proposal_sha256"],
                approvals=set(json.loads(r["approvals_json"])),
                status=r["status"],
            )
        for r in self.conn.execute("SELECT * FROM zav_dispute_messages ORDER BY created_at").fetchall():
            cid = r["case_id"]
            if cid not in self._messages:
                self._messages[cid] = []
            self._messages[cid].append({
                "message_id": r["message_id"],
                "case_id": cid,
                "sender_id": r["sender_id"],
                "text": r["message_text"],
                "attachment_sha256": r["attachment_sha256"],
                "timestamp": r["created_at"],
            })

    def register_premium_reachability_consent(
        self, user_id: str, consent_version: str = "v2026.1",
        cliente_id: Optional[str] = None, actor_user_id: Optional[str] = None
    ) -> bool:
        """Premium subscribers must explicitly consent to reachability for relevant disputes.
        Persists a durable cryptographic consent proof surviving restarts."""
        self._premium_consents[user_id] = consent_version
        now_iso = datetime.now(timezone.utc).isoformat()
        proof = hashlib.sha256(
            f"OMA-CONSENT-V1:{cliente_id or ''}:{user_id}:{consent_version}:{actor_user_id or user_id}".encode("utf-8")
        ).hexdigest()
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO zav_reachability_consents (user_id, consent_version, consented_at) VALUES (?, ?, ?)",
                (user_id, consent_version, now_iso),
            )
            self.conn.execute(
                """INSERT OR REPLACE INTO zav_consent_proofs (
                    party_id, cliente_id, consent_version, actor_user_id, consent_proof_sha256, consented_at
                ) VALUES (?, ?, ?, ?, ?, ?)""",
                (user_id, cliente_id, consent_version, actor_user_id or user_id, proof, now_iso),
            )
        return True

    def open_dispute(
        self,
        case_id: str,
        client_id: str,
        initiator_id: str,
        is_initiator_premium: bool,
        object_type: str,
        object_id: str,
        right_type: str,
        territories: List[str],
        period_from: str,
        period_to: Optional[str],
        disputed_share: float,
        all_interested_parties: List[str],
        evidence_doc_bytes: bytes
    ) -> DisputeCase:
        """Opens a dispute room. Suspends ONLY the contested share; does NOT freeze the catalog."""
        if not is_initiator_premium:
            raise PermissionError("Dispute room initiation requires Premium tier account")
        if initiator_id not in self._premium_consents:
            raise PermissionError("Initiator must accept the Premium reachability rule prior to opening disputes")

        if disputed_share <= 0 or disputed_share > 100.0:
            raise ValueError(f"Invalid disputed share: {disputed_share}%")

        doc_sha = hashlib.sha256(evidence_doc_bytes).hexdigest()

        case = DisputeCase(
            case_id=case_id,
            client_id=client_id,
            initiator_id=initiator_id,
            object_type=object_type,
            object_id=object_id,
            right_type=right_type,
            territories=territories,
            period_from=period_from,
            period_to=period_to,
            disputed_share=disputed_share,
            participants=list(all_interested_parties),
            status="open",
            suspension_active=True
        )
        self._cases[case_id] = case
        self._proposals[case_id] = {}
        self._messages[case_id] = []

        with self.conn:
            self.conn.execute("""
                INSERT INTO zav_dispute_cases (
                    case_id, cliente_id, initiator_id, object_type, object_id, right_type,
                    territories_json, period_from, period_to, disputed_share, participants_json,
                    evidence_sha256, status, current_proposal_version, suspension_active, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', 0, 1, ?)
            """, (
                case_id, client_id, initiator_id, object_type, object_id, right_type,
                json.dumps(list(territories)), period_from, period_to, float(disputed_share),
                json.dumps(list(all_interested_parties)), doc_sha, case.created_at
            ))

        self._action_logs.append({
            "action": "open_dispute",
            "case_id": case_id,
            "disputed_points": disputed_share,
            "evidence_sha256": doc_sha,
            "catalog_unfrozen_share": 100.0 - disputed_share
        })
        return case

    def post_message(
        self, case_id: str, sender_id: str, message_text: str,
        attachment_bytes: Optional[bytes] = None
    ) -> Dict[str, Any]:
        """Chat in room. Informative only: chat cannot legally transfer rights or split."""
        case = self._cases.get(case_id)
        if not case:
            raise ValueError(f"Case {case_id} not found")
        if sender_id not in case.participants:
            raise PermissionError(f"Sender {sender_id} is not an authorized participant in case {case_id}")

        att_sha = hashlib.sha256(attachment_bytes).hexdigest() if attachment_bytes else None
        ts = datetime.now(timezone.utc).isoformat()
        msg = {
            "message_id": f"MSG-{uuid.uuid4().hex[:8]}",
            "case_id": case_id,
            "sender_id": sender_id,
            "text": message_text,
            "attachment_sha256": att_sha,
            "timestamp": ts
        }
        self._messages[case_id].append(msg)
        with self.conn:
            self.conn.execute("""
                INSERT INTO zav_dispute_messages (message_id, case_id, sender_id, message_text, attachment_sha256, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (msg["message_id"], case_id, sender_id, message_text, att_sha, ts))
        return msg

    def submit_proposal(
        self,
        case_id: str,
        proposer_id: str,
        shares_breakdown: Dict[str, float],
        effective_mode: str,
        effective_date: str
    ) -> DisputeProposal:
        """Proposes revised split breakdown. Submitting a new proposal increments version and INVALIDATES prior approvals."""
        case = self._cases.get(case_id)
        if not case:
            raise ValueError(f"Case {case_id} not found")
        if proposer_id not in case.participants:
            raise PermissionError(f"Proposer {proposer_id} not in case participants")

        total = sum(shares_breakdown.values())
        if abs(total - case.disputed_share) > 0.001 and abs(total - 100.0) > 0.001:
            raise ValueError(f"Shares total ({total}) does not match contested scope ({case.disputed_share}%)")

        new_v = len(self._proposals[case_id]) + 1

        for v, p in self._proposals[case_id].items():
            if p.status == "pending":
                p.status = "superseded"

        payload_str = json.dumps({
            "case_id": case_id,
            "version": new_v,
            "shares": shares_breakdown,
            "effective_mode": effective_mode,
            "effective_date": effective_date
        }, sort_keys=True)
        doc_sha = hashlib.sha256(payload_str.encode("utf-8")).hexdigest()

        prop = DisputeProposal(
            case_id=case_id,
            version=new_v,
            proposer_id=proposer_id,
            shares_breakdown=shares_breakdown,
            effective_mode=effective_mode,
            effective_date=effective_date,
            proposal_sha256=doc_sha,
            approvals={proposer_id},
            status="pending"
        )
        self._proposals[case_id][new_v] = prop
        case.current_proposal_version = new_v
        case.status = "in_negotiation"

        with self.conn:
            self.conn.execute(
                "UPDATE zav_dispute_proposals SET status='superseded' WHERE case_id=? AND status='pending'",
                (case_id,),
            )
            self.conn.execute("""
                INSERT INTO zav_dispute_proposals (
                    case_id, version, proposer_id, shares_breakdown_json, effective_mode,
                    effective_date, proposal_sha256, approvals_json, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending')
            """, (
                case_id, new_v, proposer_id, json.dumps(shares_breakdown, sort_keys=True),
                effective_mode, effective_date, doc_sha, json.dumps([proposer_id])
            ))
            proposer_proof = hashlib.sha256(
                f"OMA-DISP-APPROVAL-V1:{case_id}:{new_v}:{proposer_id}:{doc_sha}".encode("utf-8")
            ).hexdigest()
            self.conn.execute("""
                INSERT OR IGNORE INTO zav_dispute_approval_proofs (
                    case_id, version, party_id, actor_user_id, proposal_sha256, approval_proof_sha256
                ) VALUES (?, ?, ?, ?, ?, ?)
            """, (case_id, new_v, proposer_id, proposer_id, doc_sha, proposer_proof))
            self.conn.execute(
                "UPDATE zav_dispute_cases SET status='in_negotiation', current_proposal_version=? WHERE case_id=?",
                (new_v, case_id),
            )

        self._action_logs.append({
            "action": "submit_proposal",
            "case_id": case_id,
            "version": new_v,
            "proposer": proposer_id
        })
        return prop

    def approve_proposal(
        self, case_id: str, version: int, party_id: str, actor_user_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Counterparty approves the versioned proposal. Settlement occurs ONLY when ALL interested parties approve.
        Strictly rejects approval on superseded or rejected proposals and persists durable approval proof."""
        case = self._cases.get(case_id)
        if not case:
            raise ValueError("Case not found")
        if party_id not in case.participants:
            raise PermissionError(f"Party {party_id} is not an interested party")

        props = self._proposals.get(case_id, {})
        prop = props.get(version)
        if not prop:
            raise ValueError(f"Proposal v{version} not found in case {case_id}")

        if prop.status != "pending":
            if prop.status == "superseded":
                raise ValueError("Cannot approve: terms have been superseded by a newer counterproposal")
            if prop.status == "rejected":
                raise ValueError("Cannot approve: proposal was formally rejected")
            if prop.status == "accepted" and party_id in prop.approvals:
                return {"case_id": case_id, "version": version, "status": "settled", "idempotent": True}

        prop.approvals.add(party_id)
        all_approved = all(p in prop.approvals for p in case.participants)
        approval_proof = hashlib.sha256(
            f"OMA-DISP-APPROVAL-V1:{case_id}:{version}:{party_id}:{prop.proposal_sha256}".encode("utf-8")
        ).hexdigest()

        with self.conn:
            self.conn.execute(
                "UPDATE zav_dispute_proposals SET approvals_json=?, status=? WHERE case_id=? AND version=?",
                (json.dumps(sorted(prop.approvals)), "accepted" if all_approved else "pending", case_id, version),
            )
            self.conn.execute(
                """INSERT OR IGNORE INTO zav_dispute_approval_proofs (
                    case_id, version, party_id, actor_user_id, proposal_sha256, approval_proof_sha256
                ) VALUES (?, ?, ?, ?, ?, ?)""",
                (case_id, version, party_id, actor_user_id or party_id, prop.proposal_sha256, approval_proof),
            )
            if all_approved:
                self.conn.execute(
                    "UPDATE zav_dispute_cases SET status='settled', suspension_active=0 WHERE case_id=?",
                    (case_id,),
                )

        if all_approved:
            prop.status = "accepted"
            case.status = "settled"
            case.suspension_active = False

            adj_inst = None
            if prop.effective_mode == "retroactive":
                adj_inst = {
                    "instruction_id": f"ADJ-{uuid.uuid4().hex[:10]}",
                    "case_id": case_id,
                    "object_id": case.object_id,
                    "right_type": case.right_type,
                    "retroactive_from": prop.effective_date,
                    "settled_shares": prop.shares_breakdown,
                    "action_required": "LEDGER_ADJUSTMENT_POSTING",
                    "created_at": datetime.now(timezone.utc).isoformat()
                }
                self._adjustment_instructions.append(adj_inst)

            return {
                "case_id": case_id,
                "version": version,
                "status": "settled",
                "effective_mode": prop.effective_mode,
                "adjustment_instruction": adj_inst,
                "idempotent": False
            }

        return {
            "case_id": case_id,
            "version": version,
            "status": "in_negotiation",
            "pending_parties": [p for p in case.participants if p not in prop.approvals],
            "idempotent": False
        }

    def reject_proposal(self, case_id: str, version: int, party_id: str, reason: str) -> Dict[str, Any]:
        """Counterparty formally rejects terms."""
        case = self._cases.get(case_id)
        if not case or party_id not in case.participants:
            raise PermissionError("Unauthorized rejection")
        prop = self._proposals[case_id].get(version)
        if not prop:
            raise ValueError("Proposal not found")

        prop.status = "rejected"
        with self.conn:
            self.conn.execute(
                "UPDATE zav_dispute_proposals SET status='rejected', rejection_reason=? WHERE case_id=? AND version=?",
                (reason, case_id, version),
            )
        self._action_logs.append({
            "action": "reject_proposal",
            "case_id": case_id,
            "version": version,
            "rejector": party_id,
            "reason": reason
        })
        return {"case_id": case_id, "version": version, "status": "rejected", "reason": reason}

    def get_adjustment_instructions(self) -> List[Dict[str, Any]]:
        return self._adjustment_instructions
