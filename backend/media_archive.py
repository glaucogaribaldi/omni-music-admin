"""Transfer queued originals over explicit FTPS; verify remote bytes before local cleanup."""
import argparse
from contextlib import contextmanager
import ftplib
import hashlib
import os
from pathlib import Path, PurePosixPath
import posixpath
import sqlite3
import ssl
import uuid

from distribution import media_root


@contextmanager
def connection():
    config=[os.environ.get("OMA_FTP_"+k,"") for k in ("HOST","USER","PASSWORD")]
    if not all(config):
        raise ValueError("Configure the archive connection on Brody.")
    with ftplib.FTP_TLS(context=ssl.create_default_context(), timeout=120) as ftp:
        ftp.connect(config[0],int(os.environ.get("OMA_FTP_PORT","21")))
        ftp.login(config[1],config[2])
        ftp.prot_p()
        yield ftp


def archive_one(db, root, row, ftp, base):
    file_id,client,kind,expected=row
    source=root/file_id
    folder=str(PurePosixPath(base)/str(uuid.uuid5(uuid.NAMESPACE_URL,client))/kind)
    for part in PurePosixPath(folder).parts:
        try:
            ftp.cwd(part)
        except ftplib.error_perm:
            ftp.mkd(part)
            ftp.cwd(part)
    remote=posixpath.join(folder,file_id)
    with source.open("rb") as f:
        ftp.storbinary("STOR "+file_id,f,blocksize=262144)
    digest=hashlib.sha256()
    ftp.retrbinary("RETR "+file_id,digest.update,blocksize=262144)
    if digest.hexdigest()!=expected:
        raise ValueError("Remote checksum mismatch.")
    with db:
        db.execute("""UPDATE media_files SET state='verified',archive_path=?,remote_sha256=?,verified_at=CURRENT_TIMESTAMP
                      WHERE file_id=?""",(remote,expected,file_id))
    source.unlink(missing_ok=True)
    with db:
        db.execute("UPDATE media_files SET state='archived' WHERE file_id=?",(file_id,))


def main():
    import fcntl
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database",type=Path)
    args=parser.parse_args()
    base=os.environ.get("OMA_FTP_ROOT","/oma")
    if not base.startswith("/") or any(ch in base for ch in "\r\n"):
        raise ValueError("Select an absolute FTP archive directory.")
    path=args.database.resolve()
    with open(str(path)+".archive.lock","a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        db=sqlite3.connect(path.as_uri()+"?mode=rw",uri=True)
        root=media_root(path)
        # Resume a crash between verified commit and cleanup.
        for (fid,) in db.execute("SELECT file_id FROM media_files JOIN asset_details USING(file_id) WHERE state='verified'").fetchall():
            (root/fid).unlink(missing_ok=True)
            with db:
                db.execute("UPDATE media_files SET state='archived' WHERE file_id=?",(fid,))
        rows=db.execute("""SELECT file_id,cliente_id,kind,sha256 FROM media_files JOIN asset_details USING(file_id)
                        WHERE state IN ('queued','failed') ORDER BY media_files.rowid""").fetchall()
        failed=False
        for row in rows:
            try:
                with connection() as ftp:
                    archive_one(db,root,row,ftp,base)
            except (OSError,ValueError,ftplib.Error) as exc:
                with db:
                    db.execute("UPDATE media_files SET state='failed' WHERE file_id=? AND state!='verified'",(row[0],))
                print(f"{row[0]}: {type(exc).__name__}")
                failed=True
        db.close()
        if failed:
            raise SystemExit(1)


if __name__=="__main__":
    main()
