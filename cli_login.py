import getpass
import os
import sys

import session_store


def main():
    print("PayPay login (phone/password read from stdin, never stored)")
    phone = input("phone: ").strip()
    password = getpass.getpass("password: ")
    try:
        import paypaython as paypaython
    except Exception:
        print("paypaython not installed; cannot login")
        sys.exit(1)
    path = os.environ.get("PAYPAY_SESSION_PATH", "./paypay_session.enc")
    try:
        existing = session_store.load(path) or {}
    except Exception:
        existing = {}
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
                print("login failed:", repr(e))
                sys.exit(1)
    if pp is None:
        print("login failed:", repr(last_err))
        sys.exit(1)
    if not getattr(pp, "access_token", None):
        # 2FA (OTL) branch: approve on the phone, then paste the code/URL.
        print("Approve the login on your PayPay app, then paste the code or URL:")
        code = input("code/url: ").strip()
        try:
            pp.login(code)
        except Exception as e:
            print("login failed:", repr(e))
            sys.exit(1)
    if not getattr(pp, "access_token", None):
        print("login failed: no access token")
        sys.exit(1)
    session_store.save(path, {
        "device_uuid": getattr(pp, "device_uuid", None),
        "client_uuid": getattr(pp, "client_uuid", None),
        "access_token": pp.access_token,
        "refresh_token": getattr(pp, "refresh_token", None),
    })
    print("session saved (encrypted):", path)
    with open(path) as f:
        blob = f.read().strip()
    print("===== BEGIN PAYPAY_SESSION_BLOB =====")
    print(blob)
    print("===== END PAYPAY_SESSION_BLOB =====")
    print("Copy the line(s) between BEGIN and END and set it as PAYPAY_SESSION_BLOB on Render.")


if __name__ == "__main__":
    main()
