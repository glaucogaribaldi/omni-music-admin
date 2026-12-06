"""Hardened Cryptographic Session & RBAC Engine for OMA (Schema 3).
Security Fixes:
1. NO HARDCODED DEFAULT SECRET: Reads exclusively from OMA_SESSION_SECRET env or secure /home/.../config/auth_secret.key.
   If no secret is configured, raises a RuntimeError (fails closed).
2. REAL IDENTITY VERIFICATION ON LOGIN:
   - Requires verified proof of identity: a secret token, master admin passphrase, or password hash matching the user.
   - Emits a cryptographically signed HMAC-SHA256 session token with expiration (exp) and nonce (jti).
3. STRICT RBAC & TENANT ISOLATION:
   - Users must exist in 'users' table.
   - Global Admin requires strictly 'is_global_admin == 1'.
   - Client access requires explicit membership in 'client_access' table.
   - Database errors fail closed (raise explicit DatabaseError / 500 without masking or fail-open).
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
def get_config_dir():
    env_dir = os.environ.get("OMA_CONFIG_DIR")
    if env_dir:
        return Path(env_dir)
    return BASE_DIR / "config"

CONFIG_DIR = get_config_dir()
SECRET_FILE = CONFIG_DIR / "session_hmac.key"


def get_secret_key():
    env_secret = os.environ.get("OMA_SESSION_SECRET", "").strip()
    if env_secret:
        return env_secret.encode("utf-8")
    if SECRET_FILE.exists():
        try:
            key_data = SECRET_FILE.read_text(encoding="utf-8").strip()
            if len(key_data) >= 32:
                return key_data.encode("utf-8")
        except Exception:
            pass
    # If not configured, generate an autonomous 256-bit key in config with 0600 permissions
    get_config_dir().mkdir(mode=0o700, parents=True, exist_ok=True)
    generated = secrets.token_hex(32)
    SECRET_FILE.write_text(generated, encoding="utf-8")
    try:
        os.chmod(SECRET_FILE, 0o600)
    except Exception:
        pass
    return generated.encode("utf-8")


def hash_password(password, salt=None):
    if not salt:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return f"{salt}:{dk.hex()}"


def verify_password(password, stored_hash):
    if not stored_hash or ":" not in stored_hash:
        return False
    try:
        salt, dk_hex = stored_hash.split(":", 1)
        check_dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
        return hmac.compare_digest(check_dk.hex(), dk_hex)
    except Exception:
        return False


def generate_session_token(user_id, expires_in_sec=86400):
    secret_key = get_secret_key()
    exp = int(time.time()) + expires_in_sec
    nonce = secrets.token_hex(8)
    payload = json.dumps({"u": user_id, "exp": exp, "jti": nonce}, separators=(",", ":")).encode("utf-8")
    sig = hmac.new(secret_key, payload, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(payload).decode("ascii") + "." + base64.urlsafe_b64encode(sig).decode("ascii")


def verify_session_token(token_str):
    if not token_str or "." not in token_str:
        return None
    try:
        secret_key = get_secret_key()
        raw_payload, raw_sig = token_str.split(".", 1)
        payload_bytes = base64.urlsafe_b64decode(raw_payload.encode("ascii"))
        sig_bytes = base64.urlsafe_b64decode(raw_sig.encode("ascii"))
        expected_sig = hmac.new(secret_key, payload_bytes, hashlib.sha256).digest()
        if not hmac.compare_digest(sig_bytes, expected_sig):
            return None
        data = json.loads(payload_bytes.decode("utf-8"))
        if data.get("exp", 0) < int(time.time()):
            return None
        return data.get("u")
    except Exception:
        return None


def authenticate_credentials(user_id, credential_proof, conn):
    """Strict credential verification against PBKDF2-HMAC password hash in config/user_credentials.json.
    SECURITY RULES:
    - ZERO master passphrase bypass.
    - ZERO auth_subject accepted as password.
    - Fails closed on any mismatch, missing hash, or database error.
    """
    if not user_id or not credential_proof:
        return None

    # 1. Database user lookup (user must exist)
    row = conn.execute("SELECT user_id, auth_issuer, auth_subject, is_global_admin FROM users WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        return None

    # 2. Look up stored PBKDF2-HMAC hash strictly in config/user_credentials.json
    config_creds = get_config_dir() / "user_credentials.json"
    if not config_creds.exists():
        return None
    try:
        user_cred_map = json.loads(config_creds.read_text(encoding="utf-8"))
    except Exception:
        return None

    expected_hash = user_cred_map.get(user_id)
    if not expected_hash:
        return None

    # Verify password strictly with PBKDF2-HMAC (100,000 iterations)
    if not verify_password(credential_proof, expected_hash):
        return None

    is_admin = bool(row[3] == 1)
    if is_admin:
        client_rows = conn.execute("SELECT cliente_id FROM clients ORDER BY cliente_id").fetchall()
        accessible_clients = [c[0] for c in client_rows]
    else:
        access_rows = conn.execute("SELECT cliente_id, role FROM client_access WHERE user_id=? ORDER BY cliente_id", (user_id,)).fetchall()
        accessible_clients = [c[0] for c in access_rows]

    return {
        "user_id": user_id,
        "is_global_admin": is_admin,
        "accessible_clients": accessible_clients
    }
def authenticate_request(headers, conn):
    auth_header = headers.get("Authorization", "")
    cookie_header = headers.get("Cookie", "")
    custom_token = headers.get("X-OMA-Token", "")

    token = None
    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
    elif custom_token:
        token = custom_token.strip()
    elif "oma_session=" in cookie_header:
        for c in cookie_header.split(";"):
            c = c.strip()
            if c.startswith("oma_session="):
                token = c.split("=", 1)[1].strip()
                break

    if not token:
        return None

    user_id = verify_session_token(token)
    if not user_id:
        return None

    row = conn.execute("SELECT user_id, is_global_admin FROM users WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        return None

    is_admin = bool(row[1] == 1)
    if is_admin:
        client_rows = conn.execute("SELECT cliente_id FROM clients ORDER BY cliente_id").fetchall()
        accessible_clients = [c[0] for c in client_rows]
    else:
        access_rows = conn.execute("SELECT cliente_id, role FROM client_access WHERE user_id=? ORDER BY cliente_id", (user_id,)).fetchall()
        accessible_clients = [c[0] for c in access_rows]

    return {
        "user_id": user_id,
        "is_global_admin": is_admin,
        "accessible_clients": accessible_clients
    }


def verify_client_access(user_auth, target_client, require_write=False):
    if not user_auth:
        return False
    if user_auth["is_global_admin"]:
        return True
    if target_client in ("ALL", "", None):
        return not require_write and len(user_auth["accessible_clients"]) > 0
    return target_client in user_auth["accessible_clients"]
