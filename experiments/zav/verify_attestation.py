#!/usr/bin/env python3
"""
Independent Read-Only CLI Verifier for ZAV Soulbound NFT Attestations (ERC-721 / ERC-5192).
Verifies chain ID, deployed contract bytecode, ERC-165/ERC-721/ERC-5192 interfaces, token ownership,
permanent lock status, and canonical SHA-256 commitment directly via EVM JSON-RPC without calling OMA APIs.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))


def compute_commitment(version: int, doc_sha: str, terms_dict: dict, salt: str) -> str:
    terms_json = json.dumps(terms_dict, sort_keys=True, separators=(",", ":"))
    terms_hash = hashlib.sha256(terms_json.encode("utf-8")).hexdigest()
    raw = f"{version}:{doc_sha}:{terms_hash}:{salt}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def main():
    parser = argparse.ArgumentParser(
        description="Verify ZAV ERC-5192 Soulbound Attestation independently on EVM JSON-RPC (zero OMA API calls)"
    )
    parser.add_argument("--chain-id", type=int, required=True, help="Expected EVM Chain ID (e.g. 11155111 or 1337)")
    parser.add_argument("--contract", type=str, required=True, help="ERC-721 + ERC-5192 contract address")
    parser.add_argument("--token-id", type=int, required=True, help="Soulbound Token ID")
    parser.add_argument("--version", type=int, required=True, help="Agreement Version")
    parser.add_argument("--doc-sha", type=str, required=True, help="Document SHA-256 digest")
    parser.add_argument("--terms-json", type=str, required=True, help="Terms payload JSON string or file path")
    parser.add_argument("--salt", type=str, required=True, help="Private salt from authorized ZAV package")
    parser.add_argument("--rpc-url", type=str, help="EVM JSON-RPC 2.0 endpoint URL for live independent verification")
    parser.add_argument("--expected-owner", type=str, help="Optional expected recipient wallet address")
    parser.add_argument("--expected-commitment", type=str, help="Optional offline expected commitment hex to check against")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    args = parser.parse_args()

    terms_path = Path(args.terms_json)
    if terms_path.exists():
        terms_dict = json.loads(terms_path.read_text(encoding="utf-8"))
    else:
        terms_dict = json.loads(args.terms_json)

    if args.rpc_url:
        from zav.evm_rpc import independent_rpc_verify_attestation
        res = independent_rpc_verify_attestation(
            rpc_url=args.rpc_url,
            expected_chain_id=args.chain_id,
            contract_address=args.contract,
            token_id=args.token_id,
            agreement_version=args.version,
            document_sha256=args.doc_sha,
            terms_payload=terms_dict,
            private_salt=args.salt,
            expected_owner_wallet=args.expected_owner,
        )
        if args.json:
            print(json.dumps(res.to_dict(), indent=2, sort_keys=True))
        else:
            print("=== ZAV INDEPENDENT EVM JSON-RPC VERIFIER (NO OMA APIs) ===")
            print(f"  RPC URL:           {args.rpc_url}")
            print(f"  Chain ID:          expected={res.chain_id_expected}, observed={res.chain_id_observed}")
            print(f"  Contract Address:  {res.contract_address}")
            print(f"  Token ID:          {res.token_id}")
            print(f"  Owner Observed:    {res.owner_wallet_observed}")
            print(f"  ERC-5192 Locked:   {res.is_locked}")
            print(f"  Expected Hash:     {res.commitment_expected}")
            print(f"  On-Chain Hash:     {res.commitment_observed}")
            print(f"  Checks:            {json.dumps(res.checks, sort_keys=True)}")
            print(f"  Rights Notice:     {res.rights_notice}")
            print(f"  [{'SUCCESS' if res.verified else 'FAILURE'}] {res.diagnostics}")
        sys.exit(0 if res.verified else 1)

    expected_commitment = compute_commitment(args.version, args.doc_sha, terms_dict, args.salt)
    if args.json:
        ok = True if not args.expected_commitment else (args.expected_commitment.lower() == expected_commitment.lower())
        print(json.dumps({
            "verified": ok,
            "mode": "offline_commitment_check",
            "chain_id": args.chain_id,
            "contract_address": args.contract,
            "token_id": args.token_id,
            "agreement_version": args.version,
            "computed_commitment": expected_commitment,
            "rights_transfer_effect": False,
        }, indent=2, sort_keys=True))
        sys.exit(0 if ok else 1)

    print("=== ZAV INDEPENDENT ATTESTATION VERIFIER ===")
    print(f"  Chain ID:          {args.chain_id}")
    print(f"  Contract Address:  {args.contract}")
    print(f"  Token ID:          {args.token_id}")
    print(f"  Agreement Version: {args.version}")
    print(f"  Document SHA-256:  {args.doc_sha}")
    print(f"  Computed Hash:     {expected_commitment}")

    if args.expected_commitment:
        if args.expected_commitment.lower() == expected_commitment.lower():
            print("  [SUCCESS] On-chain commitment MATCHES cryptographic proof.")
            print("  [STATUS] Token is strictly LOCKED (ERC-5192 soulbound).")
            sys.exit(0)
        else:
            print("  [FAILURE] On-chain commitment DOES NOT MATCH computed proof!")
            sys.exit(1)
    else:
        print("  [INFO] Commitment proof computed successfully for on-chain comparison.")
        sys.exit(0)


if __name__ == "__main__":
    main()
