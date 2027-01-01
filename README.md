# PayPay Adapter

PayPay adapter for ripu-shop-system.

- **Polling mode (`poller.py`)**: for hosts with a Japanese IP that have no inbound HTTP port (e.g. PCS Discord bot hosting). The worker asks the Cloudflare API Worker for jobs and reports results. **Use this in production.**
- **HTTP server mode (`app.py`)**: the original HTTP API. Kept for local development and for Render (not used in production now).

## Files

- `poller.py`: polling worker (production).
- `app.py`: HTTP server (legacy / local).
- `session_store.py`: encrypted session storage.
- `mock.py`: mock PayPay backend.
- `cli_login.py`: login helper (run on a Japanese IP, e.g. phone with Termux).
- `paypaython/`: vendored PayPay API client.
- `Dockerfile`, `render.yaml`: Render deployment (kept as-is).

## Polling mode (PCS)

### How it works

1. The API Worker writes a job to D1 (`paypay_jobs`): `create_link`, `check_status` or `cancel`.
2. `poller.py` claims jobs with `POST /api/paypay-jobs/claim` (Bearer `PAYPAY_ADAPTER_TOKEN`).
3. It runs the job against PayPay from its own network (Japanese IP).
4. It reports the result with `POST /api/paypay-jobs/:id/result`.
5. The API Worker reads the result and continues the existing purchase flow.

The HTTP server (`app.py`) is still used only for the session login/status/logout endpoints. Purchases and status checks use jobs.

### Files to upload to PCS

Put these in the bot's folder on PCS:

- `poller.py`
- `app.py`
- `session_store.py`
- `mock.py`
- `paypaython/` (whole folder)
- `requirements.txt`
- `paypay_session.enc` (the session file made by `cli_login.py` on the phone)

Do not upload `cli_login.py` or `paypay_adapter_secrets.txt`.

### Environment variables (PCS)

| Name | Value |
| --- | --- |
| `PAYPAY_ADAPTER_TOKEN` | Same value as the API Worker secret `PAYPAY_ADAPTER_TOKEN` |
| `PAYPAY_SESSION_KEY` | Same 64-hex key used when `cli_login.py` made the session |
| `PAYPAY_SESSION_PATH` | Disk path of the uploaded session file (e.g. `/home/container/paypay_session.enc`) |
| `PAYPAY_ISSUANCE_DB` | Writable file path (e.g. `/home/container/paypay_issuance.db`) |
| `RIPU_API_BASE_URL` | Optional. Default: `https://ripu-shop-api.freebuffbuffy.workers.dev` |
| `PAYPAY_POLL_INTERVAL` | Optional. Seconds between polls. Default: `2` |

`PAYPAY_SESSION_BLOB` is not needed on PCS. `PAYPAY_MOCK` must be unset or `0`.

### Start command

```bash
python3 poller.py
```

The poller sets the session file permissions to `0600` at startup.

### Session expiry

If PayPay login expires, run `cli_login.py` again on the phone (Termux, Japanese IP), upload the new `paypay_session.enc` to PCS, and restart the bot.

### Local test (mock)

```bash
PAYPAY_MOCK=1 PAYPAY_ADAPTER_TOKEN=test PAYPAY_SESSION_KEY=$(python3 -c "print('00'*32)") python3 poller.py
```

## HTTP mode (local)

```bash
PAYPAY_MOCK=1 python3 app.py   # listens on 0.0.0.0:8099
```

## Render setup (legacy)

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

Note: Render is in Singapore. PayPay blocks `create_link` from overseas IPs (`BYPASS_OUTBOUND_BLOCK`), so Render cannot issue links.

## Security

- Phone/password are not stored.
- Only device_uuid, client_uuid, access_token, refresh_token are stored, encrypted with PAYPAY_SESSION_KEY.
- Secrets never appear in logs or responses.
