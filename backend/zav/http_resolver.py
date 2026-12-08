"""
Live HTTP Network Resolver & Trusted Public Key Store for Free ZAV Desktop Players (P1 Block 6).
Connects ZavDecoderClient directly to OMA HTTP endpoints:
  - GET /api/zav/public/keys                       (install/refresh trusted Ed25519 public keys)
  - GET /api/zav/public/status                     (online update & revocation check)
  - GET /api/zav/public/verify                     (chunked local SHA-256 verification)
  - GET /api/zav/public/updates/<id>/<rev>         (Range-resumable light/delta update stream)
  - GET /api/zav/packages/<id>/<rev>/download      (Range-resumable authenticated full download)
  - GET /api/zav/private/read                      (online private entitlement & playback guard)
"""
import base64
import json
import os
from pathlib import Path
import time
from typing import Any, Dict, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

from .packager import STREAM_CHUNK_SIZE, hash_file_chunked


def load_trusted_public_keys(keys_path: Path) -> Dict[str, bytes]:
    """Loads trusted, non-revoked Ed25519 public keys (32 raw bytes each) from trusted_keys.json."""
    p = Path(keys_path)
    if not p.is_file():
        return {}
    data = json.loads(p.read_text(encoding="utf-8"))
    out: Dict[str, bytes] = {}
    for kid, meta in (data.get("keys") or {}).items():
        if meta.get("is_revoked"):
            continue
        raw = base64.b64decode(meta["public_key_b64"])
        if len(raw) == 32:
            out[kid] = raw
    return out


def save_trusted_public_keys(keyring_payload: Dict[str, Any], keys_path: Path) -> Path:
    """Atomically saves ONLY public verification keys (strip any private material defensively)."""
    safe_keys = {}
    for kid, meta in (keyring_payload.get("keys") or {}).items():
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
        "active_key_id": keyring_payload.get("active_key_id"),
        "keys": safe_keys,
    }
    p = Path(keys_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(clean, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)
    return p


class HttpZavRevisionResolver:
    """Real HTTP network resolver bridging ZavDecoderClient to a live OMA backend."""

    def __init__(
        self,
        base_url: str,
        auth_token: Optional[str] = None,
        client_id: Optional[str] = None,
        timeout: float = 15.0,
        chunk_size: int = STREAM_CHUNK_SIZE,
    ):
        self.base_url = base_url.rstrip("/")
        self.auth_token = auth_token
        self.client_id = client_id
        self.timeout = timeout
        self.chunk_size = chunk_size
        self._simulated_offline = False
        self.entitlements = set()  # compatibility attribute; live entitlement checked over HTTP

    def set_server_status(self, is_up: bool):
        self._simulated_offline = not bool(is_up)

    def _headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        hdrs: Dict[str, str] = {}
        if self.auth_token:
            hdrs["Authorization"] = f"Bearer {self.auth_token}"
        if self.client_id:
            hdrs["X-OMA-Client"] = self.client_id
        if extra:
            hdrs.update(extra)
        return hdrs

    def _get_json(self, path: str) -> Dict[str, Any]:
        if self._simulated_offline:
            raise ConnectionError("OMA Revision Resolver is offline")
        req = urllib.request.Request(f"{self.base_url}{path}", headers=self._headers(), method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            if e.code >= 500:
                raise ConnectionError(f"OMA server error HTTP {e.code}: {raw}") from e
            try:
                body = json.loads(raw)
            except Exception:
                body = {"error": raw}
            body["_http_status"] = e.code
            return body
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise ConnectionError(f"OMA backend unreachable: {exc}") from exc

    def fetch_trusted_keys(self, save_path: Optional[Path] = None) -> Dict[str, bytes]:
        """Fetches OMA's public Ed25519 keys, optionally installs them to save_path,
        and returns {key_id: 32-byte raw public key} for active non-revoked keys."""
        data = self._get_json("/api/zav/public/keys")
        if data.get("_http_status"):
            raise RuntimeError(f"Failed to fetch public keys: {data}")
        if save_path is not None:
            save_trusted_public_keys(data, save_path)
        out: Dict[str, bytes] = {}
        for kid, meta in (data.get("keys") or {}).items():
            if meta.get("is_revoked"):
                continue
            raw = base64.b64decode(meta["public_key_b64"])
            if len(raw) == 32:
                out[kid] = raw
        return out

    def check_status(self, package_id: str, client_revision: int) -> Dict[str, Any]:
        qs = urllib.parse.urlencode({"package_id": package_id, "client_revision": str(client_revision)})
        data = self._get_json(f"/api/zav/public/status?{qs}")
        if data.get("_http_status"):
            return {"status": "unknown_package", "package_id": package_id}
        return data

    def verify_file_online(self, file_path: Path) -> Dict[str, Any]:
        digest = hash_file_chunked(Path(file_path), chunk_size=self.chunk_size)
        return self._get_json(f"/api/zav/public/verify?sha256={digest}")

    def check_entitlement(self, package_id: str, revision: int, auth_user_id: Optional[str]) -> bool:
        if not auth_user_id or not self.auth_token or not self.client_id:
            return False
        qs = urllib.parse.urlencode({
            "resource_type": "package_private",
            "resource_id": package_id,
            "version": str(revision),
        })
        data = self._get_json(f"/api/zav/private/read?{qs}")
        return not data.get("_http_status") and bool(data.get("authorized", True))

    def check_audio_playback_authorized(
        self,
        recording_id: str,
        territory: str = "WORLDWIDE",
    ) -> Tuple[bool, str]:
        """Checks live online master/preview authorization via OMA server."""
        if self._simulated_offline:
            return False, "Network connection lost"
        if not self.auth_token or not self.client_id:
            return False, "Authentication required for private audio playback"
        qs = urllib.parse.urlencode({
            "resource_type": "master_original",
            "resource_id": recording_id,
            "territory": territory,
        })
        req = urllib.request.Request(
            f"{self.base_url}/api/zav/private/read?{qs}",
            headers=self._headers({"Range": "bytes=0-15"}),
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                resp.read(16)
                return True, "Authorized"
        except urllib.error.HTTPError as e:
            return False, f"Playback denied (HTTP {e.code})"
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            return False, f"Network unreachable: {exc}"

    def download_update_resumable(
        self,
        package_id: str,
        from_revision: int,
        to_revision: int,
        part_path: Path,
        interrupt_after_bytes: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Streams revision update into part_path using HTTP Range resumption in bounded chunks.
        If part_path already contains partial bytes from an interrupted transfer, resumes from
        exact byte offset via `Range: bytes=<offset>-` without re-downloading prior bytes."""
        if self._simulated_offline:
            raise ConnectionError("OMA Revision Resolver is offline")

        status_info = self.check_status(package_id, from_revision)
        pkg_quoted = urllib.parse.quote(package_id, safe="")
        # Prefer authenticated download when logged in (supports full, light, delta);
        # fall back to public updates endpoint for light/delta anonymous players.
        if self.auth_token:
            url_path = f"/api/zav/packages/{pkg_quoted}/{to_revision}/download"
        else:
            url_path = f"/api/zav/public/updates/{pkg_quoted}/{to_revision}"

        part_path = Path(part_path)
        part_path.parent.mkdir(parents=True, exist_ok=True)
        existing_bytes = part_path.stat().st_size if part_path.is_file() else 0

        extra_hdrs = {}
        if existing_bytes > 0:
            extra_hdrs["Range"] = f"bytes={existing_bytes}-"

        t0 = time.perf_counter()
        req = urllib.request.Request(
            f"{self.base_url}{url_path}",
            headers=self._headers(extra_hdrs),
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                http_status = resp.status
                server_sha = resp.headers.get("X-Package-SHA256") or status_info.get("latest_package_sha256")
                content_range = resp.headers.get("Content-Range")
                mode = "ab" if (http_status == 206 and existing_bytes > 0) else "wb"
                if mode == "wb":
                    existing_bytes = 0
                written_this_call = 0
                with part_path.open(mode) as fh:
                    while True:
                        to_read = self.chunk_size
                        if interrupt_after_bytes is not None:
                            rem = interrupt_after_bytes - written_this_call
                            if rem <= 0:
                                fh.flush()
                                os.fsync(fh.fileno())
                                raise InterruptedError(
                                    f"Transfer interrupted after {written_this_call} bytes (resumable at offset {existing_bytes + written_this_call})"
                                )
                            to_read = min(to_read, rem)
                        chunk = resp.read(to_read)
                        if not chunk:
                            break
                        fh.write(chunk)
                        written_this_call += len(chunk)
                    fh.flush()
                    os.fsync(fh.fileno())
        except urllib.error.HTTPError as e:
            if e.code == 416 and existing_bytes > 0:
                # Already complete on disk!
                http_status = 416
                written_this_call = 0
                server_sha = status_info.get("latest_package_sha256")
                content_range = e.headers.get("Content-Range")
            else:
                raise ConnectionError(f"Update download failed HTTP {e.code}: {e.read().decode(errors='replace')}") from e
        except InterruptedError:
            raise
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise ConnectionError(f"Network error during chunked download: {exc}") from exc

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        final_size = part_path.stat().st_size
        final_sha = hash_file_chunked(part_path, chunk_size=self.chunk_size)
        if server_sha and final_sha != server_sha:
            part_path.unlink(missing_ok=True)
            raise ValueError(f"Downloaded update SHA-256 mismatch: {final_sha} != {server_sha}")
        return {
            "part_path": str(part_path),
            "http_status": http_status,
            "resumed_from_offset": existing_bytes,
            "bytes_downloaded_this_call": written_this_call,
            "total_bytes": final_size,
            "sha256": final_sha,
            "content_range": content_range,
            "elapsed_ms": round(elapsed_ms, 2),
        }
