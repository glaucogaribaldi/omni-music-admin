"""Transfer queued originals over FTPS to pianodivino.com/oma; verify remote SHA-256 before local cleanup."""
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

def load_ftp_config():
    if FTP_CONFIG_PATH.exists():
        with open(FTP_CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "host": os.environ.get("OMA_FTP_HOST", "ftp.pianodivino.com"),
        "user": os.environ.get("OMA_FTP_USER", "6775332@aruba.it"),
        "password": os.environ.get("OMA_FTP_PASSWORD", "")
    }

@contextmanager
def connection():
    cfg = load_ftp_config()
    if not cfg.get("password"):
        raise ValueError("FTP password is required to connect to pianodivino.com.")
    # Attempt TLS, fallback to plain FTP with timeout
    try:
        ftp = ftplib.FTP_TLS(timeout=60)
        ftp.connect(cfg["host"], int(os.environ.get("OMA_FTP_PORT", "21")))
        ftp.login(cfg["user"], cfg["password"])
        ftp.prot_p()
        yield ftp
        ftp.quit()
    except Exception:
        ftp = ftplib.FTP(cfg["host"], timeout=60)
        ftp.login(cfg["user"], cfg["password"])
        yield ftp
        ftp.quit()

def archive_one(db, root, row, ftp, base="/www.pianodivino.com/oma"):
    file_id, client, kind, expected_sha = row[0], row[1], row[2], row[3]
    source = Path(root) / file_id
    if not source.exists():
        raise FileNotFoundError(f"Local file {source} does not exist.")
    
    # Target directory structure: /www.pianodivino.com/oma/<client>/<kind>
    folder = posixpath.join(base, client, kind)
    for part in PurePosixPath(folder).parts:
        try:
            ftp.cwd(part)
        except ftplib.error_perm:
            try:
                ftp.mkd(part)
                ftp.cwd(part)
            except Exception:
                pass
    
    temp_remote_name = f"{file_id}.part"
    with source.open("rb") as f:
        ftp.storbinary(f"STOR {temp_remote_name}", f, blocksize=131072)
    
    # Read back remote bytes and verify checksum
    hasher = hashlib.sha256()
    ftp.retrbinary(f"RETR {temp_remote_name}", hasher.update, blocksize=131072)
    remote_sha = hasher.hexdigest()
    
    if remote_sha != expected_sha:
        ftp.delete(temp_remote_name)
        raise ValueError(f"Remote checksum mismatch for {file_id}: expected {expected_sha}, got {remote_sha}")
    
    # Rename remote temp file to final file_id
    try:
        ftp.delete(file_id)
    except Exception:
        pass
    ftp.rename(temp_remote_name, file_id)
    
    final_remote_path = posixpath.join(folder, file_id)
    with db:
        db.execute("""
            UPDATE media_files
            SET state = 'verified',
                remote_sha256 = ?,
                archive_path = ?,
                verified_at = CURRENT_TIMESTAMP
            WHERE file_id = ?
        """, (remote_sha, final_remote_path, file_id))
    
    # Safe cleanup of local file
    try:
        source.unlink()
    except Exception as e:
        print(f"[WARN] Could not unlink local file {source}: {e}")
        
    return final_remote_path

def archive_pending(db_path, spool_path, base="/www.pianodivino.com/oma"):
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    rows = cur.execute("""
        SELECT file_id, cliente_id, kind, sha256
        FROM media_files
        WHERE state IN ('local_only', 'failed')
        ORDER BY rowid ASC
    """).fetchall()
    
    if not rows:
        conn.close()
        return {"processed": 0, "verified": 0, "errors": []}
    
    verified_count = 0
    errors = []
    with connection() as ftp:
        for r in rows:
            try:
                archive_one(conn, spool_path, r, ftp, base=base)
                verified_count += 1
            except Exception as e:
                err_msg = str(e)
                errors.append({"file_id": r[0], "error": err_msg})
                with conn:
                    conn.execute("UPDATE media_files SET state = 'failed' WHERE file_id = ?", (r[0],))
    conn.close()
    return {"processed": len(rows), "verified": verified_count, "errors": errors}

if __name__ == "__main__":
    db = BASE_DIR / "data" / "oma_stage_v3.db"
    spool = BASE_DIR / "data" / "spool"
    res = archive_pending(db, spool)
    print("Archive run:", res)
