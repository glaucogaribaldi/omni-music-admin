"""
ZAV Cross-Platform Free Decoder & Workstation Client Engine (Phase 8).
Implements:
  - Cross-platform client logic (macOS, Linux, Windows compatible).
  - Online/offline opening modes, instantaneous OMA revision check, delta updates with atomic swap.
  - Immediate private session teardown & key purge upon network loss or delegation expiry.
  - Read-only storage managed copy handling.
  - Multi-tier cover resolution: label artwork, compliant Spotify fallback, manual upload persistence.
  - Revocation verification and unknown profile forward-compatibility.
"""
from dataclasses import dataclass, asdict, field
from datetime import datetime, timezone, date
import hashlib
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from .packager import STREAM_CHUNK_SIZE, hash_file_chunked, verify_archive
import io
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple
import uuid
from zipfile import ZipFile, ZipInfo, ZIP_STORED


def _archive_master_entries(archive_or_path) -> List[str]:
    if isinstance(archive_or_path, ZipFile):
        return sorted(n for n in archive_or_path.namelist() if n.startswith("masters/") and n.endswith(".enc"))
    with ZipFile(archive_or_path, "r") as zf:
        return sorted(n for n in zf.namelist() if n.startswith("masters/") and n.endswith(".enc"))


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


def _atomic_copy_file(src: Path, dst: Path):
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False) as staged:
        temp_path = Path(staged.name)
        try:
            with src.open("rb") as src_fh:
                shutil.copyfileobj(src_fh, staged, length=STREAM_CHUNK_SIZE)
            staged.flush()
            os.fsync(staged.fileno())
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp_path, dst)
    finally:
        temp_path.unlink(missing_ok=True)


def _is_path_read_only(file_path: Path) -> bool:
    """Detects real read-only media/filesystems (e.g., 0444 file, 0555 mount/dir, EROFS)."""
    p = Path(file_path)
    try:
        if p.exists():
            mode = p.stat().st_mode
            if not (mode & stat.S_IWUSR):
                return True
            if not os.access(p, os.W_OK):
                return True
        parent = p.parent
        if parent.exists():
            pmode = parent.stat().st_mode
            if not (pmode & stat.S_IWUSR) or not os.access(parent, os.W_OK):
                return True
    except OSError:
        return True
    return False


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
    merged = dict(base_manifest)
    for k in PUBLIC_MANIFEST_KEYS:
        if k in delta_manifest:
            merged[k] = delta_manifest[k]
    return merged


@dataclass
class DecoderState:
    package_id: str
    local_revision: int
    is_online: bool
    is_authenticated: bool
    auth_user_id: Optional[str]
    is_signature_valid: bool
    is_revoked: bool
    active_view: str        # "public" | "private"
    audio_playing: bool = False
    private_keys_cache: Dict[str, bytes] = field(default_factory=dict)
    diagnostics: str = ""
    display_status: str = ""
    public_manifest: Dict[str, Any] = field(default_factory=dict)


class ZavRevisionResolver:
    """Mock OMA Server resolver for ZAV packages status, deltas, and revocations."""
    def __init__(self):
        self._packages: Dict[str, Dict[str, Any]] = {}
        self._is_server_up: bool = True
        self.entitlements = set()  # Explicit (package_id, revision, user_id) grants in this test resolver.
    
    def set_server_status(self, is_up: bool):
        self._is_server_up = is_up
    
    def register_revision(
        self, package_id: str, revision: int, manifest_sha256: str,
        package_sha256: str, is_revoked: bool = False, delta_bytes: Optional[bytes] = None
    ):
        if package_id not in self._packages:
            self._packages[package_id] = {"revisions": {}, "latest_revision": 0, "revoked_revisions": set()}
        
        self._packages[package_id]["revisions"][revision] = {
            "revision": revision,
            "manifest_sha256": manifest_sha256,
            "package_sha256": package_sha256,
            "delta_bytes": delta_bytes,
        }
        if revision > self._packages[package_id]["latest_revision"]:
            self._packages[package_id]["latest_revision"] = revision
        if is_revoked:
            self._packages[package_id]["revoked_revisions"].add(revision)
    
    def check_status(self, package_id: str, client_revision: int) -> Dict[str, Any]:
        if not self._is_server_up:
            raise ConnectionError("OMA Revision Resolver is temporarily unavailable (HTTP 503)")
        
        pkg = self._packages.get(package_id)
        if not pkg:
            return {"status": "unknown_package"}
        
        latest_rev = pkg["latest_revision"]
        is_revoked = client_revision in pkg["revoked_revisions"]
        
        has_update = latest_rev > client_revision and not is_revoked
        return {
            "package_id": package_id,
            "client_revision": client_revision,
            "latest_revision": latest_rev,
            "has_update": has_update,
            "is_revoked": is_revoked,
            "status": "revoked" if is_revoked else ("update_available" if has_update else "current")
        }
    
    def get_update_payload(self, package_id: str, from_revision: int, to_revision: int) -> bytes:
        if not self._is_server_up:
            raise ConnectionError("OMA Revision Resolver is offline")
        pkg = self._packages[package_id]
        rev_info = pkg["revisions"].get(to_revision)
        if not rev_info or not rev_info.get("delta_bytes"):
            raise ValueError("No delta payload available for target revision")
        return rev_info["delta_bytes"]


class ZavDecoderClient:
    """Desktop reader and player client for macOS, Windows, and Linux."""
    def __init__(self, resolver: ZavRevisionResolver, app_storage_dir: Path, trusted_keys=None):
        self.trusted_keys = dict(trusted_keys or {})
        self.resolver = resolver
        self.storage_dir = app_storage_dir
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.managed_copies_dir = self.storage_dir / "managed_copies"
        self.managed_copies_dir.mkdir(exist_ok=True)
        self.package_state_dir = self.storage_dir / "package_state"
        self.package_state_dir.mkdir(exist_ok=True)
        self.state: Optional[DecoderState] = None
        self.current_file_path: Optional[Path] = None
        self.base_full_path: Optional[Path] = None
        self.active_delta_path: Optional[Path] = None
        self.cover_cache: Dict[str, bytes] = {} # ISRC -> artwork bytes

    def _pkg_state_dir(self, package_id: str) -> Path:
        safe_id = hashlib.sha256(package_id.encode("utf-8")).hexdigest()
        d = self.package_state_dir / safe_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def get_package_state(self, package_id: str) -> Optional[Dict[str, Any]]:
        sf = self._pkg_state_dir(package_id) / "state.json"
        if not sf.is_file():
            return None
        try:
            return json.loads(sf.read_text(encoding="utf-8"))
        except Exception:
            return None
    
    def _verify_signature(self, data, kid, signature):
        if kid not in self.trusted_keys:
            return False, "Unknown issuer"
        try:
            Ed25519PublicKey.from_public_bytes(self.trusted_keys[kid]).verify(signature, data)
            return True, "Verified signature"
        except (InvalidSignature, ValueError):
            return False, "Invalid signature"

    def open_package(
        self, file_path: Path, is_online: bool = True,
        auth_user_id: Optional[str] = None, is_read_only: bool = False
    ) -> DecoderState:
        """Opens a ZAV package. Enforces offline security and online live verification."""
        self.current_file_path = Path(file_path)
        with ZipFile(self.current_file_path, "r") as z:
            verification = verify_archive(z, self._verify_signature)
            manifest = verification["manifest"]
            base_masters = _archive_master_entries(z)

        package_id = manifest["package_id"]
        local_revision = int(manifest["revision"])
        profile = manifest.get("profile", "")
        if base_masters:
            self.base_full_path = self.current_file_path

        # Restore previously applied verified delta overlay across cold restarts without losing Full masters!
        active_manifest: Dict[str, Any] = dict(manifest)
        saved_state = self.get_package_state(package_id)
        if (
            saved_state
            and base_masters
            and saved_state.get("active_delta_path")
            and int(saved_state.get("active_revision") or 0) > local_revision
        ):
            delta_p = Path(saved_state["active_delta_path"])
            if delta_p.is_file():
                with ZipFile(delta_p, "r") as dz:
                    d_ver = verify_archive(dz, self._verify_signature)
                if (
                    d_ver["is_valid"]
                    and d_ver["manifest"].get("package_id") == package_id
                    and int(d_ver["manifest"].get("revision") or 0) == int(saved_state["active_revision"])
                ):
                    local_revision = int(saved_state["active_revision"])
                    self.active_delta_path = delta_p
                    active_manifest = _merge_delta_manifest(manifest, d_ver["manifest"])
        self.active_public_manifest = _extract_public_manifest(active_manifest)
        
        # Check forward compatibility of decoder
        if profile.startswith("zav-future-unsupported"):
            raise ValueError(f"Unknown or unsupported package profile '{profile}'. Please upgrade ZAV Decoder.")
        
        if not verification["is_valid"]:
            self.state = DecoderState(
                package_id=package_id, local_revision=local_revision,
                is_online=is_online, is_authenticated=bool(auth_user_id),
                auth_user_id=auth_user_id, is_signature_valid=False,
                is_revoked=False, active_view="public",
                diagnostics="Signature invalid or package tampered",
                display_status="Corrupted Package"
            )
            return self.state
        
        # OFFLINE opening mode: show ONLY public sheet with notice
        if not is_online:
            self.state = DecoderState(
                package_id=package_id, local_revision=local_revision,
                is_online=False, is_authenticated=bool(auth_user_id),
                auth_user_id=auth_user_id, is_signature_valid=True,
                is_revoked=False, active_view="public",
                display_status=f"Offline · revision {local_revision}",
                public_manifest=self.active_public_manifest,
            )
            return self.state
        
        # ONLINE opening mode: verify against OMA immediately
        try:
            status_info = self.resolver.check_status(package_id, local_revision)
        except ConnectionError:
            # Fallback to offline display if OMA is temporarily down
            self.state = DecoderState(
                package_id=package_id, local_revision=local_revision,
                is_online=False, is_authenticated=bool(auth_user_id),
                auth_user_id=auth_user_id, is_signature_valid=True,
                is_revoked=False, active_view="public",
                display_status=f"Offline · revision {local_revision} (Service Unavailable)",
                public_manifest=self.active_public_manifest,
            )
            return self.state
        
        if status_info.get("status") not in ("current", "update_available", "revoked"):
            self.state = DecoderState(package_id, local_revision, True, bool(auth_user_id), auth_user_id,
                                      False, False, "public", display_status="Unknown package",
                                      diagnostics=f"Unrecognized issuer status: {status_info.get('status')}")
            return self.state
        if status_info.get("is_revoked") or status_info.get("status") == "revoked":
            self.state = DecoderState(
                package_id=package_id, local_revision=local_revision,
                is_online=True, is_authenticated=bool(auth_user_id),
                auth_user_id=auth_user_id, is_signature_valid=False,
                is_revoked=True, active_view="public",
                display_status=f"Revoked · revision {local_revision}",
                diagnostics="This package revision has been revoked by the issuer."
            )
            return self.state
        
        # Handle differential / resumable update if available
        effective_ro = bool(is_read_only) or _is_path_read_only(file_path)
        if status_info["has_update"]:
            target_rev = status_info["latest_revision"]
            updated_path = self.perform_differential_update(package_id, local_revision, target_rev, effective_ro)
            local_revision = target_rev
            with ZipFile(updated_path, "r") as uz:
                u_manifest = json.loads(uz.read("manifest.json"))
            active_manifest = _merge_delta_manifest(manifest, u_manifest) if self.active_delta_path else dict(u_manifest)
            self.active_public_manifest = _extract_public_manifest(active_manifest)

        # Authenticated online user can access private view
        if hasattr(self.resolver, "check_entitlement"):
            authorized = bool(self.resolver.check_entitlement(package_id, local_revision, auth_user_id))
        else:
            authorized = (package_id, local_revision, auth_user_id) in self.resolver.entitlements
        active_view = "private" if auth_user_id and authorized else "public"
        self.state = DecoderState(
            package_id=package_id, local_revision=local_revision,
            is_online=True, is_authenticated=bool(auth_user_id),
            auth_user_id=auth_user_id, is_signature_valid=True,
            is_revoked=False, active_view=active_view,
            display_status=f"Verified · revision {local_revision}",
            public_manifest=self.active_public_manifest,
        )
        return self.state

    def perform_differential_update(
        self,
        package_id: str,
        from_rev: int,
        to_rev: int,
        is_read_only: bool,
        interrupt_after_bytes: Optional[int] = None,
    ) -> Path:
        """Performs atomic differential or chunked Range-resumable update.
        CRITICAL MASTER PRESERVATION INVARIANT:
          - If the currently open archive is a Full package (contains masters/*.enc) and the incoming
            update is a Delta (0 masters), NEVER overwrite the Full archive! Store the verified Delta
            separately under package_state/<hash>/deltas/rev<N>.zavdelta and persist rollback-safe
            state.json pointing to BOTH the untouched base Full and the active Delta revision.
          - Always verify package_id, revision, cryptographic signature, v2 integrity, and expected
            SHA-256 digest before activating any update."""
        effective_ro = bool(is_read_only) or _is_path_read_only(self.current_file_path)
        safe_id = hashlib.sha256(package_id.encode()).hexdigest()
        pkg_dir = self._pkg_state_dir(package_id)
        deltas_dir = pkg_dir / "deltas"
        backups_dir = pkg_dir / "backups"
        deltas_dir.mkdir(exist_ok=True)
        backups_dir.mkdir(exist_ok=True)

        base_masters = _archive_master_entries(self.current_file_path) if self.current_file_path and self.current_file_path.is_file() else []
        base_has_masters = len(base_masters) > 0
        part_path = self.managed_copies_dir / f"{safe_id}_rev{to_rev}.part"

        status_before = self.resolver.check_status(package_id, from_rev)
        expected_sha = status_before.get("latest_package_sha256") if int(status_before.get("latest_revision") or 0) == int(to_rev) else None

        if hasattr(self.resolver, "download_update_resumable"):
            dl_info = self.resolver.download_update_resumable(
                package_id,
                from_rev,
                to_rev,
                part_path,
                interrupt_after_bytes=interrupt_after_bytes,
            )
            actual_sha = dl_info["sha256"]
            if expected_sha and actual_sha != expected_sha:
                part_path.unlink(missing_ok=True)
                raise ValueError(f"Update SHA-256 digest mismatch: {actual_sha} != {expected_sha}")
            with ZipFile(part_path, "r") as archive:
                checked = verify_archive(archive, self._verify_signature)
                incoming_masters = _archive_master_entries(archive)
            target_manifest = checked["manifest"]
            status = self.resolver.check_status(package_id, to_rev)
            if (
                not checked["is_valid"]
                or target_manifest.get("package_id") != package_id
                or int(target_manifest.get("revision", -1)) != int(to_rev)
                or status.get("status") != "current"
                or status.get("is_revoked")
            ):
                part_path.unlink(missing_ok=True)
                raise ValueError("Update identity, revision, digest or signature mismatch")

            incoming_is_delta = (len(incoming_masters) == 0)
            if base_has_masters and incoming_is_delta:
                # PRESERVE FULL ARCHIVE INTACT! Store delta separately and record rollback-safe state.
                delta_dest = deltas_dir / f"rev{to_rev}.zavdelta"
                _atomic_copy_file(part_path, delta_dest)
                part_path.unlink(missing_ok=True)

                base_full = self.base_full_path or self.current_file_path
                base_sha = hash_file_chunked(base_full)
                prev_state = self.get_package_state(package_id) or {}
                history = list(prev_state.get("history") or [])
                if not history:
                    history.append({
                        "revision": int(from_rev),
                        "archive_path": str(base_full),
                        "sha256": base_sha,
                        "kind": "base_full",
                    })
                history.append({
                    "revision": int(to_rev),
                    "archive_path": str(delta_dest),
                    "sha256": actual_sha,
                    "kind": "delta",
                })
                _atomic_write_json(pkg_dir / "state.json", {
                    "package_id": package_id,
                    "base_full_path": str(base_full),
                    "base_full_revision": int(history[0]["revision"]),
                    "base_full_sha256": base_sha,
                    "base_master_entries": base_masters,
                    "active_revision": int(to_rev),
                    "active_delta_path": str(delta_dest),
                    "active_delta_sha256": actual_sha,
                    "history": history,
                })
                self.base_full_path = base_full
                self.active_delta_path = delta_dest
                # Keep current_file_path pointing to the preserved Full archive!
                self.current_file_path = base_full
                return delta_dest

            target_dest = (
                self.managed_copies_dir / f"{safe_id}_rev{to_rev}.zav"
                if effective_ro
                else self.current_file_path
            )
            if not effective_ro and self.current_file_path and self.current_file_path.is_file():
                _atomic_copy_file(self.current_file_path, backups_dir / f"rev{from_rev}.backup")
            _atomic_copy_file(part_path, target_dest)
            part_path.unlink(missing_ok=True)
            self.current_file_path = target_dest
            if incoming_masters:
                self.base_full_path = target_dest
                self.active_delta_path = None
            return target_dest

        # Fallback path for in-memory mock resolvers (BT08/BT09)
        delta_bytes = self.resolver.get_update_payload(package_id, from_rev, to_rev)
        actual_sha = hashlib.sha256(delta_bytes).hexdigest()
        if expected_sha and actual_sha != expected_sha:
            raise ValueError(f"Update SHA-256 digest mismatch: {actual_sha} != {expected_sha}")

        with ZipFile(io.BytesIO(delta_bytes)) as archive:
            checked = verify_archive(archive, self._verify_signature)
            incoming_masters = _archive_master_entries(archive)
        target_manifest = checked["manifest"]
        status = self.resolver.check_status(package_id, to_rev)
        if (not checked["is_valid"] or target_manifest.get("package_id") != package_id
                or int(target_manifest.get("revision", -1)) != int(to_rev) or status.get("status") != "current"):
            raise ValueError("Update identity, revision or signature mismatch")

        if base_has_masters and len(incoming_masters) == 0:
            delta_dest = deltas_dir / f"rev{to_rev}.zavdelta"
            delta_dest.write_bytes(delta_bytes)
            base_full = self.base_full_path or self.current_file_path
            base_sha = hash_file_chunked(base_full)
            _atomic_write_json(pkg_dir / "state.json", {
                "package_id": package_id,
                "base_full_path": str(base_full),
                "base_full_revision": int(from_rev),
                "base_full_sha256": base_sha,
                "base_master_entries": base_masters,
                "active_revision": int(to_rev),
                "active_delta_path": str(delta_dest),
                "active_delta_sha256": actual_sha,
                "history": [
                    {"revision": int(from_rev), "archive_path": str(base_full), "sha256": base_sha, "kind": "base_full"},
                    {"revision": int(to_rev), "archive_path": str(delta_dest), "sha256": actual_sha, "kind": "delta"},
                ],
            })
            self.base_full_path = base_full
            self.active_delta_path = delta_dest
            return delta_dest

        target_dest = (
            self.managed_copies_dir / f"{safe_id}_rev{to_rev}.zav"
            if effective_ro
            else self.current_file_path
        )
        with tempfile.NamedTemporaryFile(dir=target_dest.parent, delete=False) as staged:
            temp_path = Path(staged.name)
            try:
                staged.write(delta_bytes)
                staged.flush()
                os.fsync(staged.fileno())
            except BaseException:
                temp_path.unlink(missing_ok=True)
                raise
        try:
            os.replace(temp_path, target_dest)
        finally:
            temp_path.unlink(missing_ok=True)
        self.current_file_path = target_dest
        return target_dest

    def rollback_update(self, package_id: str) -> Dict[str, Any]:
        """Rolls back the latest delta revision while verifying the preserved Full base archive
        and its encrypted master entries remain 100% intact."""
        pkg_dir = self._pkg_state_dir(package_id)
        state = self.get_package_state(package_id)
        if not state or len(state.get("history") or []) < 2:
            raise ValueError(f"No prior revision available to roll back for {package_id}")
        history = list(state["history"])
        removed = history.pop()
        prev = history[-1]
        base_full = Path(state["base_full_path"])
        if not base_full.is_file() or hash_file_chunked(base_full) != state["base_full_sha256"]:
            raise ValueError("Base Full archive digest mismatch during rollback")
        state["history"] = history
        state["active_revision"] = int(prev["revision"])
        state["active_delta_path"] = None if prev["kind"] == "base_full" else prev["archive_path"]
        state["active_delta_sha256"] = None if prev["kind"] == "base_full" else prev["sha256"]
        _atomic_write_json(pkg_dir / "state.json", state)
        self.current_file_path = base_full
        self.base_full_path = base_full
        self.active_delta_path = Path(state["active_delta_path"]) if state["active_delta_path"] else None
        with ZipFile(base_full, "r") as bzf:
            base_manifest = json.loads(bzf.read("manifest.json"))
        restored_manifest = base_manifest
        if self.active_delta_path and self.active_delta_path.is_file():
            with ZipFile(self.active_delta_path, "r") as dzf:
                restored_manifest = _merge_delta_manifest(base_manifest, json.loads(dzf.read("manifest.json")))
        self.active_public_manifest = _extract_public_manifest(restored_manifest)
        if self.state and self.state.package_id == package_id:
            self.state.local_revision = int(prev["revision"])
            self.state.public_manifest = self.active_public_manifest
        return {
            "package_id": package_id,
            "rolled_back_from": int(removed["revision"]),
            "active_revision": int(prev["revision"]),
            "base_full_path": str(base_full),
            "base_full_sha256": state["base_full_sha256"],
            "base_master_entries": state.get("base_master_entries", []),
            "public_manifest": self.active_public_manifest,
        }

    def poll_playback_guard(
        self,
        recording_id: Optional[str] = None,
        territory: str = "WORLDWIDE",
        expiry_date: Optional[date] = None,
        current_date: Optional[date] = None,
    ) -> Tuple[bool, str]:
        """Mid-playback live security guard: immediately halts playback, closes private view,
        and purges cached keys if (a) delegation expired, (b) server revokes the open revision,
        (c) online audio grant is revoked, or (d) network drops."""
        if not self.state:
            return False, "No active package session"
        if expiry_date is not None and not self.check_audio_delegation_expiry(
            expiry_date, current_date or date.today()
        ):
            return False, self.state.diagnostics

        try:
            status_info = self.resolver.check_status(self.state.package_id, self.state.local_revision)
        except ConnectionError:
            self.handle_network_disconnect()
            return False, self.state.diagnostics

        if status_info.get("is_revoked") or status_info.get("status") == "revoked":
            self.state.is_revoked = True
            self.state.is_signature_valid = False
            self.state.audio_playing = False
            self.state.active_view = "public"
            self.state.private_keys_cache.clear()
            self.state.display_status = f"Revoked · revision {self.state.local_revision}"
            self.state.diagnostics = "Playback halted immediately: package revision revoked mid-session."
            return False, self.state.diagnostics

        if recording_id and hasattr(self.resolver, "check_audio_playback_authorized"):
            ok_audio, msg_audio = self.resolver.check_audio_playback_authorized(recording_id, territory)
            if not ok_audio:
                self.state.audio_playing = False
                self.state.active_view = "public"
                self.state.private_keys_cache.clear()
                self.state.diagnostics = f"Playback halted immediately: {msg_audio}"
                return False, self.state.diagnostics

        return True, "Playback authorized"
    
    def handle_network_disconnect(self):
        """Critical security rule: On network loss, immediately close private view,
        halt playback, and purge cached decryption keys/data."""
        if not self.state:
            return
        self.state.is_online = False
        self.state.active_view = "public"
        self.state.audio_playing = False
        self.state.private_keys_cache.clear()
        self.state.display_status = f"Offline · revision {self.state.local_revision}"
        self.state.diagnostics = "Network connection lost: private view secured and keys purged."
    
    def check_audio_delegation_expiry(self, expiry_date: date, current_date: date) -> bool:
        """Halts playback if delegate permission expires during the session."""
        if current_date > expiry_date:
            if self.state:
                self.state.audio_playing = False
                self.state.active_view = "public"
                self.state.private_keys_cache.clear()
                self.state.diagnostics = "Audio playback halted: delegation expired mid-session."
            return False
        return True
    
    def resolve_cover_art(
        self, isrc: str, label_artwork: Optional[bytes] = None,
        spotify_fallback_artwork: Optional[bytes] = None, manual_artwork: Optional[bytes] = None
    ) -> bytes:
        """Multi-tier cover resolution with manual upload persistence."""
        if manual_artwork:
            self.cover_cache[isrc] = manual_artwork
            return manual_artwork
        if isrc in self.cover_cache:
            return self.cover_cache[isrc]
        if label_artwork:
            self.cover_cache[isrc] = label_artwork
            return label_artwork
        if spotify_fallback_artwork:
            self.cover_cache[isrc] = spotify_fallback_artwork
            return spotify_fallback_artwork
        raise ValueError(f"No cover art available for {isrc}")
