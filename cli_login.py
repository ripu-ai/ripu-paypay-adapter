import getpass
import os
import sys

import session_store

def main():
    print("PayPay login (phone/password read from stdin, never stored)")
    phone = input("phone: ").strip()
    password = getpass.getpass("password: ")
    try:
        import PayPaython as paypaython
    except Exception:
        print("paypaython not installed; cannot login")
        sys.exit(1)
    pp = paypaython.PayPay(phone=phone, password=password)
    session_store.save(os.environ.get("PAYPAY_SESSION_PATH", "/tmp/paypay_session.enc"), {
        "device_uuid": getattr(pp, "device_uuid", None),
        "client_uuid": pp.client_uuid,
        "access_token": pp.access_token,
        "refresh_token": pp.refresh_token,
    })
    print("session saved (encrypted)")

if __name__ == "__main__":
    main()
