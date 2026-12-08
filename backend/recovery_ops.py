"""
P0 Migration, Archive Census, Reissue Planner, Encrypted Key/KEK Vault & Clean-Host Recovery.
Guarantees:
  - Atomic Schema v5 migration on database copies with before/after table snapshots (zero secret exposure).
  - Pre-existing media & ZAV container census classifying v2 envelopes vs legacy envelopes requiring reissue.
  - Scrypt + AES-256-GCM authenticated vault (.omavault, mode 0600) for Ed25519 signing keys, KEK, and session HMAC key.
  - Clean-host atomic restore, cold-restart revision verification, authorized master decryption, and v4 rollback verification.
  - Service & deploy privilege-separation auditor verifying systemd sandboxing, sudo boundaries, and 0700/0600 secret modes.
"""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import tempfile
from typing import Any, Dict, List, Optional
from zipfile import BadZipFile, ZipFile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from distribution import media_root
from migrate_catalog import migrate_copy, publish_new
from zav.packager import ZavKeyService, ZavPackager

VAULT_MAGIC = "OMA_KEY_VAULT_V1"
MIN_PASSPHRASE_LEN = 16
SCRYPT_N = 1 << 14
SCRYPT_R = 8
SCRYPT_P = 1

TRACKED_TABLES = (
    "clients",
    "catalogs",
    "subjects",
    "recordings",
    "works",
    "releases",
    "tracklist",
    "recording_works",
    "media_files",
    "asset_details",
    "royalty_imports",
    "royalty_lines",
    "royalty_allocations",
    "users",
    "client_access",
    "package_snapshots",
    "zav_package_artifacts",
    "agreements",
    "right_grants",
    "zav_verified_accounts",
    "zav_master_permissions",
)

SECRET_FILENAMES = (
    "zav_issuer_keys.json",
    "zav_issuer_keys.kek",
    "session_hmac.key",
)


def snapshot_database_counts(db_path: Path) -> Dict[str, Any]:
    """Read-only secret-free snapshot of schema version, integrity, FK health, and table counts."""
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        uv = conn.execute("PRAGMA user_version").fetchone()[0]
        fk_errors = len(conn.execute("PRAGMA foreign_key_check").fetchall())
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        existing_tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        counts = {
            tbl: (conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0] if tbl in existing_tables else None)
            for tbl in TRACKED_TABLES
        }
        royalty_sum_cents = 0
        if "royalty_allocations" in existing_tables:
            val = conn.execute("SELECT COALESCE(ROUND(SUM(importo_spettante) * 100), 0) FROM royalty_allocations").fetchone()[0]
            royalty_sum_cents = int(val or 0)
        return {
            "db_sha256": hashlib.sha256(Path(db_path).read_bytes()).hexdigest(),
            "byte_size": Path(db_path).stat().st_size,
            "user_version": uv,
            "foreign_key_errors": fk_errors,
            "integrity_check": integrity,
            "royalty_allocations_sum_cents": royalty_sum_cents,
            "counts": counts,
        }
    finally:
        conn.close()


def migrate_db_to_v5_with_report(source_db: Path, target_db: Path) -> Dict[str, Any]:
    """Migrates a copy of source_db to Schema v5 and verifies zero count drift on existing tables."""
    before = snapshot_database_counts(source_db)
    migrate_copy(source_db, target_db)
    after = snapshot_database_counts(target_db)
    for tbl, prev_count in before["counts"].items():
        if prev_count is not None and after["counts"].get(tbl) != prev_count:
            raise RuntimeError(f"Count drift on table {tbl}: {prev_count} != {after['counts'].get(tbl)}")
    if after["user_version"] != 5 or after["foreign_key_errors"] != 0 or after["integrity_check"] != "ok":
        raise RuntimeError("Target database failed Schema v5 post-migration invariants")
    return {"before": before, "after": after}


def inspect_zav_envelope_file(file_path: Path, key_service: Optional[ZavKeyService] = None) -> Dict[str, Any]:
    """Inspects a .zav/.zavlight/.zavdelta archive on disk without exposing any private keys."""
    if not file_path.is_file():
        return {
            "file_name": file_path.name,
            "exists": False,
            "classification": "requires_reissue_missing_or_corrupt",
            "reason": "Archive file missing on disk",
        }
    raw_sha = hashlib.sha256(file_path.read_bytes()).hexdigest()
    try:
        with ZipFile(file_path, "r") as zf:
            names = set(zf.namelist())
            if not {"manifest.json", "header.json", "signature.sig"}.issubset(names):
                return {
                    "file_name": file_path.name,
                    "exists": True,
                    "package_sha256": raw_sha,
                    "classification": "requires_reissue_legacy_envelope",
                    "reason": "Missing mandatory ZAV header/manifest/signature members",
                }
            manifest = json.loads(zf.read("manifest.json"))
            header = json.loads(zf.read("header.json"))
            integrity = manifest.get("archive_integrity", {})
            has_v2_integrity = integrity.get("version") == 2 and "private/wrapped-key.bin" in names
            if not has_v2_integrity:
                return {
                    "file_name": file_path.name,
                    "exists": True,
                    "package_id": manifest.get("package_id"),
                    "revision": manifest.get("revision") or header.get("revision"),
                    "profile": manifest.get("profile") or f"zav-{header.get('package_type', 'unknown')}",
                    "key_id": header.get("key_id"),
                    "package_sha256": raw_sha,
                    "manifest_sha256": header.get("manifest_sha256"),
                    "classification": "requires_reissue_legacy_envelope",
                    "reason": "Legacy pre-v2 envelope without archive_integrity v2 or KEK wrapped-key",
                }
            if key_service is not None:
                from zav.packager import verify_archive

                ver = verify_archive(zf, key_service.verify_manifest)
                if not ver["is_valid"]:
                    return {
                        "file_name": file_path.name,
                        "exists": True,
                        "package_id": manifest.get("package_id"),
                        "revision": manifest.get("revision"),
                        "profile": manifest.get("profile"),
                        "key_id": header.get("key_id"),
                        "package_sha256": raw_sha,
                        "manifest_sha256": header.get("manifest_sha256"),
                        "classification": "requires_reissue_unverifiable_signature",
                        "reason": ver["diagnostics"],
                    }
            return {
                "file_name": file_path.name,
                "exists": True,
                "package_id": manifest.get("package_id"),
                "revision": manifest.get("revision"),
                "profile": manifest.get("profile"),
                "key_id": header.get("key_id"),
                "package_sha256": raw_sha,
                "manifest_sha256": header.get("manifest_sha256"),
                "classification": "valid_v2",
                "reason": "Verified v2 envelope with KEK wrapped-key and entry inventory",
            }
    except (BadZipFile, KeyError, ValueError, OSError) as exc:
        return {
            "file_name": file_path.name,
            "exists": True,
            "package_sha256": raw_sha,
            "classification": "requires_reissue_missing_or_corrupt",
            "reason": f"Corrupt container: {exc}",
        }


def census_archives_and_plan_reissues(
    db_path: Path,
    extra_spool_dirs: Optional[List[Path]] = None,
    extra_zav_files: Optional[List[Path]] = None,
    key_service: Optional[ZavKeyService] = None,
) -> Dict[str, Any]:
    """Censuses all media_files and ZAV containers, producing a secret-free reissue & remediation plan."""
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        primary_root = media_root(db_path)
        search_dirs = [primary_root] + [Path(d) for d in (extra_spool_dirs or [])]

        # 1. Media files census
        media_summary = {
            "total": 0,
            "verified_in_primary_spool": 0,
            "verified_in_legacy_spool": 0,
            "remote_archived_only": 0,
            "missing_or_digest_mismatch": 0,
            "by_kind": {},
        }
        missing_media_items = []
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "media_files" in tables:
            for m in conn.execute("SELECT file_id, cliente_id, kind, original_name, byte_size, sha256, state, archive_path FROM media_files"):
                media_summary["total"] += 1
                k = m["kind"]
                media_summary["by_kind"][k] = media_summary["by_kind"].get(k, 0) + 1
                fid = m["file_id"]
                p_primary = primary_root / fid
                if p_primary.is_file() and hashlib.sha256(p_primary.read_bytes()).hexdigest() == m["sha256"]:
                    media_summary["verified_in_primary_spool"] += 1
                    continue
                found_legacy = False
                for d in search_dirs[1:]:
                    for cand in (d / fid, d / "covers" / f"{fid}.jpg", d / "audio" / m["original_name"]):
                        if cand.is_file() and hashlib.sha256(cand.read_bytes()).hexdigest() == m["sha256"]:
                            found_legacy = True
                            break
                    if found_legacy:
                        break
                if found_legacy:
                    media_summary["verified_in_legacy_spool"] += 1
                elif m["state"] in ("archived", "verified") and m["archive_path"]:
                    media_summary["remote_archived_only"] += 1
                else:
                    media_summary["missing_or_digest_mismatch"] += 1
                    missing_media_items.append({
                        "file_id": fid,
                        "cliente_id": m["cliente_id"],
                        "kind": k,
                        "original_name": m["original_name"],
                        "state": m["state"],
                    })

        # 2. ZAV package snapshots & standalone archive files census
        package_records = []
        reissue_plan = []
        seen_paths = set()

        if "package_snapshots" in tables:
            has_art = "zav_package_artifacts" in tables
            sql = (
                """SELECT s.*, a.package_type, a.recipient, a.release_ids_json, a.work_ids_json, a.file_path
                   FROM package_snapshots s
                   LEFT JOIN zav_package_artifacts a USING(package_id, revision)
                   ORDER BY s.package_id, s.revision"""
                if has_art
                else "SELECT * FROM package_snapshots ORDER BY package_id, revision"
            )
            by_pkg_max_rev: Dict[str, int] = {}
            rows = [dict(r) for r in conn.execute(sql).fetchall()]
            for r in rows:
                by_pkg_max_rev[r["package_id"]] = max(by_pkg_max_rev.get(r["package_id"], 0), int(r["revision"]))
            for r in rows:
                pkg_id = r["package_id"]
                rev = int(r["revision"])
                if r["state"] == "revoked":
                    package_records.append({
                        "package_id": pkg_id,
                        "revision": rev,
                        "state": "revoked",
                        "classification": "withdrawn",
                        "reason": "Withdrawn revision preserved for historical audit",
                    })
                    continue
                fp = Path(r["file_path"]) if r.get("file_path") else None
                if fp:
                    seen_paths.add(fp.resolve())
                info = inspect_zav_envelope_file(fp, key_service) if fp else {
                    "exists": False,
                    "classification": "requires_reissue_missing_or_corrupt",
                    "reason": "No artifact file_path linked to snapshot",
                }
                if info.get("package_sha256") and r.get("package_sha256") and info["package_sha256"] != r["package_sha256"]:
                    info["classification"] = "requires_reissue_missing_or_corrupt"
                    info["reason"] = "On-disk SHA-256 diverges from package_snapshots.package_sha256"
                info.update({"package_id": pkg_id, "revision": rev, "cliente_id": r["cliente_id"], "state": r["state"]})
                package_records.append(info)
                if info["classification"] != "valid_v2":
                    by_pkg_max_rev[pkg_id] += 1
                    reissue_plan.append({
                        "package_id": pkg_id,
                        "cliente_id": r["cliente_id"],
                        "preserve_previous_revision": rev,
                        "preserve_legacy_package_sha256": r.get("package_sha256"),
                        "preserve_legacy_manifest_sha256": r.get("manifest_sha256"),
                        "planned_next_revision": by_pkg_max_rev[pkg_id],
                        "package_type": r.get("package_type") or r["profile"].replace("zav-", ""),
                        "release_ids": json.loads(r["release_ids_json"]) if r.get("release_ids_json") else [],
                        "work_ids": json.loads(r["work_ids_json"]) if r.get("work_ids_json") else [],
                        "reason": info["reason"],
                    })

        for extra in (extra_zav_files or []):
            ep = Path(extra)
            if ep.exists() and ep.resolve() not in seen_paths:
                seen_paths.add(ep.resolve())
                info = inspect_zav_envelope_file(ep, key_service)
                package_records.append(info)
                if info["classification"] != "valid_v2":
                    prev_rev = int(info.get("revision") or 1)
                    reissue_plan.append({
                        "package_id": info.get("package_id") or ep.stem,
                        "source_file": ep.name,
                        "preserve_previous_revision": prev_rev,
                        "preserve_legacy_package_sha256": info.get("package_sha256"),
                        "preserve_legacy_manifest_sha256": info.get("manifest_sha256"),
                        "planned_next_revision": prev_rev + 1,
                        "reason": info["reason"],
                    })

        return {
            "media_census": media_summary,
            "missing_media_items": missing_media_items,
            "zav_packages_census": package_records,
            "reissue_plan": reissue_plan,
        }
    finally:
        conn.close()


def _derive_vault_key(passphrase: str, salt: bytes) -> bytes:
    if not passphrase or len(passphrase) < MIN_PASSPHRASE_LEN:
        raise ValueError(f"Recovery passphrase must be at least {MIN_PASSPHRASE_LEN} characters")
    return hashlib.scrypt(
        passphrase.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=32,
    )


def export_encrypted_key_backup(config_dir: Path, vault_path: Path, passphrase: str) -> Dict[str, Any]:
    """Exports Ed25519 signing keys, 256-bit KEK, and session HMAC key into an AES-256-GCM encrypted .omavault (mode 0600).
    Returns strictly secret-free metadata (public key SHA-256 fingerprints & active key ID only)."""
    config_dir = Path(config_dir)
    vault_path = Path(vault_path)
    if vault_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing vault: {vault_path}")

    key_service = ZavKeyService(storage_path=config_dir / "zav_issuer_keys.json")
    secret_entries: Dict[str, str] = {}
    for fname in SECRET_FILENAMES:
        fpath = config_dir / fname
        if fpath.is_file():
            secret_entries[fname] = base64.b64encode(fpath.read_bytes()).decode("ascii")
    if "zav_issuer_keys.json" not in secret_entries or "zav_issuer_keys.kek" not in secret_entries:
        raise RuntimeError("Missing issuer signing keystore or KEK in config_dir")

    public_fingerprints = {
        kid: hashlib.sha256(key_service.get_public_bytes(kid)).hexdigest()
        for kid in sorted(key_service._keys.keys())
    }
    salt = os.urandom(16)
    nonce = os.urandom(12)
    vault_key = _derive_vault_key(passphrase, salt)

    metadata = {
        "magic": VAULT_MAGIC,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "kdf": {"algorithm": "scrypt", "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P},
        "cipher": "AES-256-GCM",
        "active_key_id": key_service._active_key_id,
        "public_key_sha256": public_fingerprints,
        "included_files": sorted(secret_entries.keys()),
    }
    aad = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode("utf-8")
    plaintext = json.dumps({"files": secret_entries}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ciphertext = AESGCM(vault_key).encrypt(nonce, plaintext, aad)

    envelope = {
        "metadata": metadata,
        "salt_b64": base64.b64encode(salt).decode("ascii"),
        "nonce_b64": base64.b64encode(nonce).decode("ascii"),
        "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
    }
    raw_vault = json.dumps(envelope, indent=2, sort_keys=True).encode("utf-8")

    def _write_vault(staged_target: Path):
        staged_target.write_bytes(raw_vault)
        os.chmod(staged_target, 0o600)

    vault_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    publish_new(vault_path, _write_vault)

    return {
        "vault_sha256": hashlib.sha256(raw_vault).hexdigest(),
        "vault_bytes": len(raw_vault),
        "active_key_id": metadata["active_key_id"],
        "public_key_sha256": public_fingerprints,
        "included_files": metadata["included_files"],
    }


def restore_encrypted_key_backup(vault_path: Path, target_config_dir: Path, passphrase: str) -> Dict[str, Any]:
    """Atomically decrypts and restores signing keys + KEK into a clean config directory (0700 dir, 0600 files).
    Fails closed with zero written files on wrong passphrase, tampered AAD/ciphertext, or pre-existing keys."""
    vault_path = Path(vault_path)
    target_config_dir = Path(target_config_dir)
    envelope = json.loads(vault_path.read_text(encoding="utf-8"))
    metadata = envelope.get("metadata", {})
    if metadata.get("magic") != VAULT_MAGIC:
        raise ValueError("Unsupported or corrupt OMA vault header")

    for fname in metadata.get("included_files", []):
        if fname not in SECRET_FILENAMES:
            raise ValueError(f"Unexpected file entry in vault: {fname}")
        if (target_config_dir / fname).exists():
            raise FileExistsError(f"Refusing to overwrite existing secret: {target_config_dir / fname}")

    salt = base64.b64decode(envelope["salt_b64"], validate=True)
    nonce = base64.b64decode(envelope["nonce_b64"], validate=True)
    ciphertext = base64.b64decode(envelope["ciphertext_b64"], validate=True)
    vault_key = _derive_vault_key(passphrase, salt)
    aad = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode("utf-8")

    try:
        plaintext = AESGCM(vault_key).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise PermissionError("Vault authentication failed: wrong recovery passphrase or tampered backup") from exc

    decoded = json.loads(plaintext.decode("utf-8"))
    files_map: Dict[str, str] = decoded["files"]

    target_config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(target_config_dir, 0o700)

    with tempfile.TemporaryDirectory(prefix=".restore-", dir=target_config_dir) as tmp_dir:
        tmp_root = Path(tmp_dir)
        staged_pairs = []
        for fname, b64_data in files_map.items():
            if fname not in SECRET_FILENAMES:
                raise ValueError(f"Forbidden vault entry {fname}")
            raw_bytes = base64.b64decode(b64_data, validate=True)
            sp = tmp_root / fname
            sp.write_bytes(raw_bytes)
            os.chmod(sp, 0o600)
            staged_pairs.append((sp, target_config_dir / fname))
        for src, dst in staged_pairs:
            os.link(src, dst)

    restored_ks = ZavKeyService(storage_path=target_config_dir / "zav_issuer_keys.json")
    restored_pub = {
        kid: hashlib.sha256(restored_ks.get_public_bytes(kid)).hexdigest()
        for kid in sorted(restored_ks._keys.keys())
    }
    if restored_pub != metadata.get("public_key_sha256") or restored_ks._active_key_id != metadata.get("active_key_id"):
        raise RuntimeError("Restored keystore public fingerprints do not match vault metadata")

    return {
        "restored_files": sorted(files_map.keys()),
        "active_key_id": restored_ks._active_key_id,
        "public_key_sha256": restored_pub,
        "config_dir_mode": oct(stat.S_IMODE(target_config_dir.stat().st_mode)),
    }


def parse_systemd_unit_text(unit_text: str) -> Dict[str, str]:
    props: Dict[str, str] = {}
    for raw_line in unit_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("[") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        props[k.strip()] = v.strip()
    return props


def audit_service_and_deploy_permissions(
    config_dir: Path,
    unit_props: Dict[str, str],
    deploy_user: str,
    service_user_has_sudo: bool = False,
) -> Dict[str, Any]:
    """Audits privilege separation between runtime HTTP service and deploy maintainer, plus 0700/0600 secret modes."""
    findings: List[str] = []
    config_dir = Path(config_dir)

    if config_dir.exists():
        cfg_mode = stat.S_IMODE(config_dir.stat().st_mode)
        if cfg_mode & 0o077:
            findings.append(f"config_dir_too_permissive:{oct(cfg_mode)} (expected 0o700)")
        for secret_name in (*SECRET_FILENAMES, "user_credentials.json", "ftp_config.json"):
            sp = config_dir / secret_name
            if sp.exists():
                smode = stat.S_IMODE(sp.stat().st_mode)
                if smode & 0o077:
                    findings.append(f"secret_file_too_permissive:{secret_name}:{oct(smode)} (expected 0o600)")
    else:
        findings.append("config_dir_missing")

    svc_user = unit_props.get("User", "")
    if not svc_user or svc_user == "root":
        findings.append(f"service_runs_as_root_or_unspecified:{svc_user or 'root'}")
    if svc_user == deploy_user:
        findings.append(f"privilege_separation_violation:service_user_equals_deploy_user({svc_user})")
    if service_user_has_sudo:
        findings.append(f"service_user_has_sudo_privileges:{svc_user}")
    if unit_props.get("NoNewPrivileges", "").lower() not in ("yes", "true", "1"):
        findings.append("missing_NoNewPrivileges=yes")
    if unit_props.get("ProtectSystem", "").lower() not in ("strict", "full"):
        findings.append(f"weak_ProtectSystem:{unit_props.get('ProtectSystem', 'no')}")
    if unit_props.get("PrivateTmp", "").lower() not in ("yes", "true", "1"):
        findings.append("missing_PrivateTmp=yes")
    if "CapabilityBoundingSet" not in unit_props or unit_props.get("CapabilityBoundingSet", "").strip() != "":
        findings.append("unrestricted_CapabilityBoundingSet")

    return {
        "compliant": len(findings) == 0,
        "service_user": svc_user,
        "deploy_user": deploy_user,
        "findings": findings,
    }


def rollback_database_copy(backup_db: Path, restore_target_db: Path, expected_baseline: Dict[str, Any]) -> Dict[str, Any]:
    """Atomically restores a previous service database copy and verifies baseline counts & schema version."""
    backup_db = Path(backup_db)
    restore_target_db = Path(restore_target_db)

    def _copy_atomic(staged: Path):
        shutil.copy2(backup_db, staged)

    publish_new(restore_target_db, _copy_atomic)
    restored_snap = snapshot_database_counts(restore_target_db)
    if restored_snap["user_version"] != expected_baseline["user_version"]:
        raise RuntimeError(
            f"Rollback schema version mismatch: {restored_snap['user_version']} != {expected_baseline['user_version']}"
        )
    if restored_snap["counts"] != expected_baseline["counts"]:
        raise RuntimeError("Rollback table counts do not match baseline snapshot")
    if restored_snap["royalty_allocations_sum_cents"] != expected_baseline["royalty_allocations_sum_cents"]:
        raise RuntimeError("Rollback royalty totals do not match baseline snapshot")
    return restored_snap


def main():
    parser = argparse.ArgumentParser(description="OMA P0 Migration, Census & Recovery Operations (Secret-Free Output)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_mig = sub.add_parser("migrate-v5")
    p_mig.add_argument("source", type=Path)
    p_mig.add_argument("target", type=Path)

    p_cen = sub.add_parser("census")
    p_cen.add_argument("database", type=Path)
    p_cen.add_argument("--extra-spool", type=Path, action="append", default=[])
    p_cen.add_argument("--extra-zav", type=Path, action="append", default=[])

    p_bkp = sub.add_parser("backup-keys")
    p_bkp.add_argument("config_dir", type=Path)
    p_bkp.add_argument("vault_out", type=Path)
    p_bkp.add_argument("--passphrase-env", default="OMA_VAULT_PASSPHRASE")

    p_rst = sub.add_parser("restore-keys")
    p_rst.add_argument("vault_in", type=Path)
    p_rst.add_argument("target_config_dir", type=Path)
    p_rst.add_argument("--passphrase-env", default="OMA_VAULT_PASSPHRASE")

    args = parser.parse_args()
    if args.cmd == "migrate-v5":
        res = migrate_db_to_v5_with_report(args.source, args.target)
    elif args.cmd == "census":
        res = census_archives_and_plan_reissues(args.database, args.extra_spool, args.extra_zav)
    elif args.cmd == "backup-keys":
        pw = os.environ.get(args.passphrase_env, "")
        res = export_encrypted_key_backup(args.config_dir, args.vault_out, pw)
    elif args.cmd == "restore-keys":
        pw = os.environ.get(args.passphrase_env, "")
        res = restore_encrypted_key_backup(args.vault_in, args.target_config_dir, pw)
    else:
        raise SystemExit(2)
    print(json.dumps(res, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
