"""Original master retrieval and explicit catalog permissions (including delegations & revocations) for protected audio."""
from datetime import date
import ftplib
import hashlib
import io
from distribution import media_root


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
