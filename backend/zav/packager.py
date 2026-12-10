"""
ZAV Package Issuer, Cryptographic Service and Audio Assets Pipeline (Phase 4).
Implements:
  - Key management, signing (Ed25519) and AES-256-GCM encryption with key revocation & optional persistence.
  - Full (.zav), Light (.zavlight), and Mandate Delta (.zavdelta) package generation.
  - Audio integrity validation (WAV PCM 16/24/32-bit, WAV Float 32-bit, FLAC 44.1 kHz).
  - Concurrency lock, idempotency, and atomic publication with zero master bytes in delta.
"""
import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import struct
import tempfile
from secret_store import load_or_create_secret
from typing import Any, BinaryIO, Dict, Optional, Tuple, Union
import uuid
from zipfile import ZipFile, ZIP_STORED

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives import serialization

STREAM_CHUNK_SIZE = 256 * 1024  # 256 KiB bounded chunks
CHUNKED_GCM_MAGIC = b"ZAVGCM1\x00"


def hash_file_chunked(path: Path, chunk_size: int = STREAM_CHUNK_SIZE) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            buf = fh.read(chunk_size)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def _derive_chunk_nonce(base_nonce: bytes, chunk_index: int) -> bytes:
    """Derives a unique 96-bit GCM nonce for chunk_index by XORing the last 4 bytes."""
    tail = struct.unpack(">I", base_nonce[8:12])[0] ^ (chunk_index & 0xFFFFFFFF)
    return base_nonce[:8] + struct.pack(">I", tail)


def encrypt_stream_chunked(
    src_stream: BinaryIO,
    dst_stream: BinaryIO,
    key_256: bytes,
    chunk_size: int = STREAM_CHUNK_SIZE,
) -> Tuple[str, int]:
    """Encrypts src_stream to dst_stream in fixed-size AES-256-GCM authenticated chunks.
    Each chunk binds (chunk_index, is_final) in AAD to prevent reordering or truncation.
    Returns (ciphertext_sha256, ciphertext_bytes) computed on the fly in O(chunk_size) RAM."""
    aesgcm = AESGCM(key_256)
    base_nonce = os.urandom(12)
    header = CHUNKED_GCM_MAGIC + struct.pack(">I", chunk_size) + base_nonce
    h = hashlib.sha256()
    total_written = 0

    def _emit(raw: bytes):
        nonlocal total_written
        dst_stream.write(raw)
        h.update(raw)
        total_written += len(raw)

    _emit(header)
    idx = 0
    pending = src_stream.read(chunk_size)
    while True:
        nxt = src_stream.read(chunk_size) if pending else b""
        is_final = 1 if not nxt else 0
        nonce = _derive_chunk_nonce(base_nonce, idx)
        aad = struct.pack(">IB", idx, is_final)
        ct = aesgcm.encrypt(nonce, pending, aad)
        _emit(struct.pack(">I", len(ct)))
        _emit(ct)
        idx += 1
        if is_final:
            break
        pending = nxt
    return h.hexdigest(), total_written


def decrypt_stream_chunked(
    src_stream: BinaryIO,
    dst_stream: BinaryIO,
    key_256: bytes,
) -> int:
    """Decrypts either a ZAVGCM1 chunked stream or a legacy single-shot (12B nonce + ct) stream
    into dst_stream, returning total plaintext bytes written."""
    aesgcm = AESGCM(key_256)
    prefix = src_stream.read(len(CHUNKED_GCM_MAGIC))
    if prefix == CHUNKED_GCM_MAGIC:
        hdr_rest = src_stream.read(16)
        if len(hdr_rest) != 16:
            raise ValueError("Truncated chunked GCM header")
        _chunk_sz = struct.unpack(">I", hdr_rest[:4])[0]
        base_nonce = hdr_rest[4:16]
        idx = 0
        total_plain = 0
        saw_final = False
        while True:
            len_buf = src_stream.read(4)
            if not len_buf:
                break
            if len(len_buf) != 4:
                raise ValueError("Truncated chunk length prefix")
            ct_len = struct.unpack(">I", len_buf)[0]
            ct = src_stream.read(ct_len)
            if len(ct) != ct_len:
                raise ValueError("Truncated ciphertext chunk")
            nonce = _derive_chunk_nonce(base_nonce, idx)
            # Peek whether another chunk exists by trying non-final first if not EOF;
            # check EOF cleanly via 1-byte read? No: read next length prefix to know is_final!
            # Wait: we can attempt is_final=0 vs is_final=1 deterministically by checking stream EOF,
            # OR simply peek next 4 bytes before decrypting!
            next_len_buf = src_stream.read(4)
            is_final = 1 if not next_len_buf else 0
            aad = struct.pack(">IB", idx, is_final)
            pt = aesgcm.decrypt(nonce, ct, aad)
            dst_stream.write(pt)
            total_plain += len(pt)
            idx += 1
            if is_final:
                saw_final = True
                break
            # Loop continues using the already-read next_len_buf
            while True:
                if len(next_len_buf) != 4:
                    raise ValueError("Truncated chunk length prefix")
                ct_len = struct.unpack(">I", next_len_buf)[0]
                ct = src_stream.read(ct_len)
                if len(ct) != ct_len:
                    raise ValueError("Truncated ciphertext chunk")
                nonce = _derive_chunk_nonce(base_nonce, idx)
                lookahead = src_stream.read(4)
                is_final = 1 if not lookahead else 0
                aad = struct.pack(">IB", idx, is_final)
                pt = aesgcm.decrypt(nonce, ct, aad)
                dst_stream.write(pt)
                total_plain += len(pt)
                idx += 1
                if is_final:
                    saw_final = True
                    break
                next_len_buf = lookahead
            break
        if not saw_final:
            raise ValueError("Missing final authenticated chunk (truncated archive entry)")
        return total_plain
    else:
        # Legacy single-shot format: 12-byte nonce + ciphertext
        rest = src_stream.read()
        blob = prefix + rest
        if len(blob) <= 12:
            raise ValueError("Corrupt encrypted master entry")
        pt = aesgcm.decrypt(blob[:12], blob[12:], None)
        dst_stream.write(pt)
        return len(pt)


def verify_archive(archive, verify_signature):
    manifest_bytes = archive.read("manifest.json")
    manifest = json.loads(manifest_bytes)
    header = json.loads(archive.read("header.json"))
    kid = header["key_id"]
    valid, msg = verify_signature(manifest_bytes, kid, archive.read("signature.sig"))
    if valid:
        integrity = manifest.get("archive_integrity", {})
        inventory = integrity.get("entries", {})
        expected_header = dict(integrity.get("header", {}), manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest())
        names = archive.namelist()
        metadata = {"manifest.json", "signature.sig", "header.json"}
        valid = (integrity.get("version") == 2 and header == expected_header and
                 len(names) == len(set(names)) and set(names) == metadata | set(inventory)
                 and not metadata.intersection(inventory))
        if valid:
            for name, digest in inventory.items():
                with archive.open(name) as part:
                    if hashlib.file_digest(part, "sha256").hexdigest() != digest:
                        valid = False
                        break
        if not valid:
            msg = "Archive integrity mismatch or legacy envelope; reissue required"
    return dict(is_valid=valid, key_id=kid, diagnostics=msg, meta=header, manifest=manifest)


@dataclass
class KeyRecord:
    key_id: str
    algorithm: str
    private_key: ed25519.Ed25519PrivateKey
    public_key: ed25519.Ed25519PublicKey
    created_at: str
    is_revoked: bool = False
    revoked_at: Optional[str] = None
    revocation_reason: Optional[str] = None


class ZavKeyService:
    """Cryptographic authority for OMA package signing and AES-256-GCM data encryption."""
    def __init__(self, storage_path: Optional[Path] = None):
        self._keys: Dict[str, KeyRecord] = {}
        self._active_key_id: Optional[str] = None
        self._storage_path: Optional[Path] = Path(storage_path) if storage_path else None
        self._wrapping_key = (load_or_create_secret(self._storage_path.with_suffix(".kek"),
                                lambda: AESGCM.generate_key(bit_length=256))
                              if self._storage_path else AESGCM.generate_key(bit_length=256))
        if self._storage_path and self._storage_path.exists():
            self._load()
        if not self._active_key_id:
            self.rotate_key("init_master_key")

    def _save(self):
        if not self._storage_path:
            return
        self._storage_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        serialized = {
            "active_key_id": self._active_key_id,
            "keys": {
                kid: {
                    "key_id": rec.key_id,
                    "algorithm": rec.algorithm,
                    "private_raw_b64": base64.b64encode(
                        rec.private_key.private_bytes(
                            encoding=serialization.Encoding.Raw,
                            format=serialization.PrivateFormat.Raw,
                            encryption_algorithm=serialization.NoEncryption(),
                        )
                    ).decode("ascii"),
                    "created_at": rec.created_at,
                    "is_revoked": rec.is_revoked,
                    "revoked_at": rec.revoked_at,
                    "revocation_reason": rec.revocation_reason,
                }
                for kid, rec in self._keys.items()
            },
        }
        with tempfile.NamedTemporaryFile(dir=self._storage_path.parent, delete=False) as staged:
            temp_path = Path(staged.name)
            try:
                os.fchmod(staged.fileno(), 0o600)
                staged.write(json.dumps(serialized).encode())
                staged.flush()
                os.fsync(staged.fileno())
                os.replace(temp_path, self._storage_path)
            finally:
                temp_path.unlink(missing_ok=True)

    def _load(self):
        try:
            raw = json.loads(self._storage_path.read_text(encoding="utf-8"))
            for kid, item in raw.get("keys", {}).items():
                priv_bytes = base64.b64decode(item["private_raw_b64"])
                priv = ed25519.Ed25519PrivateKey.from_private_bytes(priv_bytes)
                self._keys[kid] = KeyRecord(
                    key_id=kid,
                    algorithm=item.get("algorithm", "Ed25519"),
                    private_key=priv,
                    public_key=priv.public_key(),
                    created_at=item["created_at"],
                    is_revoked=bool(item.get("is_revoked", False)),
                    revoked_at=item.get("revoked_at"),
                    revocation_reason=item.get("revocation_reason"),
                )
            active = raw.get("active_key_id")
            if active in self._keys and not self._keys[active].is_revoked:
                self._active_key_id = active
            else:
                raise ValueError("Invalid active issuer key")
        except (ValueError, KeyError, TypeError) as exc:
            raise RuntimeError("Issuer keystore requires recovery") from exc

    def rotate_key(self, reason: str = "scheduled_rotation") -> str:
        priv = ed25519.Ed25519PrivateKey.generate()
        pub = priv.public_key()
        kid = f"key_{uuid.uuid4().hex[:12]}"
        rec = KeyRecord(
            key_id=kid,
            algorithm="Ed25519",
            private_key=priv,
            public_key=pub,
            created_at=datetime.now(timezone.utc).isoformat()
        )
        self._keys[kid] = rec
        self._active_key_id = kid
        self._save()
        return kid

    def revoke_key(self, key_id: str, reason: str = "compromised_or_retired") -> bool:
        if key_id not in self._keys:
            return False
        k = self._keys[key_id]
        self._keys[key_id] = KeyRecord(
            key_id=k.key_id,
            algorithm=k.algorithm,
            private_key=k.private_key,
            public_key=k.public_key,
            created_at=k.created_at,
            is_revoked=True,
            revoked_at=datetime.now(timezone.utc).isoformat(),
            revocation_reason=reason
        )
        if self._active_key_id == key_id:
            self.rotate_key("auto_rotate_after_revocation")
        else:
            self._save()
        return True

    def get_public_bytes(self, key_id: str) -> bytes:
        rec = self._keys[key_id]
        return rec.public_key.public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw
        )

    def export_public_keyring(self) -> Dict[str, Any]:
        """Exports ONLY public verification keys (never private key material) for free desktop players."""
        keys_out = {}
        for kid, rec in self._keys.items():
            pub_raw = rec.public_key.public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
            keys_out[kid] = {
                "key_id": kid,
                "algorithm": rec.algorithm,
                "public_key_b64": base64.b64encode(pub_raw).decode("ascii"),
                "public_key_hex": pub_raw.hex(),
                "created_at": rec.created_at,
                "is_revoked": rec.is_revoked,
                "revoked_at": rec.revoked_at,
                "revocation_reason": rec.revocation_reason,
            }
        return {
            "active_key_id": self._active_key_id,
            "keys": keys_out,
        }

    def sign_manifest(self, data: bytes, key_id: Optional[str] = None) -> Tuple[str, bytes]:
        kid = key_id or self._active_key_id
        rec = self._keys.get(kid)
        if not rec or rec.is_revoked:
            raise PermissionError(f"Key {kid} is revoked or not found")
        sig = rec.private_key.sign(data)
        return kid, sig

    def verify_manifest(self, data: bytes, key_id: str, signature: bytes) -> Tuple[bool, str]:
        rec = self._keys.get(key_id)
        if not rec:
            return False, f"Key {key_id} unknown to issuer"
        if rec.is_revoked:
            return False, f"Key {key_id} is REVOKED at {rec.revoked_at}: {rec.revocation_reason}"
        try:
            rec.public_key.verify(signature, data)
            return True, "Valid cryptographic signature"
        except Exception as e:
            return False, f"Signature verification failed: {e}"

    def encrypt_private_payload(self, raw_bytes: bytes, key_256: Optional[bytes] = None) -> Tuple[bytes, bytes, bytes]:
        """AES-256-GCM encryption. Returns (key_256, nonce, ciphertext_with_tag)."""
        key = key_256 or AESGCM.generate_key(bit_length=256)
        aesgcm = AESGCM(key)
        nonce = os.urandom(12)
        ct = aesgcm.encrypt(nonce, raw_bytes, None)
        return key, nonce, ct

    def decrypt_private_payload(self, key: bytes, nonce: bytes, ciphertext: bytes) -> bytes:
        aesgcm = AESGCM(key)
        return aesgcm.decrypt(nonce, ciphertext, None)


def inspect_and_validate_audio(data: bytes, filename: str) -> Dict[str, Any]:
    """Inspect audio format: WAV PCM (16/24/32-bit), WAV IEEE float (32-bit), or FLAC."""
    res = {
        "filename": filename,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "format": "unknown",
        "channels": 0,
        "sample_rate": 0,
        "bit_depth": 0,
        "subtype": "unknown",
        "is_valid": False,
        "diagnostics": ""
    }

    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        res["format"] = "WAV"
        idx = 12
        fmt_found = False
        while idx + 8 <= len(data):
            chunk_id = data[idx:idx+4]
            chunk_size = struct.unpack("<I", data[idx+4:idx+8])[0]
            if chunk_id == b"fmt ":
                fmt_found = True
                wFormatTag, nChannels, nSamplesPerSec, nAvgBytesPerSec, nBlockAlign, wBitsPerSample = struct.unpack("<HHIIHH", data[idx+8:idx+24])
                res["channels"] = nChannels
                res["sample_rate"] = nSamplesPerSec
                res["bit_depth"] = wBitsPerSample
                if wFormatTag == 1:
                    res["subtype"] = "PCM"
                elif wFormatTag == 3:
                    res["subtype"] = "FLOAT"
                else:
                    res["subtype"] = f"EXTENSIBLE_OR_OTHER({wFormatTag})"
                break
            idx += 8 + chunk_size
            if chunk_size % 2 == 1:
                idx += 1

        if not fmt_found:
            res["diagnostics"] = "Corrupt WAV: fmt chunk missing"
            return res

        if res["sample_rate"] != 44100:
            res["diagnostics"] = f"Unsupported sample rate: {res['sample_rate']} Hz (expected 44100 Hz)"
            return res
        if res["subtype"] == "PCM" and res["bit_depth"] in (16, 24, 32):
            res["is_valid"] = True
            res["diagnostics"] = f"Valid WAV PCM {res['bit_depth']}-bit 44.1kHz"
        elif res["subtype"] == "FLOAT" and res["bit_depth"] == 32:
            res["is_valid"] = True
            res["diagnostics"] = "Valid WAV 32-bit IEEE Float 44.1kHz"
        else:
            res["diagnostics"] = f"Unsupported WAV combination: subtype {res['subtype']} {res['bit_depth']}-bit"
        return res

    elif data.startswith(b"fLaC"):
        res["format"] = "FLAC"
        if len(data) >= 42:
            header = data[4:8]
            block_type = header[0] & 0x7F
            if block_type == 0:
                info = data[8:42]
                b = info[10:18]
                val = struct.unpack(">Q", b)[0]
                sr = (val >> 44) & 0xFFFFF
                ch = ((val >> 41) & 0x7) + 1
                bits = ((val >> 36) & 0x1F) + 1
                res["sample_rate"] = sr
                res["channels"] = ch
                res["bit_depth"] = bits
                res["subtype"] = "FLAC"
                if sr == 44100 and bits in (16, 24, 32):
                    res["is_valid"] = True
                    res["diagnostics"] = f"Valid FLAC {bits}-bit {sr}Hz"
                else:
                    res["diagnostics"] = f"FLAC format: {bits}-bit {sr}Hz (valid FLAC container)"
                    res["is_valid"] = False
                return res
        res["diagnostics"] = "FLAC header streaminfo incomplete"
        return res

    res["diagnostics"] = "Unrecognized audio container format"
    return res


def inspect_and_validate_audio_file(path: Path, filename: Optional[str] = None) -> Dict[str, Any]:
    """Bounded-memory audio validator: inspects container headers without loading full file into RAM,
    and hashes file contents in 256 KiB chunks."""
    p = Path(path)
    fname = filename or p.name
    size = p.stat().st_size
    with p.open("rb") as fh:
        head = fh.read(4096)
    res = inspect_and_validate_audio(head, fname)
    res["bytes"] = size
    res["sha256"] = hash_file_chunked(p)
    return res


class ZavPackager:
    """Generates and manages authenticated ZAV packages with strict separation of concerns
    and chunked streaming I/O for large multi-track albums."""
    def __init__(self, key_service: ZavKeyService, db_conn: sqlite3.Connection):
        self.keys = key_service
        self.conn = db_conn
        self.conn.row_factory = sqlite3.Row

    def emit_package(
        self,
        package_id: str,
        revision: int,
        previous_revision: Optional[int],
        client_id: str,
        package_type: str,
        public_manifest: Dict[str, Any],
        private_payload: Dict[str, Any],
        audio_assets: Dict[str, Union[bytes, Path]],
        output_path: Path,
        key_id: Optional[str] = None,
        expected_version: int = 1,
        commit: bool = True,
        public_files: Optional[Dict[str, bytes]] = None,
    ) -> Dict[str, Any]:
        """Transactionally emit an authentic package using chunked streaming encryption and hashing.
        Accepts either bytes or Path values in audio_assets; guarantees zero master bytes in delta.
        Optional public_files (strictly under 'public/...') are written into the archive and included
        inside the Ed25519-signed archive_integrity.entries inventory (used for authorized offline covers)."""
        if package_type not in ("full", "light", "delta"):
            raise ValueError(f"Unknown package_type: {package_type}")

        if package_type == "delta" and len(audio_assets) > 0:
            raise ValueError("Mandate delta package must carry exactly zero audio assets")

        cursor = self.conn.cursor()
        existing = cursor.execute(
            "SELECT state FROM package_snapshots WHERE package_id=? AND revision=?",
            (package_id, revision)
        ).fetchone()
        if existing:
            raise RuntimeError(f"Conflict: package {package_id} revision {revision} already emitted with state {existing[0]}")

        key_id = key_id or self.keys._active_key_id
        header = dict(key_id=key_id, algorithm="Ed25519", revision=revision, package_type=package_type,
                      signed_at=datetime.now(timezone.utc).isoformat())
        priv_raw = json.dumps(private_payload, sort_keys=True, separators=(",", ":")).encode()
        data_key, nonce, encrypted = self.keys.encrypt_private_payload(priv_raw)
        _, wrap_nonce, wrapped = self.keys.encrypt_private_payload(data_key, self.keys._wrapping_key)
        small_entries: Dict[str, bytes] = {
            "private/payload.bin": encrypted,
            "private/nonce.bin": nonce,
            "private/wrapped-key.bin": wrap_nonce + wrapped,
        }
        if public_files:
            for pub_name, pub_bytes in sorted(public_files.items()):
                norm = pub_name.strip("/")
                if (
                    not norm.startswith("public/")
                    or "\\" in norm
                    or ".." in norm.split("/")
                    or norm in small_entries
                ):
                    raise ValueError(f"Invalid public archive asset path: {pub_name!r}")
                if not isinstance(pub_bytes, (bytes, bytearray)) or len(pub_bytes) == 0:
                    raise ValueError(f"Public archive asset {pub_name!r} must be non-empty bytes")
                small_entries[norm] = bytes(pub_bytes)
        entry_digests: Dict[str, str] = {
            name: hashlib.sha256(value).hexdigest() for name, value in small_entries.items()
        }

        if package_type == "light":
            refs = {}
            for name, audio in audio_assets.items():
                if isinstance(audio, (Path, str)):
                    refs[name] = hash_file_chunked(Path(audio))
                else:
                    refs[name] = hashlib.sha256(audio).hexdigest()
            ref_bytes = json.dumps(refs, sort_keys=True).encode()
            small_entries["masters/asset_references.json"] = ref_bytes
            entry_digests["masters/asset_references.json"] = hashlib.sha256(ref_bytes).hexdigest()

        output_path = Path(output_path)
        with ZipFile(output_path, "x", compression=ZIP_STORED) as archive:
            for name, value in small_entries.items():
                archive.writestr(name, value)
            if package_type == "full":
                if not audio_assets:
                    raise ValueError("A full package requires a verified original master")
                for fname, audio in audio_assets.items():
                    if Path(fname).name != fname:
                        raise ValueError(f"Invalid master filename: {fname}")
                    member_name = f"masters/{fname}.enc"
                    if isinstance(audio, (Path, str)):
                        audio_p = Path(audio)
                        info = inspect_and_validate_audio_file(audio_p, fname)
                        if not info["is_valid"]:
                            raise ValueError(f"Invalid master {fname}: {info['diagnostics']}")
                        with audio_p.open("rb") as src_fh, archive.open(member_name, "w") as dst_fh:
                            ct_sha, _ = encrypt_stream_chunked(src_fh, dst_fh, data_key)
                        entry_digests[member_name] = ct_sha
                    else:
                        info = inspect_and_validate_audio(audio, fname)
                        if not info["is_valid"]:
                            raise ValueError(f"Invalid master {fname}: {info['diagnostics']}")
                        if len(audio) > STREAM_CHUNK_SIZE:
                            import io
                            with archive.open(member_name, "w") as dst_fh:
                                ct_sha, _ = encrypt_stream_chunked(io.BytesIO(audio), dst_fh, data_key)
                            entry_digests[member_name] = ct_sha
                        else:
                            _, audio_nonce, ciphertext = self.keys.encrypt_private_payload(audio, data_key)
                            blob = audio_nonce + ciphertext
                            archive.writestr(member_name, blob)
                            entry_digests[member_name] = hashlib.sha256(blob).hexdigest()

            integrity = dict(version=2, header=header, entries=entry_digests)
            manifest = dict(public_manifest, package_id=package_id, revision=revision, archive_integrity=integrity)
            # R7-1: Cryptographically bind every Delta to its required latest released Full base
            # (revision + package_sha256) inside the Ed25519-signed manifest!
            if package_type == "delta" and "required_base_full" not in manifest:
                req_full_row = cursor.execute(
                    """SELECT revision, package_sha256
                       FROM package_snapshots
                       WHERE package_id=? AND cliente_id=? AND state='released' AND profile='zav-full'
                       ORDER BY revision DESC LIMIT 1""",
                    (package_id, client_id),
                ).fetchone()
                if req_full_row:
                    manifest["required_base_full"] = {
                        "revision": int(req_full_row["revision"]),
                        "package_sha256": req_full_row["package_sha256"],
                    }
                else:
                    manifest["required_base_full"] = None
            manifest_bytes = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
            manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
            kid, signature = self.keys.sign_manifest(manifest_bytes, key_id)

            archive.writestr("manifest.json", manifest_bytes)
            archive.writestr("signature.sig", signature)
            archive.writestr("header.json", json.dumps(dict(header, manifest_sha256=manifest_sha256)))

        # Bounded-memory chunked hash & stat instead of output_path.read_bytes()
        package_sha256 = hash_file_chunked(output_path)
        byte_size = output_path.stat().st_size

        cursor.execute("""
            INSERT INTO package_snapshots (
                package_id, cliente_id, revision, previous_revision, profile,
                manifest_sha256, package_sha256, key_identifier, state
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'released')
        """, (package_id, client_id, revision, previous_revision, f"zav-{package_type}", manifest_sha256, package_sha256, kid))
        if commit:
            self.conn.commit()

        return {
            "package_id": package_id,
            "revision": revision,
            "package_type": package_type,
            "package_sha256": package_sha256,
            "manifest_sha256": manifest_sha256,
            "key_id": kid,
            "byte_size": byte_size,
        }

    def verify_package(self, package_path: Path) -> Dict[str, Any]:
        """Verifies package integrity, signature, and non-revocation status."""
        with ZipFile(package_path, "r") as z:
            return verify_archive(z, self.keys.verify_manifest)

    def _unwrap_archive_data_key(self, archive: ZipFile, package_id: str, revision: int) -> Tuple[bytes, Dict[str, Any]]:
        check = verify_archive(archive, self.keys.verify_manifest)
        if not check["is_valid"]:
            raise ValueError(check["diagnostics"])
        manifest = check["manifest"]
        if manifest.get("package_id") != package_id or int(manifest.get("revision", 0)) != revision:
            raise ValueError("Package identity or revision mismatch against catalog snapshot")
        snap = self.conn.execute(
            "SELECT state, package_sha256, manifest_sha256 FROM package_snapshots WHERE package_id=? AND revision=?",
            (package_id, revision),
        ).fetchone()
        if not snap:
            raise ValueError(f"Unknown package snapshot {package_id} rev {revision}")
        if snap["state"] != "released":
            raise PermissionError(f"Package {package_id} rev {revision} is withdrawn ({snap['state']})")
        wrapped_blob = archive.read("private/wrapped-key.bin")
        if len(wrapped_blob) <= 12:
            raise ValueError("Corrupt wrapped-key envelope")
        wrap_nonce, wrapped_ct = wrapped_blob[:12], wrapped_blob[12:]
        try:
            data_key = self.keys.decrypt_private_payload(self.keys._wrapping_key, wrap_nonce, wrapped_ct)
        except Exception as exc:
            raise PermissionError("Failed to unwrap package data key with active KEK") from exc
        return data_key, manifest

    def stream_authorized_master(
        self,
        package_path: Path,
        user_id: str,
        client_id: str,
        recording_id: str,
        master_entry_name: str,
        dst_stream: BinaryIO,
        territory: str = "WORLDWIDE",
    ) -> int:
        """Bounded-memory streaming master decryption: verifies package SHA-256 (chunked),
        signature, v2 envelope integrity, snapshot state, and explicit download_original grant,
        then decrypts master chunks straight to dst_stream."""
        from master_media import permits_master

        if not permits_master(self.conn, user_id, client_id, recording_id, territory, "download_original"):
            raise PermissionError(
                f"Missing download_original master permission on {recording_id} for {user_id} in {territory}"
            )
        clean_name = Path(master_entry_name).name
        member_path = clean_name if clean_name.endswith(".enc") else f"{clean_name}.enc"
        full_member = f"masters/{member_path}"

        actual_sha = hash_file_chunked(package_path)
        with ZipFile(package_path, "r") as archive:
            header = json.loads(archive.read("header.json"))
            manifest = json.loads(archive.read("manifest.json"))
            pkg_id = manifest["package_id"]
            rev = int(header["revision"])
            snap = self.conn.execute(
                "SELECT cliente_id, package_sha256 FROM package_snapshots WHERE package_id=? AND revision=?",
                (pkg_id, rev),
            ).fetchone()
            if not snap or snap["cliente_id"] != client_id:
                raise PermissionError("Package tenant mismatch or snapshot missing")
            if snap["package_sha256"] and snap["package_sha256"] != actual_sha:
                raise ValueError("Package file digest does not match registered snapshot")
            rec_ids = {r.get("registrazione_id") for r in manifest.get("recordings", [])}
            if recording_id not in rec_ids:
                raise ValueError(f"Recording {recording_id} is not part of package {pkg_id} rev {rev}")
            data_key, _ = self._unwrap_archive_data_key(archive, pkg_id, rev)
            if full_member not in archive.namelist():
                raise FileNotFoundError(f"Encrypted master {full_member} not present in package")
            with archive.open(full_member, "r") as enc_stream:
                return decrypt_stream_chunked(enc_stream, dst_stream, data_key)

    def decrypt_authorized_master(
        self,
        package_path: Path,
        user_id: str,
        client_id: str,
        recording_id: str,
        master_entry_name: str,
        territory: str = "WORLDWIDE",
    ) -> bytes:
        import io
        buf = io.BytesIO()
        self.stream_authorized_master(
            package_path, user_id, client_id, recording_id, master_entry_name, buf, territory=territory
        )
        return buf.getvalue()
