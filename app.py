import os
import json
import uuid
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MOCK = os.environ.get("PAYPAY_MOCK", "") == "1"
PAYPAY_IMPORT_ERROR = ""
try:
    import paypaython  # noqa: F401
    HAS_PP = True
except Exception as e:
    HAS_PP = False
    MOCK = True
    PAYPAY_IMPORT_ERROR = str(e)[:200]
    print("paypaython import failed:", repr(e))

import session_store
import mock as mock_backend

try:
    session_store._key()
except Exception:
    print("PAYPAY_SESSION_KEY invalid or missing; refusing to start")
    raise SystemExit(1)

SESSION_PATH = os.environ.get("PAYPAY_SESSION_PATH", "/tmp/paypay_session.enc")
SESSION_BLOB = os.environ.get("PAYPAY_SESSION_BLOB", "")
ADAPTER_TOKEN = os.environ.get("PAYPAY_ADAPTER_TOKEN", "")

# Restore session file from env blob if missing (for ephemeral hosts).
if SESSION_BLOB and not os.path.exists(SESSION_PATH):
    try:
        with open(SESSION_PATH, "w") as f:
            f.write(SESSION_BLOB)
        os.chmod(SESSION_PATH, 0o600)
    except Exception:
        print("session blob restore failed")
ISSUANCE_DB_PATH = os.environ.get("PAYPAY_ISSUANCE_DB", "/tmp/paypay_issuance.db")
_ISSUANCE_RECORDS: dict = {}
_ISSUANCE_LOCK = threading.Lock()

_PENDING_LOGINS: dict = {}
_PENDING_LOCK = threading.Lock()


def _issuance_db():
    conn = sqlite3.connect(ISSUANCE_DB_PATH, timeout=30, isolation_level=None)
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _init_issuance_db():
    conn = _issuance_db()
    conn.execute(
        """CREATE TABLE IF NOT EXISTS issuance_records (
           idempotency_key TEXT PRIMARY KEY,
           payment_id TEXT,
           order_id TEXT,
           amount INTEGER,
           status TEXT NOT NULL,
           result_json TEXT,
           created_at TEXT NOT NULL,
           updated_at TEXT NOT NULL
        )""",
    )
    conn.execute("PRAGMA journal_mode=WAL")
    conn.close()


_init_issuance_db()
PAYPAY = None  # PayPay instance (real mode)
_LAST_ERROR = {}  # last failure detail for diagnostics (no secrets)


def _log(msg):
    print(msg, flush=True)


def _set_last_error(where, e):
    global _LAST_ERROR
    msg = repr(e)
    # keep it short and avoid dumping huge payloads
    _LAST_ERROR = {
        "where": where,
        "type": type(e).__name__,
        "detail": msg[:300],
        "at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()) + "Z",
    }
    _log("adapter error [%s]: %s" % (where, msg[:300]))


def _require_adapter_auth(handler) -> bool:
    header = handler.headers.get("Authorization", "")
    token = header[7:].strip() if header.startswith("Bearer ") else ""
    if not ADAPTER_TOKEN or not token or token != ADAPTER_TOKEN:
        _json(handler, 401, {"error": {"code": "unauthorized", "message": "unauthorized"}})
        return False
    return True


def _load_session():
    global PAYPAY
    if MOCK:
        return
    try:
        import paypaython
        data = session_store.load(SESSION_PATH)
        if not data:
            return
        PAYPAY = paypaython.PayPay(
            client_uuid=data.get("client_uuid") or str(uuid.uuid4()).upper(),
            access_token=data.get("access_token"),
        )
        # restore refresh_token by assigning
        if PAYPAY is not None and data.get("refresh_token"):
            PAYPAY.refresh_token = data["refresh_token"]
    except Exception:
        print("session load failed")


_load_session()


def _real_create_link(amount):
    global PAYPAY
    if PAYPAY is None:
        raise RuntimeError("not_logged_in")
    res = PAYPAY.create_link(amount=amount)
    return {"link": res.link, "paypay_order_id": res.order_id, "chat_room_id": res.chat_room_id}


def _real_check_status(paypay_order_id):
    global PAYPAY
    if PAYPAY is None:
        raise RuntimeError("not_logged_in")
    info = PAYPAY.link_check(paypay_order_id)
    return info.status


def _real_cancel(paypay_order_id):
    global PAYPAY
    if PAYPAY is None:
        raise RuntimeError("not_logged_in")
    PAYPAY.link_cancel(paypay_order_id)
    return True


def _json(handler, status, obj):
    body = json.dumps(obj).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _read(handler):
    n = int(handler.headers.get("Content-Length", 0))
    if n == 0:
        return {}
    return json.loads(handler.rfile.read(n))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if not _require_adapter_auth(self):
            return
        if self.path == "/health":
            _json(self, 200, {"ok": True, "mock": MOCK, "has_paypaython": HAS_PP, "import_error": PAYPAY_IMPORT_ERROR})
            return
        if self.path == "/session/status":
            logged_in = os.path.exists(SESSION_PATH)
            _json(self, 200, {"logged_in": logged_in})
            return
        if self.path == "/session/diagnose":
            _json(self, 200, {
                "logged_in": os.path.exists(SESSION_PATH),
                "mock": MOCK,
                "has_paypaython": HAS_PP,
                "last_error": _LAST_ERROR,
            })
            return
        if self.path == "/session/export":
            try:
                with open(SESSION_PATH) as f:
                    blob = f.read().strip()
                _json(self, 200, {"blob": blob})
            except Exception:
                _json(self, 404, {"error": {"code": "no_session", "message": "no session"}})
            return
        if self.path.startswith("/links/") and self.path.endswith("/status"):
            oid = self.path.split("/")[2]
            try:
                if MOCK:
                    st = mock_backend.check_status(oid)
                else:
                    st = _real_check_status(oid)
                _json(self, 200, {"status": _normalize(st)})
            except Exception:
                _json(self, 500, {"error": {"code": "check_failed", "message": "check failed"}})
            return
        _json(self, 404, {"error": {"code": "not_found", "message": "not found"}})

    def do_POST(self):
        global PAYPAY
        if not _require_adapter_auth(self):
            return
        if self.path == "/session/login":
            body = _read(self)
            phone = body.get("phone")
            password = body.get("password")
            if not phone or not password:
                _json(self, 400, {"error": {"code": "invalid_input", "message": "phone and password required"}})
                return
            if MOCK:
                token = str(uuid.uuid4())
                with _PENDING_LOCK:
                    _PENDING_LOGINS[token] = {"phone": phone, "password": password, "created_at": time.time()}
                _json(self, 200, {"requires_otp": True, "login_token": token})
                return
            # Real mode: reuse stored device_uuid to make login fully automatic when possible.
            try:
                import paypaython
                existing = session_store.load(SESSION_PATH) or {}
                stored_device_uuid = existing.get("device_uuid")
                pp = None
                last_err = None
                for du in ((stored_device_uuid,) if stored_device_uuid else ()) + (None,):
                    try:
                        pp = paypaython.PayPay(phone=phone, password=password, device_uuid=du)
                        break
                    except Exception as e:
                        last_err = e
                        pp = None
                        if du is None:
                            raise
                if pp is None:
                    raise last_err if last_err else RuntimeError("login_failed")
            except Exception as e:
                _set_last_error("login", e)
                _json(self, 401, {"error": {"code": "paypay_login_failed", "message": "PayPay ログインに失敗しました。", "detail": _LAST_ERROR}})
                return
            if getattr(pp, "access_token", None):
                session_store.save(SESSION_PATH, {
                    "device_uuid": getattr(pp, "device_uuid", None),
                    "client_uuid": getattr(pp, "client_uuid", None),
                    "access_token": pp.access_token,
                    "refresh_token": getattr(pp, "refresh_token", None),
                })
                global PAYPAY
                PAYPAY = pp
                _json(self, 200, {"ok": True, "requires_otp": False})
                return
            # 2FA (OTL) branch: needs approval on the phone plus the code from the notification.
            token = str(uuid.uuid4())
            with _PENDING_LOCK:
                _PENDING_LOGINS[token] = {"phone": phone, "password": password, "pp": pp, "created_at": time.time(), "device_uuid": getattr(pp, "device_uuid", None)}
            _json(self, 200, {"requires_otp": True, "login_token": token})
            return

        if self.path == "/session/otp":
            body = _read(self)
            login_token = body.get("login_token")
            otp = str(body.get("otp") or "").strip()
            with _PENDING_LOCK:
                pending = _PENDING_LOGINS.get(login_token)
            if not pending:
                _json(self, 400, {"error": {"code": "invalid_login_token", "message": "login session expired"}})
                return
            if MOCK:
                if otp != "1234":
                    _json(self, 401, {"error": {"code": "invalid_otp", "message": "invalid otp"}})
                    return
                session_store.save(SESSION_PATH, {
                    "device_uuid": "mock-device",
                    "client_uuid": "mock-client",
                    "access_token": "mock-token",
                    "refresh_token": "mock-refresh",
                })
                with _PENDING_LOCK:
                    _PENDING_LOGINS.pop(login_token, None)
                _json(self, 200, {"ok": True})
                return
            # Real mode.
            with _PENDING_LOCK:
                pending = _PENDING_LOGINS.get(login_token)
            if not pending:
                _json(self, 400, {"error": {"code": "invalid_login_token", "message": "login session expired"}})
                return
            if time.time() - pending.get("created_at", 0) > 600:
                with _PENDING_LOCK:
                    _PENDING_LOGINS.pop(login_token, None)
                _json(self, 400, {"error": {"code": "login_expired", "message": "login session expired"}})
                return
            pp = pending.get("pp")
            if pp is None:
                _json(self, 400, {"error": {"code": "invalid_login_token", "message": "login session expired"}})
                return
            try:
                pp.login(otp)
            except Exception as e:
                # Wrong/expired OTP or network error.
                _set_last_error("otp", e)
                _json(self, 401, {"error": {"code": "invalid_otp", "message": "OTP認証に失敗しました。", "detail": _LAST_ERROR}})
                return
            if not getattr(pp, "access_token", None):
                _LAST_ERROR = {"where": "otp", "type": "NoAccessToken", "detail": "login returned without access_token", "at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()) + "Z"}
                _json(self, 401, {"error": {"code": "invalid_otp", "message": "OTP認証に失敗しました。", "detail": _LAST_ERROR}})
                return
            session_store.save(SESSION_PATH, {
                "device_uuid": getattr(pp, "device_uuid", None) or pending.get("device_uuid"),
                "client_uuid": getattr(pp, "client_uuid", None),
                "access_token": pp.access_token,
                "refresh_token": getattr(pp, "refresh_token", None),
            })
            with _PENDING_LOCK:
                _PENDING_LOGINS.pop(login_token, None)
            PAYPAY = pp
            _json(self, 200, {"ok": True})
            return

        if self.path == "/session/resend":
            body = _read(self)
            login_token = body.get("login_token")
            with _PENDING_LOCK:
                pending = _PENDING_LOGINS.get(login_token)
            if not pending:
                _json(self, 400, {"error": {"code": "invalid_login_token", "message": "login session expired"}})
                return
            if time.time() - pending.get("created_at", 0) > 600:
                with _PENDING_LOCK:
                    _PENDING_LOGINS.pop(login_token, None)
                _json(self, 400, {"error": {"code": "login_expired", "message": "login session expired"}})
                return
            if MOCK:
                _json(self, 200, {"ok": True, "otp_prefix": "1234"})
                return
            pp = pending.get("pp")
            if pp is None:
                _json(self, 400, {"error": {"code": "invalid_login_token", "message": "login session expired"}})
                return
            try:
                pp.resend_otp(pending.get("otp_reference_id"))
                pending["otp_prefix"] = getattr(pp, "otp_prefix", pending.get("otp_prefix", ""))
                pending["otp_reference_id"] = getattr(pp, "otp_reference_id", pending.get("otp_reference_id", ""))
            except Exception:
                _json(self, 400, {"error": {"code": "resend_failed", "message": "OTP再送に失敗しました。"}})
                return
            _json(self, 200, {"ok": True, "otp_prefix": pending.get("otp_prefix", "")})
            return

        if self.path == "/session/logout":
            try:
                if os.path.exists(SESSION_PATH):
                    os.remove(SESSION_PATH)
            except Exception:
                pass
            PAYPAY = None
            with _PENDING_LOCK:
                _PENDING_LOGINS.clear()
            _json(self, 200, {"ok": True})
            return

        if self.path == "/session/refresh":
            if MOCK:
                _json(self, 200, {"ok": True})
                return
            try:
                if PAYPAY is None:
                    raise RuntimeError("not_logged_in")
                PAYPAY.token_refresh(PAYPAY.refresh_token)
                session_store.save(SESSION_PATH, {
                    "device_uuid": PAYPAY.device_uuid,
                    "client_uuid": PAYPAY.client_uuid,
                    "access_token": PAYPAY.access_token,
                    "refresh_token": PAYPAY.refresh_token,
                })
                _json(self, 200, {"ok": True})
            except Exception as e:
                _set_last_error("refresh", e)
                _json(self, 401, {"error": {"code": "refresh_failed", "message": "refresh failed", "detail": _LAST_ERROR}})
            return

        if self.path == "/links":
            body = _read(self)
            amount = int(body.get("amount", 0))
            order_id = body.get("order_id")
            payment_id = body.get("payment_id")
            idempotency_key = body.get("idempotency_key") or order_id
            # Validate payment/order correspondence for an existing key.
            with _ISSUANCE_LOCK:
                conn = _issuance_db()
                row = conn.execute(
                    "SELECT payment_id, order_id, status, result_json FROM issuance_records WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if row is not None:
                    db_payment_id, db_order_id, status, result_json = row
                    if db_payment_id != payment_id or db_order_id != order_id:
                        conn.close()
                        _json(self, 409, {"error": {"code": "idempotency_key_mismatch", "message": "idempotency key mismatch"}})
                        return
                    if status == "completed" and result_json:
                        conn.close()
                        _json(self, 200, json.loads(result_json))
                        return
                    # issuing: wait briefly for completion
                    for _ in range(50):
                        time.sleep(0.1)
                        row2 = conn.execute(
                            "SELECT status, result_json FROM issuance_records WHERE idempotency_key = ?",
                            (idempotency_key,),
                        ).fetchone()
                        if row2 and row2[0] == "completed" and row2[1]:
                            conn.close()
                            _json(self, 200, json.loads(row2[1]))
                            return
                    conn.close()
                    _json(self, 409, {"error": {"code": "issuance_in_progress", "message": "issuance in progress"}})
                    return
                # Insert issuing row first (UNIQUE constraint guards races)
                now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + "Z"
                try:
                    conn.execute(
                        "INSERT INTO issuance_records (idempotency_key, payment_id, order_id, amount, status, result_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                        (idempotency_key, payment_id, order_id, amount, "issuing", None, now, now),
                    )
                    conn.commit()
                except sqlite3.IntegrityError:
                    conn.close()
                    _json(self, 409, {"error": {"code": "issuance_in_progress", "message": "issuance in progress"}})
                    return
                conn.close()
                # Call PayPay outside the DB transaction
                try:
                    if MOCK:
                        r = mock_backend.create_link(amount, order_id, payment_id, idempotency_key)
                    else:
                        r = _real_create_link(amount)
                    result = {
                        "link": r["link"],
                        "paypay_order_id": r["paypay_order_id"],
                        "chat_room_id": r["chat_room_id"],
                        "order_id": order_id,
                        "payment_id": payment_id,
                        "idempotency_key": idempotency_key,
                    }
                    conn2 = _issuance_db()
                    conn2.execute(
                        "UPDATE issuance_records SET status='completed', result_json=?, updated_at=? WHERE idempotency_key=?",
                        (json.dumps(result), now, idempotency_key),
                    )
                    conn2.commit()
                    conn2.close()
                    _json(self, 200, result)
                except Exception as e:
                    _set_last_error("create_link", e)
                    _json(self, 500, {"error": {"code": "create_link_failed", "message": "create link failed", "detail": _LAST_ERROR}})
                return

        if self.path.startswith("/links/") and self.path.endswith("/cancel"):
            oid = self.path.split("/")[2]
            try:
                if MOCK:
                    ok = mock_backend.cancel(oid)
                else:
                    ok = _real_cancel(oid)
                _json(self, 200, {"ok": ok})
            except Exception:
                _json(self, 500, {"error": {"code": "cancel_failed", "message": "cancel failed"}})
            return

        # mock helper: set status (only in mock mode, for tests)
        if self.path.startswith("/mock/set-status"):
            if not MOCK:
                _json(self, 403, {"error": {"code": "forbidden", "message": "mock only"}})
                return
            body = _read(self)
            mock_backend.set_status(body.get("paypay_order_id"), body.get("status"))
            _json(self, 200, {"ok": True})
            return

        _json(self, 404, {"error": {"code": "not_found", "message": "not found"}})


def _normalize(status: str) -> str:
    s = (status or "").upper()
    if s in ("PENDING",):
        return "pending"
    if s in ("COMPLETED", "PAID", "RECEIVED", "SUCCESS", "DONE"):
        return "paid"
    if s in ("EXPIRED",):
        return "expired"
    if s in ("CANCELED", "CANCELLED", "REJECTED"):
        return "canceled"
    return "unknown"


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8099"))
    httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"paypay-adapter listening on {port} (mock={MOCK})")
    httpd.serve_forever()
