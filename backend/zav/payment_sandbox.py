"""
Sandbox Payment Provider & Persistent Idempotent Billing/Webhook Engine (Block 7 - P1).

Explicitly distinguishes:
  - local_simulation : In-process billing simulator (is_simulated=True, no external PSP).
  - sandbox_provider : Real HTTP Sandbox PSP with Idempotency-Key header, signed HMAC-SHA256
                       webhook callbacks, provider receipt persistence, and SQLite-backed
                       deduplication surviving double-submit and cold server restarts.

Invariants:
  - Initiator-only billing: partner/recipient ALWAYS pays 0.
  - Zero duplicate charges or invoices across double-submit, duplicate webhooks, or cold restarts.
  - Fail-closed webhook verification (invalid HMAC signature, unknown charge, or amount mismatch rejected).
  - Billing / NFT issuance NEVER generates royalty lines or transfers rights.
"""
from datetime import datetime, timezone
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.request
import uuid

VALID_PAYMENT_MODES = frozenset({"local_simulation", "sandbox_provider"})
DEFAULT_SANDBOX_WEBHOOK_SECRET = os.environ.get(
    "OMA_SANDBOX_WEBHOOK_SECRET", "oma-sandbox-psp-webhook-secret-test-only-v1"
)


def sign_sandbox_webhook(raw_body: bytes, webhook_secret: str) -> str:
    mac = hmac.new(webhook_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={mac}"


def verify_sandbox_webhook_signature(raw_body: bytes, signature_header: str, webhook_secret: str) -> bool:
    if not signature_header or not webhook_secret:
        return False
    expected = sign_sandbox_webhook(raw_body, webhook_secret)
    return hmac.compare_digest(signature_header.strip().lower(), expected.lower())


class OmaPaymentBillingManager:
    """SQLite-backed initiator-only billing manager supporting local_simulation and sandbox_provider."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        webhook_secret: Optional[str] = None,
    ):
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self.webhook_secret = webhook_secret or os.environ.get(
            "OMA_SANDBOX_WEBHOOK_SECRET", DEFAULT_SANDBOX_WEBHOOK_SECRET
        )
        self._ensure_tables()

    def _ensure_tables(self) -> None:
        with self.conn:
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS zav_billing_charges (
                    idempotency_key TEXT PRIMARY KEY NOT NULL,
                    charge_id TEXT UNIQUE NOT NULL,
                    invoice_id TEXT UNIQUE NOT NULL,
                    cliente_id TEXT NOT NULL,
                    agreement_id TEXT NOT NULL,
                    initiator_id TEXT NOT NULL,
                    amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
                    currency TEXT NOT NULL DEFAULT 'EUR',
                    status TEXT NOT NULL DEFAULT 'settled',
                    charged_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
            """)
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS zav_payment_transactions (
                    idempotency_key TEXT PRIMARY KEY NOT NULL,
                    payment_id TEXT UNIQUE NOT NULL,
                    provider_name TEXT NOT NULL,
                    payment_mode TEXT NOT NULL CHECK(payment_mode IN ('local_simulation','sandbox_provider')),
                    provider_charge_id TEXT UNIQUE NOT NULL,
                    provider_receipt_id TEXT UNIQUE,
                    invoice_id TEXT UNIQUE NOT NULL,
                    cliente_id TEXT NOT NULL,
                    agreement_id TEXT NOT NULL,
                    agreement_version INTEGER NOT NULL DEFAULT 1 CHECK(agreement_version >= 1),
                    initiator_id TEXT NOT NULL,
                    amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
                    currency TEXT NOT NULL DEFAULT 'EUR',
                    status TEXT NOT NULL CHECK(status IN ('pending','authorized','settled','failed','refunded')),
                    receipt_sha256 TEXT CHECK(receipt_sha256 IS NULL OR length(receipt_sha256)=64),
                    receipt_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    settled_at TEXT,
                    UNIQUE(cliente_id, agreement_id, agreement_version, initiator_id, payment_mode)
                )
            """)
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS zav_payment_webhook_events (
                    event_id TEXT PRIMARY KEY NOT NULL,
                    provider_name TEXT NOT NULL,
                    payment_mode TEXT NOT NULL CHECK(payment_mode IN ('local_simulation','sandbox_provider')),
                    idempotency_key TEXT NOT NULL REFERENCES zav_payment_transactions(idempotency_key),
                    provider_charge_id TEXT NOT NULL,
                    event_type TEXT NOT NULL CHECK(event_type IN ('charge.authorized','charge.settled','charge.failed','charge.refunded')),
                    signature_verified INTEGER NOT NULL CHECK(signature_verified IN (0,1)),
                    payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256)=64),
                    payload_json TEXT NOT NULL,
                    processing_status TEXT NOT NULL CHECK(processing_status IN ('processed','duplicate_ignored','rejected')),
                    received_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
            """)

    def _row_to_dict(self, row: sqlite3.Row, idempotent_replay: bool = False) -> Dict[str, Any]:
        d = dict(row)
        d["is_simulated"] = (d["payment_mode"] == "local_simulation")
        d["idempotent_replay"] = idempotent_replay
        try:
            d["receipt"] = json.loads(d.get("receipt_json") or "{}")
        except Exception:
            d["receipt"] = {}
        return d

    def initiate_charge(
        self,
        *,
        cliente_id: str,
        agreement_id: str,
        agreement_version: int,
        initiator_id: str,
        amount_cents: int,
        currency: str = "EUR",
        idempotency_key: Optional[str] = None,
        payment_mode: str = "local_simulation",
        sandbox_provider_url: Optional[str] = None,
        timeout: float = 10.0,
    ) -> Dict[str, Any]:
        """
        Initiates or replays a durable initiator-only charge.
        Idempotent on BOTH idempotency_key AND (cliente_id, agreement_id, agreement_version, initiator_id, payment_mode).
        """
        if payment_mode not in VALID_PAYMENT_MODES:
            raise ValueError(f"Unsupported payment_mode {payment_mode!r}; expected one of {sorted(VALID_PAYMENT_MODES)}")
        if amount_cents < 0:
            raise ValueError("amount_cents must be >= 0")

        # Enforce initiator-only billing against persisted agreement when present
        agr = self.conn.execute(
            "SELECT cliente_id, initiator_id, partner_id FROM agreements WHERE agreement_id=? AND version=?",
            (agreement_id, agreement_version),
        ).fetchone()
        if agr:
            if agr["cliente_id"] != cliente_id:
                raise PermissionError("Tenant mismatch between agreement and billing request")
            if agr["initiator_id"] != initiator_id:
                raise PermissionError(
                    f"Initiator-only billing violation: {initiator_id} is not the initiator ({agr['initiator_id']}); partner/recipient is always free"
                )

        idem_key = (idempotency_key or "").strip() or (
            f"OMA-PAY-{payment_mode.upper()}-{cliente_id}-{agreement_id}-v{agreement_version}-{initiator_id}"
        )

        # 1. Persistent idempotency lookup by idempotency_key
        by_key = self.conn.execute(
            "SELECT * FROM zav_payment_transactions WHERE idempotency_key=?",
            (idem_key,),
        ).fetchone()
        if by_key:
            return self._row_to_dict(by_key, idempotent_replay=True)

        # 2. Persistent uniqueness lookup by agreement version + initiator + mode (prevents double-billing with altered key)
        by_agr = self.conn.execute(
            """SELECT * FROM zav_payment_transactions
               WHERE cliente_id=? AND agreement_id=? AND agreement_version=? AND initiator_id=? AND payment_mode=?""",
            (cliente_id, agreement_id, agreement_version, initiator_id, payment_mode),
        ).fetchone()
        if by_agr:
            return self._row_to_dict(by_agr, idempotent_replay=True)

        payment_id = f"PAY-{uuid.uuid4().hex[:12]}"
        invoice_id = f"INV-{uuid.uuid4().hex[:10]}"
        now_iso = datetime.now(timezone.utc).isoformat()

        if payment_mode == "local_simulation":
            provider_name = "oma_local_simulator"
            provider_charge_id = f"SIMCHG-{uuid.uuid4().hex[:10]}"
            provider_receipt_id = f"SIMRCPT-{uuid.uuid4().hex[:10]}"
            receipt_obj = {
                "provider_name": provider_name,
                "payment_mode": "local_simulation",
                "is_simulated": True,
                "provider_charge_id": provider_charge_id,
                "provider_receipt_id": provider_receipt_id,
                "idempotency_key": idem_key,
                "amount_cents": amount_cents,
                "currency": currency,
                "settled_at": now_iso,
            }
            receipt_raw = json.dumps(receipt_obj, sort_keys=True)
            receipt_sha = hashlib.sha256(receipt_raw.encode("utf-8")).hexdigest()
            with self.conn:
                self.conn.execute(
                    """INSERT INTO zav_payment_transactions (
                        idempotency_key, payment_id, provider_name, payment_mode,
                        provider_charge_id, provider_receipt_id, invoice_id,
                        cliente_id, agreement_id, agreement_version, initiator_id,
                        amount_cents, currency, status, receipt_sha256, receipt_json,
                        created_at, settled_at
                    ) VALUES (?, ?, ?, 'local_simulation', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'settled', ?, ?, ?, ?)""",
                    (
                        idem_key, payment_id, provider_name, provider_charge_id, provider_receipt_id,
                        invoice_id, cliente_id, agreement_id, agreement_version, initiator_id,
                        amount_cents, currency, receipt_sha, receipt_raw, now_iso, now_iso,
                    ),
                )
                self.conn.execute(
                    """INSERT OR IGNORE INTO zav_billing_charges (
                        idempotency_key, charge_id, invoice_id, cliente_id, agreement_id,
                        initiator_id, amount_cents, currency, status, charged_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'settled', ?)""",
                    (idem_key, provider_charge_id, invoice_id, cliente_id, agreement_id, initiator_id, amount_cents, currency, now_iso),
                )
        else:
            if not sandbox_provider_url or not sandbox_provider_url.startswith(("http://", "https://")):
                raise ValueError("sandbox_provider_url (http/https) is required for payment_mode='sandbox_provider'")
            provider_req = json.dumps({
                "idempotency_key": idem_key,
                "cliente_id": cliente_id,
                "agreement_id": agreement_id,
                "agreement_version": agreement_version,
                "initiator_id": initiator_id,
                "amount_cents": amount_cents,
                "currency": currency,
            }).encode("utf-8")
            req = urllib.request.Request(
                sandbox_provider_url.rstrip("/") + "/v1/sandbox/charges",
                data=provider_req,
                headers={
                    "Content-Type": "application/json",
                    "Idempotency-Key": idem_key,
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    psp_data = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:300]
                raise RuntimeError(f"Sandbox PSP HTTP {exc.code}: {detail}") from exc
            except Exception as exc:
                raise RuntimeError(f"Sandbox PSP unavailable: {exc}") from exc

            provider_name = str(psp_data.get("provider_name") or "oma_sandbox_psp")
            provider_charge_id = str(psp_data["provider_charge_id"])
            psp_status = str(psp_data.get("status") or "authorized")
            if psp_status not in ("pending", "authorized", "settled", "failed"):
                psp_status = "authorized"
            provider_receipt_id = psp_data.get("provider_receipt_id") if psp_status == "settled" else None
            receipt_raw = json.dumps(psp_data, sort_keys=True)
            receipt_sha = hashlib.sha256(receipt_raw.encode("utf-8")).hexdigest() if psp_status == "settled" else None
            settled_at = now_iso if psp_status == "settled" else None

            with self.conn:
                self.conn.execute(
                    """INSERT INTO zav_payment_transactions (
                        idempotency_key, payment_id, provider_name, payment_mode,
                        provider_charge_id, provider_receipt_id, invoice_id,
                        cliente_id, agreement_id, agreement_version, initiator_id,
                        amount_cents, currency, status, receipt_sha256, receipt_json,
                        created_at, settled_at
                    ) VALUES (?, ?, ?, 'sandbox_provider', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        idem_key, payment_id, provider_name, provider_charge_id, provider_receipt_id,
                        invoice_id, cliente_id, agreement_id, agreement_version, initiator_id,
                        amount_cents, currency, psp_status, receipt_sha, receipt_raw, now_iso, settled_at,
                    ),
                )
                if psp_status == "settled":
                    self.conn.execute(
                        """INSERT OR IGNORE INTO zav_billing_charges (
                            idempotency_key, charge_id, invoice_id, cliente_id, agreement_id,
                            initiator_id, amount_cents, currency, status, charged_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'settled', ?)""",
                        (idem_key, provider_charge_id, invoice_id, cliente_id, agreement_id, initiator_id, amount_cents, currency, now_iso),
                    )

        row = self.conn.execute(
            "SELECT * FROM zav_payment_transactions WHERE idempotency_key=?", (idem_key,)
        ).fetchone()
        return self._row_to_dict(row, idempotent_replay=False)

    def receive_webhook(
        self,
        raw_body: bytes,
        signature_header: str,
    ) -> Tuple[int, Dict[str, Any]]:
        """
        Receives, verifies HMAC-SHA256 signature, and persistently deduplicates sandbox payment webhooks.
        Survives duplicate deliveries AND cold server restarts.
        """
        if not verify_sandbox_webhook_signature(raw_body, signature_header, self.webhook_secret):
            return 401, {
                "ok": False,
                "error": "Invalid or missing sandbox payment webhook signature",
                "code": "INVALID_WEBHOOK_SIGNATURE",
            }

        try:
            payload = json.loads(raw_body.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Webhook payload must be a JSON object")
        except Exception as exc:
            return 400, {"ok": False, "error": f"Malformed webhook JSON: {exc}", "code": "INVALID_WEBHOOK_JSON"}

        event_id = str(payload.get("event_id") or "").strip()
        event_type = str(payload.get("event_type") or "").strip()
        idem_key = str(payload.get("idempotency_key") or "").strip()
        provider_charge_id = str(payload.get("provider_charge_id") or "").strip()
        provider_name = str(payload.get("provider_name") or "oma_sandbox_psp").strip()
        payment_mode = str(payload.get("payment_mode") or "sandbox_provider").strip()
        if not event_id or not idem_key or not provider_charge_id:
            return 400, {"ok": False, "error": "Missing required webhook fields", "code": "MISSING_WEBHOOK_FIELDS"}
        if event_type not in ("charge.authorized", "charge.settled", "charge.failed", "charge.refunded"):
            return 400, {"ok": False, "error": f"Unsupported event_type {event_type!r}", "code": "UNSUPPORTED_EVENT_TYPE"}
        if payment_mode not in VALID_PAYMENT_MODES:
            return 400, {"ok": False, "error": f"Unsupported payment_mode {payment_mode!r}", "code": "INVALID_PAYMENT_MODE"}

        payload_sha = hashlib.sha256(raw_body).hexdigest()

        # 1. Persistent deduplication by event_id (survives cold restart!)
        existing_evt = self.conn.execute(
            "SELECT * FROM zav_payment_webhook_events WHERE event_id=?",
            (event_id,),
        ).fetchone()
        if existing_evt:
            tx_cur = self.conn.execute(
                "SELECT * FROM zav_payment_transactions WHERE idempotency_key=?", (idem_key,)
            ).fetchone()
            return 200, {
                "ok": True,
                "duplicate": True,
                "processing_status": "duplicate_ignored",
                "event_id": event_id,
                "idempotency_key": idem_key,
                "charge_status": tx_cur["status"] if tx_cur else None,
                "invoice_id": tx_cur["invoice_id"] if tx_cur else None,
                "message": "Duplicate webhook event ignored via persistent SQLite deduplication",
            }

        # 2. Lookup persisted payment transaction
        tx = self.conn.execute(
            "SELECT * FROM zav_payment_transactions WHERE idempotency_key=?",
            (idem_key,),
        ).fetchone()
        if not tx:
            return 404, {
                "ok": False,
                "error": f"Unknown payment transaction for idempotency_key={idem_key}",
                "code": "UNKNOWN_PAYMENT_CHARGE",
            }

        if tx["provider_charge_id"] != provider_charge_id:
            return 409, {
                "ok": False,
                "error": "Webhook provider_charge_id does not match persisted transaction",
                "code": "PROVIDER_CHARGE_MISMATCH",
            }

        if "amount_cents" in payload and int(payload["amount_cents"]) != int(tx["amount_cents"]):
            return 409, {
                "ok": False,
                "error": f"Webhook amount_cents ({payload['amount_cents']}) mismatches transaction ({tx['amount_cents']})",
                "code": "AMOUNT_MISMATCH",
            }
        if "currency" in payload and str(payload["currency"]).upper() != str(tx["currency"]).upper():
            return 409, {
                "ok": False,
                "error": f"Webhook currency ({payload['currency']}) mismatches transaction ({tx['currency']})",
                "code": "CURRENCY_MISMATCH",
            }

        # 3. Idempotent state transition: if already settled, record duplicate event cleanly without altering invoice
        if event_type == "charge.settled" and tx["status"] == "settled":
            with self.conn:
                self.conn.execute(
                    """INSERT INTO zav_payment_webhook_events (
                        event_id, provider_name, payment_mode, idempotency_key, provider_charge_id,
                        event_type, signature_verified, payload_sha256, payload_json, processing_status
                    ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, 'duplicate_ignored')""",
                    (
                        event_id, provider_name, payment_mode, idem_key, provider_charge_id,
                        event_type, payload_sha, raw_body.decode("utf-8"),
                    ),
                )
            return 200, {
                "ok": True,
                "duplicate": True,
                "already_settled": True,
                "processing_status": "duplicate_ignored",
                "event_id": event_id,
                "idempotency_key": idem_key,
                "invoice_id": tx["invoice_id"],
                "provider_receipt_id": tx["provider_receipt_id"],
            }

        now_iso = datetime.now(timezone.utc).isoformat()
        new_status = {
            "charge.authorized": "authorized",
            "charge.settled": "settled",
            "charge.failed": "failed",
            "charge.refunded": "refunded",
        }[event_type]
        provider_receipt_id = str(payload.get("provider_receipt_id") or tx["provider_receipt_id"] or f"PSPRCPT-{uuid.uuid4().hex[:10]}")

        with self.conn:
            if new_status == "settled":
                self.conn.execute(
                    """UPDATE zav_payment_transactions
                       SET status='settled', provider_receipt_id=?, receipt_sha256=?, receipt_json=?, settled_at=?
                       WHERE idempotency_key=?""",
                    (provider_receipt_id, payload_sha, raw_body.decode("utf-8"), now_iso, idem_key),
                )
                self.conn.execute(
                    """INSERT OR IGNORE INTO zav_billing_charges (
                        idempotency_key, charge_id, invoice_id, cliente_id, agreement_id,
                        initiator_id, amount_cents, currency, status, charged_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'settled', ?)""",
                    (
                        idem_key, provider_charge_id, tx["invoice_id"], tx["cliente_id"],
                        tx["agreement_id"], tx["initiator_id"], int(tx["amount_cents"]),
                        tx["currency"], now_iso,
                    ),
                )
            else:
                self.conn.execute(
                    "UPDATE zav_payment_transactions SET status=?, receipt_json=? WHERE idempotency_key=?",
                    (new_status, raw_body.decode("utf-8"), idem_key),
                )

            self.conn.execute(
                """INSERT INTO zav_payment_webhook_events (
                    event_id, provider_name, payment_mode, idempotency_key, provider_charge_id,
                    event_type, signature_verified, payload_sha256, payload_json, processing_status
                ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, 'processed')""",
                (
                    event_id, provider_name, payment_mode, idem_key, provider_charge_id,
                    event_type, payload_sha, raw_body.decode("utf-8"),
                ),
            )

        return 200, {
            "ok": True,
            "duplicate": False,
            "processing_status": "processed",
            "event_id": event_id,
            "event_type": event_type,
            "idempotency_key": idem_key,
            "provider_charge_id": provider_charge_id,
            "provider_receipt_id": provider_receipt_id if new_status == "settled" else None,
            "invoice_id": tx["invoice_id"],
            "charge_status": new_status,
            "receipt_sha256": payload_sha if new_status == "settled" else None,
        }

    def list_transactions(
        self,
        cliente_id: Optional[str] = None,
        agreement_id: Optional[str] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        conds: List[str] = []
        params: List[Any] = []
        if cliente_id and cliente_id != "ALL":
            conds.append("cliente_id = ?")
            params.append(cliente_id)
        if agreement_id:
            conds.append("agreement_id = ?")
            params.append(agreement_id)
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        txs = [
            self._row_to_dict(r)
            for r in self.conn.execute(
                f"SELECT * FROM zav_payment_transactions {where} ORDER BY created_at DESC",
                params,
            ).fetchall()
        ]
        idem_keys = [t["idempotency_key"] for t in txs]
        webhooks: List[Dict[str, Any]] = []
        if idem_keys:
            q = ",".join("?" for _ in idem_keys)
            webhooks = [
                dict(r)
                for r in self.conn.execute(
                    f"SELECT * FROM zav_payment_webhook_events WHERE idempotency_key IN ({q}) ORDER BY received_at DESC",
                    idem_keys,
                ).fetchall()
            ]
        return {"transactions": txs, "webhook_events": webhooks}


# ---------------------------------------------------------------------------
# Deterministic Standalone HTTP Sandbox Payment Provider (PSP)
# ---------------------------------------------------------------------------
class SandboxPaymentProviderServer:
    """
    Standalone HTTP Sandbox PSP server for Block 7 end-to-end tests.
    - Enforces Idempotency-Key deduplication on POST /v1/sandbox/charges.
    - Issues realistic provider_charge_id and signed HMAC-SHA256 settlement webhooks.
    - Optionally persists provider state to disk so even PSP restarts preserve idempotency.
    """

    def __init__(
        self,
        webhook_secret: str = DEFAULT_SANDBOX_WEBHOOK_SECRET,
        provider_name: str = "oma_sandbox_psp",
        state_file: Optional[Path] = None,
        host: str = "127.0.0.1",
        port: int = 0,
    ):
        self.webhook_secret = webhook_secret
        self.provider_name = provider_name
        self.state_file = Path(state_file) if state_file else None
        self._lock = threading.Lock()
        self.charges_by_idem: Dict[str, Dict[str, Any]] = {}
        self.charges_by_id: Dict[str, Dict[str, Any]] = {}
        self.creation_count = 0
        if self.state_file and self.state_file.exists():
            self._load()

        psp = self

        class _PspHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _send(self, obj: Dict[str, Any], code: int = 200):
                body = json.dumps(obj, sort_keys=True).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception as exc:
                    self._send({"error": str(exc)}, 400)
                    return

                if self.path == "/v1/sandbox/charges":
                    idem = (self.headers.get("Idempotency-Key") or data.get("idempotency_key") or "").strip()
                    if not idem:
                        self._send({"error": "Idempotency-Key header is required"}, 400)
                        return
                    with psp._lock:
                        if idem in psp.charges_by_idem:
                            existing = dict(psp.charges_by_idem[idem])
                            existing["psp_idempotent_replay"] = True
                            self._send(existing, 200)
                            return
                        psp.creation_count += 1
                        charge_id = f"sbx_chg_{uuid.uuid4().hex[:14]}"
                        receipt_id = f"sbx_rcpt_{uuid.uuid4().hex[:14]}"
                        record = {
                            "provider_name": psp.provider_name,
                            "payment_mode": "sandbox_provider",
                            "provider_charge_id": charge_id,
                            "provider_receipt_id": receipt_id,
                            "idempotency_key": idem,
                            "cliente_id": data.get("cliente_id"),
                            "agreement_id": data.get("agreement_id"),
                            "agreement_version": data.get("agreement_version", 1),
                            "initiator_id": data.get("initiator_id"),
                            "amount_cents": int(data.get("amount_cents", 0)),
                            "currency": str(data.get("currency", "EUR")).upper(),
                            "status": "authorized",
                            "created_at": datetime.now(timezone.utc).isoformat(),
                            "psp_idempotent_replay": False,
                        }
                        psp.charges_by_idem[idem] = record
                        psp.charges_by_id[charge_id] = record
                        psp._save()
                        self._send(record, 201)
                    return

                self._send({"error": f"Unknown PSP endpoint {self.path}"}, 404)

        self._httpd = ThreadingHTTPServer((host, port), _PspHandler)
        self._thread: Optional[threading.Thread] = None

    def _save(self) -> None:
        if not self.state_file:
            return
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "creation_count": self.creation_count,
            "charges_by_idem": self.charges_by_idem,
            "charges_by_id": self.charges_by_id,
        }, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self.state_file)

    def _load(self) -> None:
        data = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.creation_count = int(data.get("creation_count", 0))
        self.charges_by_idem = dict(data.get("charges_by_idem", {}))
        self.charges_by_id = dict(data.get("charges_by_id", {}))

    @property
    def url(self) -> str:
        host, port = self._httpd.server_address
        return f"http://{host}:{port}"

    def start(self) -> "SandboxPaymentProviderServer":
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread:
            self._thread.join(timeout=3)

    def build_signed_webhook(
        self,
        provider_charge_id: str,
        *,
        event_type: str = "charge.settled",
        event_id: Optional[str] = None,
        override_amount_cents: Optional[int] = None,
        webhook_secret: Optional[str] = None,
    ) -> Tuple[bytes, str]:
        with self._lock:
            chg = self.charges_by_id.get(provider_charge_id)
            if not chg:
                raise KeyError(f"Unknown sandbox charge {provider_charge_id}")
            evt_payload = {
                "event_id": event_id or f"sbx_evt_{uuid.uuid4().hex[:14]}",
                "event_type": event_type,
                "provider_name": self.provider_name,
                "payment_mode": "sandbox_provider",
                "idempotency_key": chg["idempotency_key"],
                "provider_charge_id": chg["provider_charge_id"],
                "provider_receipt_id": chg["provider_receipt_id"],
                "amount_cents": chg["amount_cents"] if override_amount_cents is None else override_amount_cents,
                "currency": chg["currency"],
                "settled_at": datetime.now(timezone.utc).isoformat(),
            }
        raw = json.dumps(evt_payload, sort_keys=True).encode("utf-8")
        sig = sign_sandbox_webhook(raw, webhook_secret if webhook_secret is not None else self.webhook_secret)
        return raw, sig

    def dispatch_webhook(
        self,
        target_webhook_url: str,
        provider_charge_id: str,
        *,
        event_type: str = "charge.settled",
        event_id: Optional[str] = None,
        override_amount_cents: Optional[int] = None,
        webhook_secret: Optional[str] = None,
        timeout: float = 10.0,
    ) -> Tuple[int, Dict[str, Any]]:
        raw, sig = self.build_signed_webhook(
            provider_charge_id,
            event_type=event_type,
            event_id=event_id,
            override_amount_cents=override_amount_cents,
            webhook_secret=webhook_secret,
        )
        req = urllib.request.Request(
            target_webhook_url,
            data=raw,
            headers={
                "Content-Type": "application/json",
                "X-OMA-Sandbox-Signature": sig,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read().decode("utf-8", errors="replace")
                try:
                    parsed = json.loads(body)
                except Exception:
                    parsed = {"raw": body}
                return exc.code, parsed
            finally:
                exc.close()
