"""Polling worker for りぷshop SYSTEM.

Runs on a host with a Japanese IP address (e.g. PCS Discord bot hosting).
It asks the Cloudflare API Worker for PayPay jobs every few seconds, runs them
with the local PayPay session, and sends the result back.

Start: python3 poller.py
Env:   PAYPAY_ADAPTER_TOKEN (required), PAYPAY_SESSION_KEY (required),
       PAYPAY_SESSION_PATH (default /tmp/paypay_session.enc; set a disk path on PCS),
       RIPU_API_BASE_URL (default https://ripu-shop-api.freebuffbuffy.workers.dev),
       PAYPAY_ISSUANCE_DB (default /tmp/paypay_issuance.db; set a disk path on PCS),
       PAYPAY_POLL_INTERVAL (seconds, default 2),
       PAYPAY_MOCK=1 (local test only)
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

import app as adapter
import mock as mock_backend

API_BASE = os.environ.get("RIPU_API_BASE_URL", "https://ripu-shop-api.freebuffbuffy.workers.dev").rstrip("/")
TOKEN = os.environ.get("PAYPAY_ADAPTER_TOKEN", "")
POLL_INTERVAL = float(os.environ.get("PAYPAY_POLL_INTERVAL", "2"))
USER_AGENT = "ripu-paypay-poller/1.0"
ISSUING_STALE_SECONDS = 120


def _log(msg):
    print(msg, flush=True)


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + "Z"


def _request(method, path, body=None):
    data = json.dumps(body if body is not None else {}).encode()
    req = urllib.request.Request(
        API_BASE + path,
        data=data,
        method=method,
        headers={
            "Authorization": "Bearer " + TOKEN,
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=20) as res:
        raw = res.read()
    return json.loads(raw.decode() or "{}")


def _claim():
    res = _request("POST", "/api/paypay-jobs/claim", {})
    return res.get("job")


def _report_done(job_id, result):
    _request("POST", "/api/paypay-jobs/%s/result" % job_id, {"status": "done", "result": result})


def _report_failed(job_id, error):
    _request("POST", "/api/paypay-jobs/%s/result" % job_id, {"status": "failed", "error": error})


def _error_from_exception(where, e, default_code, default_message):
    adapter._set_last_error(where, e)
    cls = type(e).__name__
    if "Login" in cls:
        return {"code": "not_logged_in", "message": "PayPay にログインしていません。"}
    if "Antibot" in cls:
        return {"code": "antibot", "message": "PayPayのBot検知に当たりました。時間をおいて再試行してください。"}
    if "NetWork" in cls:
        return {"code": "network_error", "message": "PayPay に接続できませんでした。"}
    return {"code": default_code, "message": default_message}


def _create_link(payload):
    amount = int(payload.get("amount") or 0)
    order_id = payload.get("order_id")
    payment_id = payload.get("payment_id")
    idempotency_key = payload.get("idempotency_key") or order_id
    if amount <= 0 or not idempotency_key:
        return False, {"code": "invalid_input", "message": "amount and idempotency_key are required"}

    with adapter._ISSUANCE_LOCK:
        conn = adapter._issuance_db()
        try:
            row = conn.execute(
                "SELECT payment_id, order_id, status, result_json, updated_at FROM issuance_records WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if row is not None:
                db_payment_id, db_order_id, status, result_json, updated_at = row
                if db_payment_id != payment_id or db_order_id != order_id:
                    return False, {"code": "idempotency_key_mismatch", "message": "idempotency key mismatch"}
                if status == "completed" and result_json:
                    return True, json.loads(result_json)
                # An old "issuing" row from a crash must not block retries forever.
                stale = False
                try:
                    stale = updated_at is not None and updated_at < time.strftime(
                        "%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - ISSUING_STALE_SECONDS)
                    ) + "Z"
                except Exception:
                    stale = False
                if not stale:
                    return False, {"code": "issuance_in_progress", "message": "issuance in progress"}
                conn.execute("DELETE FROM issuance_records WHERE idempotency_key = ?", (idempotency_key,))

            now = _now_iso()
            try:
                conn.execute(
                    "INSERT INTO issuance_records (idempotency_key, payment_id, order_id, amount, status, result_json, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (idempotency_key, payment_id, order_id, amount, "issuing", None, now, now),
                )
                conn.commit()
            except Exception:
                return False, {"code": "issuance_in_progress", "message": "issuance in progress"}

            try:
                if adapter.MOCK:
                    r = mock_backend.create_link(amount, order_id, payment_id, idempotency_key)
                else:
                    r = adapter._real_create_link(amount)
                result = {
                    "link": r["link"],
                    "paypay_order_id": r["paypay_order_id"],
                    "chat_room_id": r["chat_room_id"],
                    "order_id": order_id,
                    "payment_id": payment_id,
                    "idempotency_key": idempotency_key,
                }
            except Exception as e:
                conn.execute(
                    "DELETE FROM issuance_records WHERE idempotency_key = ? AND status = 'issuing'",
                    (idempotency_key,),
                )
                conn.commit()
                return False, _error_from_exception("create_link", e, "create_link_failed", "create link failed")

            conn.execute(
                "UPDATE issuance_records SET status='completed', result_json=?, updated_at=? WHERE idempotency_key=?",
                (json.dumps(result), _now_iso(), idempotency_key),
            )
            conn.commit()
            return True, result
        finally:
            conn.close()


def _check_status(payload):
    paypay_order_id = payload.get("paypay_order_id")
    link = payload.get("link")
    target = link or paypay_order_id
    if not target:
        return False, {"code": "invalid_input", "message": "paypay_order_id required"}
    try:
        if adapter.MOCK:
            st = mock_backend.check_status(paypay_order_id)
        else:
            st = adapter._real_check_status(target)
        return True, {"status": adapter._normalize(st)}
    except Exception as e:
        return False, _error_from_exception("check_status", e, "check_failed", "check failed")


def _cancel(payload):
    paypay_order_id = payload.get("paypay_order_id")
    link = payload.get("link")
    verification_code = payload.get("verification_code")
    target = link or verification_code or paypay_order_id
    if not target:
        return False, {"code": "invalid_input", "message": "paypay_order_id required"}
    try:
        if adapter.MOCK:
            ok = mock_backend.cancel(paypay_order_id)
        else:
            ok = adapter._real_cancel(target)
        return True, {"ok": bool(ok)}
    except Exception as e:
        return False, _error_from_exception("cancel", e, "cancel_failed", "cancel failed")


def _execute(job):
    jtype = job.get("type")
    payload = job.get("payload") or {}
    if not adapter.MOCK and adapter.PAYPAY is None:
        adapter._load_session()
    if jtype == "create_link":
        return _create_link(payload)
    if jtype == "check_status":
        return _check_status(payload)
    if jtype == "cancel":
        return _cancel(payload)
    return False, {"code": "unknown_job_type", "message": "unknown job type"}


def main():
    if not TOKEN:
        _log("PAYPAY_ADAPTER_TOKEN is missing; refusing to start")
        sys.exit(1)
    if os.path.exists(adapter.SESSION_PATH):
        try:
            os.chmod(adapter.SESSION_PATH, 0o600)
        except Exception:
            pass
    if not adapter.MOCK and adapter.PAYPAY is None:
        adapter._load_session()
    _log(
        "paypay poller started: api=%s mock=%s session_file=%s logged_in=%s interval=%ss"
        % (API_BASE, adapter.MOCK, adapter.SESSION_PATH, adapter.PAYPAY is not None or adapter.MOCK, POLL_INTERVAL)
    )

    backoff = POLL_INTERVAL
    while True:
        try:
            job = _claim()
            backoff = POLL_INTERVAL
            if job is None:
                time.sleep(POLL_INTERVAL)
                continue
            ok, data = _execute(job)
            if ok:
                _report_done(job["id"], data)
                _log("job %s (%s) done" % (job["id"], job.get("type")))
            else:
                _report_failed(job["id"], data)
                _log("job %s (%s) failed: %s" % (job["id"], job.get("type"), data.get("code")))
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read()[:200].decode("utf-8", "replace")
            except Exception:
                pass
            _log("api http error %s: %s" % (e.code, body))
            if e.code == 401:
                _log("adapter token rejected; check PAYPAY_ADAPTER_TOKEN")
                time.sleep(30)
            else:
                time.sleep(min(10, max(POLL_INTERVAL, backoff)))
                backoff = min(10, max(POLL_INTERVAL, backoff * 2))
        except Exception as e:
            _log("poller error: %s" % repr(e)[:200])
            time.sleep(min(10, max(POLL_INTERVAL, backoff)))
            backoff = min(10, max(POLL_INTERVAL, backoff * 2))


if __name__ == "__main__":
    main()
