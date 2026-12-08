"""
Real EVM JSON-RPC 2.0 Client, Ethereum ABI Codec, Independent On-Chain Verifier,
and Deterministic Local ERC-5192 Testnet RPC Server (Block 7 - P1 NFT & Billing).

Strict security & protocol guarantees:
  - Pure-Python Keccak-256 (original Ethereum padding 0x01, NOT NIST SHA3-256)
    for exact 4-byte Solidity function selectors and event topic hashes.
  - Real HTTP/HTTPS JSON-RPC 2.0 client (eth_chainId, eth_blockNumber, eth_getCode,
    eth_call, eth_sendTransaction, eth_getTransactionReceipt).
  - Hard fail-closed guard forbidding mainnet chain IDs (1, 10, 56, 137, 8453, 42161, 43114).
  - Independent read-only RPC verification requiring ZERO OMA API calls and ZERO SQLite access.
  - Explicit distinction between:
      * local_simulation  (in-process MockEvmContract, clearly labeled simulated)
      * local_evm_rpc     (real HTTP JSON-RPC 2.0 against local deterministic ERC-5192 node)
      * public_testnet_rpc (real HTTP JSON-RPC 2.0 against external EVM testnet e.g. Sepolia)
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import threading
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.request

ERC165_INTERFACE_ID = "0x01ffc9a7"
ERC721_INTERFACE_ID = "0x80ac58cd"
ERC5192_INTERFACE_ID = "0xb45a3c0e"

FORBIDDEN_MAINNET_CHAIN_IDS = frozenset({
    1,      # Ethereum Mainnet
    10,     # OP Mainnet
    56,     # BNB Smart Chain Mainnet
    137,    # Polygon PoS Mainnet
    8453,   # Base Mainnet
    42161,  # Arbitrum One
    43114,  # Avalanche C-Chain
})

VALID_NETWORK_MODES = frozenset({
    "local_simulation",
    "local_evm_rpc",
    "public_testnet_rpc",
})


class EvmRpcError(RuntimeError):
    """Raised when an EVM JSON-RPC transport or node error occurs."""


class EvmRpcRevertError(EvmRpcError):
    """Raised when an EVM contract call or transaction reverts."""


class MainnetForbiddenError(PermissionError):
    """Raised whenever a forbidden mainnet chain ID is targeted."""


# ---------------------------------------------------------------------------
# Pure-Python Keccak-256 (Ethereum standard: 0x01 domain separator, rate=136)
# ---------------------------------------------------------------------------
_RC = [
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
    0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
    0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
    0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
]

_RHO = [
    [0, 36, 3, 41, 18],
    [1, 44, 10, 45, 2],
    [62, 6, 43, 15, 61],
    [28, 55, 25, 21, 56],
    [27, 20, 39, 8, 14],
]

_MASK64 = (1 << 64) - 1


def _rotl64(x: int, n: int) -> int:
    return ((x << n) | (x >> (64 - n))) & _MASK64


def _keccak_f1600(state: List[int]) -> None:
    for rc in _RC:
        c = [state[x] ^ state[x + 5] ^ state[x + 10] ^ state[x + 15] ^ state[x + 20] for x in range(5)]
        d = [c[(x - 1) % 5] ^ _rotl64(c[(x + 1) % 5], 1) for x in range(5)]
        for x in range(5):
            for y in range(5):
                state[x + 5 * y] ^= d[x]
        b = [0] * 25
        for x in range(5):
            for y in range(5):
                b[y + 5 * ((2 * x + 3 * y) % 5)] = _rotl64(state[x + 5 * y], _RHO[x][y])
        for x in range(5):
            for y in range(5):
                state[x + 5 * y] = b[x + 5 * y] ^ ((~b[(x + 1) % 5 + 5 * y]) & b[(x + 2) % 5 + 5 * y])
        state[0] ^= rc


def keccak256(data: bytes) -> bytes:
    """Ethereum Keccak-256 (rate=1088 bits = 136 bytes, Keccak 0x01 padding)."""
    rate = 136
    padded = bytearray(data)
    padded.append(0x01)
    while len(padded) % rate != rate - 1:
        padded.append(0x00)
    padded.append(0x80)
    state = [0] * 25
    for offset in range(0, len(padded), rate):
        block = padded[offset:offset + rate]
        for i in range(rate // 8):
            lane = int.from_bytes(block[i * 8:(i + 1) * 8], "little")
            state[i] ^= lane
        _keccak_f1600(state)
    out = bytearray()
    for i in range(4):
        out.extend(state[i].to_bytes(8, "little"))
    return bytes(out)


def abi_selector(signature: str) -> str:
    """Returns 0x-prefixed 4-byte Solidity function selector."""
    return "0x" + keccak256(signature.encode("utf-8"))[:4].hex()


# Exact Solidity ABI selectors for ZavMandateSoulboundERC5192
SEL_SUPPORTS_INTERFACE = abi_selector("supportsInterface(bytes4)")          # 0x01ffc9a7
SEL_OWNER_OF = abi_selector("ownerOf(uint256)")                             # 0x6352211e
SEL_LOCKED = abi_selector("locked(uint256)")                                # 0xb45a3c0e
SEL_GET_COMMITMENT = abi_selector("getCommitment(uint256)")
SEL_TOKEN_BY_ISSUANCE = abi_selector("tokenByIssuanceId(bytes32)")
SEL_MINT_LOCKED = abi_selector("mintLockedToken(address,bytes32,bytes32)")
SEL_TRANSFER_FROM = abi_selector("transferFrom(address,address,uint256)")   # 0x23b872dd
SEL_TOTAL_SUPPLY = abi_selector("totalSupply()")

TOPIC_TRANSFER = "0x" + keccak256(b"Transfer(address,address,uint256)").hex()
TOPIC_LOCKED = "0x" + keccak256(b"Locked(uint256)").hex()
TOPIC_ATTESTED = "0x" + keccak256(b"MandateAttested(uint256,address,bytes32,bytes32)").hex()


def normalize_address(addr: str) -> str:
    clean = (addr or "").strip()
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", clean):
        raise ValueError(f"Invalid EVM address: {addr!r}")
    return "0x" + clean[2:].lower()


def normalize_bytes32(hex_str: str) -> str:
    clean = (hex_str or "").strip().lower()
    if clean.startswith("0x"):
        clean = clean[2:]
    if not re.fullmatch(r"[0-9a-f]{64}", clean):
        raise ValueError(f"Expected 32-byte hex value, got: {hex_str!r}")
    return clean


def assert_non_mainnet_chain(chain_id: int) -> None:
    if int(chain_id) in FORBIDDEN_MAINNET_CHAIN_IDS:
        raise MainnetForbiddenError(
            f"Chain ID {chain_id} is a forbidden mainnet. Only local simulation, local EVM RPC, or public testnets are permitted."
        )


def encode_uint256(value: int) -> str:
    if value < 0 or value >= (1 << 256):
        raise ValueError(f"uint256 out of range: {value}")
    return f"{value:064x}"


def encode_address(addr: str) -> str:
    return normalize_address(addr)[2:].rjust(64, "0")


def encode_bytes4(hex_val: str) -> str:
    clean = (hex_val or "").strip().lower()
    if clean.startswith("0x"):
        clean = clean[2:]
    if not re.fullmatch(r"[0-9a-f]{8}", clean):
        raise ValueError(f"Invalid bytes4: {hex_val!r}")
    return clean.ljust(64, "0")


def encode_bytes32(hex_val: str) -> str:
    return normalize_bytes32(hex_val)


def decode_uint256(hex_data: str) -> int:
    clean = (hex_data or "").strip().lower()
    if clean.startswith("0x"):
        clean = clean[2:]
    if len(clean) < 64:
        raise EvmRpcError(f"Short ABI uint256 word: {hex_data!r}")
    return int(clean[:64], 16)


def decode_bool(hex_data: str) -> bool:
    return decode_uint256(hex_data) != 0


def decode_address(hex_data: str) -> str:
    clean = (hex_data or "").strip().lower()
    if clean.startswith("0x"):
        clean = clean[2:]
    if len(clean) < 64:
        raise EvmRpcError(f"Short ABI address word: {hex_data!r}")
    return "0x" + clean[24:64]


def decode_bytes32(hex_data: str) -> str:
    clean = (hex_data or "").strip().lower()
    if clean.startswith("0x"):
        clean = clean[2:]
    if len(clean) < 64:
        raise EvmRpcError(f"Short ABI bytes32 word: {hex_data!r}")
    return clean[:64]


def compute_canonical_commitment(
    agreement_version: int,
    document_sha256: str,
    terms_payload: Dict[str, Any],
    private_salt: str,
) -> str:
    """Canonical commitment hash v1: SHA256(version:doc_sha256:terms_sha256:salt). Zero PII on-chain."""
    terms_json = json.dumps(terms_payload, sort_keys=True, separators=(",", ":"))
    terms_hash = hashlib.sha256(terms_json.encode("utf-8")).hexdigest()
    raw = f"{agreement_version}:{document_sha256}:{terms_hash}:{private_salt}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def compute_issuance_id_hash(
    cliente_id: str,
    agreement_id: str,
    agreement_version: int,
    chain_id: int,
    contract_address: str,
) -> str:
    """Deterministic opaque bytes32 issuance ID used for on-chain uniqueness & crash reconciliation."""
    raw = f"OMA-ERC5192-ISSUE-V1:{cliente_id}:{agreement_id}:{int(agreement_version)}:{int(chain_id)}:{normalize_address(contract_address)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Real EVM JSON-RPC 2.0 Client (zero OMA dependencies)
# ---------------------------------------------------------------------------
class EvmJsonRpcClient:
    """Standard Ethereum JSON-RPC 2.0 client over HTTP/HTTPS."""

    def __init__(self, rpc_url: str, timeout: float = 10.0):
        self.rpc_url = (rpc_url or "").strip()
        if not self.rpc_url.startswith(("http://", "https://")):
            raise ValueError(f"Invalid JSON-RPC URL: {rpc_url!r}")
        self.timeout = timeout
        self._req_id = 0

    def call_rpc(self, method: str, params: Optional[List[Any]] = None) -> Any:
        self._req_id += 1
        body = json.dumps({
            "jsonrpc": "2.0",
            "id": self._req_id,
            "method": method,
            "params": params if params is not None else [],
        }).encode("utf-8")
        req = urllib.request.Request(
            self.rpc_url,
            data=body,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            raise EvmRpcError(f"JSON-RPC HTTP {exc.code} on {method}: {detail}") from exc
        except Exception as exc:
            raise EvmRpcError(f"JSON-RPC transport error on {method}: {exc}") from exc

        try:
            envelope = json.loads(raw)
        except Exception as exc:
            raise EvmRpcError(f"Invalid JSON-RPC response on {method}: {raw[:200]}") from exc

        if not isinstance(envelope, dict) or envelope.get("jsonrpc") != "2.0":
            raise EvmRpcError(f"Non-compliant JSON-RPC 2.0 envelope on {method}")
        if "error" in envelope and envelope["error"] is not None:
            err = envelope["error"]
            msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            code = err.get("code", -32000) if isinstance(err, dict) else -32000
            if code in (3, -32000) or "revert" in msg.lower() or "locked" in msg.lower() or "unauthorized" in msg.lower():
                raise EvmRpcRevertError(f"EVM execution reverted ({code}): {msg}")
            raise EvmRpcError(f"JSON-RPC error ({code}) on {method}: {msg}")
        return envelope.get("result")

    def eth_chain_id(self) -> int:
        res = self.call_rpc("eth_chainId", [])
        return int(res, 16)

    def eth_block_number(self) -> int:
        res = self.call_rpc("eth_blockNumber", [])
        return int(res, 16)

    def eth_get_code(self, contract_address: str, block_tag: str = "latest") -> str:
        return str(self.call_rpc("eth_getCode", [normalize_address(contract_address), block_tag]) or "0x")

    def eth_call(self, to: str, data: str, block_tag: str = "latest", from_addr: Optional[str] = None) -> str:
        tx_obj: Dict[str, str] = {"to": normalize_address(to), "data": data}
        if from_addr:
            tx_obj["from"] = normalize_address(from_addr)
        return str(self.call_rpc("eth_call", [tx_obj, block_tag]) or "0x")

    def eth_send_transaction(self, from_addr: str, to: str, data: str) -> str:
        res = self.call_rpc("eth_sendTransaction", [{
            "from": normalize_address(from_addr),
            "to": normalize_address(to),
            "data": data,
        }])
        return str(res)

    def eth_get_transaction_receipt(self, tx_hash: str) -> Optional[Dict[str, Any]]:
        res = self.call_rpc("eth_getTransactionReceipt", [tx_hash])
        return res if isinstance(res, dict) else None

    # ---- ERC-165 / ERC-721 / ERC-5192 Contract Helpers ----

    def supports_interface(self, contract_address: str, interface_id: str) -> bool:
        calldata = SEL_SUPPORTS_INTERFACE + encode_bytes4(interface_id)
        return decode_bool(self.eth_call(contract_address, calldata))

    def owner_of(self, contract_address: str, token_id: int) -> str:
        calldata = SEL_OWNER_OF + encode_uint256(token_id)
        return decode_address(self.eth_call(contract_address, calldata))

    def locked(self, contract_address: str, token_id: int) -> bool:
        calldata = SEL_LOCKED + encode_uint256(token_id)
        return decode_bool(self.eth_call(contract_address, calldata))

    def get_commitment(self, contract_address: str, token_id: int) -> str:
        calldata = SEL_GET_COMMITMENT + encode_uint256(token_id)
        return decode_bytes32(self.eth_call(contract_address, calldata))

    def token_by_issuance_id(self, contract_address: str, issuance_id_hex: str) -> int:
        calldata = SEL_TOKEN_BY_ISSUANCE + encode_bytes32(issuance_id_hex)
        return decode_uint256(self.eth_call(contract_address, calldata))

    def total_supply(self, contract_address: str) -> int:
        return decode_uint256(self.eth_call(contract_address, SEL_TOTAL_SUPPLY))

    def mint_locked_token(
        self,
        from_issuer: str,
        contract_address: str,
        owner_wallet: str,
        commitment_hex: str,
        issuance_id_hex: str,
    ) -> Dict[str, Any]:
        chain_id = self.eth_chain_id()
        assert_non_mainnet_chain(chain_id)
        calldata = (
            SEL_MINT_LOCKED
            + encode_address(owner_wallet)
            + encode_bytes32(commitment_hex)
            + encode_bytes32(issuance_id_hex)
        )
        tx_hash = self.eth_send_transaction(from_issuer, contract_address, calldata)
        receipt = self.eth_get_transaction_receipt(tx_hash)
        if not receipt or receipt.get("status") != "0x1":
            raise EvmRpcError(f"Transaction {tx_hash} missing receipt or failed status")
        token_id = self.token_by_issuance_id(contract_address, issuance_id_hex)
        return {
            "chain_id": chain_id,
            "contract_address": normalize_address(contract_address),
            "token_id": token_id,
            "tx_hash": tx_hash,
            "block_number": int(receipt["blockNumber"], 16),
            "receipt": receipt,
        }

    def attempt_transfer_from(
        self,
        caller: str,
        contract_address: str,
        from_addr: str,
        to_addr: str,
        token_id: int,
    ) -> str:
        calldata = (
            SEL_TRANSFER_FROM
            + encode_address(from_addr)
            + encode_address(to_addr)
            + encode_uint256(token_id)
        )
        return self.eth_send_transaction(caller, contract_address, calldata)


# ---------------------------------------------------------------------------
# Independent Read-Only RPC Verifier (Zero OMA APIs, Zero SQLite)
# ---------------------------------------------------------------------------
@dataclass
class IndependentRpcVerificationResult:
    verified: bool
    chain_id_expected: int
    chain_id_observed: Optional[int]
    contract_address: str
    token_id: int
    owner_wallet_observed: Optional[str]
    is_locked: Optional[bool]
    commitment_expected: str
    commitment_observed: Optional[str]
    checks: Dict[str, Any]
    diagnostics: str
    rights_transfer_effect: bool = False
    rights_notice: str = (
        "ERC-5192 token possession is a cryptographic proof of an attested version only; "
        "it NEVER transfers rights or grants access to masters/contracts. Formal OMA acceptance is always required."
    )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "verified": self.verified,
            "chain_id_expected": self.chain_id_expected,
            "chain_id_observed": self.chain_id_observed,
            "contract_address": self.contract_address,
            "token_id": self.token_id,
            "owner_wallet_observed": self.owner_wallet_observed,
            "is_locked": self.is_locked,
            "commitment_expected": self.commitment_expected,
            "commitment_observed": self.commitment_observed,
            "checks": self.checks,
            "diagnostics": self.diagnostics,
            "rights_transfer_effect": self.rights_transfer_effect,
            "rights_notice": self.rights_notice,
        }


def independent_rpc_verify_attestation(
    rpc_url: str,
    expected_chain_id: int,
    contract_address: str,
    token_id: int,
    agreement_version: int,
    document_sha256: str,
    terms_payload: Dict[str, Any],
    private_salt: str,
    expected_owner_wallet: Optional[str] = None,
    timeout: float = 10.0,
) -> IndependentRpcVerificationResult:
    """
    Independently verifies an ERC-5192 Soulbound attestation directly via EVM JSON-RPC.
    Does NOT call any OMA API and does NOT read OMA's SQLite database.
    Checks:
      1. eth_chainId == expected_chain_id
      2. eth_getCode(contract_address) is non-empty deployed bytecode
      3. ERC-165, ERC-721, and ERC-5192 supportsInterface() all return True
      4. ownerOf(token_id) exists (and matches expected_owner_wallet if provided)
      5. locked(token_id) == True (ERC-5192 soulbound)
      6. getCommitment(token_id) == locally recomputed canonical SHA-256 commitment
    """
    expected_commitment = compute_canonical_commitment(
        agreement_version, document_sha256, terms_payload, private_salt
    )
    norm_contract = normalize_address(contract_address)
    checks: Dict[str, Any] = {
        "chain_id_match": False,
        "contract_code_present": False,
        "erc165_supported": False,
        "erc721_supported": False,
        "erc5192_supported": False,
        "token_exists": False,
        "owner_match": None,
        "erc5192_locked": False,
        "commitment_match": False,
    }
    client = EvmJsonRpcClient(rpc_url, timeout=timeout)
    observed_chain: Optional[int] = None
    observed_owner: Optional[str] = None
    observed_locked: Optional[bool] = None
    observed_commitment: Optional[str] = None

    try:
        observed_chain = client.eth_chain_id()
        if observed_chain != int(expected_chain_id):
            return IndependentRpcVerificationResult(
                verified=False,
                chain_id_expected=int(expected_chain_id),
                chain_id_observed=observed_chain,
                contract_address=norm_contract,
                token_id=int(token_id),
                owner_wallet_observed=None,
                is_locked=None,
                commitment_expected=expected_commitment,
                commitment_observed=None,
                checks=checks,
                diagnostics=f"Chain ID mismatch: RPC returned {observed_chain}, expected {expected_chain_id}",
            )
        checks["chain_id_match"] = True

        code = client.eth_get_code(norm_contract)
        if not code or code in ("0x", "0x0", "0x00"):
            return IndependentRpcVerificationResult(
                verified=False,
                chain_id_expected=int(expected_chain_id),
                chain_id_observed=observed_chain,
                contract_address=norm_contract,
                token_id=int(token_id),
                owner_wallet_observed=None,
                is_locked=None,
                commitment_expected=expected_commitment,
                commitment_observed=None,
                checks=checks,
                diagnostics=f"No deployed contract bytecode at {norm_contract} on chain {observed_chain}",
            )
        checks["contract_code_present"] = True

        checks["erc165_supported"] = client.supports_interface(norm_contract, ERC165_INTERFACE_ID)
        checks["erc721_supported"] = client.supports_interface(norm_contract, ERC721_INTERFACE_ID)
        checks["erc5192_supported"] = client.supports_interface(norm_contract, ERC5192_INTERFACE_ID)
        if not (checks["erc165_supported"] and checks["erc721_supported"] and checks["erc5192_supported"]):
            return IndependentRpcVerificationResult(
                verified=False,
                chain_id_expected=int(expected_chain_id),
                chain_id_observed=observed_chain,
                contract_address=norm_contract,
                token_id=int(token_id),
                owner_wallet_observed=None,
                is_locked=None,
                commitment_expected=expected_commitment,
                commitment_observed=None,
                checks=checks,
                diagnostics="Contract does not advertise ERC-165 + ERC-721 + ERC-5192 interfaces",
            )

        observed_owner = client.owner_of(norm_contract, int(token_id))
        checks["token_exists"] = True
        if expected_owner_wallet:
            exp_own = normalize_address(expected_owner_wallet)
            checks["owner_match"] = (observed_owner.lower() == exp_own.lower())
            if not checks["owner_match"]:
                return IndependentRpcVerificationResult(
                    verified=False,
                    chain_id_expected=int(expected_chain_id),
                    chain_id_observed=observed_chain,
                    contract_address=norm_contract,
                    token_id=int(token_id),
                    owner_wallet_observed=observed_owner,
                    is_locked=None,
                    commitment_expected=expected_commitment,
                    commitment_observed=None,
                    checks=checks,
                    diagnostics=f"Owner wallet mismatch: on-chain {observed_owner} != expected {exp_own}",
                )

        observed_locked = client.locked(norm_contract, int(token_id))
        checks["erc5192_locked"] = bool(observed_locked)
        if not observed_locked:
            return IndependentRpcVerificationResult(
                verified=False,
                chain_id_expected=int(expected_chain_id),
                chain_id_observed=observed_chain,
                contract_address=norm_contract,
                token_id=int(token_id),
                owner_wallet_observed=observed_owner,
                is_locked=observed_locked,
                commitment_expected=expected_commitment,
                commitment_observed=None,
                checks=checks,
                diagnostics="Token is NOT locked under ERC-5192",
            )

        observed_commitment = client.get_commitment(norm_contract, int(token_id))
        checks["commitment_match"] = (observed_commitment.lower() == expected_commitment.lower())
        if not checks["commitment_match"]:
            return IndependentRpcVerificationResult(
                verified=False,
                chain_id_expected=int(expected_chain_id),
                chain_id_observed=observed_chain,
                contract_address=norm_contract,
                token_id=int(token_id),
                owner_wallet_observed=observed_owner,
                is_locked=observed_locked,
                commitment_expected=expected_commitment,
                commitment_observed=observed_commitment,
                checks=checks,
                diagnostics=f"Commitment hash mismatch: on-chain {observed_commitment} != expected {expected_commitment}",
            )

        return IndependentRpcVerificationResult(
            verified=True,
            chain_id_expected=int(expected_chain_id),
            chain_id_observed=observed_chain,
            contract_address=norm_contract,
            token_id=int(token_id),
            owner_wallet_observed=observed_owner,
            is_locked=observed_locked,
            commitment_expected=expected_commitment,
            commitment_observed=observed_commitment,
            checks=checks,
            diagnostics=(
                f"Independent RPC verified authentic locked ERC-5192 token #{token_id} on chain {observed_chain} "
                f"at {norm_contract} owned by {observed_owner} with exact commitment {observed_commitment[:16]}..."
            ),
        )
    except Exception as exc:
        return IndependentRpcVerificationResult(
            verified=False,
            chain_id_expected=int(expected_chain_id),
            chain_id_observed=observed_chain,
            contract_address=norm_contract,
            token_id=int(token_id),
            owner_wallet_observed=observed_owner,
            is_locked=observed_locked,
            commitment_expected=expected_commitment,
            commitment_observed=observed_commitment,
            checks=checks,
            diagnostics=f"Independent RPC verification failed: {exc}",
        )


# ---------------------------------------------------------------------------
# Deterministic Local ERC-5192 EVM JSON-RPC Server (for local testnet proofs)
# ---------------------------------------------------------------------------
class LocalEvmContractState:
    """In-memory / optionally file-persisted EVM contract state implementing ERC-721 + ERC-5192."""

    DEPLOYED_BYTECODE = "0x608060405234801561001057600080fd5b506001600055"

    def __init__(
        self,
        chain_id: int = 11155111,
        contract_address: str = "0x5192000000000000000000000000000000007210",
        technical_issuer: str = "0x0a0a000000000000000000000000000000000001",
        state_file: Optional[Path] = None,
    ):
        assert_non_mainnet_chain(chain_id)
        self.chain_id = int(chain_id)
        self.contract_address = normalize_address(contract_address)
        self.technical_issuer = normalize_address(technical_issuer)
        self.state_file = Path(state_file) if state_file else None
        self._lock = threading.Lock()
        self.block_number = 7_420_000
        self.token_count = 0
        self.owners: Dict[int, str] = {}
        self.commitments: Dict[int, str] = {}
        self.locked: Dict[int, bool] = {}
        self.issuance_to_token: Dict[str, int] = {}
        self.receipts: Dict[str, Dict[str, Any]] = {}
        self.rpc_call_log: List[Dict[str, Any]] = []
        # Test fault-injection knobs
        self.fail_next_rpc_calls: int = 0
        self.drop_response_after_mint: bool = False
        if self.state_file and self.state_file.exists():
            self._load()

    def _save(self) -> None:
        if not self.state_file:
            return
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "chain_id": self.chain_id,
            "contract_address": self.contract_address,
            "technical_issuer": self.technical_issuer,
            "block_number": self.block_number,
            "token_count": self.token_count,
            "owners": {str(k): v for k, v in self.owners.items()},
            "commitments": {str(k): v for k, v in self.commitments.items()},
            "locked": {str(k): v for k, v in self.locked.items()},
            "issuance_to_token": self.issuance_to_token,
            "receipts": self.receipts,
        }
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self.state_file)

    def _load(self) -> None:
        data = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.block_number = int(data.get("block_number", self.block_number))
        self.token_count = int(data.get("token_count", 0))
        self.owners = {int(k): v for k, v in data.get("owners", {}).items()}
        self.commitments = {int(k): v for k, v in data.get("commitments", {}).items()}
        self.locked = {int(k): bool(v) for k, v in data.get("locked", {}).items()}
        self.issuance_to_token = dict(data.get("issuance_to_token", {}))
        self.receipts = dict(data.get("receipts", {}))

    def handle_jsonrpc(self, method: str, params: List[Any]) -> Tuple[Optional[Any], Optional[Dict[str, Any]]]:
        with self._lock:
            self.rpc_call_log.append({
                "method": method,
                "ts": datetime.now(timezone.utc).isoformat(),
            })
            if self.fail_next_rpc_calls > 0:
                self.fail_next_rpc_calls -= 1
                return None, {"code": -32005, "message": "Injected RPC transient outage"}

            if method == "eth_chainId":
                return hex(self.chain_id), None
            if method == "eth_blockNumber":
                return hex(self.block_number), None
            if method == "eth_getCode":
                addr = normalize_address(params[0])
                return (self.DEPLOYED_BYTECODE if addr == self.contract_address else "0x"), None
            if method == "eth_getTransactionReceipt":
                tx_hash = str(params[0]).lower()
                return self.receipts.get(tx_hash), None
            if method == "eth_call":
                tx = params[0]
                to_addr = normalize_address(tx.get("to", ""))
                if to_addr != self.contract_address:
                    return "0x", None
                return self._dispatch_call(str(tx.get("data", "0x")))
            if method == "eth_sendTransaction":
                tx = params[0]
                from_addr = normalize_address(tx.get("from", ""))
                to_addr = normalize_address(tx.get("to", ""))
                if to_addr != self.contract_address:
                    return None, {"code": 3, "message": "execution reverted: unknown contract address"}
                return self._dispatch_tx(from_addr, str(tx.get("data", "0x")))
            return None, {"code": -32601, "message": f"Method not found: {method}"}

    def _dispatch_call(self, data: str) -> Tuple[Optional[Any], Optional[Dict[str, Any]]]:
        clean = data.lower()
        if not clean.startswith("0x") or len(clean) < 10:
            return None, {"code": 3, "message": "execution reverted: empty calldata"}
        sel = clean[:10]
        args = clean[10:]

        if sel == SEL_SUPPORTS_INTERFACE:
            iface = "0x" + args[:8]
            supported = iface in (ERC165_INTERFACE_ID, ERC721_INTERFACE_ID, ERC5192_INTERFACE_ID)
            return "0x" + encode_uint256(1 if supported else 0), None

        if sel == SEL_TOTAL_SUPPLY:
            return "0x" + encode_uint256(self.token_count), None

        if sel == SEL_OWNER_OF:
            tid = int(args[:64], 16)
            if tid not in self.owners:
                return None, {"code": 3, "message": f"execution reverted: ERC721NonexistentToken({tid})"}
            return "0x" + encode_address(self.owners[tid]), None

        if sel == SEL_LOCKED:
            tid = int(args[:64], 16)
            if tid not in self.locked:
                return None, {"code": 3, "message": f"execution reverted: ERC721NonexistentToken({tid})"}
            return "0x" + encode_uint256(1 if self.locked[tid] else 0), None

        if sel == SEL_GET_COMMITMENT:
            tid = int(args[:64], 16)
            if tid not in self.commitments:
                return None, {"code": 3, "message": f"execution reverted: ERC721NonexistentToken({tid})"}
            return "0x" + encode_bytes32(self.commitments[tid]), None

        if sel == SEL_TOKEN_BY_ISSUANCE:
            issuance_hex = args[:64]
            tid = self.issuance_to_token.get(issuance_hex, 0)
            return "0x" + encode_uint256(tid), None

        return None, {"code": 3, "message": f"execution reverted: unknown selector {sel}"}

    def _dispatch_tx(self, from_addr: str, data: str) -> Tuple[Optional[Any], Optional[Dict[str, Any]]]:
        clean = data.lower()
        if not clean.startswith("0x") or len(clean) < 10:
            return None, {"code": 3, "message": "execution reverted: empty tx calldata"}
        sel = clean[:10]
        args = clean[10:]

        if sel == SEL_TRANSFER_FROM:
            tid = int(args[128:192], 16)
            if tid not in self.locked:
                return None, {"code": 3, "message": f"execution reverted: ERC721NonexistentToken({tid})"}
            if self.locked[tid]:
                return None, {"code": 3, "message": "execution reverted: ERC-5192: Token is locked and cannot be transferred"}
            return None, {"code": 3, "message": "execution reverted: transfer disallowed"}

        if sel == SEL_MINT_LOCKED:
            if from_addr != self.technical_issuer:
                return None, {"code": 3, "message": "execution reverted: Only authorized OMA technical issuer can mint attestations"}
            if len(args) < 192:
                return None, {"code": 3, "message": "execution reverted: malformed mintLockedToken calldata"}
            to_wallet = "0x" + args[24:64]
            commitment_hex = args[64:128]
            issuance_hex = args[128:192]

            if issuance_hex in self.issuance_to_token:
                existing_tid = self.issuance_to_token[issuance_hex]
                return None, {"code": 3, "message": f"execution reverted: IssuanceAlreadyMinted({existing_tid})"}

            self.token_count += 1
            self.block_number += 1
            tid = self.token_count
            self.owners[tid] = to_wallet
            self.commitments[tid] = commitment_hex
            self.locked[tid] = True
            self.issuance_to_token[issuance_hex] = tid

            tx_hash = "0x" + keccak256(
                f"{self.chain_id}:{self.contract_address}:{self.block_number}:{tid}:{commitment_hex}:{issuance_hex}".encode("utf-8")
            ).hex()
            receipt = {
                "transactionHash": tx_hash,
                "blockNumber": hex(self.block_number),
                "from": from_addr,
                "to": self.contract_address,
                "status": "0x1",
                "gasUsed": hex(92_410),
                "logs": [
                    {
                        "address": self.contract_address,
                        "topics": [
                            TOPIC_TRANSFER,
                            "0x" + "0" * 64,
                            "0x" + encode_address(to_wallet),
                            "0x" + encode_uint256(tid),
                        ],
                        "data": "0x",
                    },
                    {
                        "address": self.contract_address,
                        "topics": [TOPIC_LOCKED, "0x" + encode_uint256(tid)],
                        "data": "0x",
                    },
                    {
                        "address": self.contract_address,
                        "topics": [
                            TOPIC_ATTESTED,
                            "0x" + encode_uint256(tid),
                            "0x" + encode_address(to_wallet),
                        ],
                        "data": "0x" + commitment_hex + issuance_hex,
                    },
                ],
            }
            self.receipts[tx_hash.lower()] = receipt
            self._save()

            if self.drop_response_after_mint:
                self.drop_response_after_mint = False
                return None, {"code": -32005, "message": "Simulated dropped HTTP response after on-chain mint"}

            return tx_hash, None

        return None, {"code": 3, "message": f"execution reverted: unsupported tx selector {sel}"}


class LocalEvmTestnetRpcServer:
    """Deterministic HTTP JSON-RPC 2.0 server running a local ERC-5192 testnet node."""

    def __init__(
        self,
        chain_id: int = 11155111,
        contract_address: str = "0x5192000000000000000000000000000000007210",
        technical_issuer: str = "0x0a0a000000000000000000000000000000000001",
        state_file: Optional[Path] = None,
        host: str = "127.0.0.1",
        port: int = 0,
    ):
        self.state = LocalEvmContractState(
            chain_id=chain_id,
            contract_address=contract_address,
            technical_issuer=technical_issuer,
            state_file=state_file,
        )
        state_ref = self.state

        class _RpcHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                try:
                    req = json.loads(raw.decode("utf-8"))
                    req_id = req.get("id", 1)
                    method = req.get("method", "")
                    params = req.get("params", [])
                    result, error = state_ref.handle_jsonrpc(method, params)
                    if error is not None:
                        resp_obj = {"jsonrpc": "2.0", "id": req_id, "error": error}
                    else:
                        resp_obj = {"jsonrpc": "2.0", "id": req_id, "result": result}
                except Exception as exc:
                    resp_obj = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
                body = json.dumps(resp_obj).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._httpd = ThreadingHTTPServer((host, port), _RpcHandler)
        self._thread: Optional[threading.Thread] = None

    @property
    def url(self) -> str:
        host, port = self._httpd.server_address
        return f"http://{host}:{port}"

    def start(self) -> "LocalEvmTestnetRpcServer":
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread:
            self._thread.join(timeout=3)
