#!/usr/bin/env python3
"""
OMA ZAV Free Desktop Player & Verifier (macOS · Windows · Linux).
Self-contained cross-platform player using ONLY Python stdlib + cryptography:
  - Installs & verifies trusted OMA Ed25519 public keys (zero private keys).
  - Opens .zav / .zavlight / .zavdelta offline (public verified view) or online.
  - Checks latest revision on open, resumes interrupted downloads via HTTP Range
    in bounded 256 KiB chunks, and automatically creates managed copies when
    opening archives located on read-only media/filesystems.
  - Halts playback & purges cached keys immediately on revocation, expiry, or network loss.
"""
import argparse
import base64
from dataclasses import asdict
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import struct
import sys
import tempfile
import time
import tracemalloc
from typing import Any, Dict, List, Optional, Set, Tuple
import urllib.error
import urllib.parse
import urllib.request
from zipfile import BadZipFile, ZipFile

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

CHUNK_SIZE = 256 * 1024  # 256 KiB bounded streaming I/O


def default_storage_dir() -> Path:
    sys_name = platform.system().lower()
    home = Path.home()
    if sys_name == "darwin":
        return home / "Library" / "Application Support" / "OMA-ZAV-Player"
    if sys_name == "windows":
        base = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        return base / "OMA-ZAV-Player"
    xdg = Path(os.environ.get("XDG_DATA_HOME") or (home / ".local" / "share"))
    return xdg / "oma-zav-player"


def hash_file_chunked(path: Path, chunk_size: int = CHUNK_SIZE) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            buf = fh.read(chunk_size)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def is_read_only_path(path: Path) -> bool:
    p = Path(path)
    try:
        if p.exists():
            if not (p.stat().st_mode & stat.S_IWUSR) or not os.access(p, os.W_OK):
                return True
        if p.parent.exists():
            if not (p.parent.stat().st_mode & stat.S_IWUSR) or not os.access(p.parent, os.W_OK):
                return True
    except OSError:
        return True
    return False


def load_trusted_keys(keys_path: Path) -> Dict[str, bytes]:
    p = Path(keys_path)
    if not p.is_file():
        return {}
    raw = json.loads(p.read_text(encoding="utf-8"))
    out: Dict[str, bytes] = {}
    for kid, meta in (raw.get("keys") or {}).items():
        if meta.get("is_revoked"):
            continue
        pub = base64.b64decode(meta["public_key_b64"])
        if len(pub) == 32:
            out[kid] = pub
    return out


def load_player_config(
    config_path: Optional[Path] = None,
    storage_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Loads installed player_config.json independently of the current working directory.
    Resolution priority:
      1) Explicit --config path (if provided and exists),
      2) Installed player_config.json next to zav_player.py (__file__.parent),
      3) User storage_dir/player_config.json.
    Never reads secrets or private keys; only extracts public server endpoint defaults."""
    candidates = []
    if config_path is not None:
        candidates.append(Path(config_path))
    candidates.append(Path(__file__).resolve().parent / "player_config.json")
    if storage_dir is not None:
        candidates.append(Path(storage_dir) / "player_config.json")

    for cand in candidates:
        try:
            if cand.is_file():
                raw = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    srv = (raw.get("default_server_url") or "").strip() or None
                    return {
                        "config_path": str(cand),
                        "default_server_url": srv,
                    }
        except Exception:
            continue
    return {"config_path": None, "default_server_url": None}


def install_trusted_keys_from_server(server_url: str, keys_path: Path, timeout: float = 15.0) -> Dict[str, Any]:
    url = server_url.rstrip("/") + "/api/zav/public/keys"
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    safe_keys = {}
    for kid, meta in (payload.get("keys") or {}).items():
        safe_keys[kid] = {
            "key_id": kid,
            "algorithm": meta.get("algorithm", "Ed25519"),
            "public_key_b64": meta["public_key_b64"],
            "public_key_hex": meta.get("public_key_hex") or base64.b64decode(meta["public_key_b64"]).hex(),
            "created_at": meta.get("created_at"),
            "is_revoked": bool(meta.get("is_revoked", False)),
            "revoked_at": meta.get("revoked_at"),
            "revocation_reason": meta.get("revocation_reason"),
        }
    clean = {
        "schema": "oma.trusted_public_keys.v1",
        "active_key_id": payload.get("active_key_id"),
        "keys": safe_keys,
    }
    keys_path = Path(keys_path)
    keys_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = keys_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(clean, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, keys_path)
    return {
        "installed_path": str(keys_path),
        "active_key_id": clean["active_key_id"],
        "trusted_key_count": sum(1 for v in safe_keys.values() if not v["is_revoked"]),
    }


def verify_zav_archive_chunked(archive_path: Path, trusted_keys: Dict[str, bytes]) -> Dict[str, Any]:
    """Verifies v2 ZAV envelope signature & every entry digest using bounded chunked streaming."""
    try:
        with ZipFile(archive_path, "r") as zf:
            manifest_bytes = zf.read("manifest.json")
            manifest = json.loads(manifest_bytes)
            header = json.loads(zf.read("header.json"))
            sig = zf.read("signature.sig")
            kid = header.get("key_id", "")
            if kid not in trusted_keys:
                return {
                    "is_valid": False,
                    "key_id": kid,
                    "diagnostics": f"Untrusted or revoked issuer key '{kid}'",
                    "meta": header,
                    "manifest": manifest,
                }
            try:
                Ed25519PublicKey.from_public_bytes(trusted_keys[kid]).verify(sig, manifest_bytes)
            except (InvalidSignature, ValueError):
                return {
                    "is_valid": False,
                    "key_id": kid,
                    "diagnostics": "Invalid Ed25519 cryptographic signature",
                    "meta": header,
                    "manifest": manifest,
                }
            integrity = manifest.get("archive_integrity", {})
            inventory = integrity.get("entries", {})
            expected_header = dict(
                integrity.get("header", {}),
                manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
            )
            names = zf.namelist()
            metadata = {"manifest.json", "signature.sig", "header.json"}
            valid = (
                integrity.get("version") == 2
                and header == expected_header
                and len(names) == len(set(names))
                and set(names) == metadata | set(inventory)
                and not metadata.intersection(inventory)
            )
            if valid:
                for name, expected_hex in inventory.items():
                    h = hashlib.sha256()
                    with zf.open(name, "r") as part:
                        while True:
                            buf = part.read(CHUNK_SIZE)
                            if not buf:
                                break
                            h.update(buf)
                    if h.hexdigest() != expected_hex:
                        valid = False
                        break
            return {
                "is_valid": valid,
                "key_id": kid,
                "diagnostics": "Valid cryptographic signature and v2 chunked archive integrity"
                if valid
                else "Archive integrity mismatch or legacy envelope; reissue required",
                "meta": header,
                "manifest": manifest,
            }
    except (BadZipFile, KeyError, ValueError, OSError) as exc:
        return {
            "is_valid": False,
            "key_id": "",
            "diagnostics": f"Corrupted or tampered archive: {exc}",
            "meta": {},
            "manifest": {"package_id": Path(archive_path).stem, "revision": 0},
        }


def _archive_master_entries(archive_path: Path) -> list:
    try:
        with ZipFile(archive_path, "r") as zf:
            return sorted(n for n in zf.namelist() if n.startswith("masters/") and n.endswith(".enc"))
    except (BadZipFile, OSError):
        return []


def _atomic_copy_file(src: Path, dst: Path):
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False) as staged:
        tmp_swap = Path(staged.name)
        try:
            with src.open("rb") as src_fh:
                shutil.copyfileobj(src_fh, staged, length=CHUNK_SIZE)
            staged.flush()
            os.fsync(staged.fileno())
        except BaseException:
            tmp_swap.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp_swap, dst)
    finally:
        tmp_swap.unlink(missing_ok=True)


def _atomic_write_json(path: Path, data: Dict[str, Any]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as tmp:
        tmp_path = Path(tmp.name)
        try:
            json.dump(data, tmp, indent=2, sort_keys=True)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


PUBLIC_MANIFEST_KEYS = (
    "package_id",
    "revision",
    "previous_revision",
    "profile",
    "issuer",
    "issued_at",
    "identities",
    "releases",
    "recordings",
    "works",
    "recording_works",
    "credits",
    "dsp_links",
    "authorized_covers",
    "artwork",
    "cover_art",
)


def _extract_public_manifest(manifest: Dict[str, Any]) -> Dict[str, Any]:
    return {k: manifest[k] for k in PUBLIC_MANIFEST_KEYS if k in manifest}


def _merge_delta_manifest(base_manifest: Dict[str, Any], delta_manifest: Dict[str, Any]) -> Dict[str, Any]:
    """Applies verified Delta public metadata (revision, title/releases, recordings, works,
    credits, authorized_covers/artwork, dsp_links, identities) over the base Full manifest."""
    merged = dict(base_manifest)
    for k in PUBLIC_MANIFEST_KEYS:
        if k in delta_manifest:
            merged[k] = delta_manifest[k]
    return merged


def _inspect_image_bytes(raw: bytes) -> Dict[str, Any]:
    """Validates and decodes public cover image bytes offline without network or catalog access.
    Supports JPEG and PNG via pure-Python parser, plus full pixel decode when Pillow is installed."""
    if not raw or len(raw) < 24:
        return {"is_valid": False, "format": None, "width": 0, "height": 0, "diagnostics": "Empty or truncated image"}

    fmt = None
    width = 0
    height = 0

    if raw[:2] == b"\xff\xd8":
        # JPEG: verify EOI marker and parse SOF segment for width/height
        if b"\xff\xd9" not in raw:
            return {"is_valid": False, "format": "JPEG", "width": 0, "height": 0, "diagnostics": "JPEG missing EOI marker"}
        idx = 2
        n = len(raw)
        while idx + 4 <= n:
            if raw[idx] != 0xFF:
                idx += 1
                continue
            while idx < n and raw[idx] == 0xFF:
                idx += 1
            if idx >= n:
                break
            marker = raw[idx]
            idx += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if idx + 2 > n:
                break
            seg_len = struct.unpack(">H", raw[idx:idx + 2])[0]
            if seg_len < 2 or idx + seg_len > n:
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if seg_len >= 7:
                    height, width = struct.unpack(">HH", raw[idx + 3:idx + 7])
                    fmt = "JPEG"
                    break
            idx += seg_len
    elif raw[:8] == b"\x89PNG\r\n\x1a\n" and raw[12:16] == b"IHDR":
        width, height = struct.unpack(">II", raw[16:24])
        fmt = "PNG"
    else:
        return {"is_valid": False, "format": None, "width": 0, "height": 0, "diagnostics": "Unsupported image header"}

    if not fmt or width <= 0 or height <= 0:
        return {"is_valid": False, "format": fmt, "width": width, "height": height, "diagnostics": "Invalid image dimensions"}

    # Full pixel decode verification when Pillow is available
    try:
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as im:
            im.load()
            width, height = im.size
            fmt = im.format or fmt
    except ImportError:
        pass
    except Exception as exc:
        return {"is_valid": False, "format": fmt, "width": 0, "height": 0, "diagnostics": f"Image decode failed: {exc}"}

    return {"is_valid": True, "format": fmt, "width": int(width), "height": int(height), "diagnostics": "OK"}


def _copy_state_dir(pkg_dir: Path, archive_path: Path) -> Path:
    """Per-copy state directory keyed by canonical resolved file path so rolling back
    or updating one file NEVER overrides another explicitly opened copy of the same package_id."""
    resolved = str(Path(archive_path).resolve())
    copy_key = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:24]
    return pkg_dir / "copies" / copy_key


def _load_learned_revocations(pkg_dir: Path) -> Dict[str, Set[str]]:
    """Loads artwork revocations previously learned from OMA for this package_id in this profile."""
    rev_file = pkg_dir / "revocations.json"
    if not rev_file.is_file():
        return {"file_ids": set(), "sha256s": set()}
    try:
        data = json.loads(rev_file.read_text(encoding="utf-8"))
        return {
            "file_ids": {str(x).strip() for x in (data.get("revoked_artwork_file_ids") or []) if str(x).strip()},
            "sha256s": {str(x).strip().lower() for x in (data.get("revoked_artwork_sha256s") or []) if str(x).strip()},
        }
    except (OSError, ValueError):
        return {"file_ids": set(), "sha256s": set()}


def _record_learned_revocations(pkg_dir: Path, file_ids: Set[str], sha256s: Set[str]) -> None:
    """Persists artwork revocations learned online from OMA so subsequent offline reopens in
    the SAME profile continue to suppress the revoked cover (while never-reconnected offline
    profiles keep their historical archive unchanged)."""
    clean_fids = {str(x).strip() for x in file_ids if str(x).strip()}
    clean_shas = {str(x).strip().lower() for x in sha256s if str(x).strip()}
    if not clean_fids and not clean_shas:
        return
    existing = _load_learned_revocations(pkg_dir)
    merged_fids = sorted(existing["file_ids"] | clean_fids)
    merged_shas = sorted(existing["sha256s"] | clean_shas)
    rev_file = pkg_dir / "revocations.json"
    rev_file.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(rev_file, {
        "revoked_artwork_file_ids": merged_fids,
        "revoked_artwork_sha256s": merged_shas,
    })


def _extract_required_base_full(
    delta_manifest: Dict[str, Any],
    status_info: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Resolves the required Full base archive (revision + package_sha256) bound to a Delta.
    Returns (required_base_dict_or_None, source) where source is one of:
    'signed', 'signed_none', 'oma_resolved', 'unconfirmed'."""
    if "required_base_full" in delta_manifest:
        rbf = delta_manifest.get("required_base_full")
        if isinstance(rbf, dict) and rbf.get("revision") is not None and rbf.get("package_sha256"):
            return (
                {
                    "revision": int(rbf["revision"]),
                    "package_sha256": str(rbf["package_sha256"]).strip().lower(),
                    "byte_size": int(rbf["byte_size"]) if rbf.get("byte_size") is not None else None,
                },
                "signed",
            )
        return (None, "signed_none")
    if status_info and status_info.get("required_base_full_revision") is not None and status_info.get("required_base_full_sha256"):
        return (
            {
                "revision": int(status_info["required_base_full_revision"]),
                "package_sha256": str(status_info["required_base_full_sha256"]).strip().lower(),
                "byte_size": (
                    int(status_info["required_base_full_byte_size"])
                    if status_info.get("required_base_full_byte_size") is not None
                    else None
                ),
            },
            "oma_resolved",
        )
    return (None, "unconfirmed")


def _sync_public_covers(
    archive_path: Path,
    active_delta_path: Optional[Path],
    active_manifest: Dict[str, Any],
    copy_dir: Path,
    revoked_cover_shas: Optional[Set[str]] = None,
    revoked_cover_file_ids: Optional[Set[str]] = None,
    revocation_source: str = "online",
) -> List[Dict[str, Any]]:
    """Extracts and verifies authorized embedded public cover images for offline viewing.
    Clears stale extracted covers first so rollbacks cleanly revert the image on disk.
    Suppresses any cover whose specific file_id or sha256 has been revoked (either live
    online or previously learned from OMA in this profile), without affecting replacement
    covers issued for the same release_id."""
    covers_dir = copy_dir / "public_covers"
    if covers_dir.exists():
        for old in covers_dir.iterdir():
            if old.is_file():
                old.unlink(missing_ok=True)

    cover_specs = list(active_manifest.get("authorized_covers") or [])
    if not cover_specs:
        return []

    rev_shas = {s.strip().lower() for s in (revoked_cover_shas or set()) if s}
    rev_fids = {f.strip() for f in (revoked_cover_file_ids or set()) if f}

    source_candidates: List[Path] = []
    if active_delta_path and Path(active_delta_path).is_file():
        source_candidates.append(Path(active_delta_path))
    if Path(archive_path).is_file():
        source_candidates.append(Path(archive_path))

    results: List[Dict[str, Any]] = []
    for spec in cover_specs:
        rel_id = spec.get("release_id") or spec.get("entity_id")
        ent_type = spec.get("entity_type") or "release"
        file_id = (spec.get("file_id") or "").strip()
        expected_sha = (spec.get("sha256") or "").strip().lower()
        arc_entry = (spec.get("archive_entry") or "").strip()
        is_auth = bool(spec.get("authorized"))
        is_omitted_rev = bool(spec.get("omitted_due_to_revocation"))

        is_revoked_match = (
            (bool(file_id) and file_id in rev_fids)
            or (bool(expected_sha) and expected_sha in rev_shas)
        )

        if is_revoked_match or is_omitted_rev:
            results.append({
                "entity_type": ent_type,
                "entity_id": rel_id,
                "release_id": rel_id,
                "file_id": file_id or None,
                "sha256": expected_sha or None,
                "authorized": False,
                "revoked": True,
                "revocation_source": "omitted" if is_omitted_rev else revocation_source,
                "embedded": False,
                "available_offline": False,
                "verified_offline": False,
                "extracted_path": None,
                "diagnostics": (
                    "Artwork omitted in replacement revision following revocation"
                    if is_omitted_rev
                    else (
                        "Artwork authorization previously revoked by OMA (remembered locally); public display suppressed"
                        if revocation_source == "cached_from_oma"
                        else "Artwork authorization revoked online; public display suppressed pending replacement revision"
                    )
                ),
            })
            continue

        if not is_auth:
            results.append({
                "entity_type": ent_type,
                "entity_id": rel_id,
                "release_id": rel_id,
                "sha256": expected_sha or None,
                "authorized": False,
                "revoked": False,
                "embedded": False,
                "available_offline": False,
                "verified_offline": False,
                "extracted_path": None,
                "diagnostics": "Artwork not authorized for public offline display",
            })
            continue

        if not arc_entry:
            # Legacy archive with reference-only metadata (no embedded cover bytes)
            results.append({
                "entity_type": ent_type,
                "entity_id": rel_id,
                "release_id": rel_id,
                "sha256": expected_sha or None,
                "authorized": True,
                "embedded": False,
                "available_offline": False,
                "verified_offline": False,
                "extracted_path": None,
                "diagnostics": "Legacy reference-only cover entry (no embedded image bytes in archive)",
            })
            continue

        raw_img = None
        source_archive = None
        for cand in source_candidates:
            try:
                with ZipFile(cand, "r") as zf:
                    if arc_entry in zf.namelist():
                        raw_img = zf.read(arc_entry)
                        source_archive = cand
                        break
            except (BadZipFile, KeyError, OSError):
                continue

        if raw_img is None:
            results.append({
                "entity_type": ent_type,
                "entity_id": rel_id,
                "release_id": rel_id,
                "archive_entry": arc_entry,
                "sha256": expected_sha or None,
                "authorized": True,
                "embedded": False,
                "available_offline": False,
                "verified_offline": False,
                "extracted_path": None,
                "diagnostics": f"Embedded cover entry '{arc_entry}' not present in archive",
            })
            continue

        actual_sha = hashlib.sha256(raw_img).hexdigest()
        if expected_sha and actual_sha != expected_sha:
            raise ValueError(f"Embedded cover SHA-256 mismatch for {rel_id}: {actual_sha} != {expected_sha}")

        img_info = _inspect_image_bytes(raw_img)
        if not img_info["is_valid"]:
            raise ValueError(f"Embedded cover decode failed for {rel_id}: {img_info['diagnostics']}")

        covers_dir.mkdir(parents=True, exist_ok=True)
        out_name = Path(arc_entry).name
        dest_path = covers_dir / out_name
        with tempfile.NamedTemporaryFile(dir=covers_dir, delete=False) as tmp:
            tmp_p = Path(tmp.name)
            try:
                tmp.write(raw_img)
                tmp.flush()
                os.fsync(tmp.fileno())
            except BaseException:
                tmp_p.unlink(missing_ok=True)
                raise
        try:
            os.replace(tmp_p, dest_path)
        finally:
            tmp_p.unlink(missing_ok=True)

        results.append({
            "entity_type": ent_type,
            "entity_id": rel_id,
            "release_id": rel_id,
            "archive_entry": arc_entry,
            "source_archive": str(source_archive),
            "extracted_path": str(dest_path),
            "sha256": actual_sha,
            "bytes": len(raw_img),
            "format": img_info["format"],
            "width": img_info["width"],
            "height": img_info["height"],
            "authorized": True,
            "embedded": True,
            "available_offline": True,
            "verified_offline": True,
        })

    return results


def _archive_full_snapshot(src_full: Path, pkg_dir: Path, rev: int, expected_sha: str) -> Path:
    """Persists an immutable local copy of a Full archive under package_state/<hash>/fulls/rev<N>.zav
    so subsequent Full upgrades NEVER destroy an earlier Full base required by rollback."""
    fulls_dir = pkg_dir / "fulls"
    fulls_dir.mkdir(parents=True, exist_ok=True)
    snap_path = fulls_dir / f"rev{int(rev)}.zav"
    if snap_path.is_file():
        try:
            if hash_file_chunked(snap_path) == expected_sha:
                return snap_path
        except OSError:
            pass
    _atomic_copy_file(src_full, snap_path)
    return snap_path


def _build_initial_full_history_entry(
    src_full: Path, pkg_dir: Path, rev: int, sha: str
) -> Dict[str, Any]:
    snap_path = _archive_full_snapshot(src_full, pkg_dir, rev, sha)
    return {
        "revision": int(rev),
        "archive_path": str(snap_path),
        "sha256": sha,
        "kind": "base_full",
        "base_full_revision": int(rev),
        "base_full_path": str(snap_path),
        "base_full_sha256": sha,
    }


def _download_and_verify_archive(
    server_url: str,
    dl_path: str,
    part_path: Path,
    hdrs: Dict[str, str],
    trusted: Dict[str, Ed25519PublicKey],
    pkg_id: str,
    target_rev: int,
    expected_sha: Optional[str],
    expected_byte_size: Optional[int],
    local_rev: int,
    interrupt_after_bytes: Optional[int] = None,
    controlled_update_errors: bool = False,
    check_status_after: bool = True,
    require_current_status: bool = True,
) -> Dict[str, Any]:
    """Downloads a single ZAV archive with HTTP Range resume (zero 416 loop) and performs
    strict pre-swap cryptographic verification (digest + Ed25519 signature + package_id +
    revision + optional live status check). Never modifies user files."""
    header_sha = None
    download_ok = False
    reused_verified_part = False
    resume_meta = None
    err_status = None
    err_http = None
    err_diag = None
    requires_auth = False

    existing = part_path.stat().st_size if part_path.is_file() else 0
    if existing > 0 and expected_byte_size is not None and existing >= expected_byte_size:
        if existing == expected_byte_size and expected_sha and hash_file_chunked(part_path) == expected_sha:
            reused_verified_part = True
            download_ok = True
            resume_meta = {"http_status": 200, "resumed_from": existing, "written": 0, "reused_verified_part": True}
        else:
            part_path.unlink(missing_ok=True)
            existing = 0

    if not reused_verified_part:
        for attempt in range(2):
            dl_hdrs = dict(hdrs)
            if existing > 0:
                dl_hdrs["Range"] = f"bytes={existing}-"
            req_dl = urllib.request.Request(f"{server_url.rstrip('/')}{dl_path}", headers=dl_hdrs)
            try:
                with urllib.request.urlopen(req_dl, timeout=30.0) as resp:
                    header_sha = (resp.headers.get("X-Package-SHA256") or "").strip().lower() or None
                    cl_raw = (resp.headers.get("Content-Length") or "").strip()
                    expected_resp_len = int(cl_raw) if cl_raw.isdigit() else None
                    mode = "ab" if (resp.status == 206 and existing > 0) else "wb"
                    if mode == "wb":
                        existing = 0
                    written = 0
                    truncated_exc: Optional[Exception] = None
                    with part_path.open(mode) as out_fh:
                        try:
                            while True:
                                to_read = CHUNK_SIZE
                                if interrupt_after_bytes is not None:
                                    rem = interrupt_after_bytes - written
                                    if rem <= 0:
                                        out_fh.flush()
                                        os.fsync(out_fh.fileno())
                                        raise InterruptedError(f"Interrupted at {existing + written} bytes")
                                    to_read = min(to_read, rem)
                                buf = resp.read(to_read)
                                if not buf:
                                    break
                                out_fh.write(buf)
                                written += len(buf)
                        except http.client.IncompleteRead as inc_exc:
                            if inc_exc.partial:
                                out_fh.write(inc_exc.partial)
                                written += len(inc_exc.partial)
                            truncated_exc = inc_exc
                        out_fh.flush()
                        os.fsync(out_fh.fileno())
                    resume_meta = {"http_status": resp.status, "resumed_from": existing, "written": written}
                    total_on_disk = part_path.stat().st_size if part_path.is_file() else 0
                    is_incomplete = (
                        (truncated_exc is not None)
                        or (expected_resp_len is not None and written < expected_resp_len)
                        or (expected_byte_size is not None and total_on_disk < expected_byte_size)
                    )
                    if is_incomplete:
                        err_status = "transfer_incomplete"
                        err_diag = (
                            f"Incomplete transfer for revision {target_rev}: received {written} bytes "
                            f"(total on disk {total_on_disk}, expected {expected_byte_size or expected_resp_len}). "
                            f"Retaining verified local revision {local_rev}; partial file preserved for resume."
                        )
                        download_ok = False
                    else:
                        download_ok = True
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 416 and existing > 0 and attempt == 0:
                    part_path.unlink(missing_ok=True)
                    existing = 0
                    continue
                part_path.unlink(missing_ok=True)
                raw_err = exc.read().decode("utf-8", errors="replace")
                try:
                    err_obj = json.loads(raw_err)
                    err_msg = err_obj.get("error") or raw_err
                    err_code = err_obj.get("code")
                except Exception:
                    err_msg = raw_err
                    err_code = None
                err_http = exc.code
                if err_code == "ARTWORK_REVOKED_DISTRIBUTION_HALTED":
                    err_status = "artwork_revoked_distribution_halted"
                    err_diag = err_msg
                elif exc.code in (401, 403):
                    requires_auth = True
                    err_status = "authorization_denied"
                    err_diag = (
                        f"Download of revision {target_rev} denied (HTTP {exc.code}): "
                        f"{err_msg}. Retaining verified local revision {local_rev}."
                    )
                elif exc.code == 410:
                    err_status = "target_withdrawn"
                    err_diag = (
                        f"Target revision {target_rev} was withdrawn (HTTP 410): {err_msg}. "
                        f"Retaining verified local revision {local_rev}."
                    )
                elif exc.code >= 500:
                    err_status = "service_unreachable"
                    err_diag = (
                        f"OMA service returned HTTP {exc.code} during download of revision {target_rev}. "
                        f"Retaining verified local revision {local_rev}."
                    )
                else:
                    err_status = "update_download_error"
                    err_diag = (
                        f"Download of revision {target_rev} failed (HTTP {exc.code}): {err_msg}. "
                        f"Retaining verified local revision {local_rev}."
                    )
                break
            except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException) as exc:
                err_status = "service_unreachable"
                err_diag = (
                    f"OMA service became unreachable during download of revision {target_rev}: {exc}. "
                    f"Retaining verified local revision {local_rev}."
                )
                break

    if not download_ok:
        return {
            "ok": False,
            "status": err_status or "update_download_error",
            "http_status": err_http,
            "requires_auth": requires_auth,
            "diagnostics": err_diag,
            "resume": resume_meta,
        }

    def _fail_int(msg: str):
        part_path.unlink(missing_ok=True)
        if not controlled_update_errors:
            raise ValueError(msg)
        return {
            "ok": False,
            "status": "integrity_failed",
            "http_status": None,
            "requires_auth": False,
            "diagnostics": f"{msg}. Retaining verified local revision {local_rev}.",
            "resume": resume_meta,
        }

    actual_sha = hash_file_chunked(part_path)
    if expected_sha and actual_sha != expected_sha:
        return _fail_int(f"Downloaded update SHA-256 mismatch against status: {actual_sha} != {expected_sha}")
    if header_sha and actual_sha != header_sha:
        return _fail_int(f"Downloaded update SHA-256 mismatch against header: {actual_sha} != {header_sha}")

    ver_new = verify_zav_archive_chunked(part_path, trusted)
    if (
        not ver_new["is_valid"]
        or ver_new["manifest"].get("package_id") != pkg_id
        or int(ver_new["manifest"].get("revision", -1)) != target_rev
    ):
        return _fail_int("Downloaded update failed package_id, revision, or signature verification")

    status_after = None
    if check_status_after:
        qs_after = urllib.parse.urlencode({"package_id": pkg_id, "client_revision": str(target_rev)})
        req_after = urllib.request.Request(f"{server_url.rstrip('/')}/api/zav/public/status?{qs_after}", headers=hdrs)
        try:
            with urllib.request.urlopen(req_after, timeout=15.0) as resp_after:
                status_after = json.loads(resp_after.read().decode("utf-8"))
        except urllib.error.HTTPError as exc_after:
            part_path.unlink(missing_ok=True)
            return {
                "ok": False,
                "status": "service_unreachable" if exc_after.code >= 500 else "update_download_error",
                "http_status": exc_after.code,
                "requires_auth": False,
                "diagnostics": (
                    f"Final status verification for revision {target_rev} failed (HTTP {exc_after.code}); "
                    f"retaining verified local revision {local_rev}."
                ),
                "resume": resume_meta,
            }
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException) as exc_after:
            part_path.unlink(missing_ok=True)
            return {
                "ok": False,
                "status": "service_unreachable",
                "http_status": None,
                "requires_auth": False,
                "diagnostics": (
                    f"Final status verification for revision {target_rev} unreachable ({exc_after}); "
                    f"retaining verified local revision {local_rev}."
                ),
                "resume": resume_meta,
            }

        if status_after.get("is_revoked") or status_after.get("status") == "revoked":
            part_path.unlink(missing_ok=True)
            msg_wd = f"Target revision {target_rev} was withdrawn before swap (status={status_after.get('status')})"
            if not controlled_update_errors:
                raise ValueError(msg_wd)
            return {
                "ok": False,
                "status": "target_withdrawn",
                "http_status": None,
                "requires_auth": False,
                "diagnostics": f"{msg_wd}. Retaining verified local revision {local_rev}.",
                "resume": resume_meta,
            }
        if require_current_status and status_after.get("status") != "current":
            part_path.unlink(missing_ok=True)
            msg_nc = f"Target revision {target_rev} is no longer current (status={status_after.get('status')})"
            if not controlled_update_errors:
                raise ValueError(msg_nc)
            return {
                "ok": False,
                "status": "target_superseded",
                "http_status": None,
                "requires_auth": False,
                "diagnostics": f"{msg_nc}. Retaining verified local revision {local_rev}.",
                "resume": resume_meta,
            }
        if not require_current_status and status_after.get("status") not in ("current", "update_available"):
            part_path.unlink(missing_ok=True)
            msg_inv = f"Required base revision {target_rev} unrecognized (status={status_after.get('status')})"
            if not controlled_update_errors:
                raise ValueError(msg_inv)
            return {
                "ok": False,
                "status": "target_withdrawn",
                "http_status": None,
                "requires_auth": False,
                "diagnostics": f"{msg_inv}. Retaining verified local revision {local_rev}.",
                "resume": resume_meta,
            }

    return {
        "ok": True,
        "actual_sha": actual_sha,
        "ver_new": ver_new,
        "status_after": status_after,
        "resume": resume_meta,
    }


def rollback_package(
    archive_path: Path,
    storage_dir: Path,
    keys_path: Optional[Path] = None,
    controlled_errors: bool = False,
) -> Dict[str, Any]:
    """Rolls back the latest applied revision (Delta or Full) for THIS specific copy while
    verifying BOTH the target base Full and target Delta (if any) BEFORE changing any state
    or file on disk. Isolated per copy path so rolling back copy A never affects copy B."""
    archive_path = Path(archive_path)
    storage_dir = Path(storage_dir)

    def _fail(status_code: str, msg: str, active_rev: Optional[int] = None) -> Dict[str, Any]:
        if not controlled_errors:
            raise ValueError(msg)
        return {
            "rolled_back": False,
            "status": status_code,
            "error": msg,
            "active_revision": active_rev,
            "file_path": str(archive_path),
        }

    try:
        with ZipFile(archive_path, "r") as zf:
            opened_manifest = json.loads(zf.read("manifest.json"))
    except (BadZipFile, KeyError, ValueError, OSError) as exc:
        return _fail("rollback_failed", f"Cannot inspect archive for rollback: {exc}")

    pkg_id = opened_manifest["package_id"]
    safe_id = hashlib.sha256(pkg_id.encode("utf-8")).hexdigest()
    pkg_dir = storage_dir / "package_state" / safe_id
    copy_dir = _copy_state_dir(pkg_dir, archive_path)
    state_file = copy_dir / "state.json"
    if not state_file.is_file():
        return _fail("rollback_unavailable", f"No revision history recorded for {pkg_id} at {archive_path}", int(opened_manifest["revision"]))

    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return _fail("rollback_failed", f"Corrupted revision state for {pkg_id}: {exc}")

    cur_active_rev = int(state.get("active_revision") or opened_manifest["revision"])
    history = list(state.get("history") or [])
    if len(history) < 2:
        return _fail(
            "rollback_unavailable",
            f"Already at base revision {state.get('base_full_revision', cur_active_rev)} for {pkg_id}",
            cur_active_rev,
        )

    removed = history[-1]
    prev = history[-2]
    new_history = history[:-1]

    target_base_str = prev.get("base_full_path") or (
        prev.get("archive_path") if prev.get("kind") in ("base_full", "full") else state.get("base_full_path")
    )
    target_base_sha = prev.get("base_full_sha256") or (
        prev.get("sha256") if prev.get("kind") in ("base_full", "full") else state.get("base_full_sha256")
    )
    target_base_rev = int(prev.get("base_full_revision") or (
        prev.get("revision") if prev.get("kind") in ("base_full", "full") else state.get("base_full_revision") or 1
    ))

    if not target_base_str or not target_base_sha:
        return _fail("rollback_failed", f"Missing base Full metadata for revision {prev.get('revision')}", cur_active_rev)

    target_base_path = Path(target_base_str)
    if not target_base_path.is_file():
        return _fail(
            "rollback_failed",
            f"Previous base Full archive missing on disk ({target_base_path}); retaining revision {cur_active_rev}",
            cur_active_rev,
        )
    if hash_file_chunked(target_base_path) != target_base_sha:
        return _fail(
            "rollback_integrity_failed",
            f"Base Full archive digest mismatch during rollback to revision {prev.get('revision')}; retaining revision {cur_active_rev}",
            cur_active_rev,
        )

    trusted = load_trusted_keys(keys_path) if keys_path else {}
    if trusted:
        base_ver = verify_zav_archive_chunked(target_base_path, trusted)
        if not base_ver["is_valid"] or base_ver["manifest"].get("package_id") != pkg_id:
            return _fail(
                "rollback_integrity_failed",
                f"Base Full archive cryptographic verification failed: {base_ver['diagnostics']}; retaining revision {cur_active_rev}",
                cur_active_rev,
            )
        base_manifest = base_ver["manifest"]
    else:
        try:
            with ZipFile(target_base_path, "r") as zf:
                base_manifest = json.loads(zf.read("manifest.json"))
        except (BadZipFile, KeyError, ValueError, OSError) as exc:
            return _fail("rollback_integrity_failed", f"Corrupted base Full archive: {exc}", cur_active_rev)

    restored_delta_path: Optional[Path] = None
    restored_delta_sha: Optional[str] = None
    restored_manifest = dict(base_manifest)

    if prev.get("kind") == "delta":
        restored_delta_path = Path(prev["archive_path"])
        restored_delta_sha = prev["sha256"]
        if not restored_delta_path.is_file():
            return _fail(
                "rollback_failed",
                f"Target Delta archive missing on disk ({restored_delta_path}); retaining revision {cur_active_rev}",
                cur_active_rev,
            )
        if hash_file_chunked(restored_delta_path) != restored_delta_sha:
            return _fail(
                "rollback_integrity_failed",
                f"Target Delta archive digest mismatch during rollback to revision {prev.get('revision')}; retaining revision {cur_active_rev}",
                cur_active_rev,
            )
        if trusted:
            dver = verify_zav_archive_chunked(restored_delta_path, trusted)
            if (
                not dver["is_valid"]
                or dver["manifest"].get("package_id") != pkg_id
                or int(dver["manifest"].get("revision") or -1) != int(prev["revision"])
            ):
                return _fail(
                    "rollback_integrity_failed",
                    f"Target Delta archive cryptographic verification failed; retaining revision {cur_active_rev}",
                    cur_active_rev,
                )
            restored_manifest = _merge_delta_manifest(base_manifest, dver["manifest"])
        else:
            try:
                with ZipFile(restored_delta_path, "r") as dzf:
                    restored_manifest = _merge_delta_manifest(base_manifest, json.loads(dzf.read("manifest.json")))
            except (BadZipFile, KeyError, ValueError, OSError) as exc:
                return _fail("rollback_integrity_failed", f"Corrupted target Delta archive: {exc}", cur_active_rev)

    # ALL integrity checks passed! Now atomically restore user file (if writable) and commit per-copy state.json.
    ro = is_read_only_path(archive_path)
    effective_full_path = target_base_path
    if not ro:
        try:
            if hash_file_chunked(archive_path) != target_base_sha:
                _atomic_copy_file(target_base_path, archive_path)
            effective_full_path = archive_path
        except OSError:
            effective_full_path = target_base_path

    opened_sha_after = hash_file_chunked(archive_path)
    restored_masters = _archive_master_entries(target_base_path)
    copy_dir.mkdir(parents=True, exist_ok=True)
    new_state = {
        "package_id": pkg_id,
        "user_file_path": str(archive_path.resolve()),
        "opened_file_sha256": opened_sha_after,
        "base_full_path": str(target_base_path),
        "base_full_revision": target_base_rev,
        "base_full_sha256": target_base_sha,
        "base_master_entries": restored_masters,
        "active_revision": int(prev["revision"]),
        "active_full_path": str(effective_full_path),
        "active_full_sha256": target_base_sha,
        "active_delta_path": str(restored_delta_path) if restored_delta_path else None,
        "active_delta_sha256": restored_delta_sha,
        "master_base_compatible": True,
        "master_base_status": "verified",
        "required_base_full": prev.get("required_base_full"),
        "history": new_history,
    }
    _atomic_write_json(state_file, new_state)

    learned = _load_learned_revocations(pkg_dir)
    active_covers = _sync_public_covers(
        target_base_path,
        restored_delta_path,
        restored_manifest,
        copy_dir,
        revoked_cover_shas=learned["sha256s"] or None,
        revoked_cover_file_ids=learned["file_ids"] or None,
        revocation_source="cached_from_oma",
    )

    return {
        "rolled_back": True,
        "status": "rolled_back",
        "package_id": pkg_id,
        "rolled_back_from": int(removed["revision"]),
        "active_revision": int(prev["revision"]),
        "base_full_revision": target_base_rev,
        "base_full_path": str(effective_full_path),
        "base_full_snapshot_path": str(target_base_path),
        "base_full_sha256": target_base_sha,
        "base_master_entries": restored_masters,
        "active_delta_path": str(restored_delta_path) if restored_delta_path else None,
        "active_covers": active_covers,
        "file_path": str(effective_full_path),
        "public_manifest": _extract_public_manifest(restored_manifest),
    }


def open_or_update_package(
    archive_path: Path,
    keys_path: Path,
    storage_dir: Path,
    server_url: Optional[str] = None,
    offline: bool = False,
    auth_token: Optional[str] = None,
    client_id: Optional[str] = None,
    interrupt_after_bytes: Optional[int] = None,
    controlled_update_errors: bool = False,
) -> Dict[str, Any]:
    archive_path = Path(archive_path)
    resolved_archive = str(archive_path.resolve())
    storage_dir = Path(storage_dir)
    managed_dir = storage_dir / "managed_copies"
    managed_dir.mkdir(parents=True, exist_ok=True)
    state_root = storage_dir / "package_state"
    state_root.mkdir(parents=True, exist_ok=True)

    trusted = load_trusted_keys(keys_path)
    if not trusted and server_url and not offline:
        install_trusted_keys_from_server(server_url, keys_path)
        trusted = load_trusted_keys(keys_path)

    ver = verify_zav_archive_chunked(archive_path, trusted)
    manifest = ver["manifest"]
    pkg_id = manifest["package_id"]
    local_rev = int(manifest["revision"])
    profile = manifest.get("profile", "")
    if profile.startswith("zav-future-unsupported"):
        raise ValueError(f"Unsupported ZAV profile '{profile}'; please upgrade ZAV Player")

    if not ver["is_valid"]:
        return {
            "package_id": pkg_id,
            "revision": local_rev,
            "is_online": not offline,
            "is_signature_valid": False,
            "is_verified_online": False,
            "is_revoked": False,
            "active_view": "public",
            "file_path": str(archive_path),
            "display_status": "Corrupted or Untrusted Package",
            "diagnostics": ver["diagnostics"],
        }

    opened_file_sha = hash_file_chunked(archive_path)
    base_masters = _archive_master_entries(archive_path)
    base_has_masters = len(base_masters) > 0
    safe_id = hashlib.sha256(pkg_id.encode("utf-8")).hexdigest()
    pkg_dir = state_root / safe_id
    copy_dir = _copy_state_dir(pkg_dir, archive_path)
    state_file = copy_dir / "state.json"

    # R7-3: Reload ONLY per-copy state bound to this exact resolved file path AND disk digest!
    active_manifest: Dict[str, Any] = dict(manifest)
    base_manifest_loaded: Dict[str, Any] = dict(manifest)
    delta_manifest_loaded: Optional[Dict[str, Any]] = None
    active_delta_path: Optional[Path] = None
    active_base_path: Path = archive_path
    saved_state: Optional[Dict[str, Any]] = None
    master_base_compatible: Optional[bool] = True if base_has_masters else None
    master_base_status: str = "verified" if base_has_masters else "not_applicable"
    required_base_full: Optional[Dict[str, Any]] = None

    if base_has_masters and state_file.is_file():
        try:
            cand_state = json.loads(state_file.read_text(encoding="utf-8"))
            if (
                cand_state.get("package_id") == pkg_id
                and cand_state.get("user_file_path") == resolved_archive
                and cand_state.get("opened_file_sha256") == opened_file_sha
            ):
                saved_state = cand_state
                saved_rev = int(saved_state.get("active_revision") or 0)
                cand_full_paths = []
                if saved_state.get("active_full_path"):
                    cand_full_paths.append(Path(saved_state["active_full_path"]))
                if saved_state.get("base_full_path"):
                    cand_full_paths.append(Path(saved_state["base_full_path"]))
                expected_base_sha = saved_state.get("base_full_sha256")

                resolved_base_path: Optional[Path] = None
                resolved_base_manifest: Optional[Dict[str, Any]] = None
                for cand_p in cand_full_paths:
                    if not cand_p.is_file():
                        continue
                    if expected_base_sha and hash_file_chunked(cand_p) != expected_base_sha:
                        continue
                    fver = verify_zav_archive_chunked(cand_p, trusted)
                    if fver["is_valid"] and fver["manifest"].get("package_id") == pkg_id:
                        resolved_base_path = cand_p
                        resolved_base_manifest = dict(fver["manifest"])
                        break

                if resolved_base_path and resolved_base_manifest:
                    active_base_path = resolved_base_path
                    base_manifest_loaded = resolved_base_manifest
                    base_masters = _archive_master_entries(active_base_path)
                    base_has_masters = len(base_masters) > 0
                    if saved_state.get("active_delta_path"):
                        dp = Path(saved_state["active_delta_path"])
                        exp_dsha = saved_state.get("active_delta_sha256")
                        if dp.is_file() and (not exp_dsha or hash_file_chunked(dp) == exp_dsha):
                            dver = verify_zav_archive_chunked(dp, trusted)
                            if (
                                dver["is_valid"]
                                and dver["manifest"].get("package_id") == pkg_id
                                and int(dver["manifest"].get("revision") or 0) == saved_rev
                            ):
                                local_rev = saved_rev
                                active_delta_path = dp
                                delta_manifest_loaded = dict(dver["manifest"])
                                active_manifest = _merge_delta_manifest(base_manifest_loaded, delta_manifest_loaded)
                                req_rbf, rbf_src = _extract_required_base_full(delta_manifest_loaded)
                                cur_b_sha = hash_file_chunked(active_base_path)
                                if req_rbf:
                                    required_base_full = req_rbf
                                    if cur_b_sha != req_rbf["package_sha256"]:
                                        master_base_compatible = False
                                        master_base_status = saved_state.get("master_base_status") or "base_full_mismatch"
                                    else:
                                        master_base_compatible = True
                                        master_base_status = "verified"
                                elif rbf_src == "unconfirmed":
                                    master_base_compatible = None
                                    master_base_status = "unconfirmed"
                            else:
                                local_rev = int(base_manifest_loaded["revision"])
                                active_manifest = dict(base_manifest_loaded)
                        else:
                            local_rev = int(base_manifest_loaded["revision"])
                            active_manifest = dict(base_manifest_loaded)
                    else:
                        local_rev = int(base_manifest_loaded["revision"])
                        active_delta_path = None
                        active_manifest = dict(base_manifest_loaded)
        except Exception:
            saved_state = None

    learned_revocations = _load_learned_revocations(pkg_dir)

    def _build_offline_response(status_code: str, disp_suffix: str = "") -> Dict[str, Any]:
        active_covers = _sync_public_covers(
            active_base_path,
            active_delta_path,
            active_manifest,
            copy_dir,
            revoked_cover_shas=learned_revocations["sha256s"] or None,
            revoked_cover_file_ids=learned_revocations["file_ids"] or None,
            revocation_source="cached_from_oma",
        )
        cov_revoked = any(bool(c.get("revoked")) and c.get("revocation_source") == "cached_from_oma" for c in active_covers)
        master_ok = base_has_masters and (master_base_compatible is not False)
        return {
            "package_id": pkg_id,
            "revision": local_rev,
            "latest_available_revision": local_rev,
            "is_online": False,
            "is_signature_valid": True,
            "is_verified_online": False,
            "is_revoked": False,
            "artwork_revoked": cov_revoked,
            "has_update": False,
            "updated": False,
            "metadata_updated": False,
            "update_requires_auth": (master_base_compatible is False and master_base_status in ("auth_required", "authorization_denied")),
            "update_status": status_code,
            "master_base_compatible": master_base_compatible,
            "master_base_status": master_base_status,
            "master_available": master_ok,
            "required_base_full_revision": required_base_full["revision"] if required_base_full else None,
            "required_base_full_sha256": required_base_full["package_sha256"] if required_base_full else None,
            "active_view": "public",
            "file_path": str(active_base_path),
            "base_full_path": str(active_base_path) if master_ok else None,
            "base_full_preserved": master_ok,
            "base_master_entries": base_masters if master_ok else [],
            "delta_path": str(active_delta_path) if active_delta_path else None,
            "active_covers": active_covers,
            "display_status": f"Offline · revision {local_rev}{disp_suffix}",
            "diagnostics": ver["diagnostics"],
            "public_manifest": _extract_public_manifest(active_manifest),
        }

    if offline or not server_url:
        return _build_offline_response("offline")

    # Online check against OMA server
    hdrs = {}
    if auth_token:
        hdrs["Authorization"] = f"Bearer {auth_token}"
    if client_id:
        hdrs["X-OMA-Client"] = client_id
    qs = urllib.parse.urlencode({"package_id": pkg_id, "client_revision": str(local_rev)})
    try:
        req = urllib.request.Request(f"{server_url.rstrip('/')}/api/zav/public/status?{qs}", headers=hdrs)
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            status_info = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException):
        return _build_offline_response("service_unreachable", " (Service Unavailable)")

    if status_info.get("is_revoked") or status_info.get("status") == "revoked":
        return {
            "package_id": pkg_id,
            "revision": local_rev,
            "is_online": True,
            "is_signature_valid": False,
            "is_verified_online": False,
            "is_revoked": True,
            "active_view": "public",
            "file_path": str(archive_path),
            "base_full_path": str(archive_path) if base_has_masters else None,
            "base_full_preserved": base_has_masters,
            "base_master_entries": base_masters,
            "delta_path": str(active_delta_path) if active_delta_path else None,
            "display_status": f"Revoked · revision {local_rev}",
            "diagnostics": status_info.get("revocation_reason") or "Revision revoked by issuer",
        }

    # STRICT FAIL-CLOSED: unknown_package or any non-(current|update_available) status is NEVER Verified!
    if status_info.get("status") not in ("current", "update_available"):
        return {
            "package_id": pkg_id,
            "revision": local_rev,
            "is_online": True,
            "is_signature_valid": False,
            "is_verified_online": False,
            "is_revoked": False,
            "active_view": "public",
            "file_path": str(archive_path),
            "base_full_path": str(archive_path) if base_has_masters else None,
            "base_full_preserved": base_has_masters,
            "base_master_entries": base_masters,
            "delta_path": str(active_delta_path) if active_delta_path else None,
            "display_status": "Unknown package",
            "diagnostics": f"Package or revision unrecognized by OMA issuer (status={status_info.get('status')})",
        }

    active_path = active_base_path
    updated = False
    metadata_updated = False
    resume_meta = None
    latest_available_rev = int(status_info.get("latest_revision") or local_rev)
    latest_pkg_type = (status_info.get("latest_package_type") or "").strip().lower() or None
    public_update_url = (status_info.get("public_update_url") or "").strip() or None
    public_block_reason = (status_info.get("public_distribution_blocked_reason") or "").strip() or None
    ordinary_block_reason = (status_info.get("ordinary_distribution_blocked_reason") or "").strip() or None
    auth_download_url = (status_info.get("authenticated_download_url") or "").strip() or None
    update_requires_auth = False
    update_status = "current"
    update_http_status: Optional[int] = None
    update_diagnostics: Optional[str] = None
    effective_artwork_revoked = bool(status_info.get("artwork_revoked"))
    revoked_cov_shas = set(status_info.get("revoked_artwork_sha256s") or [])
    revoked_cov_fids = set(status_info.get("revoked_artwork_file_ids") or [])
    if effective_artwork_revoked:
        _record_learned_revocations(pkg_dir, revoked_cov_fids, revoked_cov_shas)
        learned_revocations = _load_learned_revocations(pkg_dir)

    ro = is_read_only_path(archive_path)
    pkg_quoted = urllib.parse.quote(pkg_id, safe="")

    def _ensure_required_base_full(
        req_rbf: Dict[str, Any],
        delta_dest: Path,
        delta_sha: str,
        delta_rev: int,
        delta_man: Dict[str, Any],
    ) -> None:
        """R7-1: Ensures the local Full base matches `req_rbf` (revision + SHA-256) before
        declaring master compatibility for a Delta. Downloads & verifies the required Full when
        authenticated, or restricts output to public metadata only when unauthenticated/blocked."""
        nonlocal active_base_path, active_path, base_manifest_loaded, base_masters, base_has_masters
        nonlocal active_manifest, active_delta_path, delta_manifest_loaded, local_rev
        nonlocal updated, update_status, update_http_status, update_requires_auth, update_diagnostics
        nonlocal master_base_compatible, master_base_status, required_base_full, resume_meta, saved_state

        required_base_full = req_rbf
        req_rev = int(req_rbf["revision"])
        req_sha = str(req_rbf["package_sha256"]).strip().lower()
        req_size = req_rbf.get("byte_size") or (
            int(status_info["required_base_full_byte_size"])
            if (status_info.get("required_base_full_revision") == req_rev and status_info.get("required_base_full_byte_size") is not None)
            else None
        )
        cur_b_sha = hash_file_chunked(active_base_path)
        cur_b_rev = int(base_manifest_loaded["revision"])

        if cur_b_sha == req_sha and cur_b_rev == req_rev:
            master_base_compatible = True
            master_base_status = "verified"
            return

        if not auth_token:
            master_base_compatible = False
            master_base_status = "auth_required"
            update_requires_auth = True
            if update_status in ("current", "updated"):
                update_status = "base_full_auth_required"
            update_diagnostics = (
                f"Revision {delta_rev} public metadata verified, but its required base Full revision {req_rev} "
                f"requires authentication & authorization; master base not bound to stale local revision {cur_b_rev}."
            )
            return

        req_dl_url = status_info.get("required_base_full_download_url")
        if status_info.get("required_base_full_artwork_revoked") and req_dl_url is None:
            master_base_compatible = False
            master_base_status = "artwork_revoked_distribution_halted"
            update_status = "artwork_revoked_distribution_halted"
            update_diagnostics = (
                f"Required base Full revision {req_rev} embeds revoked artwork and ordinary delivery is halted; "
                f"master base not bound to stale local revision {cur_b_rev}."
            )
            return

        dl_url_full = req_dl_url or f"/api/zav/packages/{pkg_quoted}/{req_rev}/download"
        full_part = managed_dir / f"{safe_id}_full_rev{req_rev}.part"
        dl_res = _download_and_verify_archive(
            server_url=server_url,
            dl_path=dl_url_full,
            part_path=full_part,
            hdrs=hdrs,
            trusted=trusted,
            pkg_id=pkg_id,
            target_rev=req_rev,
            expected_sha=req_sha,
            expected_byte_size=req_size,
            local_rev=local_rev,
            interrupt_after_bytes=interrupt_after_bytes,
            controlled_update_errors=controlled_update_errors,
            check_status_after=True,
            require_current_status=False,
        )
        if not dl_res["ok"]:
            master_base_compatible = False
            master_base_status = dl_res["status"]
            update_status = dl_res["status"]
            update_http_status = dl_res["http_status"]
            if dl_res["requires_auth"]:
                update_requires_auth = True
            update_diagnostics = dl_res["diagnostics"]
            return

        prev_snap = _archive_full_snapshot(active_base_path, pkg_dir, cur_b_rev, cur_b_sha)
        new_full_sha = dl_res["actual_sha"]
        new_full_ver = dl_res["ver_new"]
        new_full_snap = _archive_full_snapshot(full_part, pkg_dir, req_rev, new_full_sha)
        full_part.unlink(missing_ok=True)
        new_full_masters = _archive_master_entries(new_full_snap)
        if not new_full_masters:
            master_base_compatible = False
            master_base_status = "integrity_failed"
            update_status = "integrity_failed"
            update_diagnostics = f"Required base revision {req_rev} contains no encrypted master entries."
            return

        target_full_dest = new_full_snap if ro else archive_path
        if not ro:
            _atomic_copy_file(new_full_snap, archive_path)

        history = list((saved_state or {}).get("history") or [])
        if not history:
            history.append(_build_initial_full_history_entry(prev_snap, pkg_dir, cur_b_rev, cur_b_sha))
        # Remove any stale pre-upgrade delta entry for delta_rev (e.g. guest public-only R4)
        # before recording the newly retrieved required Full base and compatible Delta, so
        # rollback history stays strictly monotonic (e.g. R1 -> R3 -> R4).
        history = [
            h for h in history
            if not (h.get("kind") == "delta" and int(h.get("revision") or -1) == delta_rev)
        ]
        if not any(h.get("kind") in ("base_full", "full") and int(h.get("revision") or -1) == req_rev for h in history):
            history.append({
                "revision": req_rev,
                "archive_path": str(new_full_snap),
                "sha256": new_full_sha,
                "kind": "full",
                "base_full_revision": req_rev,
                "base_full_path": str(new_full_snap),
                "base_full_sha256": new_full_sha,
            })
        delta_entry = {
            "revision": delta_rev,
            "archive_path": str(delta_dest),
            "sha256": delta_sha,
            "kind": "delta",
            "base_full_revision": req_rev,
            "base_full_path": str(new_full_snap),
            "base_full_sha256": new_full_sha,
            "required_base_full": req_rbf,
        }
        history.append(delta_entry)

        active_base_path = target_full_dest
        active_path = target_full_dest
        base_manifest_loaded = dict(new_full_ver["manifest"])
        base_masters = new_full_masters
        base_has_masters = True
        active_delta_path = delta_dest
        delta_manifest_loaded = delta_man
        active_manifest = _merge_delta_manifest(base_manifest_loaded, delta_man)
        local_rev = delta_rev
        master_base_compatible = True
        master_base_status = "verified"
        updated = True
        update_status = "updated"
        resume_meta = dl_res["resume"]

        copy_dir.mkdir(parents=True, exist_ok=True)
        new_st = {
            "package_id": pkg_id,
            "user_file_path": resolved_archive,
            "opened_file_sha256": hash_file_chunked(archive_path),
            "base_full_path": str(new_full_snap),
            "base_full_revision": req_rev,
            "base_full_sha256": new_full_sha,
            "base_master_entries": new_full_masters,
            "active_revision": delta_rev,
            "active_full_path": str(target_full_dest),
            "active_full_sha256": new_full_sha,
            "active_delta_path": str(delta_dest),
            "active_delta_sha256": delta_sha,
            "master_base_compatible": True,
            "master_base_status": "verified",
            "required_base_full": req_rbf,
            "history": history,
        }
        _atomic_write_json(state_file, new_st)
        saved_state = new_st

    if status_info.get("has_update"):
        target_rev = latest_available_rev
        expected_sha = (status_info.get("latest_package_sha256") or "").strip().lower() or None
        expected_byte_size = (
            int(status_info["latest_byte_size"])
            if status_info.get("latest_byte_size") is not None
            else None
        )

        explicit_no_public_url = ("public_update_url" in status_info) and (public_update_url is None)
        explicit_no_auth_url = ("authenticated_download_url" in status_info) and (auth_download_url is None)
        if not auth_token and public_block_reason == "ARTWORK_REVOKED" and explicit_no_public_url:
            update_status = "artwork_revoked_distribution_halted"
            update_diagnostics = (
                f"Public distribution of revision {target_rev} is halted because it embeds revoked artwork; "
                f"awaiting replacement revision without the revoked image or with newly authorized artwork."
            )
        elif auth_token and ordinary_block_reason == "ARTWORK_REVOKED" and explicit_no_auth_url:
            update_status = "artwork_revoked_distribution_halted"
            update_diagnostics = (
                f"Ordinary authenticated delivery of revision {target_rev} is halted because it embeds revoked artwork; "
                f"awaiting replacement revision without the revoked image or with newly authorized artwork."
            )
        elif not auth_token and (explicit_no_public_url or latest_pkg_type == "full"):
            update_requires_auth = True
            update_status = "auth_required"
            update_diagnostics = (
                f"Revision {target_rev} ({latest_pkg_type or 'full'}) requires authentication and authorization; "
                f"displaying verified local revision {local_rev}."
            )
        else:
            part_path = managed_dir / f"{safe_id}_rev{target_rev}.part"
            dl_path = (
                (auth_download_url or f"/api/zav/packages/{pkg_quoted}/{target_rev}/download")
                if auth_token
                else (public_update_url or f"/api/zav/public/updates/{pkg_quoted}/{target_rev}")
            )
            dl_res = _download_and_verify_archive(
                server_url=server_url,
                dl_path=dl_path,
                part_path=part_path,
                hdrs=hdrs,
                trusted=trusted,
                pkg_id=pkg_id,
                target_rev=target_rev,
                expected_sha=expected_sha,
                expected_byte_size=expected_byte_size,
                local_rev=local_rev,
                interrupt_after_bytes=interrupt_after_bytes,
                controlled_update_errors=controlled_update_errors,
                check_status_after=True,
                require_current_status=True,
            )
            resume_meta = dl_res.get("resume")
            if not dl_res["ok"]:
                update_status = dl_res["status"]
                update_http_status = dl_res["http_status"]
                if dl_res["requires_auth"]:
                    update_requires_auth = True
                update_diagnostics = dl_res["diagnostics"]
            else:
                actual_sha = dl_res["actual_sha"]
                ver_new = dl_res["ver_new"]
                status_after = dl_res["status_after"]
                incoming_masters = _archive_master_entries(part_path)
                incoming_is_delta = (len(incoming_masters) == 0)

                if status_after is not None:
                    effective_artwork_revoked = bool(status_after.get("artwork_revoked"))
                    revoked_cov_shas = set(status_after.get("revoked_artwork_sha256s") or [])
                    revoked_cov_fids = set(status_after.get("revoked_artwork_file_ids") or [])
                    if effective_artwork_revoked:
                        _record_learned_revocations(pkg_dir, revoked_cov_fids, revoked_cov_shas)
                        learned_revocations = _load_learned_revocations(pkg_dir)

                if base_has_masters and incoming_is_delta:
                    deltas_dir = pkg_dir / "deltas"
                    deltas_dir.mkdir(parents=True, exist_ok=True)
                    delta_dest = deltas_dir / f"rev{target_rev}.zavdelta"
                    _atomic_copy_file(part_path, delta_dest)
                    part_path.unlink(missing_ok=True)

                    delta_man = dict(ver_new["manifest"])
                    req_rbf, rbf_src = _extract_required_base_full(delta_man, status_after or status_info)
                    cur_base_rev = int(base_manifest_loaded["revision"])
                    cur_base_sha = hash_file_chunked(active_base_path)
                    base_snap_path = _archive_full_snapshot(active_base_path, pkg_dir, cur_base_rev, cur_base_sha)

                    metadata_updated = True
                    active_delta_path = delta_dest
                    delta_manifest_loaded = delta_man
                    local_rev = target_rev

                    if req_rbf is not None and (cur_base_sha != req_rbf["package_sha256"] or cur_base_rev != req_rbf["revision"]):
                        _ensure_required_base_full(req_rbf, delta_dest, actual_sha, target_rev, delta_man)
                        if master_base_compatible is not True:
                            history = list((saved_state or {}).get("history") or [])
                            if not history:
                                history.append(_build_initial_full_history_entry(base_snap_path, pkg_dir, cur_base_rev, cur_base_sha))
                            history.append({
                                "revision": target_rev,
                                "archive_path": str(delta_dest),
                                "sha256": actual_sha,
                                "kind": "delta",
                                "base_full_revision": cur_base_rev,
                                "base_full_path": str(base_snap_path),
                                "base_full_sha256": cur_base_sha,
                                "required_base_full": req_rbf,
                            })
                            copy_dir.mkdir(parents=True, exist_ok=True)
                            new_st = {
                                "package_id": pkg_id,
                                "user_file_path": resolved_archive,
                                "opened_file_sha256": hash_file_chunked(archive_path),
                                "base_full_path": str(base_snap_path),
                                "base_full_revision": cur_base_rev,
                                "base_full_sha256": cur_base_sha,
                                "base_master_entries": base_masters,
                                "active_revision": target_rev,
                                "active_full_path": str(active_base_path),
                                "active_full_sha256": cur_base_sha,
                                "active_delta_path": str(delta_dest),
                                "active_delta_sha256": actual_sha,
                                "master_base_compatible": False,
                                "master_base_status": master_base_status,
                                "required_base_full": req_rbf,
                                "history": history,
                            }
                            _atomic_write_json(state_file, new_st)
                            saved_state = new_st
                            active_manifest = _merge_delta_manifest(base_manifest_loaded, delta_man)
                            active_path = active_base_path
                            updated = True
                    else:
                        if req_rbf is not None:
                            required_base_full = req_rbf
                            master_base_compatible = True
                            master_base_status = "verified"
                        elif rbf_src == "unconfirmed":
                            master_base_compatible = None
                            master_base_status = "unconfirmed"
                        history = list((saved_state or {}).get("history") or [])
                        if not history:
                            history.append(_build_initial_full_history_entry(base_snap_path, pkg_dir, cur_base_rev, cur_base_sha))
                        history.append({
                            "revision": target_rev,
                            "archive_path": str(delta_dest),
                            "sha256": actual_sha,
                            "kind": "delta",
                            "base_full_revision": cur_base_rev,
                            "base_full_path": str(base_snap_path),
                            "base_full_sha256": cur_base_sha,
                            "required_base_full": req_rbf,
                        })
                        copy_dir.mkdir(parents=True, exist_ok=True)
                        new_st = {
                            "package_id": pkg_id,
                            "user_file_path": resolved_archive,
                            "opened_file_sha256": hash_file_chunked(archive_path),
                            "base_full_path": str(base_snap_path),
                            "base_full_revision": cur_base_rev,
                            "base_full_sha256": cur_base_sha,
                            "base_master_entries": base_masters,
                            "active_revision": target_rev,
                            "active_full_path": str(active_base_path),
                            "active_full_sha256": cur_base_sha,
                            "active_delta_path": str(delta_dest),
                            "active_delta_sha256": actual_sha,
                            "master_base_compatible": master_base_compatible,
                            "master_base_status": master_base_status,
                            "required_base_full": req_rbf,
                            "history": history,
                        }
                        _atomic_write_json(state_file, new_st)
                        saved_state = new_st
                        active_manifest = _merge_delta_manifest(base_manifest_loaded, delta_man)
                        active_path = active_base_path
                        updated = True
                        update_status = "updated"
                else:
                    history = list((saved_state or {}).get("history") or [])
                    if base_has_masters:
                        prev_base_rev = int(base_manifest_loaded["revision"])
                        prev_base_sha = hash_file_chunked(active_base_path)
                        prev_snap = _archive_full_snapshot(active_base_path, pkg_dir, prev_base_rev, prev_base_sha)
                        if not history:
                            history.append(_build_initial_full_history_entry(prev_snap, pkg_dir, prev_base_rev, prev_base_sha))
                        else:
                            for h_ent in history:
                                if h_ent.get("base_full_path") is None or Path(h_ent.get("base_full_path", "")) == archive_path:
                                    if h_ent.get("kind") == "base_full" or int(h_ent.get("base_full_revision") or prev_base_rev) == prev_base_rev:
                                        h_ent["base_full_path"] = str(prev_snap)
                                        h_ent["base_full_sha256"] = prev_base_sha
                                        h_ent["base_full_revision"] = prev_base_rev
                                        if h_ent.get("kind") == "base_full":
                                            h_ent["archive_path"] = str(prev_snap)

                    if incoming_masters:
                        new_snap_path = _archive_full_snapshot(part_path, pkg_dir, target_rev, actual_sha)
                        target_dest = new_snap_path if ro else archive_path
                        if not ro:
                            _atomic_copy_file(new_snap_path, archive_path)
                        part_path.unlink(missing_ok=True)
                        active_path = target_dest
                        active_base_path = target_dest
                        active_delta_path = None
                        delta_manifest_loaded = None
                        active_manifest = dict(ver_new["manifest"])
                        base_manifest_loaded = dict(ver_new["manifest"])
                        base_masters = incoming_masters
                        base_has_masters = True
                        master_base_compatible = True
                        master_base_status = "verified"
                        required_base_full = {"revision": target_rev, "package_sha256": actual_sha}
                        history.append({
                            "revision": target_rev,
                            "archive_path": str(new_snap_path),
                            "sha256": actual_sha,
                            "kind": "full",
                            "base_full_revision": target_rev,
                            "base_full_path": str(new_snap_path),
                            "base_full_sha256": actual_sha,
                        })
                        copy_dir.mkdir(parents=True, exist_ok=True)
                        new_st = {
                            "package_id": pkg_id,
                            "user_file_path": resolved_archive,
                            "opened_file_sha256": hash_file_chunked(archive_path),
                            "base_full_path": str(new_snap_path),
                            "base_full_revision": target_rev,
                            "base_full_sha256": actual_sha,
                            "base_master_entries": incoming_masters,
                            "active_revision": target_rev,
                            "active_full_path": str(target_dest),
                            "active_full_sha256": actual_sha,
                            "active_delta_path": None,
                            "active_delta_sha256": None,
                            "master_base_compatible": True,
                            "master_base_status": "verified",
                            "required_base_full": required_base_full,
                            "history": history,
                        }
                        _atomic_write_json(state_file, new_st)
                        saved_state = new_st
                    else:
                        target_dest = (managed_dir / f"{safe_id}_rev{target_rev}.zav") if ro else archive_path
                        _atomic_copy_file(part_path, target_dest)
                        part_path.unlink(missing_ok=True)
                        active_path = target_dest
                        active_delta_path = None
                        active_manifest = dict(ver_new["manifest"])

                    local_rev = target_rev
                    updated = True
                    metadata_updated = True
                    update_status = "updated"
    elif base_has_masters and active_delta_path is not None and delta_manifest_loaded is not None:
        # R7-1: Metadata is ALREADY at latest_revision (e.g. guest -> authorized transition or retry).
        # Still check if the active Delta requires a newer/different Full base and fetch it now!
        req_rbf, rbf_src = _extract_required_base_full(delta_manifest_loaded, status_info)
        if req_rbf is not None:
            _ensure_required_base_full(
                req_rbf,
                active_delta_path,
                hash_file_chunked(active_delta_path),
                local_rev,
                delta_manifest_loaded,
            )
            if master_base_compatible is False and saved_state is not None:
                saved_state["master_base_compatible"] = False
                saved_state["master_base_status"] = master_base_status
                saved_state["required_base_full"] = req_rbf
                _atomic_write_json(state_file, saved_state)
        elif rbf_src == "unconfirmed":
            master_base_compatible = None
            master_base_status = "unconfirmed"

    all_rev_shas = revoked_cov_shas | learned_revocations["sha256s"]
    all_rev_fids = revoked_cov_fids | learned_revocations["file_ids"]
    active_covers = _sync_public_covers(
        active_path,
        active_delta_path,
        active_manifest,
        copy_dir,
        revoked_cover_shas=all_rev_shas or None,
        revoked_cover_file_ids=all_rev_fids or None,
        revocation_source="online" if effective_artwork_revoked else "cached_from_oma",
    )
    if any(bool(c.get("revoked")) and c.get("revocation_source") in ("online", "cached_from_oma") for c in active_covers):
        effective_artwork_revoked = True

    if update_status in ("auth_required", "base_full_auth_required"):
        disp = f"Verified · revision {local_rev} (Full master revision {(required_base_full or {}).get('revision') or latest_available_rev} requires authentication & authorization)"
    elif update_status == "authorization_denied":
        disp = f"Verified · revision {local_rev} (Update denied: HTTP {update_http_status} — authorization required)"
    elif update_status == "artwork_revoked_distribution_halted":
        disp = f"Verified · revision {local_rev} (Artwork revoked: distribution halted pending replacement)"
    elif update_status in ("transfer_incomplete", "integrity_failed", "target_withdrawn", "target_superseded", "service_unreachable", "update_download_error"):
        disp = f"Verified · revision {local_rev} (Update revision {latest_available_rev} deferred: {update_status})"
    elif effective_artwork_revoked:
        disp = f"Verified · revision {local_rev} (Artwork authorization revoked — cover suppressed online)"
    else:
        disp = f"Verified · revision {local_rev}"

    master_ok = base_has_masters and (master_base_compatible is not False)
    return {
        "package_id": pkg_id,
        "revision": local_rev,
        "latest_available_revision": latest_available_rev,
        "latest_package_type": latest_pkg_type,
        "is_online": True,
        "is_signature_valid": True,
        "is_verified_online": True,
        "is_revoked": False,
        "artwork_revoked": effective_artwork_revoked,
        "has_update": latest_available_rev > local_rev,
        "updated": updated,
        "metadata_updated": metadata_updated,
        "update_requires_auth": update_requires_auth,
        "update_status": update_status,
        "update_http_status": update_http_status,
        "authenticated_download_url": (
            (status_info.get("required_base_full_download_url") or auth_download_url)
            if update_requires_auth
            else None
        ),
        "master_base_compatible": master_base_compatible,
        "master_base_status": master_base_status,
        "master_available": master_ok,
        "required_base_full_revision": required_base_full["revision"] if required_base_full else None,
        "required_base_full_sha256": required_base_full["package_sha256"] if required_base_full else None,
        "managed_copy_used": (str(active_path) != str(archive_path)) or (active_delta_path is not None and ro),
        "base_full_path": str(active_path) if master_ok else None,
        "base_full_preserved": master_ok,
        "base_master_entries": base_masters if master_ok else [],
        "stale_local_full_path": str(active_path) if (base_has_masters and not master_ok) else None,
        "delta_path": str(active_delta_path) if active_delta_path else None,
        "active_covers": active_covers,
        "resume": resume_meta,
        "active_view": "public",
        "file_path": str(active_path),
        "display_status": disp,
        "diagnostics": update_diagnostics or ver["diagnostics"],
        "public_manifest": _extract_public_manifest(active_manifest),
    }


BINARY_PRIVATE_RESOURCE_TYPES = {"agreement_document", "master_original"}
JSON_PRIVATE_RESOURCE_TYPES = {"statement_extract", "package_private"}
ALLOWED_BINARY_MIME_TYPES = {
    "master_original": {
        "audio/wav", "audio/x-wav", "audio/wave", "audio/flac", "audio/x-flac", "application/octet-stream",
    },
    "agreement_document": {
        "application/pdf", "application/octet-stream", "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "image/png", "image/jpeg", "text/plain",
    },
}


def read_private_resource_online(
    server_url: str,
    auth_token: str,
    client_id: str,
    resource_type: str,
    resource_id: str,
    version: Optional[int] = None,
    territory: str = "WORLDWIDE",
    periodo: Optional[str] = None,
    domain: Optional[str] = None,
    subject_id: Optional[str] = None,
    output_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """Queries OMA's Single Unified Private Online Read Gateway (/api/zav/private/read)
    with explicit X-OMA-Subject representation selection. Never caches keys on disk.
    USER FILE PROTECTION & GATEWAY VALIDATION INVARIANTS (R6-1 + R7-2):
      - Never opens, truncates, or deletes `output_file` directly.
      - Validates HTTP 200, compatible Content-Type (rejecting HTML/login portals and
        unexpected JSON on binary endpoints), mandatory 64-hex X-Payload-SHA256 for
        binary downloads, non-empty complete body (Content-Length), and exact digest match.
      - Streams binary responses into a unique temporary file in `output_file.parent`,
        closes & fsyncs, and atomically replaces `output_file` ONLY on verified success.
      - On ANY error, removes ONLY this operation's temp file and leaves any pre-existing
        `output_file` untouched."""
    params = {
        "resource_type": resource_type,
        "resource_id": resource_id,
        "territory": territory,
    }
    if version is not None:
        params["version"] = str(version)
    if periodo:
        params["periodo"] = periodo
    if domain:
        params["domain"] = domain
    qs = urllib.parse.urlencode(params)
    hdrs = {
        "Authorization": f"Bearer {auth_token}",
        "X-OMA-Client": client_id,
    }
    if subject_id:
        hdrs["X-OMA-Subject"] = subject_id
    req = urllib.request.Request(
        f"{server_url.rstrip('/')}/api/zav/private/read?{qs}",
        headers=hdrs,
        method="GET",
    )

    dest_path = Path(output_file) if output_file is not None else None
    tmp_path: Optional[Path] = None
    out_fh = None

    try:
        try:
            resp = urllib.request.urlopen(req, timeout=20.0)
        except urllib.error.HTTPError as e:
            raw_err = e.read().decode("utf-8", errors="replace")
            try:
                err_obj = json.loads(raw_err)
            except Exception:
                err_obj = {"error": raw_err}
            return {
                "authorized": False,
                "status": "access_denied" if e.code in (401, 403) else "http_error",
                "is_online": True,
                "http_status": e.code,
                "resource_type": resource_type,
                "resource_id": resource_id,
                "error": err_obj.get("error") or raw_err,
                "code": err_obj.get("code"),
            }
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException):
            return {
                "authorized": False,
                "status": "service_unreachable",
                "is_online": False,
                "http_status": None,
                "resource_type": resource_type,
                "resource_id": resource_id,
                "code": "SERVICE_UNREACHABLE",
                "error": "OMA service unreachable; online verification and authorization are required to access private resources",
            }

        with resp:
            if resp.status != 200:
                return {
                    "authorized": False,
                    "status": "unexpected_response",
                    "is_online": True,
                    "http_status": resp.status,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "code": "UNEXPECTED_HTTP_STATUS",
                    "error": f"Expected HTTP 200 from OMA private gateway, got HTTP {resp.status}",
                }

            ctype = resp.headers.get("Content-Type") or ""
            media_type = ctype.split(";")[0].strip().lower()
            expected_sha = (resp.headers.get("X-Payload-SHA256") or "").strip().lower() or None
            cl_raw = (resp.headers.get("Content-Length") or "").strip()
            expected_len = int(cl_raw) if cl_raw.isdigit() else None

            if media_type in ("text/html", "application/xhtml+xml"):
                return {
                    "authorized": False,
                    "status": "unexpected_response",
                    "is_online": True,
                    "http_status": resp.status,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "code": "UNEXPECTED_HTML_RESPONSE",
                    "error": f"Rejected unexpected HTML response ({media_type}) from gateway for {resource_type}",
                }

            if resource_type in JSON_PRIVATE_RESOURCE_TYPES:
                if media_type != "application/json":
                    return {
                        "authorized": False,
                        "status": "unexpected_response",
                        "is_online": True,
                        "http_status": resp.status,
                        "resource_type": resource_type,
                        "resource_id": resource_id,
                        "code": "UNEXPECTED_CONTENT_TYPE",
                        "error": f"Expected application/json for {resource_type}, got '{media_type or 'missing'}'",
                    }
                try:
                    raw = resp.read()
                except (http.client.IncompleteRead, urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException) as exc:
                    return {
                        "authorized": False,
                        "status": "transfer_incomplete",
                        "is_online": False,
                        "http_status": resp.status,
                        "resource_type": resource_type,
                        "resource_id": resource_id,
                        "code": "TRANSFER_INCOMPLETE",
                        "error": f"Interrupted JSON response transfer: {exc}",
                    }
                if expected_len is not None and len(raw) != expected_len:
                    return {
                        "authorized": False,
                        "status": "transfer_incomplete",
                        "is_online": False,
                        "http_status": resp.status,
                        "resource_type": resource_type,
                        "resource_id": resource_id,
                        "code": "TRANSFER_INCOMPLETE",
                        "error": f"Truncated JSON response: received {len(raw)} of {expected_len} bytes",
                    }
                if not raw:
                    return {
                        "authorized": False,
                        "status": "unexpected_response",
                        "is_online": True,
                        "http_status": resp.status,
                        "resource_type": resource_type,
                        "resource_id": resource_id,
                        "code": "EMPTY_PAYLOAD",
                        "error": f"Empty JSON response from OMA gateway for {resource_type}",
                    }
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as exc:
                    return {
                        "authorized": False,
                        "status": "unexpected_response",
                        "is_online": True,
                        "http_status": resp.status,
                        "resource_type": resource_type,
                        "resource_id": resource_id,
                        "code": "INVALID_JSON_PAYLOAD",
                        "error": f"Invalid JSON payload from OMA gateway: {exc}",
                    }
                if not isinstance(data, dict):
                    return {
                        "authorized": False,
                        "status": "unexpected_response",
                        "is_online": True,
                        "http_status": resp.status,
                        "resource_type": resource_type,
                        "resource_id": resource_id,
                        "code": "UNEXPECTED_JSON_SHAPE",
                        "error": f"Expected JSON object from OMA gateway for {resource_type}",
                    }
                return {
                    "authorized": True,
                    "status": "authorized",
                    "is_online": True,
                    "http_status": resp.status,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "payload_sha256": expected_sha,
                    "data": data,
                }

            if media_type == "application/json":
                return {
                    "authorized": False,
                    "status": "unexpected_response",
                    "is_online": True,
                    "http_status": resp.status,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "code": "UNEXPECTED_JSON_RESPONSE",
                    "error": f"Unexpected application/json response for binary resource '{resource_type}'",
                }
            allowed_mimes = ALLOWED_BINARY_MIME_TYPES.get(resource_type)
            if allowed_mimes is not None and media_type not in allowed_mimes:
                return {
                    "authorized": False,
                    "status": "unexpected_response",
                    "is_online": True,
                    "http_status": resp.status,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "code": "UNEXPECTED_CONTENT_TYPE",
                    "error": f"Incompatible Content-Type '{media_type or 'missing'}' for binary resource '{resource_type}'",
                }
            if not (expected_sha and re.fullmatch(r"[0-9a-f]{64}", expected_sha)):
                return {
                    "authorized": False,
                    "status": "unexpected_response",
                    "is_online": True,
                    "http_status": resp.status,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "code": "MISSING_OR_INVALID_DIGEST_HEADER",
                    "error": f"Missing or invalid X-Payload-SHA256 digest header for binary resource '{resource_type}'",
                }
            if expected_len is not None and expected_len == 0:
                return {
                    "authorized": False,
                    "status": "unexpected_response",
                    "is_online": True,
                    "http_status": resp.status,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "code": "EMPTY_PAYLOAD",
                    "error": f"Declared empty (0-byte) payload for binary resource '{resource_type}'",
                }

            if dest_path is not None:
                try:
                    if dest_path.exists() and dest_path.is_dir():
                        raise IsADirectoryError(f"Output path is a directory: {dest_path}")
                    parent_dir = dest_path.parent
                    if not parent_dir.exists() or not parent_dir.is_dir():
                        raise FileNotFoundError(f"Destination directory does not exist: {parent_dir}")
                    tf = tempfile.NamedTemporaryFile(
                        dir=parent_dir, prefix=".oma_pr_", suffix=".tmp", delete=False
                    )
                    tmp_path = Path(tf.name)
                    out_fh = tf
                except OSError as disk_exc:
                    return {
                        "authorized": False,
                        "status": "disk_error",
                        "is_online": True,
                        "http_status": resp.status,
                        "resource_type": resource_type,
                        "resource_id": resource_id,
                        "code": "DISK_ERROR",
                        "error": f"Cannot stage output in destination directory: {disk_exc}",
                    }

            h = hashlib.sha256()
            total = 0
            while True:
                try:
                    chunk = resp.read(CHUNK_SIZE)
                except (http.client.IncompleteRead, urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException) as net_exc:
                    return {
                        "authorized": False,
                        "status": "transfer_incomplete",
                        "is_online": False,
                        "http_status": resp.status,
                        "resource_type": resource_type,
                        "resource_id": resource_id,
                        "code": "TRANSFER_INCOMPLETE",
                        "error": f"Binary payload transfer interrupted: {net_exc}",
                    }
                if not chunk:
                    break
                h.update(chunk)
                total += len(chunk)
                if out_fh is not None:
                    try:
                        out_fh.write(chunk)
                    except OSError as disk_exc:
                        return {
                            "authorized": False,
                            "status": "disk_error",
                            "is_online": True,
                            "http_status": resp.status,
                            "resource_type": resource_type,
                            "resource_id": resource_id,
                            "code": "DISK_ERROR",
                            "error": f"Local disk write failed: {disk_exc}",
                        }

            if out_fh is not None:
                try:
                    out_fh.flush()
                    os.fsync(out_fh.fileno())
                    out_fh.close()
                    out_fh = None
                except OSError as disk_exc:
                    return {
                        "authorized": False,
                        "status": "disk_error",
                        "is_online": True,
                        "http_status": resp.status,
                        "resource_type": resource_type,
                        "resource_id": resource_id,
                        "code": "DISK_ERROR",
                        "error": f"Local disk flush failed: {disk_exc}",
                    }

            if total == 0:
                return {
                    "authorized": False,
                    "status": "unexpected_response",
                    "is_online": True,
                    "http_status": resp.status,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "code": "EMPTY_PAYLOAD",
                    "error": f"Received empty (0-byte) binary payload for '{resource_type}'",
                }
            if expected_len is not None and total != expected_len:
                return {
                    "authorized": False,
                    "status": "transfer_incomplete",
                    "is_online": False,
                    "http_status": resp.status,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "code": "TRANSFER_INCOMPLETE",
                    "error": f"Truncated binary payload: received {total} of {expected_len} declared bytes",
                }

            actual_sha = h.hexdigest()
            if actual_sha != expected_sha:
                return {
                    "authorized": False,
                    "status": "integrity_failed",
                    "is_online": True,
                    "http_status": resp.status,
                    "resource_type": resource_type,
                    "resource_id": resource_id,
                    "code": "INTEGRITY_MISMATCH",
                    "error": f"Private payload SHA-256 mismatch: {actual_sha} != {expected_sha}",
                }

            if dest_path is not None and tmp_path is not None:
                try:
                    os.replace(tmp_path, dest_path)
                    tmp_path = None
                except OSError as disk_exc:
                    return {
                        "authorized": False,
                        "status": "disk_error",
                        "is_online": True,
                        "http_status": resp.status,
                        "resource_type": resource_type,
                        "resource_id": resource_id,
                        "code": "DISK_ERROR",
                        "error": f"Atomic replace of destination failed: {disk_exc}",
                    }

            return {
                "authorized": True,
                "status": "authorized",
                "is_online": True,
                "http_status": resp.status,
                "resource_type": resource_type,
                "resource_id": resource_id,
                "bytes": total,
                "payload_sha256": actual_sha,
                "output_file": str(dest_path) if dest_path is not None else None,
            }
    finally:
        if out_fh is not None:
            try:
                out_fh.close()
            except OSError:
                pass
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def benchmark_archive(archive_path: Path, keys_path: Path) -> Dict[str, Any]:
    archive_path = Path(archive_path)
    trusted = load_trusted_keys(keys_path)
    tracemalloc.start()
    t0 = time.perf_counter()
    digest = hash_file_chunked(archive_path)
    ver = verify_zav_archive_chunked(archive_path, trusted)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {
        "file_path": str(archive_path),
        "file_bytes": archive_path.stat().st_size,
        "sha256": digest,
        "is_valid": ver["is_valid"],
        "key_id": ver["key_id"],
        "elapsed_ms": round(elapsed_ms, 2),
        "peak_heap_kib": round(peak_bytes / 1024.0, 2),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="zav-player", description="OMA ZAV Free Desktop Player & Verifier")
    parser.add_argument("--storage-dir", type=Path, default=default_storage_dir())
    parser.add_argument("--keys", type=Path, default=None, help="Path to trusted_keys.json")
    parser.add_argument("--config", type=Path, default=None, help="Path to player_config.json")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_k = sub.add_parser("install-keys", help="Download and install OMA trusted public keys")
    p_k.add_argument("--server", default=None)

    p_o = sub.add_parser("open", help="Open a .zav/.zavlight/.zavdelta archive")
    p_o.add_argument("file", type=Path)
    p_o.add_argument("--server", default=None)
    p_o.add_argument("--offline", action="store_true")
    p_o.add_argument("--token", default=None)
    p_o.add_argument("--client", default=None)

    p_v = sub.add_parser("verify", help="Verify local archive offline against trusted public keys")
    p_v.add_argument("file", type=Path)

    p_b = sub.add_parser("benchmark", help="Measure chunked verification time and peak Python heap")
    p_b.add_argument("file", type=Path)

    p_rb = sub.add_parser("rollback", help="Roll back latest delta overlay while keeping base Full archive intact")
    p_rb.add_argument("file", type=Path)

    p_pr = sub.add_parser("private-read", help="Read authorized private resource via OMA unified online gateway")
    p_pr.add_argument("--server", default=None)
    p_pr.add_argument("--token", required=True)
    p_pr.add_argument("--client", required=True)
    p_pr.add_argument("--resource-type", required=True, choices=["agreement_document", "package_private", "statement_extract", "master_original"])
    p_pr.add_argument("--resource-id", required=True)
    p_pr.add_argument("--version", type=int, default=None)
    p_pr.add_argument("--territory", default="WORLDWIDE")
    p_pr.add_argument("--periodo", default=None)
    p_pr.add_argument("--domain", default=None)
    p_pr.add_argument("--subject", default=None)
    p_pr.add_argument("--output", type=Path, default=None)

    p_gui = sub.add_parser("gui", help="Launch local loopback graphical interface for ZAV Player")
    p_gui.add_argument("file", nargs="?", type=Path, default=None)
    p_gui.add_argument("--server", default=None)
    p_gui.add_argument("--offline", action="store_true")
    p_gui.add_argument("--port", type=int, default=0)
    p_gui.add_argument("--no-browser", action="store_true")

    args = parser.parse_args(argv)
    keys_path = args.keys or (args.storage_dir / "trusted_keys.json")
    # Also check bundled trusted_keys.json next to executable/script if user storage has none
    if not keys_path.is_file():
        bundled = Path(__file__).resolve().parent / "trusted_keys.json"
        if bundled.is_file():
            keys_path = bundled

    player_cfg = load_player_config(args.config, args.storage_dir)

    if args.cmd == "install-keys":
        srv = (args.server or player_cfg.get("default_server_url") or "").strip()
        if not srv:
            parser.error("install-keys requires --server or a configured default_server_url in player_config.json")
        res = install_trusted_keys_from_server(srv, keys_path)
    elif args.cmd == "open":
        if args.offline:
            effective_server = None
        else:
            effective_server = (args.server or player_cfg.get("default_server_url") or "").strip() or None
        res = open_or_update_package(
            args.file, keys_path, args.storage_dir,
            server_url=effective_server, offline=args.offline,
            auth_token=args.token, client_id=args.client,
            controlled_update_errors=True,
        )
        # Persist last sanitized public open result so native OS double-click / ShellExecute can be inspected cleanly
        try:
            args.storage_dir.mkdir(parents=True, exist_ok=True)
            _atomic_write_json(args.storage_dir / "last_open_result.json", res)
        except OSError:
            pass
    elif args.cmd == "verify":
        res = verify_zav_archive_chunked(args.file, load_trusted_keys(keys_path))
    elif args.cmd == "benchmark":
        res = benchmark_archive(args.file, keys_path)
    elif args.cmd == "rollback":
        res = rollback_package(args.file, args.storage_dir, keys_path=keys_path, controlled_errors=True)
    elif args.cmd == "private-read":
        srv = (args.server or player_cfg.get("default_server_url") or "").strip()
        if not srv:
            parser.error("private-read requires --server or a configured default_server_url in player_config.json")
        res = read_private_resource_online(
            server_url=srv,
            auth_token=args.token,
            client_id=args.client,
            resource_type=args.resource_type,
            resource_id=args.resource_id,
            version=args.version,
            territory=args.territory,
            periodo=args.periodo,
            domain=args.domain,
            subject_id=args.subject,
            output_file=args.output,
        )
    elif args.cmd == "gui":
        import importlib.util
        gui_mod_path = Path(__file__).resolve().parent / "zav_player_gui.py"
        spec = importlib.util.spec_from_file_location("zav_player_gui", gui_mod_path)
        if not spec or not spec.loader:
            raise RuntimeError(f"Unable to load GUI module from {gui_mod_path}")
        gui_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gui_mod)
        srv = "" if args.offline else ((args.server or player_cfg.get("default_server_url") or "").strip())
        return gui_mod.launch_gui(
            storage_dir=args.storage_dir,
            keys_path=keys_path,
            default_server_url=srv,
            initial_file=args.file,
            port=args.port,
            open_browser=not args.no_browser,
            offline=args.offline,
        )
    else:
        return 2

    print(json.dumps(res, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
