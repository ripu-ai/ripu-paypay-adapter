# PayPay Adapter

PayPay adapter for ripu-shop-system. Exposes a small HTTP API.

## Files

- `app.py`: HTTP server.
- `session_store.py`: encrypted session storage.
- `mock.py`: mock PayPay backend.
- `cli_login.py`: optional real-mode login helper.
- `Dockerfile`, `render.yaml`: Render deployment.

## Run locally (mock)

```bash
PAYPAY_MOCK=1 python3 app.py
```

Listens on `0.0.0.0:8099`.

## Render setup (free Web Service)

1. Create a free Web Service from this repository.
2. Set these environment variables in Render (names only):
   - `PAYPAY_MOCK` (`1` for mock, unset/`0` for real)
   - `PAYPAY_SESSION_KEY` (64 hex chars, 32 bytes)
   - `PAYPAY_ADAPTER_TOKEN`
   - `PAYPAY_SESSION_PATH` (example: `/tmp/paypay_session.enc`)
   - `PAYPAY_SESSION_BLOB` (optional, for restoring session on ephemeral hosts)
   - `PAYPAY_ISSUANCE_DB` (example: `/tmp/paypay_issuance.db`)
   - `PORT` (Render sets this automatically)
3. Health check path: `/health`.
4. For real mode, run `cli_login.py` or use the adapter login endpoints.

## Security

- Phone/password are not stored.
- Only device_uuid, client_uuid, access_token, refresh_token are stored, encrypted with PAYPAY_SESSION_KEY.
- Secrets never appear in logs or responses.
