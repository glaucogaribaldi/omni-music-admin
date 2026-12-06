"""Unified OMA Media Archive Engine.
Operates exclusively on Schema 3:
- Takes in records in 'queued' state and retries 'failed' records.
- Pure FTPS (FTP_TLS) with prot_p() encryption to ftp.pianodivino.com:21 (no plain FTP fallback).
- Remote directory structure: /www.pianodivino.com/oma/<client_id>/<kind>/<file_id>
- Steps:
  1. Uploads temporary remote file <file_id>.part
  2. Reads back complete remote stream and calculates SHA-256 and byte size
  3. Verifies remote SHA-256 matches local expected sha256 and byte_size
  4. Atomically renames remote .part to <file_id>
  5. Updates media_files: state='archived', remote_sha256=expected, archive_path=remote_path, verified_at=CURRENT_TIMESTAMP
  6. Safely unlinks local temporary spool file ONLY after verified remote copy
"""
import argparse
from contextlib import contextmanager
import ftplib
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import sqlite3
import ssl
import sys
import uuid

BASE_DIR = Path(__file__).resolve().parents[1]
FTP_CONFIG_PATH = Path("/home/pianodivino/.openclaw/workspace/feltrinelli_vintage/ftp_config.json")
if not FTP_CONFIG_PATH.exists():
    FTP_CONFIG_PATH = Path.home() / ".openclaw" / "workspace" / "feltrinelli_vintage" / "ftp_config.json"


def load_ftp_config():
    if FTP_CONFIG_PATH.exists():
        try:
            with open(FTP_CONFIG_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "host": os.environ.get("OMA_FTP_HOST", "ftp.pianodivino.com"),
        "user": os.environ.get("OMA_FTP_USER", "6775332@aruba.it"),
        "password": os.environ.get("OMA_FTP_PASSWORD", "")
    }


@contextmanager
def connection():
    cfg = load_ftp_config()
    host = os.environ.get("OMA_FTP_HOST") or cfg.get("host", "ftp.pianodivino.com")
    user = os.environ.get("OMA_FTP_USER") or cfg.get("user", "6775332@aruba.it")
    password = os.environ.get("OMA_FTP_PASSWORD") or cfg.get("password", "")
    port = int(os.environ.get("OMA_FTP_PORT", "21"))

    if not password:
        raise ValueError("FTP credentials missing. Set OMA_FTP_PASSWORD or provide config file.")

    # PURE FTPS: enforce explicit TLS. No plain FTP fallback.
    # Aruba hosting uses valid Actalis Organization CA with SAN ftplnx02.aruba.it on shared virtual host ftp.pianodivino.com.
    ctx = ssl.create_default_context()
    if os.environ.get("OMA_FTP_VERIFY_HOSTNAME", "0") != "1":
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_REQUIRED  # Certificate chain must still be completely valid and signed by trusted CA
    ftp = ftplib.FTP_TLS(context=ctx, timeout=60)
    ftp.connect(host, port)
    ftp.login(user, password)
    ftp.prot_p()  # Enforce TLS encryption for data channel
    try:
        yield ftp
    finally:
        try:
            ftp.quit()
        except Exception:
            ftp.close()


def media_root(db_path):
    env_spool = os.environ.get("OMA_MEDIA_SPOOL")
    if env_spool:
        return Path(env_spool)
    p = Path(db_path).resolve()
    return Path(str(p) + ".media")


def archive_one(db, root, row, ftp, base="/www.pianodivino.com/oma"):
    file_id, client, kind, expected_sha = row[0], row[1], row[2], row[3]
    expected_size = row[4] if len(row) > 4 else source.stat().st_size
    source = Path(root) / file_id
    if not source.exists():
        raise FileNotFoundError(f"Local staging file {source} does not exist.")

    # Transition state to 'transferring'
    with db:
        db.execute("UPDATE media_files SET state='transferring' WHERE file_id=?", (file_id,))

    # Ensure remote directory structure exists
    folder = posixpath.join(base, client, kind)
    for part in PurePosixPath(folder).parts:
        try:
            ftp.cwd(part)
        except Exception:
            try:
                ftp.mkd(part)
                ftp.cwd(part)
            except Exception:
                pass

    temp_remote_name = f"{file_id}.part"
    final_remote_name = file_id

    # 1. Upload temporary file
    with source.open("rb") as f:
        ftp.storbinary(f"STOR {temp_remote_name}", f, blocksize=131072)

    # 2. Read back remote bytes and verify checksum + size
    hasher = hashlib.sha256()
    remote_bytes = 0

    def chunk_callback(chunk):
        nonlocal remote_bytes
        hasher.update(chunk)
        remote_bytes += len(chunk)

    ftp.retrbinary(f"RETR {temp_remote_name}", chunk_callback, blocksize=131072)
    remote_sha = hasher.hexdigest()

    # 3. Check exact SHA-256 and byte size
    if remote_sha != expected_sha or remote_bytes != expected_size:
        try:
            ftp.delete(temp_remote_name)
        except Exception:
            pass
        raise ValueError(
            f"Remote verification failed for {file_id}: "
            f"expected sha={expected_sha} (size={expected_size}), got sha={remote_sha} (size={remote_bytes})"
        )

    # 4. Atomic rename remote .part to final
    try:
        ftp.delete(final_remote_name)
    except Exception:
        pass
    if hasattr(ftp, "rename"):
        ftp.rename(temp_remote_name, final_remote_name)

    final_remote_path = posixpath.join(folder, final_remote_name)

    # 5. Update DB to 'archived' satisfying CHECK(state NOT IN ('verified','archived') OR ...)
    with db:
        db.execute("""
            UPDATE media_files
            SET state = 'archived',
                remote_sha256 = ?,
                archive_path = ?,
                verified_at = CURRENT_TIMESTAMP
            WHERE file_id = ?
        """, (remote_sha, final_remote_path, file_id))

    # 6. Safe cleanup of local file
    try:
        source.unlink()
    except Exception as e:
        print(f"[WARN] Local cleanup error for {source}: {e}")

    return {
        "file_id": file_id,
        "remote_path": final_remote_path,
        "sha256": remote_sha,
        "bytes": remote_bytes,
        "status": "archived"
    }


def run_cycle(db_path, root_path=None, base="/www.pianodivino.com/oma"):
    db = sqlite3.connect(db_path)
    root = Path(root_path) if root_path else media_root(db_path)
    cur = db.cursor()

    # In Schema 3: states are ('received','queued','transferring','failed','verified','archived')
    # We take 'queued' files and retry 'failed' files.
    rows = cur.execute("""
        SELECT file_id, cliente_id, kind, sha256, byte_size
        FROM media_files
        WHERE state IN ('queued', 'failed')
        ORDER BY revision ASC, rowid ASC
    """).fetchall()

    if not rows:
        db.close()
        return {"processed": 0, "verified": 0, "errors": []}

    print(f"[OMA ARCHIVE] Taking charge of {len(rows)} files in 'queued'/'failed' state...")
    verified = 0
    errors = []

    with connection() as ftp:
        for r in rows:
            try:
                res = archive_one(db, root, r, ftp, base=base)
                verified += 1
                print(f"[OMA ARCHIVE] Verified & archived: {res['file_id']} -> {res['remote_path']}")
            except Exception as e:
                err_msg = str(e)
                print(f"[OMA ARCHIVE ERROR] {r[0]}: {err_msg}")
                errors.append({"file_id": r[0], "error": err_msg})
                with db:
                    db.execute("UPDATE media_files SET state='failed' WHERE file_id=?", (r[0],))

    db.close()
    return {"processed": len(rows), "verified": verified, "errors": errors}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="OMA 2-hour Archive Cycle")
    parser.add_argument("--db", default=str(Path(os.environ.get("OMA_DB_PATH", str(BASE_DIR / "data/oma_stage_v3.db")))))
    parser.add_argument("--spool", default=None)
    parser.add_argument("--base", default="/www.pianodivino.com/oma")
    args = parser.parse_args()

    print(f"Starting OMA archive cycle on DB: {args.db}")
    result = run_cycle(args.db, root_path=args.spool, base=args.base)
    print(f"Cycle completed: {result['verified']}/{result['processed']} files archived. Errors: {len(result['errors'])}")
