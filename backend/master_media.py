"""Original master retrieval, chunked SHA-256 verification, Range streaming, and explicit catalog permissions."""
from datetime import date
import ftplib
import hashlib
import io
from pathlib import Path
import tempfile
from distribution import media_root

STREAM_CHUNK_SIZE = 256 * 1024  # 256 KiB bounded streaming chunks


def hash_file_chunked(path: Path, chunk_size: int = STREAM_CHUNK_SIZE) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def stream_file_range(path: Path, start: int, end: int, out_stream, chunk_size: int = STREAM_CHUNK_SIZE) -> int:
    """Streams inclusive byte range [start, end] from path to out_stream in bounded chunks."""
    remaining = max(0, (end - start) + 1)
    sent = 0
    with Path(path).open("rb") as fh:
        fh.seek(start)
        while remaining > 0:
            chunk = fh.read(min(chunk_size, remaining))
            if not chunk:
                break
            try:
                out_stream.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                break
            n = len(chunk)
            remaining -= n
            sent += n
    return sent


def _has_table(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def permits_master(conn, user, client, recording, territory, capability, on_date=None):
    """Checks whether user holds an active, non-revoked master permission or documented delegation
    on recording in client covering territory and capability.
    Strict invariants:
      - preview_listen NEVER satisfies download_original or deliver.
      - Expired or revoked delegations/representations return False immediately.
      - Supports multiple verified representations per account (zav_account_representations + zav_verified_accounts)."""
    from access_control import get_user_representations

    eff_date = on_date or date.today().isoformat()
    reps = get_user_representations(conn, user, client, on_date=eff_date)
    subject_ids = [r["soggetto_id"] for r in reps]
    if not subject_ids:
        return False

    q = ",".join("?" for _ in subject_ids)
    req_terr = (territory or "WORLDWIDE").strip().upper()

    # Allowed capabilities that satisfy requested capability
    if capability == "preview_listen":
        caps = ("preview_listen", "download_original", "deliver")
    elif capability == "download_original":
        caps = ("download_original",)
    elif capability == "deliver":
        caps = ("deliver",)
    else:
        return False
    cap_q = ",".join("?" for _ in caps)

    # 1. Root master permissions (zav_master_permissions)
    if _has_table(conn, "zav_master_permissions"):
        hit = conn.execute(
            f"""SELECT 1 FROM zav_master_permissions
                WHERE cliente_id=? AND soggetto_id IN ({q}) AND registrazione_id=?
                  AND capability IN ({cap_q})
                  AND territory IN ('WORLDWIDE', ?)
                  AND valid_from <= ? AND (valid_to IS NULL OR valid_to >= ?)
                LIMIT 1""",
            (client, *subject_ids, recording, *caps, req_terr, eff_date, eff_date),
        ).fetchone()
        if hit is not None:
            return True

    # 2. Active, non-revoked documented delegations (zav_master_delegations)
    if _has_table(conn, "zav_master_delegations"):
        hit = conn.execute(
            f"""SELECT 1 FROM zav_master_delegations
                WHERE cliente_id=? AND grantee_soggetto_id IN ({q}) AND registrazione_id=?
                  AND capability IN ({cap_q})
                  AND territory IN ('WORLDWIDE', ?)
                  AND status='active' AND revoked_at IS NULL
                  AND valid_from <= ? AND (valid_to IS NULL OR valid_to >= ?)
                LIMIT 1""",
            (client, *subject_ids, recording, *caps, req_terr, eff_date, eff_date),
        ).fetchone()
        if hit is not None:
            return True

    return False


def resolve_original_file(db_path, asset):
    """Returns (file_path, is_temp_file) after bounded-memory chunked size & SHA-256 verification.
    Caller must unlink file_path when is_temp_file is True."""
    local = media_root(db_path) / asset["file_id"]
    if local.is_file():
        size = local.stat().st_size
        if size != asset["bytes"] or hash_file_chunked(local) != asset["sha256"]:
            raise ValueError(f"Master failed catalog digest check for {asset['file_id']}")
        return local, False
    if asset["archive_state"] in ("verified", "archived") and asset["archive_path"]:
        from media_archive import connection
        tmp = tempfile.NamedTemporaryFile(prefix="oma-master-", delete=False)
        tmp_path = Path(tmp.name)
        h = hashlib.sha256()
        total = 0
        try:
            def _write_chunk(chunk):
                nonlocal total
                tmp.write(chunk)
                h.update(chunk)
                total += len(chunk)
            with connection() as ftp:
                ftp.retrbinary("RETR " + asset["archive_path"], _write_chunk, blocksize=STREAM_CHUNK_SIZE)
            tmp.close()
        except (ftplib.all_errors, OSError) as exc:
            tmp.close()
            tmp_path.unlink(missing_ok=True)
            raise ValueError(f"Original master unavailable for {asset['file_id']}") from exc
        if total != asset["bytes"] or h.hexdigest() != asset["sha256"]:
            tmp_path.unlink(missing_ok=True)
            raise ValueError(f"Master failed catalog digest check for {asset['file_id']}")
        return tmp_path, True
    raise ValueError(f"Original master unavailable for {asset['file_id']}")


def read_original(db_path, asset):
    fpath, is_temp = resolve_original_file(db_path, asset)
    try:
        return fpath.read_bytes()
    finally:
        if is_temp:
            fpath.unlink(missing_ok=True)
