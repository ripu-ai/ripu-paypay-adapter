import os
import json
import base64
import stat
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

SESSION_FILE_MODE = 0o600


def _key() -> bytes:
    raw = os.environ.get("PAYPAY_SESSION_KEY", "")
    if not raw or len(raw) < 64:
        raise ValueError("PAYPAY_SESSION_KEY is missing or too short (need 64 hex chars).")
    hexpart = raw[:64]
    try:
        key = bytes.fromhex(hexpart)
    except ValueError as exc:
        raise ValueError("PAYPAY_SESSION_KEY must be hex.") from exc
    if len(key) != 32:
        raise ValueError("PAYPAY_SESSION_KEY must decode to 32 bytes.")
    if any(c not in "0123456789abcdefABCDEF" for c in hexpart):
        raise ValueError("PAYPAY_SESSION_KEY must be hexadecimal.")
    return key


def encrypt(obj: dict) -> str:
    aes = AESGCM(_key())
    iv = os.urandom(12)
    ct = aes.encrypt(iv, json.dumps(obj).encode(), None)
    return base64.b64encode(iv + ct).decode()


def decrypt(blob: str) -> dict:
    aes = AESGCM(_key())
    data = base64.b64decode(blob)
    iv, ct = data[:12], data[12:]
    return json.loads(aes.decrypt(iv, ct, None))


def _check_mode(path: str) -> None:
    mode = stat.S_IMODE(os.stat(path).st_mode)
    if mode != SESSION_FILE_MODE:
        raise PermissionError(
            f"session file permissions are {oct(mode)}, expected {oct(SESSION_FILE_MODE)}",
        )


def load(path: str) -> dict | None:
    if not os.path.exists(path):
        return None
    _check_mode(path)
    with open(path) as f:
        return decrypt(f.read().strip())


def save(path: str, obj: dict) -> None:
    # Write with restrictive permissions from the start.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, SESSION_FILE_MODE)
    with os.fdopen(fd, "w") as f:
        f.write(encrypt(obj))
    os.chmod(path, SESSION_FILE_MODE)
    _check_mode(path)
