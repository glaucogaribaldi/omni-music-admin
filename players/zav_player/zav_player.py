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
import io
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import struct
import sys
import tempfile
import time
import tracemalloc
from typing import Any, Dict, List, Optional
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


def _sync_public_covers(
    archive_path: Path,
    active_delta_path: Optional[Path],
    active_manifest: Dict[str, Any],
    pkg_dir: Path,
) -> List[Dict[str, Any]]:
    """Extracts and verifies authorized embedded public cover images for offline viewing.
    Clears stale extracted covers first so rollbacks cleanly revert the image on disk.
    Gracefully handles legacy archives that lack embedded cover bytes."""
    covers_dir = pkg_dir / "public_covers"
    if covers_dir.exists():
        for old in covers_dir.iterdir():
            if old.is_file():
                old.unlink(missing_ok=True)

    cover_specs = list(active_manifest.get("authorized_covers") or [])
    if not cover_specs:
        return []

    source_candidates: List[Path] = []
    if active_delta_path and Path(active_delta_path).is_file():
        source_candidates.append(Path(active_delta_path))
    if Path(archive_path).is_file():
        source_candidates.append(Path(archive_path))

    results: List[Dict[str, Any]] = []
    for spec in cover_specs:
        rel_id = spec.get("release_id") or spec.get("entity_id")
        ent_type = spec.get("entity_type") or "release"
        expected_sha = (spec.get("sha256") or "").strip().lower()
        arc_entry = (spec.get("archive_entry") or "").strip()
        is_auth = bool(spec.get("authorized"))

        if not is_auth:
            results.append({
                "entity_type": ent_type,
                "entity_id": rel_id,
                "release_id": rel_id,
                "sha256": expected_sha or None,
                "authorized": False,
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


def rollback_package(archive_path: Path, storage_dir: Path) -> Dict[str, Any]:
    """Rolls back the latest applied delta revision for a preserved Full archive while
    verifying the base Full archive and its encrypted master entries remain intact byte-for-byte."""
    archive_path = Path(archive_path)
    with ZipFile(archive_path, "r") as zf:
        base_manifest = json.loads(zf.read("manifest.json"))
    pkg_id = base_manifest["package_id"]
    safe_id = hashlib.sha256(pkg_id.encode("utf-8")).hexdigest()
    pkg_dir = Path(storage_dir) / "package_state" / safe_id
    state_file = pkg_dir / "state.json"
    if not state_file.is_file():
        raise ValueError(f"No revision history recorded for {pkg_id}")
    state = json.loads(state_file.read_text(encoding="utf-8"))
    history = list(state.get("history") or [])
    if len(history) < 2:
        raise ValueError(f"Already at base revision {state.get('base_full_revision')} for {pkg_id}")
    removed = history.pop()
    prev = history[-1]
    base_full = Path(state["base_full_path"])
    if not base_full.is_file() or hash_file_chunked(base_full) != state["base_full_sha256"]:
        raise ValueError("Base Full archive digest mismatch during rollback")
    state["history"] = history
    state["active_revision"] = int(prev["revision"])
    state["active_delta_path"] = None if prev["kind"] == "base_full" else prev["archive_path"]
    state["active_delta_sha256"] = None if prev["kind"] == "base_full" else prev["sha256"]
    _atomic_write_json(state_file, state)

    restored_manifest = base_manifest
    restored_delta = Path(state["active_delta_path"]) if state["active_delta_path"] else None
    if restored_delta:
        with ZipFile(restored_delta, "r") as dzf:
            restored_manifest = _merge_delta_manifest(base_manifest, json.loads(dzf.read("manifest.json")))

    active_covers = _sync_public_covers(base_full, restored_delta, restored_manifest, pkg_dir)

    return {
        "package_id": pkg_id,
        "rolled_back_from": int(removed["revision"]),
        "active_revision": int(prev["revision"]),
        "base_full_path": str(base_full),
        "base_full_sha256": state["base_full_sha256"],
        "base_master_entries": _archive_master_entries(base_full),
        "active_delta_path": state["active_delta_path"],
        "active_covers": active_covers,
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
) -> Dict[str, Any]:
    archive_path = Path(archive_path)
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

    base_masters = _archive_master_entries(archive_path)
    base_has_masters = len(base_masters) > 0
    safe_id = hashlib.sha256(pkg_id.encode("utf-8")).hexdigest()
    pkg_dir = state_root / safe_id
    state_file = pkg_dir / "state.json"

    # Reload any verified delta overlay or managed Full upgrade previously persisted for this archive (restart-safe!)
    active_manifest: Dict[str, Any] = dict(manifest)
    active_delta_path: Optional[Path] = None
    active_base_path: Path = archive_path
    saved_state: Optional[Dict[str, Any]] = None
    if base_has_masters and state_file.is_file():
        try:
            saved_state = json.loads(state_file.read_text(encoding="utf-8"))
            if saved_state.get("package_id") == pkg_id:
                saved_rev = int(saved_state.get("active_revision") or 0)
                managed_full = saved_state.get("active_full_path")
                if managed_full and saved_rev > local_rev and Path(managed_full).is_file():
                    fver = verify_zav_archive_chunked(Path(managed_full), trusted)
                    if (
                        fver["is_valid"]
                        and fver["manifest"].get("package_id") == pkg_id
                        and int(fver["manifest"].get("revision") or 0) == saved_rev
                    ):
                        active_base_path = Path(managed_full)
                        local_rev = saved_rev
                        active_manifest = dict(fver["manifest"])
                        base_masters = _archive_master_entries(active_base_path)
                        base_has_masters = len(base_masters) > 0
                elif saved_state.get("active_delta_path") and saved_rev > local_rev:
                    dp = Path(saved_state["active_delta_path"])
                    if dp.is_file():
                        dver = verify_zav_archive_chunked(dp, trusted)
                        if (
                            dver["is_valid"]
                            and dver["manifest"].get("package_id") == pkg_id
                            and int(dver["manifest"].get("revision") or 0) == saved_rev
                        ):
                            local_rev = saved_rev
                            active_delta_path = dp
                            active_manifest = _merge_delta_manifest(manifest, dver["manifest"])
        except Exception:
            saved_state = None

    if offline or not server_url:
        active_covers = _sync_public_covers(active_base_path, active_delta_path, active_manifest, pkg_dir)
        return {
            "package_id": pkg_id,
            "revision": local_rev,
            "latest_available_revision": local_rev,
            "is_online": False,
            "is_signature_valid": True,
            "is_verified_online": False,
            "is_revoked": False,
            "has_update": False,
            "updated": False,
            "update_requires_auth": False,
            "update_status": "offline",
            "active_view": "public",
            "file_path": str(active_base_path),
            "base_full_path": str(active_base_path) if base_has_masters else None,
            "base_full_preserved": base_has_masters,
            "base_master_entries": base_masters,
            "delta_path": str(active_delta_path) if active_delta_path else None,
            "active_covers": active_covers,
            "display_status": f"Offline · revision {local_rev}",
            "diagnostics": ver["diagnostics"],
            "public_manifest": _extract_public_manifest(active_manifest),
        }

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
    except (urllib.error.URLError, OSError, TimeoutError):
        active_covers = _sync_public_covers(active_base_path, active_delta_path, active_manifest, pkg_dir)
        return {
            "package_id": pkg_id,
            "revision": local_rev,
            "latest_available_revision": local_rev,
            "is_online": False,
            "is_signature_valid": True,
            "is_verified_online": False,
            "is_revoked": False,
            "has_update": False,
            "updated": False,
            "update_requires_auth": False,
            "update_status": "service_unreachable",
            "active_view": "public",
            "file_path": str(active_base_path),
            "base_full_path": str(active_base_path) if base_has_masters else None,
            "base_full_preserved": base_has_masters,
            "base_master_entries": base_masters,
            "delta_path": str(active_delta_path) if active_delta_path else None,
            "active_covers": active_covers,
            "display_status": f"Offline · revision {local_rev} (Service Unavailable)",
            "public_manifest": _extract_public_manifest(active_manifest),
        }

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
    resume_meta = None
    latest_available_rev = int(status_info.get("latest_revision") or local_rev)
    latest_pkg_type = (status_info.get("latest_package_type") or "").strip().lower() or None
    public_update_url = (status_info.get("public_update_url") or "").strip() or None
    auth_download_url = (status_info.get("authenticated_download_url") or "").strip() or None
    update_requires_auth = False
    update_status = "current"
    update_http_status: Optional[int] = None
    update_diagnostics: Optional[str] = None

    if status_info.get("has_update"):
        target_rev = latest_available_rev
        expected_sha = (status_info.get("latest_package_sha256") or "").strip().lower() or None
        pkg_quoted = urllib.parse.quote(pkg_id, safe="")

        # Respect explicit public_update_url=None and latest_package_type=='full' for anonymous visitors:
        # DO NOT request /api/zav/public/updates/... when the server declares the update requires auth!
        explicit_no_public_url = ("public_update_url" in status_info) and (public_update_url is None)
        if not auth_token and (explicit_no_public_url or latest_pkg_type == "full"):
            update_requires_auth = True
            update_status = "auth_required"
            update_diagnostics = (
                f"Revision {target_rev} ({latest_pkg_type or 'full'}) requires authentication and authorization; "
                f"displaying verified local revision {local_rev}."
            )
        else:
            ro = is_read_only_path(archive_path)
            part_path = managed_dir / f"{safe_id}_rev{target_rev}.part"
            dl_path = (
                (auth_download_url or f"/api/zav/packages/{pkg_quoted}/{target_rev}/download")
                if auth_token
                else (public_update_url or f"/api/zav/public/updates/{pkg_quoted}/{target_rev}")
            )
            existing = part_path.stat().st_size if part_path.is_file() else 0
            dl_hdrs = dict(hdrs)
            if existing > 0:
                dl_hdrs["Range"] = f"bytes={existing}-"
            req_dl = urllib.request.Request(f"{server_url.rstrip('/')}{dl_path}", headers=dl_hdrs)
            header_sha = None
            download_ok = False
            try:
                with urllib.request.urlopen(req_dl, timeout=30.0) as resp:
                    header_sha = (resp.headers.get("X-Package-SHA256") or "").strip().lower() or None
                    mode = "ab" if (resp.status == 206 and existing > 0) else "wb"
                    if mode == "wb":
                        existing = 0
                    written = 0
                    with part_path.open(mode) as out_fh:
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
                        out_fh.flush()
                        os.fsync(out_fh.fileno())
                    resume_meta = {"http_status": resp.status, "resumed_from": existing, "written": written}
                    download_ok = True
            except urllib.error.HTTPError as exc:
                part_path.unlink(missing_ok=True)
                raw_err = exc.read().decode("utf-8", errors="replace")
                try:
                    err_obj = json.loads(raw_err)
                    err_msg = err_obj.get("error") or raw_err
                except Exception:
                    err_msg = raw_err
                update_http_status = exc.code
                if exc.code in (401, 403):
                    update_requires_auth = True
                    update_status = "authorization_denied"
                    update_diagnostics = (
                        f"Update to revision {target_rev} ({latest_pkg_type or 'package'}) denied (HTTP {exc.code}): "
                        f"{err_msg}. Retaining verified local revision {local_rev}."
                    )
                else:
                    update_status = "update_download_error"
                    update_diagnostics = (
                        f"Update download failed (HTTP {exc.code}): {err_msg}. Retaining verified local revision {local_rev}."
                    )
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                update_status = "service_unreachable"
                update_diagnostics = (
                    f"OMA service became unreachable during update to revision {target_rev}: {exc}. "
                    f"Retaining verified local revision {local_rev}."
                )

            if download_ok:
                # STRICT PRE-SWAP VERIFICATION: digest + signature + package_id + revision + live status!
                actual_sha = hash_file_chunked(part_path)
                if expected_sha and actual_sha != expected_sha:
                    part_path.unlink(missing_ok=True)
                    raise ValueError(f"Downloaded update SHA-256 mismatch against status: {actual_sha} != {expected_sha}")
                if header_sha and actual_sha != header_sha:
                    part_path.unlink(missing_ok=True)
                    raise ValueError(f"Downloaded update SHA-256 mismatch against header: {actual_sha} != {header_sha}")

                ver_new = verify_zav_archive_chunked(part_path, trusted)
                if (
                    not ver_new["is_valid"]
                    or ver_new["manifest"].get("package_id") != pkg_id
                    or int(ver_new["manifest"].get("revision", -1)) != target_rev
                ):
                    part_path.unlink(missing_ok=True)
                    raise ValueError("Downloaded update failed package_id, revision, or signature verification")

                qs_after = urllib.parse.urlencode({"package_id": pkg_id, "client_revision": str(target_rev)})
                req_after = urllib.request.Request(f"{server_url.rstrip('/')}/api/zav/public/status?{qs_after}", headers=hdrs)
                with urllib.request.urlopen(req_after, timeout=15.0) as resp_after:
                    status_after = json.loads(resp_after.read().decode("utf-8"))
                if status_after.get("status") != "current" or status_after.get("is_revoked"):
                    part_path.unlink(missing_ok=True)
                    raise ValueError(f"Target revision {target_rev} is no longer current (status={status_after.get('status')})")

                incoming_masters = _archive_master_entries(part_path)
                incoming_is_delta = (len(incoming_masters) == 0)

                if base_has_masters and incoming_is_delta:
                    # CRITICAL MASTER PRESERVATION: NEVER overwrite the Full archive with a Delta!
                    # Store the verified Delta separately in package_state/<hash>/deltas/ and record state.json.
                    deltas_dir = pkg_dir / "deltas"
                    deltas_dir.mkdir(parents=True, exist_ok=True)
                    delta_dest = deltas_dir / f"rev{target_rev}.zavdelta"
                    _atomic_copy_file(part_path, delta_dest)
                    part_path.unlink(missing_ok=True)

                    base_sha = hash_file_chunked(active_base_path)
                    history = list((saved_state or {}).get("history") or [])
                    if not history:
                        history.append({
                            "revision": int(manifest["revision"]),
                            "archive_path": str(active_base_path),
                            "sha256": base_sha,
                            "kind": "base_full",
                        })
                    history.append({
                        "revision": target_rev,
                        "archive_path": str(delta_dest),
                        "sha256": actual_sha,
                        "kind": "delta",
                    })
                    _atomic_write_json(state_file, {
                        "package_id": pkg_id,
                        "base_full_path": str(active_base_path),
                        "base_full_revision": int(history[0]["revision"]),
                        "base_full_sha256": base_sha,
                        "base_master_entries": base_masters,
                        "active_revision": target_rev,
                        "active_delta_path": str(delta_dest),
                        "active_delta_sha256": actual_sha,
                        "history": history,
                    })
                    active_delta_path = delta_dest
                    active_manifest = _merge_delta_manifest(manifest, ver_new["manifest"])
                    active_path = active_base_path  # Base Full stays untouched at its original path!
                    local_rev = target_rev
                    updated = True
                    update_status = "updated"
                else:
                    target_dest = (managed_dir / f"{safe_id}_rev{target_rev}.zav") if ro else archive_path
                    _atomic_copy_file(part_path, target_dest)
                    part_path.unlink(missing_ok=True)
                    active_path = target_dest
                    active_delta_path = None
                    active_manifest = dict(ver_new["manifest"])
                    if incoming_masters:
                        base_masters = incoming_masters
                        base_has_masters = True
                        history = list((saved_state or {}).get("history") or [])
                        history.append({
                            "revision": target_rev,
                            "archive_path": str(target_dest),
                            "sha256": actual_sha,
                            "kind": "full",
                        })
                        _atomic_write_json(state_file, {
                            "package_id": pkg_id,
                            "base_full_path": str(target_dest),
                            "base_full_revision": target_rev,
                            "base_full_sha256": actual_sha,
                            "base_master_entries": incoming_masters,
                            "active_revision": target_rev,
                            "active_full_path": str(target_dest) if str(target_dest) != str(archive_path) else None,
                            "active_delta_path": None,
                            "active_delta_sha256": None,
                            "history": history,
                        })
                    local_rev = target_rev
                    updated = True
                    update_status = "updated"

    active_covers = _sync_public_covers(active_path, active_delta_path, active_manifest, pkg_dir)
    if update_status == "auth_required":
        disp = f"Verified · revision {local_rev} (Update revision {latest_available_rev} [{latest_pkg_type or 'full'}] requires authentication & authorization)"
    elif update_status == "authorization_denied":
        disp = f"Verified · revision {local_rev} (Update revision {latest_available_rev} denied: HTTP {update_http_status} — authorization required)"
    elif update_status in ("service_unreachable", "update_download_error"):
        disp = f"Verified · revision {local_rev} (Update revision {latest_available_rev} deferred: {update_status})"
    else:
        disp = f"Verified · revision {local_rev}"

    return {
        "package_id": pkg_id,
        "revision": local_rev,
        "latest_available_revision": latest_available_rev,
        "latest_package_type": latest_pkg_type,
        "is_online": True,
        "is_signature_valid": True,
        "is_verified_online": True,
        "is_revoked": False,
        "has_update": latest_available_rev > local_rev,
        "updated": updated,
        "update_requires_auth": update_requires_auth,
        "update_status": update_status,
        "update_http_status": update_http_status,
        "authenticated_download_url": auth_download_url if update_requires_auth else None,
        "managed_copy_used": (str(active_path) != str(archive_path)) or (active_delta_path is not None and is_read_only_path(archive_path)),
        "base_full_path": str(active_path) if base_has_masters else None,
        "base_full_preserved": base_has_masters,
        "base_master_entries": base_masters,
        "delta_path": str(active_delta_path) if active_delta_path else None,
        "active_covers": active_covers,
        "resume": resume_meta,
        "active_view": "public",
        "file_path": str(active_path),
        "display_status": disp,
        "diagnostics": update_diagnostics or ver["diagnostics"],
        "public_manifest": _extract_public_manifest(active_manifest),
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
    with explicit X-OMA-Subject representation selection. Never caches keys on disk."""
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
    try:
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            ctype = resp.headers.get("Content-Type") or ""
            expected_sha = (resp.headers.get("X-Payload-SHA256") or "").strip().lower() or None
            if "application/json" in ctype:
                raw = resp.read()
                data = json.loads(raw.decode("utf-8"))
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
            # Stream binary payload in bounded 256 KiB chunks while hashing
            h = hashlib.sha256()
            total = 0
            out_fh = Path(output_file).open("wb") if output_file else None
            try:
                while True:
                    chunk = resp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    h.update(chunk)
                    total += len(chunk)
                    if out_fh:
                        out_fh.write(chunk)
            finally:
                if out_fh:
                    out_fh.flush()
                    os.fsync(out_fh.fileno())
                    out_fh.close()
            actual_sha = h.hexdigest()
            if expected_sha and actual_sha != expected_sha:
                if output_file:
                    Path(output_file).unlink(missing_ok=True)
                raise ValueError(f"Private payload SHA-256 mismatch: {actual_sha} != {expected_sha}")
            return {
                "authorized": True,
                "status": "authorized",
                "is_online": True,
                "http_status": resp.status,
                "resource_type": resource_type,
                "resource_id": resource_id,
                "bytes": total,
                "payload_sha256": actual_sha,
                "output_file": str(output_file) if output_file else None,
            }
    except urllib.error.HTTPError as e:
        if output_file:
            Path(output_file).unlink(missing_ok=True)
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
    except (urllib.error.URLError, OSError, TimeoutError):
        if output_file:
            Path(output_file).unlink(missing_ok=True)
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
        res = rollback_package(args.file, args.storage_dir)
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
    else:
        return 2

    print(json.dumps(res, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
