# TransfersDemoApp — Isolated Sandbox Microservice for CauseCall

Standalone FastAPI microservice (`uvicorn app.main:app --host 0.0.0.0 --port 8081`) with persistent SQLite synthetic ledger (`SANDBOX_SQLITE_PATH`), structured PII-redacted JSONL runtime logs (`SANDBOX_LOGS_PATH`), deterministic injected clock (`early_morning_ist`, `midday_ist`, `after_cutoff_ist`, `custom`), and reviewed immutable `artifacts/bad` and `artifacts/fixed` bundles.

Zero imports from `causecall` or `engine`. Zero real funds or real customer accounts.

## Domain & Artifact Modules

- `artifacts/bad/` vs `artifacts/fixed/`:
  - `cutoff.py`: UTC hour `>= 16` defect vs `Asia/Kolkata` (`16:00 IST`) cutoff per `DOC-CUTOFF-01`
  - `daily_limit.py`: `>= 100000.00` boundary defect vs `> 100000.00` per `DOC-LIMITS-01`
  - `calculator.py`: binary float rounding vs `Decimal` `ROUND_HALF_UP` per `DOC-FEES-01`
  - `idempotency.py`: case-sensitive header lookup vs case-insensitive locked check per `DOC-IDEMPOTENCY-01`
  - `sms.py`: single attempt vs 3-attempt retry per `DOC-SMS-01`
- `app/`: legacy endpoints (`POST /api/transfers`, `GET /api/transfers/{id}`, etc.) preserved alongside new sandbox endpoints (`GET /healthz`, `GET /health`, `GET /api/revision`, `POST /api/sandbox/transactions`, `GET /api/sandbox/transactions/{id}`, `GET /api/logs`, `POST /api/regression/run`, `POST /api/artifacts/stage`).

## Environment Variables

- `PORT` (default `8081`)
- `SANDBOX_DEFAULT_ARTIFACT` (`bad` | `fixed`, default `bad`)
- `SANDBOX_SQLITE_PATH` (default `transfers-demo-app/data/sandbox_ledger.db`)
- `SANDBOX_LOGS_PATH` (default `transfers-demo-app/data/sandbox_logs.jsonl`)
- `SANDBOX_SHARED_SECRET` (optional `X-Sandbox-Secret` required by `POST /api/artifacts/stage`)

## Standalone Test & Container Run

```bash
cd transfers-demo-app
pytest -q tests/test_sandbox_service.py
uvicorn app.main:app --host 0.0.0.0 --port 8081
```
