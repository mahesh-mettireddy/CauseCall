# TransfersDemoApp — Target Banking Microservice for TriagePilot

> *"Live & Fixture Target Microservice for 4-Way Evidentiary Cross-Examination."*

- **Parent Project:** [`README.md`](../README.md)
- **Full Technical Specification:** [`ARCHITECTURE_AND_SPEC.md`](../ARCHITECTURE_AND_SPEC.md)

---

## 📌 Domain Modules (`app/`)

- [`app/transfers/`](app/transfers/): Core payment orchestration (`service.py`), same-day cutoff windows (`cutoff.py` — `S01`), and idempotency handling (`idempotency.py` — `S03`).
- [`app/fees/`](app/fees/): Tiered percentage fee calculation and rounding logic (`calculator.py` — `S02`).
- [`app/notifications/`](app/notifications/): Downstream SMS notification gateway dispatch (`sms.py` — `S04`).
- [`app/limits/`](app/limits/): Retail daily aggregate and per-transfer volume limits (`daily_limit.py` — `S06`).
- [`app/settlement/`](app/settlement/): NEFT batch settlement processing (`batch.py` — `S09`).
- [`app/beneficiary/`](app/beneficiary/): Domestic and international beneficiary validation (`manager.py` — `S10`).

---

## 🚀 Running Standalone Locally

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```
