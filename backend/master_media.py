"""Original master retrieval and explicit catalog permissions for protected audio."""
import ftplib
import hashlib
import io
from distribution import media_root


def permits_master(conn, user, client, recording, territory, capability):
    return conn.execute("""SELECT 1 FROM zav_master_permissions p
        JOIN zav_verified_accounts a USING(cliente_id,soggetto_id)
        WHERE a.user_id=? AND p.cliente_id=? AND p.registrazione_id=? AND p.capability=?
          AND p.territory IN ('WORLDWIDE',?) AND p.valid_from<=date('now')
          AND (p.valid_to IS NULL OR p.valid_to>=date('now')) LIMIT 1""",
        (user, client, recording, capability, territory)).fetchone() is not None


def read_original(db_path, asset):
    local = media_root(db_path) / asset["file_id"]
    if local.is_file():
        raw = local.read_bytes()
    elif asset["archive_state"] in ("verified", "archived") and asset["archive_path"]:
        from media_archive import connection
        buf = io.BytesIO()
        try:
            with connection() as ftp:
                ftp.retrbinary("RETR " + asset["archive_path"], buf.write)
        except ftplib.all_errors as exc:
            raise ValueError(f"Original master unavailable for {asset['file_id']}") from exc
        raw = buf.getvalue()
    else:
        raise ValueError(f"Original master unavailable for {asset['file_id']}")
    if len(raw) != asset["bytes"] or hashlib.sha256(raw).hexdigest() != asset["sha256"]:
        raise ValueError(f"Master failed catalog digest check for {asset['file_id']}")
    return raw
