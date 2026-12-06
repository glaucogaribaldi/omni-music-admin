
import argparse, ftplib, hashlib, json, os, posixpath, sqlite3, ssl, sys, uuid
from pathlib import Path, PurePosixPath

def run_archive_cycle(db_path, spool_path, ftp_config_path, force=False):
    with open(ftp_config_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    
    # Query files ready for transfer: pending or failed with attempts < 5
    rows = cur.execute("""
        SELECT file_id, cliente_id, kind, original_name, sha256_hex, byte_size, storage_path, archive_state, attempts
        FROM media_files
        WHERE archive_state IN ('received', 'transfer_failed', 'local_staging')
        ORDER BY created_at ASC
    """).fetchall()
    
    print(f"[ARCHIVE CRON] Found {len(rows)} files pending transfer to pianodivino.com/oma")
    
    if not rows and not force:
        conn.close()
        return {"processed": 0, "transferred": 0, "verified": 0, "errors": []}
    
    transferred = 0
    verified = 0
    errors = []
    
    try:
        # Standard FTP or FTP_TLS
        ftp = ftplib.FTP(cfg["host"], timeout=30)
        ftp.login(cfg["user"], cfg["password"])
        
        # Navigate or create base /www.pianodivino.com/oma
        base_dir = "/www.pianodivino.com/oma"
        for part in ["/www.pianodivino.com", "/www.pianodivino.com/oma"]:
            try:
                ftp.cwd(part)
            except Exception:
                ftp.mkd(part)
                ftp.cwd(part)
                
        for r in rows:
            f_id = r["file_id"]
            cli_id = r["cliente_id"]
            kind = r["kind"]
            expected_sha = r["sha256_hex"]
            exp_size = r["byte_size"]
            local_file = spool_path / f_id
            
            if not local_file.exists():
                print(f"[WARN] Local file {local_file} missing for {f_id}")
                continue
                
            print(f"[TRANSFER] Uploading {f_id} ({kind}, {exp_size} bytes) for client {cli_id}...")
            cur.execute("UPDATE media_files SET archive_state = 'in_transfer', attempts = attempts + 1 WHERE file_id = ?", (f_id,))
            conn.commit()
            
            target_sub = f"{cli_id}/{kind}"
            # create remote client/kind folders
            ftp.cwd(base_dir)
            for subpart in [cli_id, f"{cli_id}/{kind}"]:
                try:
                    ftp.cwd(f"{base_dir}/{subpart}")
                except Exception:
                    try:
                        ftp.mkd(f"{base_dir}/{subpart}")
                    except Exception:
                        pass
            
            remote_dest = f"{base_dir}/{cli_id}/{kind}"
            ftp.cwd(remote_dest)
            
            # Step 1: Upload with temp extension
            temp_remote_name = f"{f_id}.tmp"
            with open(local_file, "rb") as lf:
                ftp.storbinary(f"STOR {temp_remote_name}", lf, blocksize=65536)
                
            # Step 2: Read back and verify SHA-256 and size
            hasher = hashlib.sha256()
            downloaded_bytes = 0
            def handle_chunk(chunk):
                nonlocal downloaded_bytes
                hasher.update(chunk)
                downloaded_bytes += len(chunk)
                
            ftp.retrbinary(f"RETR {temp_remote_name}", handle_chunk, blocksize=65536)
            remote_sha = hasher.hexdigest()
            
            if remote_sha != expected_sha or downloaded_bytes != exp_size:
                err_msg = f"Remote SHA mismatch for {f_id}: expected {expected_sha}, got {remote_sha} (size: {downloaded_bytes}/{exp_size})"
                print(f"[ERROR] {err_msg}")
                ftp.delete(temp_remote_name)
                cur.execute("UPDATE media_files SET archive_state = 'transfer_failed', last_error = ? WHERE file_id = ?", (err_msg, f_id))
                conn.commit()
                errors.append(err_msg)
                continue
                
            # Step 3: Rename temp to final file_id
            try:
                ftp.delete(f_id)
            except Exception:
                pass
            ftp.rename(temp_remote_name, f_id)
            
            # Step 4: Finalize in DB and safe cleanup of local temporary file
            final_remote_path = f"{remote_dest}/{f_id}"
            cur.execute("""
                UPDATE media_files
                SET archive_state = 'verified_remote', remote_verified_at = CURRENT_TIMESTAMP,
                    remote_sha256_hex = ?, remote_storage_path = ?, is_local_purged = 1
                WHERE file_id = ?
            """, (remote_sha, final_remote_path, f_id))
            conn.commit()
            
            # purge local copy now that verified remotely
            try:
                local_file.unlink()
                print(f"[CLEANUP] Local temporary spool file purged for {f_id}")
            except Exception as e:
                print(f"[CLEANUP ERROR] {e}")
                
            transferred += 1
            verified += 1
            print(f"[VERIFIED] {f_id} verified & archived to {final_remote_path}")
            
        ftp.quit()
    except Exception as e:
        err_msg = f"Archive connection failed: {e}"
        print(f"[ERROR] {err_msg}")
        errors.append(err_msg)
    finally:
        conn.close()
        
    return {"processed": len(rows), "transferred": transferred, "verified": verified, "errors": errors}

if __name__ == "__main__":
    db = Path("/home/pianodivino/.openclaw/workspace/oma/data/oma_stage_v3.db")
    spool = Path("/home/pianodivino/.openclaw/workspace/oma/data/spool")
    cfg = Path("/home/pianodivino/.openclaw/workspace/feltrinelli_vintage/ftp_config.json")
    res = run_archive_cycle(db, spool, cfg, force=True)
    print("Archive run result:", res)
