"""
ZAV NFT Attestation Engine with ERC-5192 Soulbound Lock (Phase 7B & Block 7 P1).

Explicitly separates three execution modes:
  1. local_simulation   : In-process MockEvmContract (explicitly tagged is_simulated=True).
  2. local_evm_rpc      : Real HTTP JSON-RPC 2.0 against a local deterministic ERC-5192 EVM node.
  3. public_testnet_rpc : Real HTTP JSON-RPC 2.0 against a public EVM testnet (e.g. Sepolia 11155111).
                          Mainnet chain IDs are strictly forbidden (fail-closed).

Guarantees:
  - Mints ERC-721 / ERC-5192 soulbound tokens ONLY for confirmed (accepted) agreement versions.
  - Durable SQLite job/idempotency tracking (zav_nft_attestation_jobs) surviving retries & cold restarts.
  - Crash/lost-receipt reconciliation via on-chain tokenByIssuanceId(bytes32) before any retry (zero double mint).
  - Private commitment with versioned salt: SHA256(version:doc_hash:terms_hash:salt); zero PII on-chain.
  - Independent read-only RPC verification (chain ID, bytecode, ERC-165/721/5192, owner, locked, commitment).
  - Token possession NEVER transfers rights and NEVER grants access to OMA masters or contracts.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import sqlite3
from typing import Any, Dict, Optional, Tuple
import uuid

try:
    from .evm_rpc import (
        ERC165_INTERFACE_ID,
        ERC5192_INTERFACE_ID,
        ERC721_INTERFACE_ID,
        EvmJsonRpcClient,
        EvmRpcError,
        EvmRpcRevertError,
        MainnetForbiddenError,
        VALID_NETWORK_MODES,
        assert_non_mainnet_chain,
        compute_canonical_commitment,
        compute_issuance_id_hash,
        independent_rpc_verify_attestation,
        normalize_address,
    )
except ImportError:
    from zav.evm_rpc import (
        ERC165_INTERFACE_ID,
        ERC5192_INTERFACE_ID,
        ERC721_INTERFACE_ID,
        EvmJsonRpcClient,
        EvmRpcError,
        EvmRpcRevertError,
        MainnetForbiddenError,
        VALID_NETWORK_MODES,
        assert_non_mainnet_chain,
        compute_canonical_commitment,
        compute_issuance_id_hash,
        independent_rpc_verify_attestation,
        normalize_address,
    )


@dataclass
class AttestationRecord:
    token_id: int
    chain_id: int
    contract_address: str
    owner_wallet: str
    commitment_hash: str
    agreement_id: str
    agreement_version: int
    is_locked: bool = True
    network_mode: str = "local_simulation"
    minted_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    tx_hash: str = field(default_factory=lambda: f"0x{uuid.uuid4().hex}{uuid.uuid4().hex}")
    block_number: int = 12345678


class MockEvmContract:
    """Simulated in-process smart contract implementing ERC-721 and ERC-5192 (local_simulation only)."""

    def __init__(self, contract_address: str, chain_id: int, technical_issuer: str):
        self.address = contract_address
        self.chain_id = chain_id
        self.issuer = technical_issuer
        self._owners: Dict[int, str] = {}
        self._commitments: Dict[int, str] = {}
        self._locked: Dict[int, bool] = {}
        self._issuance_to_token: Dict[str, int] = {}
        self._token_count = 0

    def hydrate_token(self, token_id: int, owner: str, commitment_hash: str, locked: bool = True):
        self._owners[token_id] = owner
        self._commitments[token_id] = commitment_hash
        self._locked[token_id] = locked
        if token_id > self._token_count:
            self._token_count = token_id

    def supportsInterface(self, interface_id: str) -> bool:
        return interface_id.lower() in (
            ERC165_INTERFACE_ID.lower(),
            ERC721_INTERFACE_ID.lower(),
            ERC5192_INTERFACE_ID.lower(),
        )

    def mintLockedToken(
        self,
        caller: str,
        to: str,
        commitment_hash: str,
        issuance_id: Optional[str] = None,
    ) -> Tuple[int, str]:
        if caller.lower() != self.issuer.lower():
            raise PermissionError("Only authorized OMA technical issuer can mint attestations")
        if issuance_id and issuance_id in self._issuance_to_token:
            tid = self._issuance_to_token[issuance_id]
            tx_hash = f"0x{hashlib.sha256(f'{self.address}:{tid}:{self._commitments[tid]}'.encode()).hexdigest()}"
            return tid, tx_hash
        self._token_count += 1
        tid = self._token_count
        self._owners[tid] = to
        self._commitments[tid] = commitment_hash
        self._locked[tid] = True
        if issuance_id:
            self._issuance_to_token[issuance_id] = tid
        tx_hash = f"0x{hashlib.sha256(f'{self.address}:{tid}:{commitment_hash}'.encode()).hexdigest()}"
        return tid, tx_hash

    def ownerOf(self, token_id: int) -> str:
        if token_id not in self._owners:
            raise ValueError("Token does not exist")
        return self._owners[token_id]

    def locked(self, token_id: int) -> bool:
        if token_id not in self._locked:
            raise ValueError("Token does not exist")
        return self._locked[token_id]

    def getCommitment(self, token_id: int) -> str:
        if token_id not in self._commitments:
            raise ValueError("Token does not exist")
        return self._commitments[token_id]

    def transferFrom(self, caller: str, from_addr: str, to_addr: str, token_id: int):
        """ERC-5192 Locked token cannot be transferred."""
        if self.locked(token_id):
            raise PermissionError("ERC-5192: Token is locked and cannot be transferred")
        self._owners[token_id] = to_addr


class ZavNftAttestationService:
    DEFAULT_SIM_ISSUER = "0x0a0a000000000000000000000000000000000001"
    DEFAULT_SIM_CONTRACT = "0x1234567890123456789012345678901234567890"
    DEFAULT_SIM_CHAIN_ID = 1337

    def __init__(
        self,
        db_conn: sqlite3.Connection,
        network_mode: str = "local_simulation",
        rpc_url: Optional[str] = None,
        chain_id: Optional[int] = None,
        contract_address: Optional[str] = None,
        technical_issuer: Optional[str] = None,
    ):
        if network_mode not in VALID_NETWORK_MODES:
            raise ValueError(f"Unsupported network_mode {network_mode!r}; expected one of {sorted(VALID_NETWORK_MODES)}")
        self.conn = db_conn
        self.conn.row_factory = sqlite3.Row
        self.network_mode = network_mode
        self.rpc_url = rpc_url.strip() if rpc_url else None
        self.technical_issuer = technical_issuer or self.DEFAULT_SIM_ISSUER
        self.chain_id = int(chain_id) if chain_id is not None else self.DEFAULT_SIM_CHAIN_ID
        self.contract_address = contract_address or self.DEFAULT_SIM_CONTRACT
        assert_non_mainnet_chain(self.chain_id)

        self._ensure_tables()
        self.contract = MockEvmContract(
            contract_address=self.contract_address,
            chain_id=self.chain_id,
            technical_issuer=self.technical_issuer,
        )
        self._reload_contract_state()

    def _ensure_tables(self):
        with self.conn:
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS zav_nft_attestations (
                    attestation_id TEXT PRIMARY KEY NOT NULL,
                    agreement_id TEXT NOT NULL,
                    agreement_version INTEGER NOT NULL,
                    token_id INTEGER NOT NULL,
                    contract_address TEXT NOT NULL,
                    chain_id INTEGER NOT NULL,
                    owner_wallet TEXT NOT NULL,
                    commitment_hash TEXT NOT NULL,
                    private_salt TEXT NOT NULL,
                    tx_hash TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('minted', 'revoked')),
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    UNIQUE(agreement_id, agreement_version)
                );
            """)
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS zav_nft_attestation_jobs (
                    job_id TEXT PRIMARY KEY NOT NULL,
                    idempotency_key TEXT UNIQUE NOT NULL,
                    cliente_id TEXT NOT NULL,
                    agreement_id TEXT NOT NULL,
                    agreement_version INTEGER NOT NULL CHECK(agreement_version >= 1),
                    network_mode TEXT NOT NULL CHECK(network_mode IN ('local_simulation','local_evm_rpc','public_testnet_rpc')),
                    chain_id INTEGER NOT NULL,
                    contract_address TEXT NOT NULL,
                    owner_wallet TEXT NOT NULL,
                    commitment_hash TEXT NOT NULL CHECK(length(commitment_hash)=64),
                    private_salt TEXT NOT NULL,
                    commitment_version TEXT NOT NULL DEFAULT 'v1',
                    issuance_id_hash TEXT NOT NULL CHECK(length(issuance_id_hash)=64),
                    status TEXT NOT NULL CHECK(status IN ('queued','submitted','confirmed','failed','reconciled')),
                    token_id INTEGER,
                    tx_hash TEXT,
                    block_number INTEGER,
                    rpc_endpoint TEXT,
                    receipt_json TEXT NOT NULL DEFAULT '{}',
                    supersedes_job_id TEXT,
                    last_error TEXT,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                    UNIQUE(cliente_id, agreement_id, agreement_version, network_mode)
                );
            """)

    def _reload_contract_state(self):
        for r in self.conn.execute(
            "SELECT token_id, owner_wallet, commitment_hash FROM zav_nft_attestations WHERE chain_id=? ORDER BY token_id",
            (self.chain_id,),
        ).fetchall():
            self.contract.hydrate_token(int(r["token_id"]), r["owner_wallet"], r["commitment_hash"], True)

    def _verify_bilateral_confirmations(self, agr: sqlite3.Row) -> None:
        """If signature proof table has entries for this agreement version, verify both parties signed exact doc_sha."""
        has_sig_tbl = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='zav_agreement_signatures'"
        ).fetchone()
        if not has_sig_tbl:
            return
        sigs = self.conn.execute(
            """SELECT signer_soggetto_id, signer_role, terms_sha256
               FROM zav_agreement_signatures
               WHERE agreement_id=? AND version=?""",
            (agr["agreement_id"], agr["version"]),
        ).fetchall()
        if not sigs:
            return
        roles_signed = {s["signer_role"] for s in sigs}
        if "initiator" not in roles_signed or "partner" not in roles_signed:
            raise ValueError(
                f"Agreement {agr['agreement_id']} v{agr['version']} is missing bilateral signature proofs ({sorted(roles_signed)})"
            )
        for s in sigs:
            if s["terms_sha256"] != agr["document_sha256"]:
                raise ValueError(
                    f"Document digest mismatch between agreement {agr['agreement_id']} v{agr['version']} and recorded signature proofs"
                )

    def _find_superseded_job_id(self, cliente_id: str, agreement_id: str, version: int, network_mode: str) -> Optional[str]:
        if version <= 1:
            return None
        row = self.conn.execute(
            """SELECT job_id FROM zav_nft_attestation_jobs
               WHERE cliente_id=? AND agreement_id=? AND agreement_version < ? AND network_mode=?
                 AND status IN ('confirmed','reconciled')
               ORDER BY agreement_version DESC LIMIT 1""",
            (cliente_id, agreement_id, version, network_mode),
        ).fetchone()
        return row["job_id"] if row else None

    def queue_and_mint_attestation(
        self,
        agreement_id: str,
        version: int,
        owner_wallet: str,
        *,
        network_mode: Optional[str] = None,
        rpc_url: Optional[str] = None,
        chain_id: Optional[int] = None,
        contract_address: Optional[str] = None,
        technical_issuer: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Mints an ERC-5192 locked NFT for confirmed agreements only.
        Durable & idempotent on (cliente_id, agreement_id, version, network_mode).
        Reconciles crash/lost-receipt state via on-chain tokenByIssuanceId before retrying.
        """
        mode = network_mode or self.network_mode
        if mode not in VALID_NETWORK_MODES:
            raise ValueError(f"Unsupported network_mode {mode!r}")

        eff_rpc = (rpc_url if rpc_url is not None else self.rpc_url) or None
        eff_chain = int(chain_id) if chain_id is not None else self.chain_id
        eff_contract = contract_address or self.contract_address
        eff_issuer = technical_issuer or self.technical_issuer
        assert_non_mainnet_chain(eff_chain)

        if mode in ("local_evm_rpc", "public_testnet_rpc"):
            if not eff_rpc:
                raise ValueError(f"rpc_url is required when network_mode={mode!r}")
            eff_contract = normalize_address(eff_contract)
            eff_issuer = normalize_address(eff_issuer)
            norm_wallet = normalize_address(owner_wallet)
        else:
            norm_wallet = owner_wallet

        agr = self.conn.execute(
            "SELECT * FROM agreements WHERE agreement_id=? AND version=?",
            (agreement_id, version),
        ).fetchone()
        if not agr:
            raise ValueError(f"Agreement {agreement_id} v{version} not found")
        if agr["status"] != "accepted":
            raise ValueError(f"Cannot mint NFT for agreement in status {agr['status']} (must be accepted)")
        self._verify_bilateral_confirmations(agr)

        cliente_id = agr["cliente_id"]
        idempotency_key = f"NFT:{cliente_id}:{agreement_id}:v{version}:{mode}:{eff_chain}:{eff_contract.lower()}"

        # 1. Check durable job table first (survives restarts & duplicate submissions)
        existing_job = self.conn.execute(
            """SELECT * FROM zav_nft_attestation_jobs
               WHERE cliente_id=? AND agreement_id=? AND agreement_version=? AND network_mode=?""",
            (cliente_id, agreement_id, version, mode),
        ).fetchone()

        if existing_job and existing_job["status"] in ("confirmed", "reconciled") and existing_job["token_id"] is not None:
            return self._job_row_to_response(existing_job, idempotent_replay=True)

        # Backward compatibility: if local_simulation already minted in legacy table
        if mode == "local_simulation" and not existing_job:
            legacy = self.conn.execute(
                "SELECT * FROM zav_nft_attestations WHERE agreement_id=? AND agreement_version=?",
                (agreement_id, version),
            ).fetchone()
            if legacy:
                d = dict(legacy)
                d["is_locked"] = True
                d["network_mode"] = "local_simulation"
                d["is_simulated"] = True
                d["idempotent_replay"] = True
                d["rights_transfer_effect"] = False
                return d

        terms = json.loads(agr["terms_json"]) if agr["terms_json"] else {}

        # Reuse salt/commitment/issuance_id if retrying a failed/queued/submitted job!
        if existing_job:
            job_id = existing_job["job_id"]
            private_salt = existing_job["private_salt"]
            commitment = existing_job["commitment_hash"]
            issuance_id_hash = existing_job["issuance_id_hash"]
            supersedes_job_id = existing_job["supersedes_job_id"]
        else:
            job_id = f"NFTJOB-{uuid.uuid4().hex[:12]}"
            private_salt = uuid.uuid4().hex
            commitment = compute_canonical_commitment(version, agr["document_sha256"], terms, private_salt)
            issuance_id_hash = compute_issuance_id_hash(
                cliente_id, agreement_id, version, eff_chain,
                normalize_address(eff_contract) if eff_contract.startswith("0x") and len(eff_contract) == 42 else self.DEFAULT_SIM_CONTRACT,
            )
            supersedes_job_id = self._find_superseded_job_id(cliente_id, agreement_id, version, mode)
            with self.conn:
                self.conn.execute(
                    """INSERT INTO zav_nft_attestation_jobs (
                        job_id, idempotency_key, cliente_id, agreement_id, agreement_version,
                        network_mode, chain_id, contract_address, owner_wallet,
                        commitment_hash, private_salt, commitment_version, issuance_id_hash,
                        status, rpc_endpoint, supersedes_job_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'v1', ?, 'queued', ?, ?)""",
                    (
                        job_id, idempotency_key, cliente_id, agreement_id, version,
                        mode, eff_chain, eff_contract, norm_wallet,
                        commitment, private_salt, issuance_id_hash, eff_rpc, supersedes_job_id,
                    ),
                )

        # 2. Execute minting according to explicit network mode
        if mode == "local_simulation":
            try:
                token_id, tx_hash = self.contract.mintLockedToken(
                    caller=eff_issuer,
                    to=norm_wallet,
                    commitment_hash=commitment,
                    issuance_id=issuance_id_hash,
                )
            except Exception as exc:
                with self.conn:
                    self.conn.execute(
                        "UPDATE zav_nft_attestation_jobs SET status='failed', last_error=?, updated_at=datetime('now') WHERE job_id=?",
                        (str(exc), job_id),
                    )
                raise
            block_num = 12345678
            receipt_obj = {"simulated": True, "tx_hash": tx_hash, "block_number": block_num}
            final_status = "confirmed"
        else:
            rpc = EvmJsonRpcClient(eff_rpc)
            observed_chain = rpc.eth_chain_id()
            assert_non_mainnet_chain(observed_chain)
            if observed_chain != eff_chain:
                err_msg = f"RPC chain_id mismatch: expected {eff_chain}, RPC returned {observed_chain}"
                with self.conn:
                    self.conn.execute(
                        "UPDATE zav_nft_attestation_jobs SET status='failed', last_error=?, updated_at=datetime('now') WHERE job_id=?",
                        (err_msg, job_id),
                    )
                raise EvmRpcError(err_msg)

            # Reconciliation-first pattern: check on-chain if previous attempt already minted!
            already_tid = rpc.token_by_issuance_id(eff_contract, issuance_id_hash)
            if already_tid > 0:
                onchain_commit = rpc.get_commitment(eff_contract, already_tid)
                if onchain_commit.lower() != commitment.lower():
                    raise EvmRpcError(
                        f"On-chain reconciliation conflict: token #{already_tid} commitment {onchain_commit} != {commitment}"
                    )
                token_id = already_tid
                tx_hash = f"reconciled:token:{already_tid}:{issuance_id_hash[:16]}"
                block_num = rpc.eth_block_number()
                receipt_obj = {
                    "reconciled_via_rpc": True,
                    "token_id": token_id,
                    "chain_id": observed_chain,
                    "contract_address": eff_contract,
                    "issuance_id_hash": issuance_id_hash,
                }
                final_status = "reconciled"
            else:
                with self.conn:
                    self.conn.execute(
                        "UPDATE zav_nft_attestation_jobs SET status='submitted', updated_at=datetime('now') WHERE job_id=?",
                        (job_id,),
                    )
                try:
                    mint_res = rpc.mint_locked_token(
                        from_issuer=eff_issuer,
                        contract_address=eff_contract,
                        owner_wallet=norm_wallet,
                        commitment_hex=commitment,
                        issuance_id_hex=issuance_id_hash,
                    )
                    token_id = int(mint_res["token_id"])
                    tx_hash = str(mint_res["tx_hash"])
                    block_num = int(mint_res["block_number"])
                    receipt_obj = mint_res["receipt"]
                    final_status = "confirmed"
                except Exception as exc:
                    with self.conn:
                        self.conn.execute(
                            "UPDATE zav_nft_attestation_jobs SET status='failed', last_error=?, updated_at=datetime('now') WHERE job_id=?",
                            (str(exc), job_id),
                        )
                    raise

        # 3. Persist confirmed/reconciled job and mirror into zav_nft_attestations
        att_id = f"ATT-{uuid.uuid4().hex[:10]}"
        with self.conn:
            self.conn.execute(
                """UPDATE zav_nft_attestation_jobs
                   SET status=?, token_id=?, tx_hash=?, block_number=?, receipt_json=?, last_error=NULL, updated_at=datetime('now')
                   WHERE job_id=?""",
                (final_status, token_id, tx_hash, block_num, json.dumps(receipt_obj, sort_keys=True), job_id),
            )
            self.conn.execute(
                """INSERT OR REPLACE INTO zav_nft_attestations (
                    attestation_id, agreement_id, agreement_version, token_id,
                    contract_address, chain_id, owner_wallet, commitment_hash,
                    private_salt, tx_hash, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'minted')""",
                (att_id, agreement_id, version, token_id, eff_contract, eff_chain, norm_wallet, commitment, private_salt, tx_hash),
            )

        updated_job = self.conn.execute(
            "SELECT * FROM zav_nft_attestation_jobs WHERE job_id=?", (job_id,)
        ).fetchone()
        res = self._job_row_to_response(updated_job, idempotent_replay=False)
        res["attestation_id"] = att_id
        return res

    def _job_row_to_response(self, row: sqlite3.Row, idempotent_replay: bool = False) -> Dict[str, Any]:
        mode = row["network_mode"]
        return {
            "job_id": row["job_id"],
            "idempotency_key": row["idempotency_key"],
            "agreement_id": row["agreement_id"],
            "agreement_version": int(row["agreement_version"]),
            "network_mode": mode,
            "is_simulated": (mode == "local_simulation"),
            "token_id": int(row["token_id"]) if row["token_id"] is not None else None,
            "contract_address": row["contract_address"],
            "chain_id": int(row["chain_id"]),
            "owner_wallet": row["owner_wallet"],
            "commitment_hash": row["commitment_hash"],
            "commitment_version": row["commitment_version"],
            "issuance_id_hash": row["issuance_id_hash"],
            "tx_hash": row["tx_hash"],
            "block_number": row["block_number"],
            "private_salt": row["private_salt"],
            "supersedes_job_id": row["supersedes_job_id"],
            "is_locked": True,
            "status": "minted" if row["status"] in ("confirmed", "reconciled") else row["status"],
            "job_status": row["status"],
            "reconciled": (row["status"] == "reconciled"),
            "idempotent_replay": idempotent_replay,
            "rights_transfer_effect": False,
            "rights_notice": (
                "NFT possession does NOT transfer rights or grant access to OMA masters/contracts; "
                "formal bilateral acceptance in OMA is always required."
            ),
        }

    def independent_onchain_verify(
        self,
        chain_id: int,
        contract_address: str,
        token_id: int,
        agreement_version: int,
        document_sha256: str,
        terms_payload: Dict[str, Any],
        private_salt: str,
        *,
        rpc_url: Optional[str] = None,
        expected_owner_wallet: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """
        Independent verification.
        - If rpc_url (or service rpc_url) is set, queries real EVM JSON-RPC directly without OMA APIs.
        - Otherwise, verifies against local_simulation MockEvmContract (clearly identified as simulation).
        """
        eff_rpc = rpc_url or self.rpc_url
        if eff_rpc:
            res = independent_rpc_verify_attestation(
                rpc_url=eff_rpc,
                expected_chain_id=int(chain_id),
                contract_address=contract_address,
                token_id=int(token_id),
                agreement_version=int(agreement_version),
                document_sha256=document_sha256,
                terms_payload=terms_payload,
                private_salt=private_salt,
                expected_owner_wallet=expected_owner_wallet,
            )
            return res.verified, res.diagnostics

        # Local simulation fallback
        if chain_id != self.contract.chain_id or contract_address.lower() != self.contract.address.lower():
            return False, f"Contract or Chain ID mismatch (expected chain {self.contract.chain_id}, got {chain_id})"

        try:
            owner = self.contract.ownerOf(token_id)
            is_locked = self.contract.locked(token_id)
            onchain_commitment = self.contract.getCommitment(token_id)
        except Exception as e:
            return False, f"RPC Read Error: {e}"

        if expected_owner_wallet and owner.lower() != expected_owner_wallet.lower():
            return False, f"Owner wallet mismatch: {owner} != {expected_owner_wallet}"

        if not is_locked:
            return False, "Token is not locked according to ERC-5192"

        expected_commitment = compute_canonical_commitment(
            agreement_version, document_sha256, terms_payload, private_salt
        )
        if onchain_commitment != expected_commitment:
            return False, f"Commitment hash mismatch: on-chain {onchain_commitment} != expected {expected_commitment}"

        return True, f"[local_simulation] Verified authentic locked token {token_id} owned by {owner} with exact commitment {onchain_commitment[:16]}..."
