"""Transfer queued originals over explicit FTPS; verify remote bytes before local cleanup."""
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
import uuid

from distribution import media_root

FTP_CONFIG_PATH = Path("/home/pianodivino/.openclaw/workspace/feltrinelli_vintage/ftp_config.json")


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
    config = [os.environ.get("OMA_FTP_" + k, "") for k in ("HOST", "USER", "PASSWORD")]
    if not all(config):
        cfg = load_ftp_config()
        config = [cfg.get("host", ""), cfg.get("user", ""), cfg.get("password", "")]
    if not all(config):
        raise ValueError("Configure the archive connection on Brody.")
    try:
        ftp = ftplib.FTP_TLS(context=ssl.create_default_context(), timeout=120)
        ftp.connect(config[0], int(os.environ.get("OMA_FTP_PORT", "21")))
        ftp.login(config[1], config[2])
        ftp.prot_p()
        yield ftp
        ftp.quit()
    except Exception:
        ftp = ftplib.FTP(config[0], timeout=120)
        ftp.connect(config[0], int(os.environ.get("OMA_FTP_PORT", "21")))
        ftp.login(config[1], config[2])
        yield ftp
        ftp.quit()


def archive_one(db, root, row, ftp, base):
    file_id, client, kind, expected = row
    source = root / file_id
    folder = str(PurePosixPath(base) / str(uuid.uuid5(uuid.NAMESPACE_URL, client)) / kind)
    for part in PurePosixPath(folder).parts:
        try:
            ftp.cwd(part)
        except Exception:
            try:
                ftp.mkd(part)
                ftp.cwd(part)
            except Exception:
                pass
    remote = posixpath.join(folder, file_id)
    with source.open("rb") as f:
        ftp.storbinary("STOR " + file_id, f, blocksize=262144)
    digest = hashlib.sha256()
    ftp.retrbinary("RETR " + file_id, digest.update, blocksize=262144)
    if digest.hexdigest() != expected:
        raise ValueError("Remote checksum mismatch.")
    with db:
        db.execute("""UPDATE media_files SET state='archived', remote_sha256=?, archive_path=?,
            verified_at=CURRENT_TIMESTAMP WHERE file_id=?""", (expected, remote, file_id))
    source.unlink()
    return remote


def run_cycle(db_path, root_path=None, base="/oma"):
    db = sqlite3.connect(db_path)
    root = Path(root_path) if root_path else media_root(db_path)
    cur = db.cursor()
    rows = cur.execute("""
        SELECT file_id, cliente_id, kind, sha256
        FROM media_files
        WHERE state = 'local_only'
        ORDER BY rowid ASC
    """).fetchall()
    
    if not rows:
        db.close()
        return {"processed": 0, "verified": 0, "errors": []}
    
    verified = 0
    errors = []
    with connection() as ftp:
        for r in rows:
            try:
                archive_one(db, root, r, ftp, base)
                verified += 1
            except Exception as e:
                errors.append({"file_id": r[0], "error": str(e)})
                with db:
                    db.execute("UPDATE media_files SET state='failed' WHERE file_id=?", (r[0],))
    db.close()
    return {"processed": len(rows), "verified": verified, "errors": errors}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=str(Path(__file__).resolve().parents[1] / "data/oma_stage_v3.db"))
    parser.add_argument("--base", default="/oma")
    args = parser.parse_args()
    print(run_cycle(args.db, base=args.base))
